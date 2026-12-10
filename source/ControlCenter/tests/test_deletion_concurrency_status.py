"""Regression tests for deletion outcomes and a Metadata rebind at the GET boundary."""
import json
import unittest
from unittest.mock import patch

import test_recovery_checkpoint
import film_deletion
import test_amane_deletion_api


RETAINED = 'RETAINED_NO_ATOMIC_REBIND_GUARD'
RESOURCE = 'RETAINED_NO_PER_RESOURCE_API'
EXTERNAL = 'RETAINED_EXTERNAL_SUCCESSOR'


class DeletionConcurrency(unittest.TestCase):
    def setUp(self):
        f = test_recovery_checkpoint.Checkpoint()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.fixture = f
        self.key, _, self.target, _, _ = f.fixture(1)
        self.manager = f.manager()
        self.api = test_amane_deletion_api.AmaneFixture(f.amane_db)
        self.manager.amane_api = self.api

    def sql(self, sql, args=()):
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(self.fixture.amane_db)) as conn, conn:
            return conn.execute(sql, args).fetchall()

    def run_delete(self):
        tx = self.manager.preview(self.key, 'delete')
        result = self.manager.run(tx['id'], confirm=True)
        self.assertEqual(result['phase'], 'COMPLETED', result['error'])
        return result

    def test_empty_metadata_is_preserved_without_an_atomic_guard(self):
        result = self.run_delete()
        self.assertEqual(result['amaneSteps']['metadata'], RETAINED)
        self.assertTrue(result['amaneSteps']['metadataReason'])
        self.assertEqual(self.sql('select id from metadata'), [(1,)])
        self.assertFalse(self.target.exists())
        self.assertFalse(any(c['method']=='DELETE' and c['route']=='metadata/1' for c in self.api.calls))

    def test_rebind_after_empty_get_preserves_metadata_and_new_link(self):
        self.fixture.fixture(2)
        request = self.api.request
        observed = []

        def rebind(method, route, data=None):
            status, body = request(method, route, data)
            if method == 'GET' and route == 'metadata/1' and status == 200 and not body['files'] and not observed:
                self.sql('update media_files set metadata_id=1 where id=2')
                observed.append(self.sql('select id,metadata_id from media_files'))
            return status, body

        with patch.object(self.api, 'request', side_effect=rebind):
            result = self.run_delete()
        self.assertEqual(observed, [[(2, 1)]])
        self.assertEqual(result['amaneSteps']['metadata'], RETAINED)
        self.assertEqual(self.sql('select id,metadata_id from media_files'), [(2,1)])
        self.assertIn((1,), self.sql('select id from metadata'))

    def test_resume_after_emby_failure_preserves_reason_and_does_not_replay(self):
        tx = self.manager.preview(self.key, 'delete')
        with patch.object(self.fixture.emby_service, 'forget_item', side_effect=OSError('isolated Emby fault')):
            partial = self.manager.run(tx['id'], confirm=True)
        self.assertEqual(partial['phase'], 'PARTIAL_FAILURE')
        api = self.api
        writes_before = list(api.calls)
        restarted = self.fixture.manager()
        restarted.amane_api = api
        result = restarted.run(tx['id'])
        self.assertEqual(result['phase'], 'COMPLETED', result['error'])
        self.assertEqual(result['amaneSteps']['metadata'], RETAINED)
        self.assertEqual(result['amaneSteps']['metadataReason'], partial['amaneSteps']['metadataReason'])
        self.assertEqual(api.calls, writes_before)

    def test_resource_record_and_file_are_observed_independently(self):
        cache = self.fixture.amane / 'resources' / 'art.asset'
        cache.parent.mkdir()
        cache.write_bytes(b'temporary plain text')
        self.sql('insert into resources values(?,?)', ('art-reference', cache.name))
        self.sql('update metadata set poster_urls=? where id=1', ('["art-reference"]',))
        result = self.run_delete()
        state = film_deletion.status_snapshot(result)['amaneResult']['resources']
        self.assertEqual((state['status'], state['recordCount'], state['fileCount']), (RESOURCE, 1, 1))
        self.assertEqual(cache.read_bytes(), b'temporary plain text')

    def test_single_batch_and_resume_use_same_persisted_summary(self):
        from deletion_batch import batch_preview
        other, *_ = self.fixture.fixture(2)
        self.fixture.fixture(3)
        self.sql('update media_files set metadata_id=1 where id=3')
        manager = self.fixture.manager()
        batch = batch_preview(manager,[self.key,other],'delete')
        confirmed = film_deletion.execute(manager,'batch-confirm',batch['id'])
        self.assertEqual(confirmed['phase'],'COMPLETED')
        restarted = self.fixture.manager()
        children = film_deletion.execute(restarted,'batch-status',batch['id'])['transactions']
        self.assertEqual(len(children),2)
        for child,expected in zip(children,('RETAINED_SHARED',RETAINED)):
            uid = child['id']
            single = film_deletion.execute(restarted,'status',uid)
            resumed = film_deletion.execute(restarted,'resume',uid)
            self.assertEqual(single['amaneResult'],child['amaneResult'])
            self.assertEqual(single['amaneResult'],resumed['amaneResult'])
            self.assertEqual(single['description'],child['description'])
            self.assertEqual(single['amaneResult']['metadata']['status'],expected)


class DeletionStatus(unittest.TestCase):
    def snapshot(self, **state):
        return dict(id='fixture',mode='delete',phase='COMPLETED',done=['Amane'],plan={'files': []},
                    amaneSteps={'media':'ABSENT', 'metadata':'NOT_ASSOCIATED', **state})

    def test_retention_combinations(self):
        named = {'metadata':'元数据因缺少安全的并发删除保护', 'resources':'图片缓存因缺少单资源删除接口',
                 'tasks':'任务因存在外部后继'}
        fields = {'metadata':RETAINED, 'resources':dict(checked=True,status=RESOURCE,recordCount=1,fileCount=1),
                  'tasks':{'31':EXTERNAL}}
        for approved in ((), ('metadata',), ('resources',), ('tasks',), ('metadata','resources'), tuple(named)):
            with self.subTest(approved=approved):
                arguments = {'resources':dict(checked=True,status='NO_KNOWN_CACHE',recordCount=0,fileCount=0)}
                arguments.update({k:fields[k] for k in approved})
                status = film_deletion.status_snapshot(self.snapshot(**arguments))
                self.assertEqual(status['phase'], 'COMPLETED')
                for key, phrase in named.items():
                    self.assertEqual(phrase in status['description'], key in approved)
                if not approved:
                    self.assertEqual(status['description'], '影片删除完成。')

    def test_unverified_legacy_resources_do_not_claim_preservation(self):
        old = self.snapshot(resources={'status':RESOURCE,'knownPaths':[]})
        old.update(description='影片删除完成；Amane 图片缓存保留')
        status = film_deletion.status_snapshot(old)
        self.assertNotIn('图片缓存保留', status['description'])
        self.assertIn('无法确认是否存在残留',status['description'])
        self.assertEqual(status['amaneResult']['resources']['status'], 'NOT_VERIFIED')

    def test_shared_and_unverified_metadata_reasons_are_distinct(self):
        for value, phrase in [('RETAINED_SHARED','仍被其他影片使用'),
                              ('RETAINED_UNVERIFIED_MEDIA','媒体身份未核实')]:
            with self.subTest(value=value):
                item = film_deletion.status_snapshot(self.snapshot(metadata=value))
                self.assertIn(phrase,item['description'])
                self.assertEqual(item['amaneResult']['metadata']['status'],value)
                self.assertIn(phrase,item['amaneResult']['metadata']['reason'])

    def test_projection_does_not_expose_raw_transport_state(self):
        status = film_deletion.status_snapshot(self.snapshot(
            metadata='ABSENT', token='example-private-marker', batchResponse={'authorization':'example-private-marker'}))
        self.assertNotIn('example-private-marker', json.dumps(status))


if __name__ == '__main__':
    unittest.main()
