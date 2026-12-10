"""Small Runtime boundary cases using temporary text, SQLite and in-memory stubs."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from amane_deletion_api import AmaneApi
from intake_link import safe_link
from processing_status import aggregate
from reconcile_intake import manual_ready, scan_receipt
from thunder_proofs import videos
from verify_emby_library import verify

class ReleaseRuntimeBehaviors(unittest.TestCase):
    def setUp(self):
        # The parent removes the scratch tree after the Python process closes DB handles.
        self.root=Path(tempfile.mkdtemp())

    def test_intake_link_is_idempotent_and_does_not_replace(self):
        source=self.root/'source.asset'
        target=self.root/'target.asset'
        source.write_bytes(b'fixture source')
        self.assertEqual(safe_link('check',source,target),'missing')
        self.assertEqual(safe_link('link',source,target),'linked')
        self.assertEqual(safe_link('link',source,target),'same')
        target.unlink()
        target.write_bytes(b'other identity')
        self.assertEqual(safe_link('link',source,target),'conflict')
        self.assertEqual(target.read_bytes(),b'other identity')

    def test_existing_intake_target_with_different_identity_is_preserved(self):
        source=self.root/'source.asset'
        target=self.root/'target.asset'
        source.write_bytes(b'new source')
        self.assertEqual(safe_link('check',source,target),'missing')
        target.write_bytes(b'unchanged target')
        self.assertEqual(safe_link('link',source,target),'conflict')
        self.assertEqual(target.read_bytes(),b'unchanged target')

    def test_emby_requires_one_exact_item_and_exact_external_track(self):
        database=self.root/'fixture.sqlite'
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript('CREATE TABLE MediaItems(Id,Path,type); CREATE TABLE MediaStreams2(ItemId,Path,IsExternal);')
            db.executemany('INSERT INTO MediaItems VALUES(?,?,?)',[(3,'Clip.asset',5),(4,'Clip.asset.extra',5),
                                                                  (5,'Duplicate.asset',5),(6,'Duplicate.asset',5)])
            db.executemany('INSERT INTO MediaStreams2 VALUES(?,?,?)',[(3,'exact.srt',1),(3,'internal.srt',0)])
        findings=verify(database,[dict(id='external',path='CLIP.asset',subtitles=['EXACT.srt']),
                                  dict(id='internal',path='Clip.asset',subtitles=['internal.srt']),
                                  dict(id='duplicate',path='Duplicate.asset',subtitles=[])])
        self.assertEqual(findings,[{'entry':'external','item':3}])

    def test_reconciliation_only_accepts_receipt_matching_library_path_and_time(self):
        with closing(sqlite3.connect(self.root/'amane.db')) as db, db:
            db.execute('CREATE TABLE tasks(id,type,created_at,payload)')
            db.executemany('INSERT INTO tasks VALUES(?,?,?,?)',[
                (10,'refresh','2025-01-01T00:00:00','{"library_id":7,"path":"isolated/film"}'),
                (20,'refresh','2025-01-03T00:00:00','{"library_id":9,"path":"isolated/film"}'),
                (30,'REFRESH','2025-01-04T00:00:00','{"library_id":7,"path":"isolated/film"}'),
            ])
        cfg={'amaneData':str(self.root),'completedRoot':str(self.root)}
        self.assertEqual(scan_receipt(cfg,'isolated/film','7','2025-01-02T00:00:00')['id'],30)
        self.assertFalse(scan_receipt(cfg,'isolated/other','7','2025-01-02T00:00:00'))
        self.assertFalse(manual_ready(cfg,self.root/'absent.sqlite'))

    def test_incomplete_or_unconfirmed_thunder_history_is_ignored(self):
        self.assertEqual(list(videos(self.root)),[])
        data=self.root/'Data'
        data.mkdir()
        with closing(sqlite3.connect(data/'tasks.sqlite')) as db, db:
            db.execute('CREATE TABLE jobs(id,infohash,verified,state,confirmed)')
            db.executemany('INSERT INTO jobs VALUES(?,?,?,?,?)',[
                ('a'*32,'b'*40,'invalid data must not be reached','COMPLETED',0),
                ('c'*32,'d'*40,'invalid data must not be reached','FAILED',1),
                ('e'*32,'f'*40,'{}','COMPLETED',1),
            ])
        self.assertEqual(list(videos(self.root)),[])

    def test_processing_status_keeps_partial_index_and_pending_retry(self):
        common=dict(filmKey='TEST-100',hash='abc',provider='local',task='fixture',time=1)
        one=dict(common,name='One',key='a',item='3')
        two=dict(common,name='Two',key='b',item='',time=2,retry=True,waiting=True)
        result,=aggregate([one,two])
        self.assertFalse(result['indexed'])
        self.assertTrue(result['waiting'])
        self.assertEqual(result['retryKey'],'b')
        self.assertEqual(len(result['members']),2)

    def test_amane_rejects_identity_mismatch_before_mutation(self):
        client=AmaneApi({'amaneData':str(self.root)})
        with patch.object(client,'_send',return_value=(200,{'data_dir':str(self.root/'other')})) as fake:
            with self.assertRaises(ValueError):
                client.request('DELETE','media/1')
        fake.assert_called_once_with('GET','system/desktop')
