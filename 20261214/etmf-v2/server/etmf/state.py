"""v1.27 共享状态接口的兼容实现（/api/state），只在阶段 3–4 过渡期使用。

v1.27 页面把所有共享数据放在 localStorage 里，通过 /api/state 同步。新服务按 key 分三类处理：

1. 由正式表生成、只读：项目、中心、角色、管理员、文件元数据（etmf_remark_*）、文件变动通知（etmf_remark_fs:*）。
   内容按当前账号的权限过滤；页面写这些 key 会被忽略（真正的修改走 /api/fs/*、/api/admin/*）。
2. 暂存在 compat_state 表：缺失占位、删除申请、合规预设、审计列表。阶段 4 迁到正式表后删除。
3. 其他 key：不接收。

GET 支持 X-If-Rev：数据没变时返回 204，避免每 5 秒传一遍全部数据。
"""
import json

from .fsmap import classify, require_view
from .http import ApiError, Response, forbidden
from .util import dumps, now_iso

COMPAT_PREFIXES = ('etmf_compliance_presets_v1', 'etmf_delete_requests_v1', 'etmf_placeholder_v1:',
                   'etmf_closed_placeholder_v1:', 'etmf_audit')
SYNTH_PREFIXES = ('etmf_projects', 'etmf_site_rows', 'etmf_roles_trial', 'etmf_roles_site', 'etmf_admins',
                  'etmf_admin', 'etmf_remark_')
# 只通知真正的文件操作；扫描时顺带登记新发现的文件（sync）不通知，否则每个人打开目录都会让所有页面重扫一遍
FS_KINDS = ('upload', 'replace', 'delete', 'rename')
MAX_VALUE = 2 * 1024 * 1024


def is_compat(key):
    return any(key == p or key.startswith(p) for p in COMPAT_PREFIXES) and not key.startswith('etmf_audit_')


def placeholder_path(key):
    for p in ('etmf_placeholder_v1:', 'etmf_closed_placeholder_v1:'):
        if key.startswith(p):
            return key[len(p):]
    return None


class State:
    def __init__(self, app):
        self.app = app

    def _rev(self, conn):
        return str(conn.execute("SELECT COALESCE(MAX(seq),0) FROM change_log").fetchone()[0])

    def get(self, req):
        conn = req.conn
        rev = self._rev(conn) + ':' + req.session['account']
        if req.headers.get('X-If-Rev') == rev:
            return Response(status=204, raw=b'', headers=[('X-State-Rev', rev)])
        acc = self.app.access(req)
        items = self._synth(conn, acc) + self.app.files.remark_items(conn, acc) + self._fs_events(conn, acc)
        for r in conn.execute("SELECT key, value, updated_at FROM compat_state"):
            if self._compat_visible(conn, acc, r['key']):
                items.append({'key': r['key'], 'value': r['value'], 'updatedAt': r['updated_at']})
        return Response({'items': items, 'rev': rev}, headers=[('X-State-Rev', rev)])

    # ---- 由正式表生成 ----
    def _synth(self, conn, acc):
        now = now_iso()
        projects, rows = [], []
        visible_sites = {}
        for p in conn.execute("SELECT * FROM projects WHERE status='active' ORDER BY code"):
            if not acc.can_view_project(p['id']):
                continue
            sites = []
            for s in conn.execute("SELECT * FROM sites WHERE project_id=? AND status='active' ORDER BY sort_no, dir_name",
                                  (p['id'],)):
                if not acc.can_view_site(p['id'], s['id']):
                    continue
                visible_sites[s['id']] = s
                cra = [r['account'] for r in conn.execute(
                    "SELECT account FROM site_roles WHERE site_id=? AND status='active' ORDER BY account", (s['id'],))]
                # 与 v1.27 一致：中心只有 id / name（文件夹名）/ cra；带 code 会让仪表盘显示成「site01 · site01-医院」
                sites.append({'id': s['id'], 'name': s['dir_name'], 'cra': '、'.join(cra)})
                rows.append({'projId': p['id'], 'code': s['code'], 'name': s['name'], 'rawName': s['dir_name'],
                             'cra': '、'.join(cra)})
            projects.append({'id': p['id'], 'code': p['code'], 'name': p['dir_name'], 'pname': p['pname'],
                             'desc': p['description'], 'remote': True, 'hasTrial': bool(p['has_trial']),
                             'hasSiteFolder': bool(p['has_site_folder']), 'sites': sites})
        trial = []
        for r in conn.execute("SELECT * FROM trial_roles WHERE status='active' ORDER BY account, created_at"):
            pids = [x['project_id'] for x in conn.execute(
                "SELECT project_id FROM trial_role_projects WHERE role_id=?", (r['id'],)) if acc.can_view_project(x['project_id'])]
            if not pids:
                continue
            trial.append({'id': r['id'], 'account': r['account'], 'name': r['display_name'], 'projIds': pids,
                          'role': r['role'], 'permissions': json.loads(r['permissions'])})
        site = [{'id': r['id'], 'account': r['account'], 'projId': r['project_id'],
                 'siteName': visible_sites[r['site_id']]['dir_name'], 'role': 'CRA'}
                for r in conn.execute("SELECT * FROM site_roles WHERE status='active' ORDER BY account")
                if r['site_id'] in visible_sites]
        admins = list(self.app.config.admin_users) + [
            r['account'] for r in conn.execute("SELECT account FROM users WHERE is_admin=1 ORDER BY account")
            if r['account'] not in self.app.config.admin_users]
        out = [('etmf_projects', projects), ('etmf_site_rows', rows), ('etmf_roles_trial', trial),
               ('etmf_roles_site', site), ('etmf_admins', admins)]
        items = [{'key': k, 'value': dumps(v), 'updatedAt': now} for k, v in out]
        items.append({'key': 'etmf_admin', 'value': admins[0] if admins else '', 'updatedAt': now})
        return items

    def _fs_events(self, conn, acc):
        out = []
        q = ','.join('?' * len(FS_KINDS))
        for r in conn.execute(
                "SELECT c.* FROM change_log c JOIN (SELECT project_id, MAX(seq) AS seq FROM change_log "
                "WHERE kind IN (%s) AND project_id<>'_global' GROUP BY project_id) m ON m.seq=c.seq" % q, FS_KINDS):
            if not acc.can_view_project(r['project_id']):
                continue
            paths = json.loads(r['dir_paths'] or '[]')
            ev = {'projId': r['project_id'], 'path': paths[0] if paths else '', 'action': r['kind'], 'name': '',
                  'at': r['at'], 'by': r['account'] or '', 'seq': r['seq']}
            out.append({'key': 'etmf_remark_fs:' + r['project_id'], 'value': dumps(ev), 'updatedAt': r['at']})
        return out

    # ---- 过渡期暂存 ----
    def _compat_visible(self, conn, acc, key):
        p = placeholder_path(key)
        if p is None:
            return True
        loc = classify(conn, self.app.config.root_path, p)
        try:
            require_view(acc, loc)
        except ApiError:
            return False
        if loc.kind == 'trial' and not acc.is_full(loc.project_id):
            return False
        return True

    def _check_write(self, req, key):
        acc = self.app.access(req)
        if not (acc.is_admin or acc.has_any_role):
            raise forbidden('当前账号没有任何项目角色')
        if not self._compat_visible(req.conn, acc, key):
            raise forbidden('当前账号没有该目录的权限')

    def put(self, req):
        key = req.params['key']
        body = req.json()
        if not is_compat(key):
            return Response({'ok': True, 'ignored': True, 'updatedAt': now_iso()})
        self._check_write(req, key)
        value = body.get('value')
        if not isinstance(value, str):
            value = '' if value is None else str(value)
        if len(value.encode('utf-8')) > MAX_VALUE:
            raise ApiError(413, 'too_large', '数据过大')
        now = now_iso()
        with self.app.db.write(req.conn, req.session['account']) as tx:
            cur = tx.execute("SELECT value FROM compat_state WHERE key=?", (key,)).fetchone()
            if cur is None or cur['value'] != value:
                tx.execute("INSERT INTO compat_state(key, value, updated_at, updated_by) VALUES(?,?,?,?) "
                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, "
                           "updated_by=excluded.updated_by", (key, value, now, req.session['account']))
                tx.bump(None, ['compat'], 'compat_state', entity_type='state', entity_id=key)
        return Response({'ok': True, 'updatedAt': now})

    def delete(self, req):
        key = req.params['key']
        if not is_compat(key):
            return Response({'ok': True, 'ignored': True})
        self._check_write(req, key)
        with self.app.db.write(req.conn, req.session['account']) as tx:
            if tx.execute("DELETE FROM compat_state WHERE key=?", (key,)).rowcount:
                tx.bump(None, ['compat'], 'compat_state', entity_type='state', entity_id=key)
        return Response({'ok': True})

    def seed(self, req):
        # v1.27 在服务器为空时会把本机数据推上来；新系统以服务端为准，一律忽略
        return Response({'ok': True, 'ignored': True})
