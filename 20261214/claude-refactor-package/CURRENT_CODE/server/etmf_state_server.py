#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eTMF 共享状态服务（SQLite，Python 3 标准库，无第三方依赖）

用途：
  - 把原先存在每个浏览器 localStorage 里的项目/中心、角色、审批状态、
    占位/删除申请、合规预设、审计日志等，存到服务器上的 SQLite。
  - 只监听 127.0.0.1，由同一个 Nginx 的 /api/ 反向代理访问。

启动：
  python3 etmf_state_server.py

环境变量：
  STATE_LISTEN_HOST=127.0.0.1
  STATE_LISTEN_PORT=8788
  STATE_DB_PATH=/opt/etmf/data/etmf.db
  STATE_MAX_BYTES=16777216
  ETMF_ADMIN_USERS=zhangdie@tgrx.local   # 逗号分隔，首次/兜底管理员
  STATE_CORS_ORIGIN=*                    # 同源部署可保持 *
"""

import os
import sys
import json
import sqlite3
import threading
import queue
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

LISTEN_HOST = os.environ.get("STATE_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("STATE_LISTEN_PORT", "8788"))
DB_PATH = os.environ.get("STATE_DB_PATH", "/opt/etmf/data/etmf.db")
MAX_BYTES = int(os.environ.get("STATE_MAX_BYTES", str(16 * 1024 * 1024)))
CORS_ORIGIN = os.environ.get("STATE_CORS_ORIGIN", "*")
ADMIN_USERS = [
    x.strip().lower()
    for x in os.environ.get("ETMF_ADMIN_USERS", "zhangdie@tgrx.local").split(",")
    if x.strip()
]

# 允许同步的 localStorage 键。前缀匹配，避免把 UI 尺寸、文件缓存等每台电脑私有的数据也同步。
DEFAULT_KEY_PREFIXES = [
    "etmf_projects",
    "etmf_site_rows",
    "etmf_roles_trial",
    "etmf_roles_site",
    "etmf_admins",
    "etmf_admin",
    "etmf_compliance_presets_v1",
    "etmf_delete_requests_v1",
    "etmf_placeholder_v1:",
    "etmf_closed_placeholder_v1:",
    "etmf_remark_",
    "etmf_remark_name:",
    "etmf_audit",
]
KEY_PREFIXES = [
    x.strip()
    for x in os.environ.get("STATE_KEY_PREFIXES", ",".join(DEFAULT_KEY_PREFIXES)).split(",")
    if x.strip()
]

# 这些键只允许管理员写。审批/占位/删除申请/审计不在此列，普通用户也要能写。
ADMIN_PREFIXES = [
    "etmf_roles_trial",
    "etmf_roles_site",
    "etmf_admins",
    "etmf_admin",
]

_db_lock = threading.Lock()
# SSE 订阅者：每个浏览器保持一条长连接，写库后立即通知所有客户端拉取。
_subscribers = set()
_sub_lock = threading.Lock()


def now_iso():
    # 毫秒级时间戳，避免同一秒内连续修改被当成同一版本。
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def notify_state_change(key=None):
    payload={"key": key or "", "at": now_iso()}
    with _sub_lock:
        subscribers=list(_subscribers)
    for q in subscribers:
        try:
            q.put_nowait(payload)
        except queue.Full:
            pass


def key_allowed(key):
    return any(key == p or key.startswith(p) for p in KEY_PREFIXES)


def admin_key(key):
    return any(key == p or key.startswith(p) for p in ADMIN_PREFIXES)


def db_path_dir():
    d = os.path.dirname(os.path.abspath(DB_PATH))
    if d:
        os.makedirs(d, exist_ok=True)


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db():
    db_path_dir()
    with _db_lock, connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS state (
                key         TEXT PRIMARY KEY,
                value       TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                updated_by  TEXT
            )
        """)
        conn.commit()


def rows_as_items(conn, key=None):
    if key:
        rows = conn.execute(
            "SELECT key, value, updated_at, updated_by FROM state WHERE key=? ORDER BY key",
            (key,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT key, value, updated_at, updated_by FROM state ORDER BY key"
        ).fetchall()
    return [
        {
            "key": r["key"],
            "value": r["value"],
            "updatedAt": r["updated_at"],
            "updatedBy": r["updated_by"],
        }
        for r in rows
    ]


def current_admins(conn):
    """数据库里的 etmf_admins + 环境变量兜底管理员，取并集。

    环境变量 ETMF_ADMIN_USERS 视为“装机管理员”，即使页面里的管理员列表
    暂时为空，也不会把首个管理员锁在门外。
    """
    admins = set(ADMIN_USERS)
    try:
        row = conn.execute("SELECT value FROM state WHERE key='etmf_admins'").fetchone()
        if row:
            data = json.loads(row["value"])
            if isinstance(data, list):
                admins.update(str(x).strip().lower() for x in data if str(x).strip())
    except Exception:
        pass
    return sorted(admins)


class Handler(BaseHTTPRequestHandler):
    server_version = "eTMFStateServer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("[state] " + (fmt % args) + "\n")
        sys.stdout.flush()

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", CORS_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, DELETE, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-ETMF-User")
        self.send_header("Access-Control-Max-Age", "86400")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _user(self):
        return (self.headers.get("X-ETMF-User") or "").strip()

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length <= 0:
            return b""
        if length > MAX_BYTES:
            raise OverflowError("request body too large")
        return self.rfile.read(length)

    def _read_json(self):
        raw = self._read_body()
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _path_key(self):
        # /api/state/<url-encoded-key>
        prefix = "/api/state/"
        if not self.path.startswith(prefix):
            return None
        return unquote(self.path[len(prefix):].split("?", 1)[0])

    def _check_write(self, conn, key):
        user = self._user()
        if not user:
            self._json(401, {"ok": False, "error": "missing X-ETMF-User"})
            return False
        if admin_key(key):
            admins = current_admins(conn)
            if user.lower() not in admins:
                self._json(403, {"ok": False, "error": "admin only: " + key})
                return False
        return True

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self._json(200, {"ok": True})

    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        # 关键：让 Nginx 不要缓冲 SSE，事件可以立刻到达浏览器。
        self.send_header("X-Accel-Buffering", "no")
        self._cors()
        self.end_headers()
        q=queue.Queue(maxsize=200)
        with _sub_lock:
            _subscribers.add(q)
        try:
            self.wfile.write(b"retry: 2000\n\n: connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    item=q.get(timeout=15)
                    line=("data: "+json.dumps(item, ensure_ascii=False)+"\n\n").encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            with _sub_lock:
                _subscribers.discard(q)

    def do_GET(self):
        conn = None
        try:
            if self.path == "/api/state/events":
                self._sse()
                return
            if self.path in ("/api/health", "/health"):
                conn = connect()
                count = conn.execute("SELECT COUNT(*) AS n FROM state").fetchone()["n"]
                self._json(200, {"ok": True, "db": DB_PATH, "rows": count})
                return
            if self.path == "/api/state":
                conn = connect()
                items = rows_as_items(conn)
                self._json(200, {"ok": True, "items": items})
                return
            key = self._path_key()
            if key is not None:
                if not key_allowed(key):
                    self._json(403, {"ok": False, "error": "key not allowed"})
                    return
                conn = connect()
                items = rows_as_items(conn, key)
                self._json(200, {"ok": True, "item": items[0] if items else None})
                return
            self._json(404, {"ok": False, "error": "not found"})
        except Exception as e:
            self._json(500, {"ok": False, "error": str(e)})
        finally:
            if conn:
                conn.close()

    def do_PUT(self):
        conn = None
        try:
            key = self._path_key()
            if key is None:
                self._json(404, {"ok": False, "error": "not found"})
                return
            if not key_allowed(key):
                self._json(403, {"ok": False, "error": "key not allowed"})
                return
            if len(key) > 300:
                self._json(400, {"ok": False, "error": "key too long"})
                return
            data = self._read_json()
            conn = connect()
            if not self._check_write(conn, key):
                return
            if isinstance(data, dict) and "value" in data:
                value = data["value"]
            else:
                value = data
            if not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            if len(value.encode("utf-8")) > MAX_BYTES:
                self._json(413, {"ok": False, "error": "value too large"})
                return
            ts = now_iso()
            user = self._user()
            with _db_lock, conn:
                conn.execute(
                    "INSERT INTO state(key,value,updated_at,updated_by) VALUES(?,?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                    (key, value, ts, user),
                )
                conn.commit()
            notify_state_change(key)
            self._json(200, {"ok": True, "key": key, "updatedAt": ts, "updatedBy": user})
        except OverflowError as e:
            self._json(413, {"ok": False, "error": str(e)})
        except Exception as e:
            self._json(500, {"ok": False, "error": str(e)})
        finally:
            if conn:
                conn.close()

    def do_DELETE(self):
        conn = None
        try:
            key = self._path_key()
            if key is None:
                self._json(404, {"ok": False, "error": "not found"})
                return
            if not key_allowed(key):
                self._json(403, {"ok": False, "error": "key not allowed"})
                return
            conn = connect()
            if not self._check_write(conn, key):
                return
            with _db_lock, conn:
                conn.execute("DELETE FROM state WHERE key=?", (key,))
                conn.commit()
            notify_state_change(key)
            self._json(200, {"ok": True, "key": key, "deleted": True})
        except Exception as e:
            self._json(500, {"ok": False, "error": str(e)})
        finally:
            if conn:
                conn.close()

    def do_POST(self):
        conn = None
        try:
            if self.path == "/api/state/batch":
                data = self._read_json()
                items = data.get("items") if isinstance(data, dict) else None
                if not isinstance(items, list) or not items:
                    self._json(400, {"ok": False, "error": "items required"})
                    return
                conn = connect()
                # 先全部校验，再一次性写，避免半批成功
                for item in items:
                    if not isinstance(item, dict) or "key" not in item:
                        self._json(400, {"ok": False, "error": "bad item"})
                        return
                    key = str(item["key"])
                    if not key_allowed(key):
                        self._json(403, {"ok": False, "error": "key not allowed: " + key})
                        return
                    if not self._check_write(conn, key):
                        return
                ts = now_iso()
                user = self._user()
                with _db_lock, conn:
                    for item in items:
                        key = str(item["key"])
                        value = item.get("value", "")
                        if not isinstance(value, str):
                            value = json.dumps(value, ensure_ascii=False)
                        conn.execute(
                            "INSERT INTO state(key,value,updated_at,updated_by) VALUES(?,?,?,?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                            (key, value, ts, user),
                        )
                    conn.commit()
                notify_state_change("")
                self._json(200, {"ok": True, "count": len(items), "updatedAt": ts})
                return
            if self.path == "/api/state/seed":
                # 只在数据库完全为空时，用第一个浏览器的本地数据做一次初始化。
                # 一旦有数据，这个入口就关闭，避免以后被覆盖。
                data = self._read_json()
                items = data.get("items") if isinstance(data, dict) else None
                if not isinstance(items, list) or not items:
                    self._json(400, {"ok": False, "error": "items required"})
                    return
                conn = connect()
                with _db_lock, conn:
                    count = conn.execute("SELECT COUNT(*) AS n FROM state").fetchone()["n"]
                    if count > 0:
                        self._json(409, {"ok": False, "error": "state already initialized"})
                        return
                    for item in items:
                        if not isinstance(item, dict) or "key" not in item:
                            self._json(400, {"ok": False, "error": "bad item"})
                            return
                        key = str(item["key"])
                        if not key_allowed(key):
                            self._json(403, {"ok": False, "error": "key not allowed: " + key})
                            return
                        value = item.get("value", "")
                        if not isinstance(value, str):
                            value = json.dumps(value, ensure_ascii=False)
                        conn.execute(
                            "INSERT INTO state(key,value,updated_at,updated_by) VALUES(?,?,?,?)",
                            (key, value, now_iso(), "bootstrap"),
                        )
                    conn.commit()
                notify_state_change("")
                self._json(200, {"ok": True, "count": len(items), "seeded": True})
                return
            self._json(404, {"ok": False, "error": "not found"})
        except OverflowError as e:
            self._json(413, {"ok": False, "error": str(e)})
        except Exception as e:
            self._json(500, {"ok": False, "error": str(e)})
        finally:
            if conn:
                conn.close()


def main():
    init_db()
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    print(f"[state] listening on http://{LISTEN_HOST}:{LISTEN_PORT}, db={DB_PATH}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
