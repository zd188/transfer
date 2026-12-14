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
SCHEMA_VERSION = '1'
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

    def init_schema(self):
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        with self.write_lock:
            conn = self.connect()
            try:
                has = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
                if not has:
                    with open(SCHEMA_FILE, encoding='utf-8') as f:
                        conn.executescript(f.read())
                ver = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
                if ver != SCHEMA_VERSION:
                    raise RuntimeError('数据库版本 %s 与程序版本 %s 不一致，请先运行升级脚本' % (ver, SCHEMA_VERSION))
            finally:
                conn.close()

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
