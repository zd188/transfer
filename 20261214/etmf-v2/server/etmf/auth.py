"""登录、会话、CSRF、来源校验。

浏览器只拿到随机 token（HttpOnly Cookie）；库里只存 SHA-256。
MxsDoc 授权码保存在服务端 sessions.mx_auth_code，永不下发给浏览器。
密码只存在于登录请求的内存中，不落盘、不写日志。
"""
import hashlib
import hmac
import secrets
from urllib.parse import urlparse

from .http import ApiError, Response, bad_request, forbidden, unauthorized
from .mxsdoc import MxError
from .util import iso_after, iso_before, now_iso

COOKIE_NAME = 'etmf_sid'
SAFE_METHODS = ('GET', 'HEAD')


def token_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def norm_account(v):
    return str(v or '').strip().strip('"\'“”').strip().lower()


class Auth:
    def __init__(self, app):
        self.app = app
        self.cfg = app.config

    # ---------- 管理员 ----------
    def is_admin(self, conn, account):
        if account in self.cfg.admin_users:
            return True
        r = conn.execute("SELECT is_admin FROM users WHERE account=?", (account,)).fetchone()
        return bool(r and r['is_admin'])

    # ---------- 请求守卫 ----------
    def guard(self, req, route):
        if route.auth:
            req.session = self._load_session(req)
            if req.session is None:
                raise unauthorized()
            if route.csrf and req.method not in SAFE_METHODS:
                self._check_origin(req)
                sent = req.headers.get('X-CSRF-Token') or ''
                if not hmac.compare_digest(sent.encode(), req.session['csrf_token'].encode()):
                    raise forbidden('安全校验失败，请刷新页面后重试', code='csrf')
            if route.admin and not req.session['is_admin']:
                raise forbidden('仅管理员可以执行此操作')
        elif req.method not in SAFE_METHODS:
            self._check_origin(req)

    def _check_origin(self, req):
        host = (req.headers.get('Host') or '').lower()
        src = req.headers.get('Origin') or req.headers.get('Referer') or ''
        src_host = (urlparse(src).netloc or '').lower() if src else ''
        if not host or src_host != host:
            raise forbidden('请求来源校验失败', code='origin')

    def _load_session(self, req):
        token = req.cookie(COOKIE_NAME)
        if not token or len(token) > 200:
            return None
        conn = req.conn
        row = conn.execute(
            "SELECT s.*, u.status AS user_status, u.display_name FROM sessions s JOIN users u ON u.account=s.account "
            "WHERE s.token_hash=?", (token_hash(token),)).fetchone()
        if not row or row['revoked_at'] or row['user_status'] != 'active':
            return None
        now = now_iso()
        if now >= row['idle_expires_at'] or now >= row['abs_expires_at']:
            return None
        # 空闲超时滑动续期：每分钟最多写一次库
        if row['last_seen_at'] < iso_before(minutes=1):
            with self.app.db.write(conn) as tx:
                tx.execute("UPDATE sessions SET last_seen_at=?, idle_expires_at=? WHERE token_hash=?",
                           (now, iso_after(hours=self.cfg.session_idle_hours), row['token_hash']))
        return {
            'token_hash': row['token_hash'],
            'account': row['account'],
            'display_name': row['display_name'],
            'csrf_token': row['csrf_token'],
            'mx_auth_code': row['mx_auth_code'],
            'is_admin': self.is_admin(conn, row['account']),
        }

    # ---------- 登录限速 ----------
    def _rate_limited(self, conn, account, ip):
        since = iso_before(minutes=self.cfg.login_window_minutes)
        n_acc = conn.execute("SELECT COUNT(*) FROM login_attempts WHERE account=? AND ok=0 AND at>=?",
                             (account, since)).fetchone()[0]
        n_ip = conn.execute("SELECT COUNT(*) FROM login_attempts WHERE ip=? AND ok=0 AND at>=?",
                            (ip, since)).fetchone()[0] if ip else 0
        return n_acc >= self.cfg.login_max_fail_account or n_ip >= self.cfg.login_max_fail_ip

    def _record_attempt(self, conn, account, ip, ok):
        with self.app.db.write(conn) as tx:
            tx.execute("INSERT INTO login_attempts(account, ip, ok, at) VALUES(?,?,?,?)",
                       (account, ip, 1 if ok else 0, now_iso()))
            tx.execute("DELETE FROM login_attempts WHERE at<?", (iso_before(days=2),))

    def _cookie(self, req, token, max_age):
        secure = self.cfg.cookie_secure == '1' or (self.cfg.cookie_secure == 'auto' and req.is_https)
        parts = ['%s=%s' % (COOKIE_NAME, token), 'Path=/', 'HttpOnly', 'SameSite=Strict', 'Max-Age=%d' % max_age]
        if secure:
            parts.append('Secure')
        return '; '.join(parts)

    # ---------- 接口 ----------
    def login(self, req):
        body = req.json()
        account = norm_account(body.get('account'))
        password = body.get('password')
        if not account or len(account) > 200:
            raise bad_request('请输入账号')
        if not isinstance(password, str) or not password or len(password) > 500:
            raise bad_request('请输入密码')
        conn, ip = req.conn, req.client_ip
        if self.cfg.mx_service_user and account == self.cfg.mx_service_user:
            raise forbidden('该账号是系统只读服务账号，不能登录 eTMF 界面', code='service_account')
        if self._rate_limited(conn, account, ip):
            raise ApiError(429, 'rate_limited', '登录失败次数过多，请 %d 分钟后再试' % self.cfg.login_window_minutes)
        user = conn.execute("SELECT status FROM users WHERE account=?", (account,)).fetchone()
        if user and user['status'] != 'active':
            raise forbidden('该账号已被停用，请联系管理员', code='disabled')
        try:
            code = self.app.mx.get_auth_code(account, password)
        except MxError as e:
            if e.kind == 'auth':
                self._record_attempt(conn, account, ip, False)
                raise unauthorized('账号或密码不正确：' + e.message, code='bad_credentials')
            raise ApiError(502, 'mx_unavailable', e.message)
        finally:
            password = None  # noqa: F841  尽快释放引用
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        now = now_iso()
        abs_seconds = int(self.cfg.session_abs_days * 86400)
        with self.app.db.write(conn, account) as tx:
            tx.execute(
                "INSERT INTO users(account, display_name, first_login_at, last_login_at, created_at, updated_at, updated_by) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(account) DO UPDATE SET last_login_at=excluded.last_login_at, "
                "first_login_at=COALESCE(users.first_login_at, excluded.first_login_at)",
                (account, '', now, now, now, now, 'login'))
            tx.execute(
                "INSERT INTO sessions(token_hash, account, csrf_token, mx_auth_code, created_at, last_seen_at, "
                "idle_expires_at, abs_expires_at, ip, user_agent) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (token_hash(token), account, csrf, code, now, now,
                 iso_after(hours=self.cfg.session_idle_hours), iso_after(seconds=abs_seconds),
                 ip, (req.headers.get('User-Agent') or '')[:300]))
            tx.execute("INSERT INTO login_attempts(account, ip, ok, at) VALUES(?,?,1,?)", (account, ip, now))
            tx.execute("DELETE FROM sessions WHERE abs_expires_at<? OR (revoked_at IS NOT NULL AND revoked_at<?)",
                       (iso_before(days=1), iso_before(days=1)))
            tx.audit('login', '登录成功', ip=ip)
        data = self._me_payload(conn, account, csrf)
        return Response({'ok': True, 'data': data}).set_cookie(self._cookie(req, token, abs_seconds))

    def logout(self, req):
        with self.app.db.write(req.conn, req.session['account']) as tx:
            tx.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=?", (now_iso(), req.session['token_hash']))
            tx.audit('logout', '退出登录', ip=req.client_ip)
        return Response({'ok': True}).set_cookie(self._cookie(req, '', 0))

    def me(self, req):
        return self._me_payload(req.conn, req.session['account'], req.session['csrf_token'])

    def _me_payload(self, conn, account, csrf):
        u = conn.execute("SELECT account, display_name FROM users WHERE account=?", (account,)).fetchone()
        return {
            'account': u['account'],
            'display_name': u['display_name'] or u['account'],
            'is_admin': self.is_admin(conn, account),
            'csrf_token': csrf,
        }
