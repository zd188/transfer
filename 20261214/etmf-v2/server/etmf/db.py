"""SQLite 访问层。

- 每个请求单独开一个连接（打开很便宜），用完关闭。
- 所有写操作经过进程内写锁 + BEGIN IMMEDIATE：不会出现 database is locked。
- 读操作在 WAL 模式下与写并发。
- Tx.bump()：业务写入时在同一事务里把项目 revision +1 并写 change_log（同步模型核心）。
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

from .util import dumps, now_iso

SCHEMA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'schema.sql')
SCHEMA_VERSION = '2'
MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'migrations')
GLOBAL_PROJECT = '_global'


class Tx:
    def __init__(self, conn, account=None):
        self.conn = conn
        self.account = account
        self.seqs = []          # 本事务产生的 change_log.seq，提交后通知 SSE

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def bump(self, project_id, scopes, kind, dir_paths=(), entity_type=None, entity_id=None):
        """项目 revision +1，写 change_log，返回新的 revision。"""
        at = now_iso()
        project_id = project_id or GLOBAL_PROJECT
        rev = self.conn.execute(
            "INSERT INTO project_revisions(project_id, revision, updated_at, last_scopes) VALUES(?,1,?,?) "
            "ON CONFLICT(project_id) DO UPDATE SET revision=revision+1, updated_at=excluded.updated_at, "
            "last_scopes=excluded.last_scopes RETURNING revision",
            (project_id, at, dumps(list(scopes)))).fetchone()[0]
        cur = self.conn.execute(
            "INSERT INTO change_log(project_id, revision, scopes, dir_paths, kind, entity_type, entity_id, account, at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (project_id, rev, dumps(list(scopes)), dumps(list(dir_paths)), kind, entity_type,
             None if entity_id is None else str(entity_id), self.account, at))
        self.seqs.append(cur.lastrowid)
        return rev

    def audit(self, action, details='', project_id=None, target_type=None, target_id=None, ip=None,
              account=None, source='app'):
        self.conn.execute(
            "INSERT INTO audit_logs(at, account, action, details, project_id, target_type, target_id, ip, source) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (now_iso(), account or self.account or 'system', action, details, project_id, target_type,
             None if target_id is None else str(target_id), ip, source))


class Database:
    def __init__(self, path):
        self.path = path
        self.write_lock = threading.RLock()
        self._commit_listeners = []

    def on_commit(self, fn):
        """注册提交回调：fn(list_of_seq)。用于唤醒 SSE。"""
        self._commit_listeners.append(fn)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=10000')
        return conn

    def init_schema(self, backup_dir=None):
        """新库：执行 schema.sql（版本 1），再依次执行 migrations/000N_*.sql 升到最新。
        旧库：升级前先在线备份一份到 backup_dir，再在一个事务里执行缺少的升级脚本。"""
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        with self.write_lock:
            conn = self.connect()
            try:
                has = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
                fresh = not has
                if fresh:
                    with open(SCHEMA_FILE, encoding='utf-8') as f:
                        conn.executescript(f.read())
                ver = int(conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0])
                target = int(SCHEMA_VERSION)
                if ver > target:
                    raise RuntimeError('数据库版本 %d 比程序版本 %d 新，请安装新版程序' % (ver, target))
                if ver < target:
                    if not fresh:
                        self._backup_before_upgrade(conn, ver, backup_dir)
                    for n in range(ver + 1, target + 1):
                        names = [x for x in os.listdir(MIGRATIONS_DIR) if x.startswith('%04d_' % n) and x.endswith('.sql')]
                        if len(names) != 1:
                            raise RuntimeError('缺少数据库升级脚本 %04d' % n)
                        with open(os.path.join(MIGRATIONS_DIR, names[0]), encoding='utf-8') as f:
                            sql = f.read()
                        conn.execute('BEGIN IMMEDIATE')
                        try:
                            for stmt in _split_sql(sql):
                                conn.execute(stmt)
                            conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (str(n),))
                            conn.execute('COMMIT')
                        except BaseException:
                            conn.execute('ROLLBACK')
                            raise
                        if not fresh:
                            print('[db] 数据库已升级到版本 %d（%s）' % (n, names[0]), flush=True)
            finally:
                conn.close()

    def _backup_before_upgrade(self, conn, ver, backup_dir):
        import sqlite3 as _sq
        import time as _t
        bdir = backup_dir or os.path.dirname(os.path.abspath(self.path))
        os.makedirs(bdir, exist_ok=True)
        dst = os.path.join(bdir, 'etmf2-before-upgrade-v%d-%s.db' % (ver, _t.strftime('%Y%m%d-%H%M%S')))
        out = _sq.connect(dst)
        try:
            conn.backup(out)
        finally:
            out.close()
        print('[db] 升级前已备份：%s' % dst, flush=True)

    @contextmanager
    def session(self):
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self, conn, account=None):
        """写事务。块内抛异常则整体回滚。"""
        with self.write_lock:
            conn.execute('BEGIN IMMEDIATE')
            tx = Tx(conn, account)
            try:
                yield tx
                conn.execute('COMMIT')
            except BaseException:
                conn.execute('ROLLBACK')
                raise
        if tx.seqs:
            for fn in self._commit_listeners:
                try:
                    fn(tx.seqs)
                except Exception:
                    pass


def _split_sql(sql):
    """按分号拆分语句（升级脚本里不写触发器以外的复杂语句；触发器整体用 sqlite3.complete_statement 判断）。"""
    out, buf = [], ''
    for line in sql.splitlines(keepends=True):
        if line.strip().startswith('--') and not buf.strip():
            continue
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf.strip())
            buf = ''
    if buf.strip():
        out.append(buf.strip())
    return out
