"""Exercise the exact GET-to-DELETE race on a temporary native Amane instance."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time

from run_amane_native_deletion import AmaneCleanup, Trace, isolated_server, seed
from film_deletion import store


GUARDED = 'RETAINED_NO_ATOMIC_REBIND_GUARD'


def verify(api, data, allowed, evidence):
    calls = evidence.setdefault('apiCalls', [])
    trace = Trace(api, calls)
    database = data / 'amane.db'
    watch, fixture = allowed / 'watch', allowed / 'fixture'
    watch.mkdir()
    fixture.mkdir()
    assert trace.request('POST','tasks/worker/pause')[0] == 200
    assert trace.request('GET','tasks/worker') == (200,{'paused':True})
    with closing(sqlite3.connect(database.as_uri()+'?mode=rw',uri=True)) as con, con:
        seed(con,fixture,data/'resources'/'sample.asset')
        con.execute("insert into metadata(id,number,title,created_at,updated_at) "
                    "select 601,'D1-legacy','Legacy response loss fixture',created_at,updated_at from metadata where id=401")
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as con:
        evidence['journalMode'] = con.execute('pragma journal_mode').fetchone()[0]
        evidence['mediaForeignKeys'] = con.execute('pragma foreign_key_list(media_files)').fetchall()
    status, spec = api.request('GET','docs/openapi.json')
    assert status == 200
    operation = spec['paths']['/api/metadata/{metadata_id}']['delete']
    assert 'requestBody' not in operation
    evidence['metadataDeleteOpenApi'] = operation
    evidence['mediaPatchOpenApi'] = spec['components']['schemas']['MediaFileUpdateRequest']
    _, config = api.request('GET','config')
    assert config['watcher']['media_extensions'] == ['.avbdwatch'] and not config['watcher']['use_polling']
    evidence['watcherConfig'] = dict(extensions=config['watcher']['media_extensions'],usePolling=False)
    status, _ = trace.request('POST','libraries',dict(path=str(watch),name='D1 Watcher isolated fixture',
                              scan=False,automation='watch',ingest='native',auto_organize=False))
    assert status in (200,201), status

    def register_and_bind(name, meta):
        file = watch/(name+'.avbdwatch')
        assert not file.exists()
        created = datetime.now(timezone.utc).isoformat()
        file.write_bytes(b'Isolated D1 text for the native Watcher; contains no media stream.\n')
        deadline = time.monotonic()+14
        while time.monotonic()<deadline:
            status, recent = trace.request('GET','media?limit=20')
            assert status == 200
            match = next((item for item in recent['items'] if Path(item['path'])==file),None)
            if match:
                break
            time.sleep(0.25)
        else:
            raise AssertionError('Native Watcher did not register the isolated text fixture')
        assert match['metadata_id'] is None
        status, bound = trace.request('PATCH',f'media/{match["id"]}',{'metadata_id':meta})
        assert status == 200 and bound['metadata_id'] == meta
        assert trace.request('GET',f'metadata/{meta}')[1]['files'][0]['id'] == match['id']
        return dict(id=match['id'], createdFileAt=created, registeredAt=match['created_at'], metadataId=meta,
                    watchedPath=str(file))

    class Interleaved:
        def request(self, method, route, body=None):
            status, value = trace.request(method,route,body)
            if method=='GET' and route=='metadata/201' and 'watcherRebind' not in evidence:
                assert status==200 and value['files']==[]
                evidence['candidateSawEmptyAt']=datetime.now(timezone.utc).isoformat()
                evidence['watcherRebind'] = register_and_bind('D1-201-racing',201)
            return status,value

    checkpoint = data/'candidate-checkpoint.json'
    plan = dict(media=21,meta=201,taskIds=[21,22],staged=str(fixture/'21.asset'))
    state = {}
    cleanup = AmaneCleanup(Interleaved(),plan,state,lambda:store(checkpoint,state))
    cleanup.verify_media()
    cleanup.cleanup()
    assert state['metadata']==GUARDED and state['metadataReason']
    evidence['candidateCheckpoint'] = state
    assert trace.request('GET','media/21') == (404,None)
    rebound=f'media/{evidence["watcherRebind"]["id"]}'
    assert trace.request('GET',rebound)[1]['metadata_id']==201
    assert not any(c['method']=='DELETE' and c['path']=='/api/metadata/201' for c in calls)
    restored=json.loads(checkpoint.read_bytes())
    before=len(calls)
    AmaneCleanup(trace,plan,restored,lambda:store(checkpoint,restored)).cleanup()
    assert len(calls)==before and restored==state
    evidence['reenteredWithoutRequests']=True

    # Negative control of the old ordering, isolated rows only. Upstream
    # deliberately detaches an intervening reference and then deletes Metadata.
    assert trace.request('DELETE','media/41') == (204,None)
    status, empty = trace.request('GET','metadata/401')
    assert status==200 and empty['files']==[]
    control=register_and_bind('D1-401-control',401)
    assert trace.request('DELETE','metadata/401') == (204,None)
    assert trace.request('GET','metadata/401') == (404,None)
    status, after=trace.request('GET',f'media/{control["id"]}')
    assert status==200 and after['metadata_id'] is None and after['status']=='pending'
    evidence['nativeNegativeControl']=dict(watcher=control,after=after)

    # Model a real Revision-1 write that committed but lost its response.
    # The R2 candidate recovers only from authoritative GET and never replays it.
    trace.lose={('DELETE','metadata/601')}
    try:
        trace.request('DELETE','metadata/601')
    except TimeoutError:
        pass
    else:
        raise AssertionError('Legacy response was not dropped')
    legacy=dict(media='ABSENT',mediaVerified=True)
    recovery_plan=dict(media=61,meta=601,taskIds=[],staged=str(fixture/'61.asset'))
    before=len(calls)
    AmaneCleanup(trace,recovery_plan,legacy,lambda:store(checkpoint,legacy)).cleanup()
    assert legacy['metadata']=='ABSENT' and legacy['metadataReason']
    assert all(c['method']=='GET' for c in calls[before:])
    evidence['legacyRecovery']=legacy
    evidence['result']='PASS'


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--server',required=True,type=Path)
    parser.add_argument('--evidence',required=True,type=Path)
    args=parser.parse_args()
    evidence={}
    try:
        with isolated_server(args.server,evidence,watch_extension='.avbdwatch') as (api,data,allowed):
            verify(api,data,allowed,evidence)
    finally:
        root=evidence.get('isolatedRoot')
        evidence['temporaryDirectoryRemoved']=bool(root) and not Path(root).exists()
        with args.evidence.open('x',encoding='utf-8') as f:
            json.dump(evidence,f,ensure_ascii=False,indent=2)
        print(json.dumps({k:evidence.get(k) for k in ('result','amaneVersion','serverSha256','processId',
                                                         'exitCode','temporaryDirectoryRemoved')}),flush=True)


if __name__=='__main__':
    main()
