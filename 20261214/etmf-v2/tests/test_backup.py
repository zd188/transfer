"""备份工具：在线备份、完整性、拒绝覆盖、过期清理；恢复后数据一致（验收 12 的基础）。"""
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

from helpers import HERE
sys.path.insert(0, os.path.join(HERE, '..', 'tools'))
import etmf_backup  # noqa: E402
from etmf.db import Database  # noqa: E402


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='etmf-bk-')
        self.src = os.path.join(self.tmp, 'etmf2.db')
        self.db = Database(self.src)
        self.db.init_schema()
        with self.db.session() as c:
            with self.db.write(c, 'a@x') as tx:
                for i in range(100):
                    tx.audit('test', 'row %d' % i)
        self.keep = self.db.connect()          # 保持一个打开的连接，模拟服务运行中

    def tearDown(self):
        self.keep.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_backup_restore_and_prune(self):
        bdir = os.path.join(self.tmp, 'backup')
        etmf_backup.main(['--src', self.src, '--dir', bdir, '--keep-days', '14'])
        files = os.listdir(bdir)
        self.assertEqual(len(files), 1)
        b = os.path.join(bdir, files[0])
        c = sqlite3.connect(b)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM audit_logs').fetchone()[0], 100)
        c.close()
        with self.assertRaises(SystemExit):
            etmf_backup.main(['--src', self.src, '--dst', b])
        old = os.path.join(bdir, 'etmf2-20000101-000000.db')
        shutil.copy(b, old)
        os.utime(old, (time.time() - 30 * 86400,) * 2)
        etmf_backup.main(['--src', self.src, '--dir', bdir, '--keep-days', '14'])
        self.assertFalse(os.path.exists(old))
        self.assertFalse([f for f in os.listdir(bdir) if f.endswith('.partial')])


if __name__ == '__main__':
    unittest.main()
