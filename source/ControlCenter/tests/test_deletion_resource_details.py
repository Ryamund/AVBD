"""Verify persisted Resource counts, unknowns and deletion detail projections."""
from contextlib import closing
import hashlib
import sqlite3
import unittest
from unittest.mock import patch

import test_recovery_checkpoint
import film_deletion


UNKNOWN = 'Amane 图片缓存状态未核实，无法确认是否存在残留'
RETAINED = 'RETAINED_NO_PER_RESOURCE_API'
FIELDS = ('resource_records_count','resource_files_count','resource_status','resource_reason')


class ResourceDetails(unittest.TestCase):
    def setUp(self):
        fixture = test_recovery_checkpoint.Checkpoint()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.key, _, self.target, _, _ = fixture.fixture(1)
        self.manager = fixture.manager()
        self.folder = fixture.amane/'resources'
        self.folder.mkdir()

    def sql(self, query, args=()):
        with closing(sqlite3.connect(self.fixture.amane_db)) as db, db:
            db.execute(query,args)

    def artwork(self, exists=True):
        cache = self.folder/'art.asset'
        if exists:
            cache.write_bytes(b'isolated image cache text')
        self.sql('insert into resources values(?,?)',('art-reference',cache.name))
        self.sql('update metadata set poster_urls=? where id=1',('["art-reference"]',))
        return cache

    def delete(self, tx=None):
        tx = tx or self.manager.preview(self.key,'delete')
        result = film_deletion.execute(self.manager,'confirm',tx['id'])
        self.assertEqual(result['phase'],'COMPLETED',result['error'])
        self.assertFalse(self.target.exists())
        return result

    def counts(self, result, records, files, state):
        self.assertEqual(result['resource_records_count'],records)
        self.assertEqual(result['resource_files_count'],files)
        self.assertEqual(result['resource_status'],state)

    def test_real_record_and_file_counts_match_details(self):
        self.artwork()
        result = self.delete()
        self.counts(result,1,1,RETAINED)
        self.assertIn('数据库记录 1 条，磁盘文件 1 个',result['amaneDetails'][0])
        self.assertIn('缺少单资源删除接口',result['resource_reason'])
        self.assertIn('元数据因缺少安全的并发删除保护',result['description'])
        self.assertIn('图片缓存因缺少单资源删除接口',result['description'])

    def test_record_can_exist_with_zero_files(self):
        self.artwork(exists=False)
        result = self.delete()
        self.counts(result,1,0,RETAINED)
        self.assertIn('数据库记录 1 条，磁盘文件 0 个',result['amaneDetails'][0])
        self.assertIn('图片缓存记录因',result['description'])

    def test_previewed_file_survives_with_zero_resource_rows(self):
        cache = self.artwork()
        self.sql('alter table resources add column id integer')
        self.sql('alter table resources add column content_hash text')
        self.sql('update resources set id=17,content_hash=?',(hashlib.sha256(cache.read_bytes()).hexdigest(),))
        tx = self.manager.preview(self.key,'delete')
        self.assertEqual(len(tx['plan']['resources']),1)
        tx['confirmed'] = True
        film_deletion.store(self.manager.tx/(tx['id']+'.json'),tx)
        self.sql('delete from resources where id=17')
        result = self.delete(tx)
        self.counts(result,0,1,RETAINED)
        self.assertIn('数据库记录 0 条，磁盘文件 1 个',result['amaneDetails'][0])
        self.assertTrue(cache.exists())

    def test_unknown_file_count_preserves_database_count_and_metadata_reason(self):
        self.artwork()
        with patch.object(film_deletion,'safe',side_effect=PermissionError('isolated metadata probe denied')):
            result = self.delete()
        self.counts(result,1,None,'NOT_VERIFIED')
        self.assertIn('数据库记录 1 条，磁盘文件 未核实',result['amaneDetails'][0])
        self.assertIn(UNKNOWN,result['description'])
        self.assertIn('元数据因缺少安全的并发删除保护',result['description'])
        self.assertEqual(result['resource_reason'],UNKNOWN)

    def test_legacy_completed_transactions_expose_unknown_counts(self):
        snapshot = dict(id='legacy',mode='delete',phase='COMPLETED',done=['Amane'],plan={'files':[]})
        result = film_deletion.status_snapshot(snapshot)
        self.counts(result,None,None,'NOT_VERIFIED')
        self.assertEqual(result['description'],'影片删除完成；'+UNKNOWN+'。')
        self.assertIn('数据库记录 未核实，磁盘文件 未核实',result['amaneDetails'][0])

    def test_chargeable_states_come_from_persisted_single_batch_and_resume(self):
        from deletion_batch import batch_preview
        third, *_ = self.fixture.fixture(3)
        self.sql('insert into task_links values(1,3)')
        self.artwork()
        manager = self.fixture.manager()
        batch = batch_preview(manager,[self.key],'delete')
        confirmed = film_deletion.execute(manager,'batch-confirm',batch['id'])
        self.assertEqual(confirmed['phase'],'COMPLETED')
        child = confirmed['transactions'][0]
        reader = self.fixture.manager()
        variants = [
            film_deletion.execute(reader,'status',child['id']),
            film_deletion.execute(reader,'batch-status',batch['id'])['transactions'][0],
            film_deletion.execute(reader,'resume',child['id']),
        ]
        self.assertIn('外部后继任务 3',child['amaneDetails'][-1])
        for mode in variants:
            for key in (*FIELDS,'description','amaneDetails'):
                self.assertEqual(mode[key],child[key])
        self.counts(child,1,1,RETAINED)


if __name__ == '__main__':
    unittest.main()
