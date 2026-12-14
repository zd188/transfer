"""项目 / 中心：从 MxsDoc 自动发现（决定 D10）、管理员维护、在 MxsDoc 建标准目录。"""
import re
import threading
import time
import traceback

from . import mxtree, structure
from .common import cas_update, expected_version, new_id, text
from .http import ApiError, bad_request, not_found
from .mxsdoc import MxError
from .paths import clean_quote, site_identity_key, site_match_key, site_num, strip_site_prefix
from .util import now_iso

INVALID_DIR_CHARS = re.compile(r'[\\/:*?"<>|]')


def site_code_of(dir_name):
    """centerCodeOf：site01-xxx → site01；没有编号返回空串。"""
    m = re.search(r'site[\s]*[-_]?[\s]*([0-9]+)', dir_name or '', re.IGNORECASE)
    return 'site' + m.group(1) if m else ''


def site_name_of(dir_name):
    """centerNameOnly"""
    raw = strip_site_prefix(dir_name)
    t = re.sub(r'^site\s*[-_]?\s*[0-9]+\s*[-–—_:：\)）\s]*', '', raw, flags=re.IGNORECASE).strip()
    return t or raw


def check_dir_name(name, label):
    name = clean_quote(name)
    if not name:
        raise bad_request('请填写%s' % label)
    if INVALID_DIR_CHARS.search(name) or name in ('.', '..'):
        raise bad_request('%s不能包含 \\ / : * ? " < > | 这些字符' % label)
    if len(name) > 120:
        raise bad_request('%s太长' % label)
    return name


def project_row(r):
    return {'id': r['id'], 'code': r['code'], 'dir_name': r['dir_name'], 'pname': r['pname'],
            'description': r['description'], 'has_trial': bool(r['has_trial']),
            'has_site_folder': bool(r['has_site_folder']), 'remote_seen_at': r['remote_seen_at'],
            'status': r['status'], 'row_version': r['row_version'], 'updated_at': r['updated_at'],
            'updated_by': r['updated_by']}


def site_row(r):
    return {'id': r['id'], 'project_id': r['project_id'], 'dir_name': r['dir_name'], 'code': r['code'],
            'name': r['name'], 'sort_no': r['sort_no'], 'match_key': r['match_key'],
            'remote_seen_at': r['remote_seen_at'], 'status': r['status'], 'row_version': r['row_version'],
            'updated_at': r['updated_at'], 'updated_by': r['updated_by']}


def get_project(conn, pid):
    r = conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    return project_row(r) if r else None


def get_site(conn, sid):
    r = conn.execute("SELECT * FROM sites WHERE id=?", (sid,)).fetchone()
    return site_row(r) if r else None


def list_sites(conn, pid, include_archived=False):
    sql = "SELECT * FROM sites WHERE project_id=?" + ("" if include_archived else " AND status='active'")
    rows = [site_row(r) for r in conn.execute(sql, (pid,))]
    rows.sort(key=lambda s: (s['status'] != 'active', s['sort_no'], s['dir_name']))
    return rows


def insert_site(tx, pid, dir_name, seen_at=None):
    now = now_iso()
    sid = new_id('site')
    tx.execute(
        "INSERT INTO sites(id, project_id, dir_name, code, name, match_key, identity_key, sort_no, remote_seen_at, "
        "created_at, created_by, updated_at, updated_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, pid, dir_name, site_code_of(dir_name), site_name_of(dir_name), site_match_key(dir_name),
         site_identity_key(dir_name), site_num(dir_name), seen_at, now, tx.account, now, tx.account))
    return sid


class Projects:
    def __init__(self, app):
        self.app = app
        self.cfg = app.config
        self._discover_lock = threading.Lock()
        self.last_discover = None        # 最近一次发现的结果摘要

    # ---------------- 自动发现 ----------------
    def _remote_snapshot(self):
        """只读服务账号列出根目录 + 每个项目的一层 + Site 文件夹。网络操作，不持有写锁。"""
        svc = self.app.service
        root = self.cfg.root_path
        snap = {}
        for x in svc.list_dir(root, fresh=True):
            if x.get('type') != 2 or not x.get('name'):
                continue
            name = x['name']
            proj_path = root.rstrip('/') + '/' + name
            entry = {'has_trial': False, 'has_site_folder': False, 'sites': [], 'error': None}
            try:
                names = {c.get('name') for c in svc.list_dir(proj_path, fresh=True) if c.get('type') == 2}
                entry['has_trial'] = structure.TRIAL_FOLDER in names
                entry['has_site_folder'] = structure.SITE_FOLDER in names
                if entry['has_site_folder']:
                    entry['sites'] = sorted(c['name'] for c in svc.list_dir(proj_path + '/' + structure.SITE_FOLDER, fresh=True)
                                            if c.get('type') == 2 and c.get('name'))
            except MxError as e:
                entry['error'] = e.message
            snap[name] = entry
        return snap

    def discover(self, account='system'):
        """把 MxsDoc 上的项目文件夹、中心文件夹同步进库：
        - 新文件夹 → 新建项目 / 中心；已有 → 更新 remote_seen_at 和标志位
        - 已归档的项目/中心不会被重新启用；MxsDoc 上消失的不删除（列表里标记“MxsDoc 上未找到”）
        """
        if not self.app.service.configured:
            raise ApiError(503, 'service_account_missing', '未配置只读服务账号，无法从 MxsDoc 发现项目')
        with self._discover_lock:
            t0 = time.time()
            try:
                snap = self._remote_snapshot()
            except MxError as e:
                raise ApiError(502, 'mx_unavailable', '读取 MxsDoc 根目录失败：' + e.message)
            seen = now_iso()
            report = {'projects_new': [], 'sites_new': [], 'errors': [], 'projects_total': len(snap)}
            with self.app.db.session() as conn, self.app.db.write(conn, account) as tx:
                for dir_name, e in snap.items():
                    row = tx.execute("SELECT * FROM projects WHERE dir_name=? ORDER BY status='active' DESC LIMIT 1",
                                     (dir_name,)).fetchone()
                    if row and row['status'] != 'active':
                        continue
                    if not row:
                        pid = new_id('proj')
                        tx.execute(
                            "INSERT INTO projects(id, code, dir_name, has_trial, has_site_folder, remote_seen_at, "
                            "created_at, created_by, updated_at, updated_by) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (pid, dir_name, dir_name, int(e['has_trial']), int(e['has_site_folder']), seen,
                             seen, account, seen, account))
                        report['projects_new'].append(dir_name)
                    else:
                        pid = row['id']
                        if e['error'] is None:
                            tx.execute("UPDATE projects SET remote_seen_at=?, has_trial=?, has_site_folder=? WHERE id=?",
                                       (seen, int(e['has_trial']), int(e['has_site_folder']), pid))
                        else:
                            tx.execute("UPDATE projects SET remote_seen_at=? WHERE id=?", (seen, pid))
                    if e['error']:
                        report['errors'].append('%s：%s' % (dir_name, e['error']))
                        continue
                    for sd in e['sites']:
                        srow = tx.execute("SELECT id, status FROM sites WHERE project_id=? AND dir_name=? "
                                          "ORDER BY status='active' DESC LIMIT 1", (pid, sd)).fetchone()
                        if srow:
                            if srow['status'] == 'active':
                                tx.execute("UPDATE sites SET remote_seen_at=? WHERE id=?", (seen, srow['id']))
                        else:
                            insert_site(tx, pid, sd, seen)
                            report['sites_new'].append('%s / %s' % (dir_name, sd))
                tx.execute("INSERT INTO app_settings(key, value, updated_at, updated_by) VALUES('last_discover_at',?,?,?) "
                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, "
                           "updated_by=excluded.updated_by", (seen, seen, account))
                if report['projects_new'] or report['sites_new']:
                    tx.bump(None, ['projects'], 'discover')
                    tx.audit('discover', '从 MxsDoc 发现新项目 %d 个、新中心 %d 个' % (
                        len(report['projects_new']), len(report['sites_new'])))
            report['at'] = seen
            report['ms'] = int((time.time() - t0) * 1000)
            self.last_discover = report
            return report

    def start_background(self):
        if self.cfg.discover_minutes <= 0 or not self.app.service.configured:
            return

        def loop():
            while True:
                try:
                    r = self.discover()
                    if r['projects_new'] or r['sites_new'] or r['errors']:
                        print('[discover] 新项目 %s 新中心 %s 错误 %s' % (r['projects_new'], r['sites_new'], r['errors']),
                              flush=True)
                except Exception as e:      # 网络问题不能让线程退出
                    print('[discover] 失败：%s' % getattr(e, 'message', e), flush=True)
                    if not isinstance(e, (ApiError, MxError)):
                        traceback.print_exc()
                time.sleep(self.cfg.discover_minutes * 60)

        threading.Thread(target=loop, name='discover', daemon=True).start()

    def last_discover_at(self, conn):
        r = conn.execute("SELECT value FROM app_settings WHERE key='last_discover_at'").fetchone()
        return r['value'] if r else None

    # ---------------- 管理员维护 ----------------
    def _admin_auth_code(self, req):
        return req.session['mx_auth_code']

    def _init_dirs_call(self, fn, *args):
        try:
            return fn(*args)
        except MxError as e:
            if e.kind == 'auth_code':
                raise ApiError(401, 'mx_reauth', 'MxsDoc 登录已过期，请重新登录 eTMF 后再试')
            raise ApiError(502, 'mx_unavailable', '在 MxsDoc 建目录失败：' + e.message)
        finally:
            # 新建了目录：作废目录缓存，列表和“发现”马上能看到
            self.app.service.invalidate(self.app.config.root_path, recursive=True)

    def create_project(self, req):
        b = req.json()
        dir_name = check_dir_name(b.get('code'), '项目编号')
        pname = text(b, 'pname', 200, label='试验简称')
        desc = text(b, 'description', 2000, label='项目描述')
        conn = req.conn
        if conn.execute("SELECT 1 FROM projects WHERE status='active' AND (code=? OR dir_name=?)",
                        (dir_name, dir_name)).fetchone():
            raise ApiError(409, 'duplicate', '项目编号 %s 已存在' % dir_name)
        dirs = None
        if b.get('init_dirs', True):
            dirs = self._init_dirs_call(mxtree.init_project, self.app.mx, self._admin_auth_code(req),
                                        self.cfg.root_path, dir_name, [])
        now = now_iso()
        acc = req.session['account']
        with self.app.db.write(conn, acc) as tx:
            pid = new_id('proj')
            tx.execute("INSERT INTO projects(id, code, dir_name, pname, description, has_trial, has_site_folder, "
                       "remote_seen_at, created_at, created_by, updated_at, updated_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (pid, dir_name, dir_name, pname, desc, int(bool(dirs)), int(bool(dirs)),
                        now if dirs else None, now, acc, now, acc))
            tx.bump(None, ['projects'], 'project_create', entity_type='project', entity_id=pid)
            tx.audit('project_create', '新建项目 %s' % dir_name, project_id=pid, target_type='project',
                     target_id=pid, ip=req.client_ip)
        return {'project': get_project(conn, pid), 'init_dirs': dirs}

    def update_project(self, req):
        pid = req.params['pid']
        b = req.json()
        ver = expected_version(b)
        sets = {}
        if 'pname' in b:
            sets['pname'] = text(b, 'pname', 200, label='试验简称')
        if 'description' in b:
            sets['description'] = text(b, 'description', 2000, label='项目描述')
        if 'status' in b:
            if b['status'] not in ('active', 'archived'):
                raise bad_request('status 只能是 active 或 archived')
            sets['status'] = b['status']
        if not sets:
            raise bad_request('没有要修改的内容')
        conn = req.conn
        cur = get_project(conn, pid)
        if not cur:
            raise not_found('项目不存在')
        if sets.get('status') == 'active' and cur['status'] != 'active' and conn.execute(
                "SELECT 1 FROM projects WHERE status='active' AND dir_name=? AND id<>?", (cur['dir_name'], pid)).fetchone():
            raise ApiError(409, 'duplicate', '已有同名的有效项目，不能恢复')
        with self.app.db.write(conn, req.session['account']) as tx:
            cas_update(tx, 'projects', pid, ver, sets, lambda i: get_project(conn, i))
            tx.bump(None, ['projects'], 'project_update', entity_type='project', entity_id=pid)
            tx.bump(pid, ['projects'], 'project_update', entity_type='project', entity_id=pid)
            what = {'archived': '归档项目', 'active': '恢复项目'}.get(sets.get('status'), '修改项目信息')
            tx.audit('project_update', '%s %s' % (what, cur['code']), project_id=pid, target_type='project',
                     target_id=pid, ip=req.client_ip)
        return get_project(conn, pid)

    def init_project_dirs(self, req):
        pid = req.params['pid']
        conn = req.conn
        p = get_project(conn, pid)
        if not p or p['status'] != 'active':
            raise not_found('项目不存在')
        sites = [s['dir_name'] for s in list_sites(conn, pid)]
        res = self._init_dirs_call(mxtree.init_project, self.app.mx, self._admin_auth_code(req),
                                   self.cfg.root_path, p['dir_name'], sites)
        with self.app.db.write(conn, req.session['account']) as tx:
            tx.execute("UPDATE projects SET has_trial=1, has_site_folder=1, remote_seen_at=? WHERE id=?",
                       (now_iso(), pid))
            tx.audit('init_dirs', '项目 %s 建标准目录：新建 %d，已存在 %d，失败 %d' % (
                p['code'], res['created'], res['exist'], len(res['errors'])), project_id=pid, ip=req.client_ip)
        return res

    def create_site(self, req):
        pid = req.params['pid']
        b = req.json()
        conn = req.conn
        p = get_project(conn, pid)
        if not p or p['status'] != 'active':
            raise not_found('项目不存在')
        dir_name = check_dir_name(b.get('dir_name'), '中心文件夹名')
        key = site_match_key(dir_name)
        for s in list_sites(conn, pid):
            if s['dir_name'] == dir_name or s['match_key'] == key:
                raise ApiError(409, 'duplicate', '该项目下已有中心 %s' % s['dir_name'])
        dirs = None
        if b.get('init_dirs', True):
            dirs = self._init_dirs_call(mxtree.init_site, self.app.mx, self._admin_auth_code(req),
                                        self.cfg.root_path, p['dir_name'], dir_name)
        with self.app.db.write(conn, req.session['account']) as tx:
            sid = insert_site(tx, pid, dir_name, now_iso() if dirs else None)
            tx.bump(pid, ['sites'], 'site_create', entity_type='site', entity_id=sid)
            tx.bump(None, ['projects'], 'site_create', entity_type='site', entity_id=sid)
            tx.audit('site_create', '项目 %s 新建中心 %s' % (p['code'], dir_name), project_id=pid,
                     target_type='site', target_id=sid, ip=req.client_ip)
        return {'site': get_site(conn, sid), 'init_dirs': dirs}

    def update_site(self, req):
        pid, sid = req.params['pid'], req.params['sid']
        b = req.json()
        ver = expected_version(b)
        conn = req.conn
        cur = get_site(conn, sid)
        if not cur or cur['project_id'] != pid:
            raise not_found('中心不存在')
        sets = {}
        if 'code' in b:
            sets['code'] = text(b, 'code', 50, label='中心编号')
        if 'name' in b:
            sets['name'] = text(b, 'name', 200, label='中心名称')
        if 'status' in b:
            if b['status'] not in ('active', 'archived'):
                raise bad_request('status 只能是 active 或 archived')
            sets['status'] = b['status']
        if not sets:
            raise bad_request('没有要修改的内容')
        with self.app.db.write(conn, req.session['account']) as tx:
            cas_update(tx, 'sites', sid, ver, sets, lambda i: get_site(conn, i))
            tx.bump(pid, ['sites'], 'site_update', entity_type='site', entity_id=sid)
            tx.bump(None, ['projects'], 'site_update', entity_type='site', entity_id=sid)
            what = {'archived': '归档中心', 'active': '恢复中心'}.get(sets.get('status'), '修改中心信息')
            tx.audit('site_update', '%s %s' % (what, cur['dir_name']), project_id=pid, target_type='site',
                     target_id=sid, ip=req.client_ip)
        return get_site(conn, sid)

    def init_site_dirs(self, req):
        pid, sid = req.params['pid'], req.params['sid']
        conn = req.conn
        p, s = get_project(conn, pid), get_site(conn, sid)
        if not p or not s or s['project_id'] != pid or s['status'] != 'active':
            raise not_found('中心不存在')
        res = self._init_dirs_call(mxtree.init_site, self.app.mx, self._admin_auth_code(req),
                                   self.cfg.root_path, p['dir_name'], s['dir_name'])
        with self.app.db.write(conn, req.session['account']) as tx:
            tx.execute("UPDATE sites SET remote_seen_at=? WHERE id=?", (now_iso(), sid))
            tx.audit('init_dirs', '中心 %s 建标准目录：新建 %d，已存在 %d，失败 %d' % (
                s['dir_name'], res['created'], res['exist'], len(res['errors'])), project_id=pid, ip=req.client_ip)
        return res
