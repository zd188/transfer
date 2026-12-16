"""应用装配与路由（阶段 1：认证、健康检查；阶段 2：项目 / 中心 / 角色 / 管理员 / 权限）。"""
import os
import shutil
import time

from . import structure
from .auth import Auth
from .authz import PERMISSION_KEYS, PERMISSION_LABELS, ROLES, compute_access, default_permissions
from .config import Config
from .db import Database, SCHEMA_VERSION
from .http import Router, Server, make_handler, not_found
from .filecache import FileCache
from .files import Files
from .projects import Projects, get_project, list_sites
from .roles import Roles
from .state import State
from .mxsdoc import MxClient, MxError, ServiceReader
from .util import now_iso

APP_VERSION = '2.0.0-phase3+20261216'


class App:
    def __init__(self, config: Config, mx=None):
        self.config = config
        self.db = Database(config.db_path)
        self.db.init_schema(config.backup_dir)
        self.mx = mx or MxClient(config)
        self.service = ServiceReader(self.mx, config.mx_service_user, config.mx_service_password)
        self.filecache = FileCache(config.file_cache_dir, config.file_cache_mb)
        self.auth = Auth(self)
        self.projects = Projects(self)
        self.roles = Roles(self)
        self.files = Files(self)
        self.state = State(self)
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
            acc = self.access(req)
            conn = req.conn
            projects = self._visible_projects(conn, acc)
            revs = {row['project_id']: row['revision'] for row in conn.execute(
                "SELECT project_id, revision FROM project_revisions")}
            seq = conn.execute("SELECT COALESCE(MAX(seq),0) FROM change_log").fetchone()[0]
            return {
                'user': {'account': s['account'], 'display_name': s['display_name'] or s['account'],
                         'is_admin': s['is_admin']},
                'csrf_token': s['csrf_token'],
                'settings': {'serverUrl': self.config.mx_base_url, 'reposId': self.config.mx_repos_id,
                             'rootPath': self.config.root_path},
                'structure_version': structure.VERSION,
                'nav_role': acc.nav_role,
                'has_any_role': acc.has_any_role or acc.is_admin,
                'projects': projects,
                'capabilities': {p['id']: {'full': p['full'], 'perms': p['perms'],
                                           'sites': [x['id'] for x in p['sites']]} for p in projects},
                'permission_keys': [{'key': k, 'label': PERMISSION_LABELS[k]} for k in PERMISSION_KEYS],
                'roles': ROLES,
                'default_permissions': {x: default_permissions(x) for x in ROLES},
                'revisions': {k: v for k, v in revs.items() if k == '_global' or k in acc.projects},
                'change_seq': seq,
                'last_discover_at': self.projects.last_discover_at(conn),
                'app_version': APP_VERSION,
            }

        # ---------- 项目 / 中心 ----------
        @r.add('GET', '/api/projects')
        def projects_list(req):
            acc = self.access(req)
            if req.q('all') == '1' and acc.is_admin:
                last = self.projects.last_discover_at(req.conn)
                out = []
                for row in req.conn.execute("SELECT id FROM projects ORDER BY status='active' DESC, code"):
                    p = get_project(req.conn, row['id'])
                    p['remote_missing'] = bool(last and (not p['remote_seen_at'] or p['remote_seen_at'] < last))
                    p['sites'] = list_sites(req.conn, p['id'], include_archived=True)
                    for x in p['sites']:
                        x['remote_missing'] = bool(last and (not x['remote_seen_at'] or x['remote_seen_at'] < last))
                    out.append(p)
                return out
            return self._visible_projects(req.conn, acc)

        P = self.projects
        r.add('POST', '/api/projects', admin=True)(P.create_project)
        r.add('PATCH', '/api/projects/{pid}', admin=True)(P.update_project)
        r.add('POST', '/api/projects/{pid}/init-dirs', admin=True)(P.init_project_dirs)
        r.add('POST', '/api/projects/{pid}/sites', admin=True)(P.create_site)
        r.add('PATCH', '/api/projects/{pid}/sites/{sid}', admin=True)(P.update_site)
        r.add('POST', '/api/projects/{pid}/sites/{sid}/init-dirs', admin=True)(P.init_site_dirs)

        @r.add('POST', '/api/projects/discover', admin=True)
        def discover(req):
            return P.discover(req.session['account'])

        @r.add('GET', '/api/projects/{pid}/sites')
        def sites_list(req):
            acc = self.access(req)
            pid = req.params['pid']
            acc.require_project(pid)
            return [x for x in list_sites(req.conn, pid) if acc.can_view_site(pid, x['id'])]

        @r.add('GET', '/api/projects/{pid}/people')
        def people(req):
            acc = self.access(req)
            pid = req.params['pid']
            acc.require_project(pid)
            return self.roles.people(req.conn, pid)

        @r.add('GET', '/api/me/access')
        def my_access(req):
            """调试 / 验收用：当前账号在各项目的权限。"""
            acc = self.access(req)
            return {'account': acc.account, 'is_admin': acc.is_admin, 'nav_role': acc.nav_role,
                    'projects': {pid: {'full': pa.full, 'sites': sorted(pa.sites),
                                       'perms': [k for k in PERMISSION_KEYS if k in pa.perms]}
                                 for pid, pa in acc.projects.items()}}

        # ---------- 角色 / 管理员（仅管理员） ----------
        R = self.roles
        r.add('GET', '/api/admin/trial-roles', admin=True)(R.list_trial)
        r.add('POST', '/api/admin/trial-roles', admin=True)(R.create_trial)
        r.add('POST', '/api/admin/trial-roles/import', admin=True)(R.import_trial)
        r.add('PATCH', '/api/admin/trial-roles/{rid}', admin=True)(R.update_trial)
        r.add('DELETE', '/api/admin/trial-roles/{rid}', admin=True)(R.delete_trial)
        r.add('GET', '/api/admin/site-roles', admin=True)(R.list_site)
        r.add('POST', '/api/admin/site-roles', admin=True)(R.create_site_role)
        r.add('POST', '/api/admin/site-roles/import', admin=True)(R.import_site)
        r.add('DELETE', '/api/admin/site-roles/{rid}', admin=True)(R.delete_site_role)
        r.add('GET', '/api/admin/admins', admin=True)(R.get_admins)
        r.add('PUT', '/api/admin/admins', admin=True)(R.put_admins)

        # ---------- 文件（阶段 3） ----------
        F = self.files
        r.add('GET', '/api/fs/list')(F.list)
        r.add('GET', '/api/fs/tree')(F.tree)
        r.add('GET', '/api/fs/info')(F.info)
        r.add('GET', '/api/fs/download')(F.download)
        r.add('POST', '/api/fs/upload')(F.upload)
        r.add('POST', '/api/fs/delete')(F.delete)
        r.add('POST', '/api/fs/rename')(F.rename)
        r.add('POST', '/api/fs/mkdir', admin=True)(F.mkdir)
        r.add('POST', '/api/fs/batch-rename', admin=True)(F.batch_rename)
        r.add('POST', '/api/fs/batch-archive', admin=True)(F.batch_archive)
        r.add('POST', '/api/fs/meta')(F.save_meta)

        # ---------- v1.27 共享状态兼容接口（过渡期） ----------
        S = self.state
        r.add('GET', '/api/state')(S.get)
        r.add('POST', '/api/state/seed')(S.seed)
        r.add('PUT', '/api/state/{key}')(S.put)
        r.add('DELETE', '/api/state/{key}')(S.delete)

        @r.add('GET', '/api/admin/users', admin=True)
        def users(req):
            return [dict(x) for x in req.conn.execute(
                "SELECT account, display_name, is_admin, status, last_login_at FROM users ORDER BY account")]

        @r.add('GET', '/api/fs/health', admin=True)
        def fs_health(req):
            """管理员诊断：服务账号能否登录 MxsDoc 并列出根目录。"""
            out = {'mx_base_url': self.config.mx_base_url, 'root_path': self.config.root_path,
                   'service_account': self.config.mx_service_user or None,
                   'service_configured': self.service.configured}
            du = shutil.disk_usage(os.path.dirname(os.path.abspath(self.config.db_path)))
            out['disk_free_gb'] = round(du.free / 1024 ** 3, 1)
            out['file_cache'] = self.filecache.info()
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

    # ---------- 权限 ----------
    def access(self, req):
        if getattr(req, '_access', None) is None:
            req._access = compute_access(req.conn, req.session['account'], req.session['is_admin'],
                                         self.config.legacy_open_access)
        return req._access

    def _visible_projects(self, conn, acc):
        out = []
        for row in conn.execute("SELECT id FROM projects WHERE status='active' ORDER BY code"):
            pid = row['id']
            if not acc.can_view_project(pid):
                continue
            p = get_project(conn, pid)
            pa = acc.projects[pid]
            p['full'] = pa.full
            p['perms'] = [k for k in PERMISSION_KEYS if k in pa.perms]
            p['sites'] = [x for x in list_sites(conn, pid) if pa.full or x['id'] in pa.sites]
            out.append(p)
        return out

    def start_background(self):
        self.projects.start_background()

    def make_server(self, host=None, port=None):
        return Server((host or self.config.listen_host, self.config.listen_port if port is None else port),
                      make_handler(self))
