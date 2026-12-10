"""Exercise the D1 transaction through a temporary Amane API contract fixture."""
from contextlib import closing
import json
import sqlite3
import unittest

import test_recovery_checkpoint


class AmaneFixture:
    def __init__(self, database):
        self.database = database
        self.calls = []
        self.lose = set()

    def request(self, method, route, data=None):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.row_factory = sqlite3.Row
            status, body = self.respond(conn, method, route, data)
        self.calls.append(dict(method=method, route=route, request=data, status=status, response=body))
        if (method, route) in self.lose:
            self.lose.remove((method, route))
            raise TimeoutError("fixture dropped response after commit")
        return status, body

    def respond(self, conn, method, route, data):
        parts = route.split('?')[0].split('/')
        table = dict(tasks='tasks', media='media_files', metadata='metadata')[parts[0]]
        if route == 'tasks/batch':
            assert method == 'POST' and data['action'] == 'delete'
            ids = set(data['task_ids'])
            edges = conn.execute('select * from task_links').fetchall()
            found = {i: conn.execute('select status from tasks where id=?', (i,)).fetchone() for i in ids}
            eligible = {i for i, row in found.items() if row and row[0].upper() in ('DONE', 'FAILED')}
            deleting = set(eligible)
            while (protected := {a for a, b in edges if a in deleting and b not in deleting}):
                deleting -= protected
            for i in deleting:
                conn.execute('delete from task_links where parent_task_id=? or child_task_id=?', (i, i))
                conn.execute('delete from tasks where id=?', (i,))
            return 200, dict(affected=len(deleting), skipped=sum(bool(r) for r in found.values())-len(deleting),
                             missing=sum(r is None for r in found.values()))
        key = int(parts[1])
        row = conn.execute(f'select * from {table} where id=?', (key,)).fetchone()
        if not row:
            return 404, None
        if method == 'DELETE':
            conn.execute(f'delete from {table} where id=?', (key,))
            return 204, None
        if len(parts) == 3:
            assert parts[2] == 'children'
            children = [dict(id=r[0]) for r in conn.execute(
                'select child_task_id from task_links where parent_task_id=?', (key,))]
            return 200, dict(items=children, total=len(children))
        result = dict(row)
        if table == 'tasks':
            result['payload'] = json.loads(result['payload'])
            result['status'] = result['status'].lower()
        if table == 'metadata':
            result = dict(metadata=result, files=[dict(r) for r in conn.execute(
                'select * from media_files where metadata_id=? order by id', (key,))])
        return 200, result


class AmaneContract(unittest.TestCase):
    def setUp(self):
        fixture = test_recovery_checkpoint.Checkpoint()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.api = AmaneFixture(fixture.amane_db)
        self.key, _, self.target, _, _ = fixture.fixture(1)
        self.manager = fixture.manager()
        self.manager.amane_api = self.api
        self.addCleanup(self.write_trace)

    def write_trace(self):
        print(json.dumps(dict(test=self._testMethodName, transport='fixture', calls=self.api.calls),
                         ensure_ascii=True))

    def sql(self, statement, args=()):
        with closing(sqlite3.connect(self.fixture.amane_db)) as conn, conn:
            return conn.execute(statement, args).fetchall()

    def run_deletion(self):
        txn = self.manager.preview(self.key, 'delete')
        return self.manager.run(txn['id'], True)

    def writes(self):
        return [(c['method'], c['route']) for c in self.api.calls if c['method'] in ('DELETE', 'POST')]

    def test_native_writes_in_order_without_direct_sql(self):
        result = self.run_deletion()
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(self.writes(), [('POST', 'tasks/batch'), ('DELETE', 'media/1')])
        self.assertEqual(result['amaneSteps']['tasks'], {'1': 'ABSENT'})
        self.assertEqual(result['amaneSteps']['metadata'], 'RETAINED_NO_ATOMIC_REBIND_GUARD')

    def test_outside_successor_is_preserved_and_checked(self):
        self.fixture.fixture(2)
        self.sql('insert into task_links values(1,2)')
        result = self.run_deletion()
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(self.sql('select * from task_links'), [(1, 2)])
        self.assertEqual(result['amaneSteps']['tasks'], {'1': 'RETAINED_EXTERNAL_SUCCESSOR'})
        self.assertTrue(any(c['route'].startswith('tasks/1/children') for c in self.api.calls))

    def test_queued_and_running_never_reach_writes(self):
        txn = self.manager.preview(self.key, 'delete')
        txn['confirmed'] = True
        from film_deletion import store
        store(self.manager.tx / (txn['id'] + '.json'), txn)
        for status in ('QUEUED', 'RUNNING'):
            with self.subTest(status=status):
                self.sql('update tasks set status=? where id=1', (status,))
                result = self.manager.run(txn['id'])
                self.assertEqual(result['phase'], 'PARTIAL_FAILURE')
                self.assertTrue(self.target.exists())
        self.assertEqual(self.writes(), [])
        self.assertTrue(any(c['route'] == 'media/1' for c in self.api.calls))

    def test_shared_metadata_is_preserved_from_native_files_list(self):
        self.fixture.fixture(2)
        self.sql('update media_files set metadata_id=1 where id=2')
        result = self.run_deletion()
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(self.sql('select metadata_id from media_files'), [(1,)])
        self.assertEqual(result['amaneSteps']['metadata'], 'RETAINED_SHARED')
        self.assertNotIn(('DELETE', 'metadata/1'), self.writes())

    def test_lost_responses_query_state_without_repeating_writes(self):
        self.api.lose = {('POST', 'tasks/batch'), ('DELETE', 'media/1')}
        result = self.run_deletion()
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(self.writes(), [('POST', 'tasks/batch'), ('DELETE', 'media/1')])
        self.assertEqual(self.manager.run(result['id'])['amaneSteps'], result['amaneSteps'])
        self.assertEqual(find_404(self.api.calls), {'tasks/1', 'media/1'})
        self.assertFalse(self.api.lose)
        self.assertEqual(self.sql('select id from metadata'), [(1,)])

    def test_retained_cache_record_and_file_are_visible_in_transaction(self):
        import hashlib
        cache = self.fixture.amane / 'resources' / 'poster.asset'
        cache.parent.mkdir()
        cache.write_bytes(b'isolated artwork')
        self.sql('alter table resources add column id integer')
        self.sql('alter table resources add column content_hash text')
        self.sql('insert into resources values(?,?,?,?)',
                 ('art', cache.name, 1, hashlib.sha256(cache.read_bytes()).hexdigest()))
        self.sql('update metadata set poster_urls=? where id=1', ('["art"]',))
        result = self.run_deletion()
        self.assertEqual(result['phase'], 'COMPLETED', result.get('error'))
        self.assertEqual(cache.read_bytes(), b'isolated artwork')
        self.assertEqual(self.sql('select id from resources'), [(1,)])
        self.assertEqual(result['amaneSteps']['resources']['status'], 'RETAINED_NO_PER_RESOURCE_API')
        self.assertEqual(result['amaneSteps']['resources']['recordCount'], 1)
        self.assertEqual(result['amaneSteps']['resources']['fileCount'], 1)


def find_404(calls):
    return {c['route'] for c in calls if c['method'] == 'GET' and c['status'] == 404}


if __name__ == '__main__':
    unittest.main()
