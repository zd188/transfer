"""数据库层：写事务、revision/change_log、回滚、并发写不报 locked。"""
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

from helpers import HERE  # noqa: F401
from etmf.db import Database


class DbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='etmf-db-')
        self.db = Database(os.path.join(self.tmp, 'x.db'))
        self.db.init_schema()
        self.notified = []
        self.db.on_commit(self.notified.extend)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bump_and_change_log(self):
        with self.db.session() as c:
            with self.db.write(c, 'a@x') as tx:
                r1 = tx.bump('p1', ['files'], 'upload', ['/d'])
                r2 = tx.bump('p1', ['tree'], 'scan')
                tx.bump(None, ['config'], 'roles')
            self.assertEqual((r1, r2), (1, 2))
            rows = c.execute('SELECT project_id, revision, kind, account FROM change_log ORDER BY seq').fetchall()
            self.assertEqual([tuple(r) for r in rows],
                             [('p1', 1, 'upload', 'a@x'), ('p1', 2, 'scan', 'a@x'), ('_global', 1, 'roles', 'a@x')])
        self.assertEqual(len(self.notified), 3)

    def test_rollback(self):
        with self.db.session() as c:
            with self.assertRaises(ValueError):
                with self.db.write(c) as tx:
                    tx.bump('p1', ['files'], 'upload')
                    raise ValueError('boom')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM change_log').fetchone()[0], 0)
        self.assertEqual(self.notified, [])

    def test_audit_append_only(self):
        with self.db.session() as c:
            with self.db.write(c, 'a@x') as tx:
                tx.audit('login', 'x')
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.write(c) as tx:
                    tx.execute("DELETE FROM audit_logs")

    def test_concurrent_writes(self):
        errors = []

        def worker(i):
            try:
                for _ in range(50):
                    with self.db.session() as c:
                        with self.db.write(c) as tx:
                            tx.bump('p%d' % (i % 3), ['files'], 'w')
            except Exception as e:      # pragma: no cover
                errors.append(e)
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errors, [])
        with self.db.session() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM change_log').fetchone()[0], 1000)
            self.assertEqual(c.execute('SELECT SUM(revision) FROM project_revisions').fetchone()[0], 1000)


if __name__ == '__main__':
    unittest.main()
