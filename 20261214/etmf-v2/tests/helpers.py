"""测试辅助：启动假 MxsDoc + 新服务（临时库），以及带 Cookie/CSRF 的 HTTP 客户端。"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'server'))

from etmf.app import App  # noqa: E402
from etmf.config import Config  # noqa: E402
from fake_mxsdoc import FakeMxsDoc  # noqa: E402

ADMIN = 'zhangdie@tgrx.local'
SERVICE = '1@tgrx.local'
ROOT = '/文件管理系统-eTMF'


class Client:
    def __init__(self, port, origin=True):
        self.port = port
        self.cookie = None
        self.csrf = None
        self.origin = origin

    def request(self, method, path, body=None, headers=None, csrf=True, raw=None):
        h = {'Accept': 'application/json'}
        if self.origin and method not in ('GET', 'HEAD'):
            h['Origin'] = 'http://127.0.0.1:%d' % self.port
        if self.cookie:
            h['Cookie'] = self.cookie
        if csrf and self.csrf and method not in ('GET', 'HEAD'):
            h['X-CSRF-Token'] = self.csrf
        data = raw
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            h['Content-Type'] = 'application/json'
        h.update(headers or {})
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            text = r.read().decode('utf-8')
            for k, v in r.getheaders():
                if k.lower() == 'set-cookie' and v.startswith('etmf_sid='):
                    self.last_set_cookie = v
                    val = v.split(';', 1)[0]
                    self.cookie = None if val == 'etmf_sid=' else val
            try:
                payload = json.loads(text)
            except ValueError:
                payload = text
            return r.status, payload
        finally:
            conn.close()

    def login(self, account, password):
        st, p = self.request('POST', '/api/auth/login', {'account': account, 'password': password})
        if st == 200:
            self.csrf = p['data']['csrf_token']
        return st, p


class AppTestCase(unittest.TestCase):
    """每个测试类一套独立环境：假 MxsDoc + 临时库 + 新服务。"""

    config_overrides = {}

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='etmf-test-')
        cls.mx = FakeMxsDoc()
        url = cls.mx.start()
        cls.mx.add_user(ADMIN, 'admin-pw')
        cls.mx.add_user('pm@tgrx.local', 'pm-pw')
        cls.mx.add_user('cra@tgrx.local', 'cra-pw')
        cls.mx.add_user(SERVICE, 'svc-pw')
        cls.mx.mkdirs(ROOT + '/P1')
        cfg = Config()
        cfg.db_path = os.path.join(cls.tmp, 'etmf2.db')
        cfg.mx_base_url = url
        cfg.admin_users = [ADMIN]
        cfg.mx_service_user = SERVICE
        cfg.mx_service_password = 'svc-pw'
        cfg.backup_dir = os.path.join(cls.tmp, 'backup')
        cfg.file_cache_dir = os.path.join(cls.tmp, 'filecache')
        cfg.mx_list_cache_seconds = getattr(cls, 'LIST_CACHE_SECONDS', 0)   # 大多数测试关掉目录缓存，直接看到 MxsDoc 的变化
        for k, v in cls.config_overrides.items():
            setattr(cfg, k, v)
        cls.cfg = cfg
        cls.app = App(cfg)
        cls.srv = cls.app.make_server('127.0.0.1', 0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.mx.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def client(self, **kw):
        return Client(self.port, **kw)
