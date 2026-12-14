"""应用装配与路由（阶段 1：认证、启动信息、健康检查）。"""
import os
import shutil
import time

from . import structure
from .auth import Auth
from .config import Config
from .db import Database, SCHEMA_VERSION
from .http import Router, Server, make_handler
from .mxsdoc import MxClient, MxError, ServiceReader
from .util import now_iso

APP_VERSION = '2.0.0-phase1'


class App:
    def __init__(self, config: Config, mx=None):
        self.config = config
        self.db = Database(config.db_path)
        self.db.init_schema()
        self.mx = mx or MxClient(config)
        self.service = ServiceReader(self.mx, config.mx_service_user, config.mx_service_password)
        self.auth = Auth(self)
        self.router = Router()
        self._routes()

    def _routes(self):
        r = self.router
        auth = self.auth

        r.add('POST', '/api/auth/login', auth=False)(auth.login)
        r.add('POST', '/api/auth/logout')(auth.logout)
        r.add('GET', '/api/auth/me')(auth.me)

        @r.add('GET', '/api/health', auth=False)
        def health(req):
            ver = req.conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
            return {'status': 'ok', 'version': APP_VERSION, 'schema_version': ver, 'time': now_iso()}

        @r.add('GET', '/api/bootstrap')
        def bootstrap(req):
            s = req.session
            return {
                'user': {'account': s['account'], 'display_name': s['display_name'] or s['account'],
                         'is_admin': s['is_admin']},
                'csrf_token': s['csrf_token'],
                'settings': {'serverUrl': self.config.mx_base_url, 'reposId': self.config.mx_repos_id,
                             'rootPath': self.config.root_path},
                'structure_version': structure.VERSION,
                'projects': [],          # 阶段 2 填充
                'capabilities': {},      # 阶段 2 填充
                'app_version': APP_VERSION,
            }

        @r.add('GET', '/api/fs/health', admin=True)
        def fs_health(req):
            """管理员诊断：服务账号能否登录 MxsDoc 并列出根目录。"""
            out = {'mx_base_url': self.config.mx_base_url, 'root_path': self.config.root_path,
                   'service_account': self.config.mx_service_user or None,
                   'service_configured': self.service.configured}
            du = shutil.disk_usage(os.path.dirname(os.path.abspath(self.config.db_path)))
            out['disk_free_gb'] = round(du.free / 1024 ** 3, 1)
            if not self.service.configured:
                out.update(ok=False, error='未配置只读服务账号')
                return out
            t0 = time.time()
            try:
                items = self.service.list_dir(self.config.root_path)
                out.update(ok=True, latency_ms=int((time.time() - t0) * 1000),
                           project_dirs=sorted(x.get('name', '') for x in items if x.get('type') == 2))
            except MxError as e:
                out.update(ok=False, error=e.message, error_kind=e.kind, latency_ms=int((time.time() - t0) * 1000))
            return out

    def make_server(self, host=None, port=None):
        return Server((host or self.config.listen_host, self.config.listen_port if port is None else port),
                      make_handler(self))
