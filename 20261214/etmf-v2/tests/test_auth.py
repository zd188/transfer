"""阶段 1：认证、会话、CSRF、来源校验、限速、服务账号。对应需求验收 7、9、11。"""
import os
import sqlite3
import threading
import unittest

from helpers import ADMIN, SERVICE, AppTestCase, Client
from etmf.app import App


class AuthTests(AppTestCase):

    def test_login_ok_and_me(self):
        c = self.client()
        st, p = c.login('PM@tgrx.local ', 'pm-pw')        # 大小写、空格归一
        self.assertEqual(st, 200, p)
        self.assertEqual(p['data']['account'], 'pm@tgrx.local')
        self.assertFalse(p['data']['is_admin'])
        self.assertNotIn('mx_auth_code', str(p))           # 授权码不下发
        self.assertNotIn('code-', str(p))
        sc = c.last_set_cookie
        self.assertIn('HttpOnly', sc)
        self.assertIn('SameSite=Strict', sc)
        self.assertNotIn('Secure', sc)                     # HTTP 部署（Q4）不加 Secure
        st, p = c.request('GET', '/api/auth/me')
        self.assertEqual(st, 200)
        self.assertEqual(p['data']['account'], 'pm@tgrx.local')

    def test_secure_cookie_behind_https(self):
        c = self.client()
        st, _ = c.request('POST', '/api/auth/login', {'account': 'pm@tgrx.local', 'password': 'pm-pw'},
                          headers={'X-Forwarded-Proto': 'https'})
        self.assertEqual(st, 200)
        self.assertIn('Secure', c.last_set_cookie)

    def test_admin_from_env(self):
        c = self.client()
        st, p = c.login(ADMIN, 'admin-pw')
        self.assertEqual(st, 200)
        self.assertTrue(p['data']['is_admin'])

    def test_bad_password(self):
        st, p = self.client().login('cra@tgrx.local', 'wrong')
        self.assertEqual(st, 401)
        self.assertEqual(p['error']['code'], 'bad_credentials')

    def test_password_never_stored(self):
        self.client().login('cra@tgrx.local', 'cra-pw')
        raw = b''
        for f in (self.cfg.db_path, self.cfg.db_path + '-wal'):
            if os.path.exists(f):
                with open(f, 'rb') as fh:
                    raw += fh.read()
        self.assertNotIn(b'cra-pw', raw)

    def test_unauthenticated_is_401(self):
        c = self.client()
        for m, path in [('GET', '/api/auth/me'), ('GET', '/api/bootstrap'), ('POST', '/api/auth/logout'),
                        ('GET', '/api/fs/health')]:
            st, p = c.request(m, path, {} if m == 'POST' else None)
            self.assertEqual(st, 401, path)

    def test_forged_user_header_ignored(self):
        """验收 9：伪造 X-ETMF-User 无效。"""
        c = self.client()
        st, _ = c.request('GET', '/api/fs/health', headers={'X-ETMF-User': ADMIN})
        self.assertEqual(st, 401)
        c.login('pm@tgrx.local', 'pm-pw')
        st, p = c.request('GET', '/api/fs/health', headers={'X-ETMF-User': ADMIN})
        self.assertEqual(st, 403)

    def test_csrf_required(self):
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        st, p = c.request('POST', '/api/auth/logout', {}, csrf=False)
        self.assertEqual(st, 403)
        self.assertEqual(p['error']['code'], 'csrf')
        c.csrf = 'wrong'
        st, p = c.request('POST', '/api/auth/logout', {})
        self.assertEqual(st, 403)

    def test_origin_required(self):
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        st, p = c.request('POST', '/api/auth/logout', {}, headers={'Origin': 'http://evil.example'})
        self.assertEqual(st, 403)
        self.assertEqual(p['error']['code'], 'origin')
        c2 = self.client(origin=False)
        st, p = c2.request('POST', '/api/auth/login', {'account': 'pm@tgrx.local', 'password': 'pm-pw'})
        self.assertEqual(st, 403)

    def test_logout_revokes(self):
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        cookie = c.cookie
        st, _ = c.request('POST', '/api/auth/logout', {})
        self.assertEqual(st, 200)
        c.cookie = cookie                                   # 重放旧 token
        st, _ = c.request('GET', '/api/auth/me')
        self.assertEqual(st, 401)

    def test_service_account_cannot_login(self):
        st, p = self.client().login(SERVICE, 'svc-pw')
        self.assertEqual(st, 403)
        self.assertEqual(p['error']['code'], 'service_account')

    def test_fs_health_admin(self):
        c = self.client()
        c.login(ADMIN, 'admin-pw')
        st, p = c.request('GET', '/api/fs/health')
        self.assertEqual(st, 200, p)
        self.assertTrue(p['data']['ok'], p)
        self.assertEqual(p['data']['project_dirs'], ['P1'])

    def test_bootstrap(self):
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        st, p = c.request('GET', '/api/bootstrap')
        self.assertEqual(st, 200)
        d = p['data']
        self.assertEqual(d['user']['account'], 'pm@tgrx.local')
        self.assertEqual(d['projects'], [])                 # D3：无角色 → 看不到项目
        self.assertEqual(d['settings']['rootPath'], '/文件管理系统-eTMF')

    def test_session_survives_restart(self):
        """验收 11：服务重启后会话仍有效。"""
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        app2 = App(self.cfg, mx=self.app.mx)
        srv2 = app2.make_server('127.0.0.1', 0)
        threading.Thread(target=srv2.serve_forever, daemon=True).start()
        try:
            c2 = Client(srv2.server_address[1])
            c2.cookie = c.cookie
            st, p = c2.request('GET', '/api/auth/me')
            self.assertEqual(st, 200)
        finally:
            srv2.shutdown()
            srv2.server_close()

    def test_expired_session(self):
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        con = sqlite3.connect(self.cfg.db_path)
        con.execute("UPDATE sessions SET idle_expires_at='2000-01-01T00:00:00.000Z' WHERE account='pm@tgrx.local'")
        con.commit()
        con.close()
        st, _ = c.request('GET', '/api/auth/me')
        self.assertEqual(st, 401)

    def test_unknown_route_and_bad_json(self):
        c = self.client()
        st, p = c.request('GET', '/api/nope')
        self.assertEqual(st, 404)
        st, p = c.request('POST', '/api/auth/login', raw=b'{not json', headers={'Content-Type': 'application/json'})
        self.assertEqual(st, 400)


class RateLimitTests(AppTestCase):
    config_overrides = {'login_max_fail_account': 3}

    def test_rate_limit(self):
        c = self.client()
        for _ in range(3):
            st, _ = c.login('cra@tgrx.local', 'wrong')
            self.assertEqual(st, 401)
        st, p = c.login('cra@tgrx.local', 'cra-pw')        # 正确密码也被拒
        self.assertEqual(st, 429)
        st, _ = c.login('pm@tgrx.local', 'pm-pw')          # 其他账号不受影响
        self.assertEqual(st, 200)


class MxDownTests(AppTestCase):
    def test_mx_unreachable_is_502(self):
        self.mx.stop()
        st, p = self.client().login('pm@tgrx.local', 'pm-pw')
        self.assertEqual(st, 502)
        self.assertEqual(p['error']['code'], 'mx_unavailable')


if __name__ == '__main__':
    unittest.main()


class KeepAliveTests(AppTestCase):
    def test_unread_body_does_not_corrupt_next_request(self):
        """回归：logout 不读请求体时，同一连接上的下一个请求不能被解析成 '{}GET'。"""
        import http.client
        import json as _json
        c = self.client()
        c.login('pm@tgrx.local', 'pm-pw')
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        h = {'Cookie': c.cookie, 'X-CSRF-Token': c.csrf, 'Origin': 'http://127.0.0.1:%d' % self.port,
             'Content-Type': 'application/json'}
        conn.request('POST', '/api/auth/logout', body=b'{}', headers=h)
        r = conn.getresponse(); r.read()
        self.assertEqual(r.status, 200)
        conn.request('GET', '/api/health')
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.assertTrue(_json.loads(r.read())['ok'])
        conn.close()


class ServiceAccountTests(AppTestCase):
    def test_service_reader_relogin_on_expired_code(self):
        svc = self.app.service
        self.assertTrue(svc.list_dir('/文件管理系统-eTMF') is not None)
        self.mx.codes.clear()                              # 模拟授权码全部过期
        items = svc.list_dir('/文件管理系统-eTMF')          # 自动重新登录一次后成功
        self.assertEqual([x['name'] for x in items], ['P1'])

    def test_missing_dir_is_not_relogin(self):
        from etmf.mxsdoc import MxError
        self.app.service.list_dir('/文件管理系统-eTMF')     # 先完成首次登录
        n = len(self.mx.calls)
        with self.assertRaises(MxError) as cm:
            self.app.service.list_dir('/不存在的目录')
        self.assertEqual(cm.exception.kind, 'fail')
        logins = [c for c in self.mx.calls[n:] if c[0].endswith('getAuthCode.do')]
        self.assertEqual(logins, [])                       # 普通失败不触发重新登录
