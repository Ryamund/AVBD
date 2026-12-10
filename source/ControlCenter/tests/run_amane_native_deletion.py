"""Run against a supervised Amane 0.28.0 server in a new temporary directory."""
from contextlib import closing, contextmanager
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
from amane_deletion_api import AmaneApi, AmaneCleanup
from deletion_ntfs import safe


@contextmanager
def isolated_server(executable, evidence, watch_extension=None):
    executable = executable.resolve(strict=True)
    package = executable.parent / '_internal/amane-0.28.0.dist-info/METADATA'
    version = next(x for x in package.read_text(encoding='utf-8').splitlines() if x.startswith('Version: '))
    if version != 'Version: 0.28.0' or executable.name != 'Amane.Server.exe':
        raise ValueError('A verified Amane.Server.exe 0.28.0 is required')
    with executable.open('rb') as server:
        digest = hashlib.file_digest(server, 'sha256').hexdigest()
    if digest != 'f474859f3b149586e555c4cb5129a90abb8ad8222b8f942ae3aa1ef9469a7105':
        raise ValueError('Amane.Server.exe does not match the reviewed installed binary')
    evidence['serverSha256'] = digest
    parent = safe(Path(os.environ['LOCALAPPDATA']) / 'Temp')
    with tempfile.TemporaryDirectory(prefix='avbd-d1-amane-', dir=parent) as temp:
        root = safe(Path(temp))
        evidence['isolatedRoot'] = str(root)
        evidence['amaneVersion'] = version.split()[-1]
        data, logs, allowed = [root / n for n in ('data', 'logs', 'allowed')]
        for path in (data, logs, allowed):
            path.mkdir()
        if watch_extension is not None:
            if watch_extension != '.avbdwatch':
                raise ValueError('The watcher fixture accepts only its own text extension')
            (data / 'config.toml').write_text(
                '[watcher]\nuse_polling = false\nmedia_extensions = [".avbdwatch"]\n',encoding='utf-8')
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
        if port == 18000:
            raise ValueError('Refusing to use the formal Amane port')
        env = {key:value for key,value in os.environ.items() if not key.startswith('AMANE_')}
        env.update(AMANE_HOST='127.0.0.1', AMANE_PORT=str(port), AMANE_DATA_DIR=str(data),
                   AMANE_LOG_DIR=str(logs), AMANE_SAFE_DIRS=str(allowed), AMANE_SUPERVISED='1',
                   AMANE_UPDATE_URL='http://127.0.0.1:1')
        cfg = dict(amaneUrl=f'http://127.0.0.1:{port}', amaneData=str(data))
        api = AmaneApi(cfg)
        ready = False
        with (root / 'server.stdout').open('wb') as stdout, (root / 'server.stderr').open('wb') as stderr:
            proc = subprocess.Popen([str(executable)], cwd=root, env=env, stdout=stdout, stderr=stderr,
                                    stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            evidence.update(processId=proc.pid, port=port)
            try:
                deadline = time.monotonic() + 35
                while proc.poll() is None and time.monotonic() < deadline:
                    if (data / 'token').is_file():
                        try:
                            status, info = api.request('GET', 'system/desktop')
                            if status == 200 and info.get('supervised') is True:
                                ready = True
                                break
                        except (OSError, ValueError):
                            pass
                    time.sleep(0.25)
                if not ready:
                    # Do not include startup output, which may contain the generated key.
                    raise RuntimeError(f'Isolated server did not attest its data path, rc={proc.poll()}')
                evidence['isolatedInstanceVerified'] = True
                evidence['database'] = str(data / 'amane.db')
                yield api, data, allowed
            finally:
                try:
                    if ready and proc.poll() is None:
                        try:
                            api.request('POST', 'system/restart')
                        except OSError:
                            pass
                        proc.wait(timeout=15)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=10)
                    evidence['exitCode'] = proc.returncode


class Trace:
    def __init__(self, api, calls):
        self.api, self.calls = api, calls
        self.lose = set()

    def request(self, method, route, data=None):
        status, body = self.api.request(method, route, data)
        self.calls.append(dict(method=method, path='/api/' + route, request=data, http=status, response=body))
        if (method, route) in self.lose:
            self.lose.remove((method, route))
            self.calls[-1]['discardedAfterServerResponse'] = True
            raise TimeoutError('test dropped response after actual native commit')
        return status, body


def seed(db, allowed, cache):
    now = '2026-12-06 00:00:00'
    db.execute("pragma foreign_keys=on")
    db.execute("insert into libraries(id,name,path,recursive,patterns,video_template,automation) "
               "values(1,'D1 temporary fixture',?,0,'[]','{number}','NONE')", (str(allowed),))
    data = [(11, 101), (12, 101), (21, 201), (31, 301), (41, 401)]
    for key, meta in sorted({(m, f'D1-{m}') for _, m in data}):
        db.execute('insert into metadata(id,number,title,created_at,updated_at) values(?,?,?,?,?)',
                   (key, meta, 'D1 synthetic text scenario', now, now))
    for media, meta in data:
        db.execute('insert into media_files(id,path,status,metadata_id,library_id,created_at,updated_at) '
                   "values(?,?,'PENDING',?,1,?,?)", (media, str(allowed / f'{media}.asset'), meta, now, now))
    for task, media, status, root in [(11, 11, 'DONE', 11), (12, 12, 'DONE', 11), (21, 21, 'DONE', 21),
                                      (22, 21, 'FAILED', 21), (31, 31, 'QUEUED', None), (41, 41, 'DONE', None)]:
        payload = json.dumps(dict(number=f'D1-{media}', media_file_id=media))
        db.execute("insert into tasks(id,type,status,payload,retries,priority,created_at,root_task_id) "
                   "values(?,'SCRAPE',?,?,0,0,?,?)", (task, status, payload, now, root))
    db.executemany('insert into task_links(parent_task_id,child_task_id,key,created_at) values(?,?,?,?)',
                   [(11, 12, 'outside', now), (21, 22, 'inside', now)])
    for table, key in [('actors', 'actor_id'), ('directors', 'director_id'), ('tags', 'tag_id')]:
        db.execute(f'insert into {table}(id,name,created_at,updated_at) values(1,?,?,?)', (table, now, now))
        db.execute(f'insert into metadata_{table}(metadata_id,{key},position) values(201,1,0)')
        db.execute(f'insert into metadata_{table}(metadata_id,{key},position) values(101,1,0)')
    db.execute('insert into user_tags(id,name,created_at,updated_at) values(1,?,?,?)', ('D1 user tag', now, now))
    db.executemany('insert into metadata_user_tags(metadata_id,user_tag_id) values(?,1)', [(101,), (201,)])
    db.executemany('insert into comments(metadata_id,body,created_at,updated_at) values(?,?,?,?)',
                   [(101, 'shared', now, now), (201, 'target', now, now)])
    url = 'https://example.invalid/d1-shared-art'
    db.execute('update metadata set poster_urls=?,actors=?,directors=?,tags=? where id in (101,201)',
               tuple(json.dumps([value]) for value in (url, 'actors', 'directors', 'tags')))
    db.execute('insert into resources(id,url,file_path,downloaded_at) values(1,?,?,?)', (url, cache.name, now))


def verify_integration(api, data, allowed, evidence):
    calls = evidence.setdefault('apiCalls', [])
    trace = Trace(api, calls)
    status, spec = api.request('GET', 'docs/openapi.json')
    if status == 200:
        resources = {path: sorted(methods) for path, methods in spec['paths'].items()
                     if path.startswith('/api/resources')}
        evidence['resourceOpenApiRoutes'] = resources
        assert resources and not any('delete' in methods for methods in resources.values())
    else:
        evidence['resourceOpenApiStatus'] = status
    status, _ = trace.request('POST', 'tasks/worker/pause')
    assert status == 200 and trace.request('GET', 'tasks/worker') == (200, {'paused': True})
    cache = data / 'resources' / 'd1-shared-art.asset'
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(b'owned temporary shared artwork')
    database = data / 'amane.db'
    with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True)) as con, con:
        seed(con, allowed, cache)
    evidence['artBefore'] = hashlib.sha256(cache.read_bytes()).hexdigest()
    outcomes = evidence.setdefault('outcomes', {})
    checkpoints = evidence.setdefault('checkpoints', {})

    def start(media, meta, ids):
        state = {}
        outcomes[str(media)] = state
        planned = dict(media=media, meta=meta, staged=str(allowed / f'{media}.asset'), taskIds=ids)
        def save():
            checkpoints.setdefault(str(media), []).append(json.loads(json.dumps(state)))
        handler = AmaneCleanup(trace, planned, state, save)
        handler.verify_media()
        return handler, state

    handler, state = start(11, 101, [11])
    handler.cleanup()
    assert state['tasks'] == {'11': 'RETAINED_EXTERNAL_SUCCESSOR'}
    assert state['externalSuccessors'] == {'11': [12]} and state['metadata'] == 'RETAINED_SHARED'
    assert trace.request('GET', 'media/11') == (404, None)
    assert trace.request('GET', 'media/12')[1]['metadata_id'] == 101

    handler, state = start(21, 201, [21, 22])
    detail = trace.request('GET', 'metadata/201')[1]
    assert detail['actor_ids'] and detail['director_ids'] and detail['tag_ids'] and detail['user_tags'] and detail['comments']
    handler.cleanup()
    assert state['tasks'] == {'21': 'ABSENT', '22': 'ABSENT'}
    assert state['metadata'] == 'RETAINED_NO_ATOMIC_REBIND_GUARD'
    assert trace.request('GET', 'metadata/201')[1]['files'] == []

    handler, state = start(31, 301, [31])
    writes_before = len([event for event in calls if event['method'] != 'GET'])
    try:
        handler.cleanup()
    except ValueError as error:
        assert '任务 31 不可删除' in str(error), str(error)
    else:
        raise AssertionError('Active task was not rejected')
    assert len([event for event in calls if event['method'] != 'GET']) == writes_before
    assert trace.request('GET', 'media/31')[0] == 200
    outcomes['31']['activeTaskBlocked'] = True

    handler, state = start(41, 401, [41])
    trace.lose = {('POST', 'tasks/batch'), ('DELETE', 'media/41')}
    handler.cleanup()
    assert not trace.lose and state['metadata'] == 'RETAINED_NO_ATOMIC_REBIND_GUARD' and state['tasks'] == {'41': 'ABSENT'}
    first_writes = len([event for event in calls if event['method'] != 'GET'])
    handler.cleanup()
    assert len([event for event in calls if event['method'] != 'GET']) == first_writes

    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as con:
        counts = evidence.setdefault('cascadeCounts', {})
        for table in ('metadata_actors', 'metadata_directors', 'metadata_tags', 'metadata_user_tags', 'comments'):
            counts[table] = {str(i): con.execute(
                f'select count(*) from {table} where metadata_id=?', (i,)).fetchone()[0] for i in (101, 201)}
            assert counts[table] == {'101': 1, '201': 1}, counts
        evidence['taskLinks'] = con.execute(
            'select parent_task_id,child_task_id from task_links order by parent_task_id').fetchall()
        assert evidence['taskLinks'] == [(11, 12)]
        evidence['resourceRows'] = con.execute('select id,file_path from resources order by id').fetchall()
        assert evidence['resourceRows'] == [(1, cache.name)]
    evidence['artAfter'] = hashlib.sha256(cache.read_bytes()).hexdigest()
    assert evidence['artBefore'] == evidence['artAfter']
    assert not any(call['method']=='DELETE' and '/metadata/' in call['path'] for call in calls)
    evidence['result'] = 'PASS'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--server', required=True, type=Path)
    parser.add_argument('--evidence', required=True, type=Path)
    args = parser.parse_args()
    evidence = {}
    try:
        with isolated_server(args.server, evidence) as (api, data, allowed):
            verify_integration(api, data, allowed, evidence)
    finally:
        evidence['temporaryDirectoryRemoved'] = bool(evidence.get('isolatedRoot')) and not Path(
            evidence['isolatedRoot']).exists()
        with args.evidence.open('x', encoding='utf-8') as out:
            json.dump(evidence, out, indent=2, ensure_ascii=False)


if __name__ == '__main__':
    main()
