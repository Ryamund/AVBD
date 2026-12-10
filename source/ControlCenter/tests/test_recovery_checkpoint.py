"""D1 behavior in isolation: local .asset text, owned temporary databases and fake Emby."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
import deletion_catalog
import deletion_ntfs as ntfs
from deletion_batch import batch_preview, batch_run
from film_deletion import Manager, progress, read, store
from identity_fixture import produce_text_paths


class FakeEmby:
    def __init__(self, database):
        self.database = database
        self.forgot = []
        self.idle_checks = 0

    def idle(self, plan):
        self.idle_checks += 1

    def index_absent(self, plan):
        with closing(sqlite3.connect(self.database)) as db:
            return not db.execute('select 1 from MediaItems where Id=?', (plan['item'],)).fetchone()

    def forget_item(self, plan):
        self.forgot.append(plan['item'])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('delete from MediaItems where Id=? and Path=?', (plan['item'], plan['target']))

    def remove_host(self, _host):
        raise AssertionError('deletion attempted to remove a download task')

    def verify_absent(self, _host):
        raise AssertionError('deletion waited for download history to disappear')


class Checkpoint(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix='avbd-d1-text-')
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.state, self.amane, self.emby, self.completed, self.stage, self.library = (
            self.root / name for name in ('state', 'amane', 'emby', 'completed', 'stage', 'library'))
        for folder in (self.state, self.amane, self.emby / 'data', self.completed, self.stage, self.library):
            folder.mkdir(parents=True)
        self.amane_db = self.amane / 'amane.db'
        self.emby_db = self.emby / 'data/library.db'
        self.thunder = self.root / 'download-history'
        self.thunder.mkdir()
        self.cfg = dict(state=str(self.state), amaneData=str(self.amane), embyData=str(self.emby),
                        thunderRoot=str(self.thunder), completedRoot=str(self.completed),
                        avdbDatabase=str(self.root / 'avdb.sqlite'), nativeDatabase=str(self.root / 'native.sqlite'))
        self.schema(self.amane_db, '''
            create table media_files(id integer primary key,path text,duration real,metadata_id integer);
            create table metadata(id integer primary key,number text,title text,poster_urls text);
            create table resources(url text,file_path text);
            create table tasks(id integer primary key,type text,status text,payload text,result text,root_task_id integer);
            create table task_links(parent_task_id integer,child_task_id integer);
        ''')
        self.schema(self.emby_db, 'create table MediaItems(Id integer primary key,Type integer,Path text);')
        self.emby_service = FakeEmby(self.emby_db)
        self.download_records = (Path(self.cfg['avdbDatabase']), Path(self.cfg['nativeDatabase']),
                                 self.thunder / 'Data/tasks.sqlite', self.state / 'native-completion.json',
                                 self.state / 'task-view-thunder.json', self.state / 'task-history.json')
        for path in self.download_records:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'{}' if path.suffix == '.json' else b'opaque untouched download history')
        store(self.state / 'download-intake-config.json', dict(stageRoot=str(self.stage), publishRoot=str(self.library)))
        self.journal = {}
        video = patch.object(deletion_catalog, 'VIDEO', {'.asset'})
        video.start()
        self.addCleanup(video.stop)

    def schema(self, path, sql):
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(sql)

    def fixture(self, number, provider='local-file'):
        import hashlib
        content = bytes((number,)) * 64
        digest = hashlib.sha256(content).hexdigest()
        key = digest + '-0'
        src = self.completed / ('source-' + str(number)) / 'film.asset'
        if provider == 'thunder':
            digest = digest[:40]
            key = digest + '-0'
            src = self.thunder / 'Completed' / ('b' * 32) / 'film.asset'
        target, staged = self.library / key / src.name, self.stage / key / src.name
        original = self.completed / ('origin-' + str(number)) / src.name
        original,original_identity=produce_text_paths(self.root,self.state,key,provider,src,target,staged,original,content)
        s = src.stat()
        row = dict(stage='done', selection=dict(decision='main', seconds=200), source=str(src),
                   target=str(target), folder=str(staged.parent), key=key, hash=digest, size=s.st_size,
                   fileId=str(s.st_ino), mtime=s.st_mtime_ns, provider=provider)
        if provider == 'local-file':
            store(self.state / 'local-imports' / (digest + '.json'), {**row, 'originalSource': str(original),
                  'originalIdentity':original_identity})
        self.journal[key] = row
        store(self.state / 'download-intake.json', self.journal)
        with closing(sqlite3.connect(self.amane_db)) as db, db:
            db.execute('insert into media_files values(?,?,?,?)', (number, str(staged), 200, number))
            db.execute('insert into metadata values(?,?,?,?)', (number, str(number), 'Film', '[]'))
            db.execute("insert into tasks values(?,'SCRAPE','DONE',?,'{}',null)",
                       (number, json.dumps(dict(media_file_id=number))))
        with closing(sqlite3.connect(self.emby_db)) as db, db:
            db.execute('insert into MediaItems values(?,5,?)', (number, str(target)))
        return key, src, target, staged, original

    def manager(self):
        from test_amane_deletion_api import AmaneFixture
        api = patch('film_deletion.AmaneApi', side_effect=lambda _: AmaneFixture(self.amane_db))
        api.start()
        self.addCleanup(api.stop)
        return Manager(self.cfg, self.emby_service)


    def authorized_with_sidecars(self, suffixes):
        key, src, target, staged, original = self.fixture(1)
        sidecars = [target.parent / 'poster.jpg' if suffix == '.poster.jpg' else target.with_suffix(suffix)
                    for suffix in suffixes]
        for sidecar in sidecars:
            sidecar.write_text('isolated auxiliary text', encoding='utf-8')
        manager = self.manager()
        txn = manager.preview(key, 'delete')
        txn['confirmed'] = True
        store(manager.tx / (txn['id'] + '.json'), txn)
        return manager, txn, target, sidecars, (src, target, staged, original)

    def change_auxiliary_and_finish(self, suffix):
        manager, txn, _, sidecars, videos = self.authorized_with_sidecars([suffix])
        auxiliary = sidecars[0]
        identity = ntfs.inspect(auxiliary)
        stat = auxiliary.stat()
        os.utime(auxiliary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2000000000))
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(auxiliary.exists())
        self.assertFalse(any(video.exists() for video in videos))
        saved = read(manager.tx / (txn['id'] + '.json'), {})
        self.assertEqual(saved['plan'], txn['plan'])
        skip = saved['skippedFiles'][str(auxiliary)]
        self.assertEqual(skip['status'], 'SKIPPED_IDENTITY_CHANGED')
        self.assertEqual(skip['expected']['fileId'], identity['fileId'])
        self.assertNotIn(str(auxiliary), saved['done'])
        self.assertIn(str(auxiliary), saved['remainingLinks'])
        from film_deletion import status_snapshot
        displayed = status_snapshot(saved)
        self.assertIn(str(auxiliary), '\n'.join(displayed['steps']))
        self.assertIn('辅助文件', displayed['description'])
        self.assertEqual(manager.run(txn['id']), saved)
        return result


    def test_polish_visible_reason_mapping_and_all_changed_attributes(self):
        import copy
        from film_deletion import status_snapshot
        labels = {'fileId': 'NTFS File ID 变化', 'written': '最后写入时间变化',
                  'created': '创建时间变化', 'size': '文件大小变化', 'links': '硬链接数量变化'}
        base = dict(fileId='volume:old-id', written=10, created=20, size=30, links=1)
        for changed in [*[ [key] for key in labels ], list(labels)]:
            with self.subTest(changed=changed):
                observed = {**base, **{key: 'new-value' if key == 'fileId' else base[key]+1 for key in changed}}
                entry = dict(path='C:/isolated/film.nfo', status='SKIPPED_IDENTITY_CHANGED',
                             expected=base.copy(), observed=observed,
                             reason='原授权辅助文件的属性或身份已变化：'+', '.join(changed))
                transaction = dict(id='a'*32, mode='delete', phase='COMPLETED', done=[],
                    plan=dict(source='C:/isolated/film.asset',staged='C:/isolated/film.asset',
                              target='C:/isolated/film.asset',files=[]),
                    skippedFiles={entry['path']:entry})
                original = copy.deepcopy(transaction)
                shown = status_snapshot(transaction)
                expected = ('辅助文件 ' if 'fileId' in changed else '辅助文件')+'、'.join(labels[key] for key in labels if key in changed)+'，已保留'
                self.assertIn(expected, shown['description'])
                self.assertEqual(shown['skippedFiles'][0]['reason'], expected)
                self.assertTrue(any(expected in line for line in shown['steps']))
                self.assertNotIn('written', shown['description'])
                self.assertNotIn('身份变化', shown['description'])
                self.assertEqual(transaction, original)
                self.assertEqual(shown['skippedFiles'][0]['status'], 'SKIPPED_IDENTITY_CHANGED')
                self.assertEqual(shown['skippedFiles'][0]['expected'], base)
                self.assertEqual(shown['skippedFiles'][0]['observed'], observed)

    def test_polish_written_only_nfo_in_single_batch_and_resume(self):
        from film_deletion import execute
        from deletion_batch import batch_preview
        key, _, target, _, _ = self.fixture(1)
        nfo = target.with_suffix('.nfo')
        nfo.write_text('isolated non-media metadata',encoding='utf-8')
        manager = self.manager()
        batch = batch_preview(manager, [key], 'delete')
        child_path = manager.tx/(batch['children'][0]+'.json')
        txn = read(child_path,{})
        txn['confirmed']=True
        store(child_path,txn)
        info = nfo.stat()
        os.utime(nfo,ns=(info.st_atime_ns,info.st_mtime_ns+2000000000))
        with patch.object(self.emby_service,'forget_item',side_effect=OSError('isolated interrupted service')):
            manager.run(txn['id'])
        persisted = child_path.read_bytes()
        failed = execute(manager,'status',txn['id'])
        expected = '辅助文件最后写入时间变化，已保留'
        self.assertIn(expected,failed['error'])
        resumed = execute(manager,'resume',txn['id'])
        single = execute(manager,'status',txn['id'])
        batch_result = execute(manager,'batch-status',batch['id'])
        for shown in (resumed,single,batch_result['transactions'][0]):
            self.assertIn(expected,shown['description'])
            self.assertEqual(shown['skippedFiles'][0]['reason'],expected)
            self.assertEqual(shown['skippedFiles'][0]['status'],'SKIPPED_IDENTITY_CHANGED')
        self.assertTrue(nfo.exists())
        raw = read(child_path,{})
        self.assertIn('written',raw['skippedFiles'][str(nfo)]['reason'])
        self.assertEqual(raw['plan'],txn['plan'])

    def test_polish_legacy_entries_and_missing_reason_evidence_are_read_only(self):
        import copy
        from film_deletion import status_snapshot
        legacy = dict(id='b'*32,phase='COMPLETED',mode='delete',done=[],
            plan=dict(source='C:/isolated/film.asset',target='C:/isolated/film.asset',
                      staged='C:/isolated/film.asset',files=[]))
        original = copy.deepcopy(legacy)
        self.assertEqual(status_snapshot(legacy)['skippedFiles'],[])
        self.assertEqual(legacy,original)
        legacy['skippedFiles']={'C:/isolated/film.nfo':dict(path='C:/isolated/film.nfo',
                              status='SKIPPED_IDENTITY_CHANGED',reason='written')}
        original=copy.deepcopy(legacy)
        shown=status_snapshot(legacy)
        self.assertIn('辅助文件变化原因未核实，已保留',shown['description'])
        self.assertNotIn('written',shown['description'])
        self.assertEqual(legacy,original)

    def test_repair_nfo_written_time_changed_keeps_original_identity(self):
        self.change_auxiliary_and_finish('.nfo')

    def test_repair_subtitle_changed_does_not_block_video(self):
        self.change_auxiliary_and_finish('.srt')

    def test_repair_image_changed_does_not_block_video(self):
        self.change_auxiliary_and_finish('.poster.jpg')

    def test_repair_multiple_changed_auxiliaries(self):
        manager, txn, _, sidecars, videos = self.authorized_with_sidecars(['.nfo', '.srt', '.bif'])
        for sidecar in sidecars:
            info = sidecar.stat()
            os.utime(sidecar, ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(len(result['skippedFiles']), 3)
        self.assertTrue(all(p.exists() for p in sidecars))
        self.assertFalse(any(p.exists() for p in videos))

    def test_repair_same_path_auxiliary_replacement_is_preserved(self):
        manager, txn, _, sidecars, _ = self.authorized_with_sidecars(['.nfo'])
        path = sidecars[0]
        path.rename(path.with_suffix('.previous'))
        path.write_text('different auxiliary file', encoding='utf-8')
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(path.read_text(), 'different auxiliary file')
        self.assertNotEqual(result['skippedFiles'][str(path)]['expected']['fileId'],
                            result['skippedFiles'][str(path)]['observed']['fileId'])

    def test_repair_video_replacement_stops_before_other_files(self):
        manager, txn, target, sidecars, videos = self.authorized_with_sidecars(['.nfo'])
        target.rename(target.with_suffix('.previous'))
        target.write_bytes(b'new video identity, fixture text only')
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'PARTIAL_FAILURE')
        self.assertTrue(all(p.exists() for p in (*videos, *sidecars)))
        self.assertEqual(result['plan'], txn['plan'])
        self.assertEqual(self.emby_service.forgot, [])

    def test_repair_auxiliary_with_unknown_role_remains_blocked(self):
        manager, txn, _, sidecars, videos = self.authorized_with_sidecars(['.nfo'])
        for asset in txn['plan']['files']:
            if asset['path'] == str(sidecars[0]):
                asset['role'] = 'UNKNOWN'
        store(manager.tx / (txn['id'] + '.json'), txn)
        info = sidecars[0].stat()
        os.utime(sidecars[0], ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'PARTIAL_FAILURE')
        self.assertTrue(all(p.exists() for p in videos))

    def test_repair_new_external_video_hardlink_is_preserved(self):
        manager, txn, target, _, _ = self.authorized_with_sidecars([])
        external = self.root / 'retained.asset'
        os.link(target, external)
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(external.exists())
        self.assertIn(str(external), result['remainingLinks'])

    def test_repair_auxiliary_new_hardlink_is_retained(self):
        manager, txn, _, sidecars, _ = self.authorized_with_sidecars(['.nfo'])
        external = self.root / 'retained-sidecar.nfo'
        os.link(sidecars[0], external)
        result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(sidecars[0].exists() and external.exists())
        self.assertIn(str(external), result['remainingLinks'])
        self.assertIn('links', result['skippedFiles'][str(sidecars[0])]['reason'])

    def test_repair_skip_survives_service_failure_and_resume(self):
        manager, txn, _, sidecars, _ = self.authorized_with_sidecars(['.nfo'])
        info = sidecars[0].stat()
        os.utime(sidecars[0], ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
        with patch.object(self.emby_service, 'forget_item', side_effect=OSError('isolated service interruption')):
            first = manager.run(txn['id'])
        self.assertEqual(first['phase'], 'PARTIAL_FAILURE')
        self.assertIn('Amane', first['done'])
        from film_deletion import status_snapshot
        shown = status_snapshot(first)
        self.assertIn(str(sidecars[0]), shown['error'])
        self.assertEqual(shown['skippedFiles'][0]['status'], 'SKIPPED_IDENTITY_CHANGED')
        self.assertIn('辅助文件最后写入时间变化，已保留', shown['error'])
        skipped = first['skippedFiles']
        with patch('film_deletion.AmaneCleanup.cleanup', side_effect=AssertionError('completed Amane replayed')):
            result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(result['skippedFiles'], skipped)
        self.assertTrue(sidecars[0].exists())

    def test_repair_auxiliary_changes_after_preflight(self):
        manager, txn, _, sidecars, _ = self.authorized_with_sidecars(['.nfo'])
        actual_unlink = ntfs.unlink
        def race(asset):
            if asset['path'] == str(sidecars[0]):
                info = sidecars[0].stat()
                os.utime(sidecars[0], ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
            return actual_unlink(asset)
        with patch('film_deletion.unlink', side_effect=race):
            result = manager.run(txn['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(sidecars[0].exists())

    def test_local_import_without_download_id_cleans_exact_film_and_keeps_download_history(self):
        key, src, target, staged, original = self.fixture(1)
        _, other_src, other_target, _, _ = self.fixture(2)
        sidecar = target.with_suffix('.nfo')
        sidecar.write_text('text fixture', encoding='utf8')
        history = {p: p.read_bytes() for p in (*self.download_records, self.state / 'download-intake.json')}
        manager = self.manager()
        txn = manager.preview(key, 'delete')
        result = manager.run(txn['id'], True)
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertFalse(any(p.exists() for p in (src, target, staged, original, sidecar)))
        self.assertTrue(other_src.is_file() and other_target.is_file())
        for p, data in history.items():
            self.assertEqual(p.read_bytes(), data, p.name)
        for database, sql in ((self.amane_db, 'select Id from media_files'),
                              (self.amane_db, 'select Id from tasks'), (self.emby_db, 'select Id from MediaItems')):
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute(sql).fetchall(), [(2,)])
        with closing(sqlite3.connect(self.amane_db)) as db:
            self.assertEqual(db.execute('select Id from metadata order by Id').fetchall(), [(1,), (2,)])
        self.assertEqual(result['amaneSteps']['metadata'], 'RETAINED_NO_ATOMIC_REBIND_GUARD')
        self.assertEqual(self.emby_service.forgot, ['1'])
        manager.run(txn['id'])
        self.assertEqual(self.emby_service.forgot, ['1'])

    def test_checkpoint_keeps_legacy_done_and_ignores_download_step(self):
        # Seal04: capture a real authorized transaction, then fail only its final
        # records cleanup after actual file/Amane/Emby work has completed.
        key, src, target, staged, original = self.fixture(1)
        history = {p: p.read_bytes() for p in self.download_records}
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        self.assertEqual(transaction['plan']['issues'], [])
        uid = transaction['id']
        actual_paths = {str(p) for p in (src, target, staged, original)}
        self.assertTrue(all(Path(p).is_file() for p in actual_paths))
        with patch.object(manager, 'clean', side_effect=RuntimeError('isolated final records interruption')):
            interrupted = manager.run(uid, True)
        self.assertEqual(interrupted['phase'], 'PARTIAL_FAILURE')
        self.assertTrue(all(not Path(p).exists() for p in actual_paths))
        self.assertTrue(actual_paths.issubset(interrupted['done']))
        self.assertIn('Amane', interrupted['done'])
        self.assertIn('Emby', interrupted['done'])
        self.assertGreater(interrupted['released'], 0)
        released = interrupted['released']
        prior_idle, prior_forgot = self.emby_service.idle_checks, list(self.emby_service.forgot)
        # Only the obsolete downloader marker is seeded for compatibility;
        # every completed file/service step above was actually performed.
        interrupted['done'].append('迅雷 270080472')
        store(manager.tx / (uid + '.json'), interrupted)
        result = manager.run(uid)
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertIn('迅雷 270080472', result['done'])
        self.assertTrue(actual_paths.issubset(result['done']))
        self.assertEqual(result['released'], released)  # resume did not delete absent files again
        self.assertFalse(any('迅雷' in line for line in progress(result)))
        self.assertEqual(self.emby_service.idle_checks, prior_idle)
        self.assertEqual(self.emby_service.forgot, prior_forgot)
        before = (manager.tx / (uid + '.json')).read_bytes()
        manager.run(uid)
        self.assertEqual((manager.tx / (uid + '.json')).read_bytes(), before)
        self.assertEqual({p: p.read_bytes() for p in history}, history)

        # A missing legacy path without its content grant must not acquire a
        # successful deletion record. Removing this test-owned target is setup,
        # not an observed product deletion result.
        key, src, target, staged, original = self.fixture(2)
        manager = self.manager()
        legacy = manager.preview(key, 'delete')
        self.assertEqual(legacy['plan']['issues'], [])
        target.unlink()
        for asset in legacy['plan']['files']:
            if asset['path'] == str(target):
                del asset['contentSha256']
        legacy.update(confirmed=True, phase='PARTIAL_FAILURE')
        store(manager.tx / (legacy['id'] + '.json'), legacy)
        retained = {p: p.read_bytes() for p in {src, staged, original}}
        rejected = manager.run(legacy['id'])
        self.assertEqual(rejected['phase'], 'PARTIAL_FAILURE')
        self.assertIn('IDENTITY_UNPROVEN', rejected['error'])
        self.assertNotIn(str(target), rejected['done'])
        self.assertEqual(rejected['released'], 0)
        self.assertEqual({p: p.read_bytes() for p in retained}, retained)
        self.assertEqual({p: p.read_bytes() for p in history}, history)

    @contextmanager
    def reader(self, path):
        handle = ntfs.open_file(str(path), 0x80000000, 7, None, 3, 0, None)
        self.assertNotEqual(handle, ntfs.w.HANDLE(-1).value)
        open_handles = [handle]
        def release(*_):
            if open_handles:
                ntfs.close(open_handles.pop())
        try:
            yield release
        finally:
            release()

    def test_file_release_retries_same_authorized_transaction(self):
        key, _, target, _, _ = self.fixture(1)
        manager = self.manager()
        uid = manager.preview(key, 'delete')['id']
        with self.reader(target) as release, patch('time.sleep', side_effect=release):
            result = manager.run(uid, True)
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(result['confirmed'])
        self.assertIn(str(target), result['done'])
        self.assertFalse(target.exists())
        waits = result['fileWaits']
        self.assertTrue(any(r['path'] == str(target) and r['winerror'] == 32 and os.getpid() in r['pids'] for r in waits), waits)

    def test_bounded_timeout_persists_win32_code_and_resume_refuses_replacement(self):
        key, _, target, _, _ = self.fixture(1)
        manager = self.manager()
        uid = manager.preview(key, 'delete')['id']
        with self.reader(target), patch('time.sleep') as sleep:
            result = manager.run(uid, True)
        self.assertEqual(result['phase'], 'PARTIAL_FAILURE')
        self.assertEqual(result['fileBlock']['path'], str(target))
        self.assertEqual(result['fileBlock']['winerror'], 32)
        self.assertIn(os.getpid(), result['fileBlock']['pids'])
        self.assertGreater(sleep.call_count, 0)
        self.assertLessEqual(sleep.call_count, 5)
        self.assertTrue(target.exists())
        old = target.with_name('original.asset')
        target.rename(old)
        target.write_bytes(b'replacement belongs to another file')
        blocked = manager.run(uid)
        self.assertEqual(blocked['phase'], 'PARTIAL_FAILURE')
        self.assertEqual(target.read_bytes(), b'replacement belongs to another file')
        target.unlink()
        old.rename(target)
        self.assertEqual(manager.run(uid)['phase'], 'COMPLETED')

    def test_batch_unavailable_download_store_does_not_block_bridge_or_local_film(self):
        key, _, target, _, _ = self.fixture(1, 'thunder')
        local, _, local_target, _, _ = self.fixture(2)
        manager = self.manager()
        history = {p: p.read_bytes() for p in self.download_records}
        batch = batch_preview(manager, [key, local], 'delete')
        result = batch_run(manager, batch['id'], True)
        self.assertEqual(result['phase'], 'COMPLETED')
        self.assertFalse(target.exists() or local_target.exists())
        self.assertEqual({p:p.read_bytes() for p in history}, history)



    def test_records_cleanup_keeps_download_store_and_removes_only_own_manual_issue(self):
        key, src, _, _, _ = self.fixture(1, 'native-thunder')
        self.journal[key]['hostJob'] = '100'
        store(self.state / 'download-intake.json', self.journal)
        snapshot = self.state / 'reconciliation-status.json'
        store(snapshot, {'manualIssues': [{'task': '100'}, {'task': '101'}]})
        manager = self.manager()
        transaction = manager.preview(key, 'records')
        self.assertEqual(manager.run(transaction['id'], True)['phase'], 'COMPLETED')
        self.assertEqual(read(snapshot, {})['manualIssues'], [{'task': '101'}])
        self.assertTrue(src.is_file())

    def test_bridge_collection_original_is_resolved_from_the_correct_nested_link(self):
        # Historical method name retained. Same bytes or a download-job path
        # alone cannot authorize a separate directory entry for deletion.
        key, src, target, staged, _ = self.fixture(1, 'thunder')
        original = self.thunder / 'Incomplete' / ('b' * 32) / 'collection' / src.name
        outside = self.root / 'unrelated' / src.name
        original.parent.mkdir(parents=True)
        outside.parent.mkdir()
        original.write_bytes(src.read_bytes())
        outside.write_bytes(src.read_bytes())
        history = {p: p.read_bytes() for p in self.download_records}
        retained = {p: p.read_bytes() for p in (original, outside)}
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        plan = transaction['plan']
        approved = {asset['path'] for asset in plan['files']}
        self.assertEqual(plan['issues'], [])
        self.assertTrue({str(p) for p in (src, target, staged)}.issubset(approved))
        self.assertNotIn(str(original), approved)
        self.assertNotIn(str(outside), approved)
        result = manager.run(transaction['id'], True)
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(all(not p.exists() for p in (src, target, staged)))
        self.assertTrue({str(p) for p in (src, target, staged)}.issubset(result['done']))
        self.assertNotIn(str(original), result['done'])
        self.assertEqual({p: p.read_bytes() for p in retained}, retained)
        self.assertEqual({p: p.read_bytes() for p in history}, history)

        # A real staged copy without its completed producer event is refused.
        from deletion_provenance import event_file
        self.journal = read(self.state / 'download-intake.json', {})
        key, src, target, staged, _ = self.fixture(2, 'thunder')
        event_file(self.state, key, 'staged').unlink()
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        self.assertTrue(transaction['plan']['issues'])
        live = {p: p.read_bytes() for p in (src, target, staged)}
        transaction_path = manager.tx / (transaction['id'] + '.json')
        before = transaction_path.read_bytes()
        with self.assertRaises(ValueError):
            manager.run(transaction['id'], True)
        self.assertEqual(transaction_path.read_bytes(), before)
        rejected = read(transaction_path, {})
        self.assertFalse(rejected['confirmed'])
        self.assertEqual(rejected['done'], [])
        self.assertEqual(rejected['released'], 0)
        self.assertEqual({p: p.read_bytes() for p in live}, live)
        self.assertEqual({p: p.read_bytes() for p in retained}, retained)
        self.assertEqual({p: p.read_bytes() for p in history}, history)

    def test_amane_absent_file_does_not_remove_now_shared_resource_record(self):
        import hashlib
        key, *_ = self.fixture(1)
        self.fixture(2)
        cache = self.amane / 'resources' / 'art.asset'
        cache.parent.mkdir()
        cache.write_bytes(b'amane text art')
        digest = hashlib.sha256(cache.read_bytes()).hexdigest()
        url = 'art-1'
        with closing(sqlite3.connect(self.amane_db)) as db, db:
            db.execute('alter table resources add column id integer')
            db.execute('alter table resources add column content_hash text')
            db.execute('insert into resources values(?,?,?,?)', (url, cache.name, 1, digest))
            db.execute('update metadata set poster_urls=? where id=1', (json.dumps([url]),))
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        transaction['confirmed'] = True
        store(manager.tx / (transaction['id'] + '.json'), transaction)
        cache.unlink()
        with closing(sqlite3.connect(self.amane_db)) as db, db:
            db.execute('update metadata set poster_urls=? where id=2', (json.dumps([url]),))
        result = manager.run(transaction['id'])
        self.assertEqual(result['phase'], 'PARTIAL_FAILURE')
        with closing(sqlite3.connect(self.amane_db)) as db:
            self.assertEqual(db.execute('select id from resources').fetchall(), [(1,)])

    def test_shared_amane_task_with_same_folder_stays_intact(self):
        key, _, _, staged, _ = self.fixture(1)
        self.fixture(2)
        payload = json.dumps(dict(path=str(staged.parent), media_file_ids=[1, 2], media_file_id=1))
        with closing(sqlite3.connect(self.amane_db)) as db, db:
            db.execute("insert into tasks values(9,'SCRAPE','DONE',?,'{}',null)", (payload,))
            db.execute('insert into task_links values(9,2)')
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        self.assertEqual(manager.run(transaction['id'], True)['phase'], 'COMPLETED')
        with closing(sqlite3.connect(self.amane_db)) as db:
            self.assertEqual(db.execute('select id from tasks order by id').fetchall(), [(2,), (9,)])
            self.assertEqual(db.execute('select * from task_links').fetchall(), [(9, 2)])


    def test_recovered_local_bridge_original_uses_reverse_same_job_link(self):
        # The registered canonical original is authorized. Reverse job-path
        # inference does not grant either unrecorded, same-content peer.
        key, src, target, staged, registered_original = self.fixture(1)
        job = 'c' * 32
        original = self.thunder / 'Incomplete' / job / 'collection' / src.name
        completed = self.thunder / 'Completed' / job / src.name
        for path in (original, completed):
            path.parent.mkdir(parents=True)
            path.write_bytes(src.read_bytes())
        row = self.journal[key]
        row['originalProvider'] = '迅雷'
        store(self.state / 'download-intake.json', self.journal)
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        plan = transaction['plan']
        self.assertEqual(plan['issues'], [])
        approved = {f['path'] for f in plan['files']}
        self.assertIn(str(registered_original), approved)
        self.assertTrue({str(p) for p in (src, target, staged)}.issubset(approved))
        self.assertNotIn(str(original), approved)
        self.assertNotIn(str(completed), approved)
        retained = {p: p.read_bytes() for p in (original, completed)}
        history = {p: p.read_bytes() for p in self.download_records}
        actual = {src, target, staged, registered_original}
        self.assertTrue(all(p.is_file() for p in actual))
        result = manager.run(transaction['id'], True)
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertTrue(all(not p.exists() for p in actual))
        self.assertTrue({str(p) for p in actual}.issubset(result['done']))
        self.assertEqual({p: p.read_bytes() for p in retained}, retained)
        self.assertEqual({p: p.read_bytes() for p in history}, history)

        # The same local import without originalIdentity must stay intact;
        # do not synthesize a reverse-link identity or repair the old receipt.
        key, src, target, staged, registered_original = self.fixture(2)
        proof = self.state / 'local-imports' / (self.journal[key]['hash'] + '.json')
        receipt = read(proof, {})
        del receipt['originalIdentity']
        store(proof, receipt)
        manager = self.manager()
        transaction = manager.preview(key, 'delete')
        self.assertTrue(transaction['plan']['issues'])
        live = {p: p.read_bytes() for p in {src, target, staged, registered_original}}
        transaction_path = manager.tx / (transaction['id'] + '.json')
        before = transaction_path.read_bytes()
        with self.assertRaises(ValueError):
            manager.run(transaction['id'], True)
        self.assertEqual(transaction_path.read_bytes(), before)
        rejected = read(transaction_path, {})
        self.assertFalse(rejected['confirmed'])
        self.assertEqual(rejected['done'], [])
        self.assertEqual(rejected['released'], 0)
        self.assertEqual({p: p.read_bytes() for p in live}, live)
        self.assertEqual({p: p.read_bytes() for p in retained}, retained)
        self.assertEqual({p: p.read_bytes() for p in history}, history)

if __name__ == '__main__':
    unittest.main()

