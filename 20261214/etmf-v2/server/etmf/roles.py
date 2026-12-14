"""角色与管理员（写操作仅管理员）：项目层角色、中心 CRA、管理员名单、批量导入、项目人员。"""
import json
import re

from .authz import ROLES, parse_permissions
from .common import cas_update, conflict, expected_version, new_id, text
from .http import ApiError, bad_request, not_found
from .paths import clean_quote, site_match_key
from .util import dumps, now_iso

ACCOUNT_RX = re.compile(r'^[^\s,，;；]{1,200}$')


def norm_account(v, label='账号'):
    a = clean_quote(v if isinstance(v, str) else '').lower()
    if not a:
        raise ValueError('%s为空' % label)
    if not ACCOUNT_RX.match(a):
        raise ValueError('%s「%s」格式不正确' % (label, a))
    return a


def split_list(v):
    if isinstance(v, list):
        return [clean_quote(str(x)) for x in v if clean_quote(str(x))]
    return [x for x in (clean_quote(t) for t in re.split(r'[,，、;；\n]+', str(v or ''))) if x]


class Roles:
    def __init__(self, app):
        self.app = app
        self.cfg = app.config

    # ================= 项目层角色 =================
    def _trial(self, conn, rid):
        r = conn.execute("SELECT * FROM trial_roles WHERE id=?", (rid,)).fetchone()
        if not r:
            return None
        pids = [x['project_id'] for x in conn.execute(
            "SELECT trp.project_id FROM trial_role_projects trp JOIN projects p ON p.id=trp.project_id "
            "WHERE trp.role_id=? ORDER BY p.code", (rid,))]
        return {'id': r['id'], 'account': r['account'], 'display_name': r['display_name'], 'role': r['role'],
                'permissions': json.loads(r['permissions']), 'project_ids': pids, 'status': r['status'],
                'row_version': r['row_version'], 'updated_at': r['updated_at'], 'updated_by': r['updated_by']}

    def list_trial(self, req):
        conn = req.conn
        ids = [r['id'] for r in conn.execute(
            "SELECT id FROM trial_roles WHERE status='active' ORDER BY account, role, created_at")]
        return [self._trial(conn, i) for i in ids]

    def _validate_trial(self, conn, b, partial=False):
        out = {}
        try:
            if not partial or 'account' in b:
                out['account'] = norm_account(b.get('account'))
            if not partial or 'role' in b:
                role = str(b.get('role') or '').strip().upper()
                if role not in ROLES:
                    raise ValueError('角色必须是 %s 之一' % '/'.join(ROLES))
                out['role'] = role
            if not partial or 'permissions' in b:
                out['permissions'] = parse_permissions(b.get('permissions'), out.get('role') or b.get('_role'))
        except ValueError as e:
            raise bad_request(str(e))
        if not partial or 'display_name' in b:
            out['display_name'] = text(b, 'display_name', 100, label='姓名')
        if not partial or 'project_ids' in b:
            pids = b.get('project_ids')
            if not isinstance(pids, list) or not pids:
                raise bad_request('请至少选择一个项目')
            pids = list(dict.fromkeys(str(x) for x in pids))
            for pid in pids:
                if not conn.execute("SELECT 1 FROM projects WHERE id=? AND status='active'", (pid,)).fetchone():
                    raise bad_request('项目不存在或已归档：%s' % pid)
            out['project_ids'] = pids
        return out

    def _set_projects(self, tx, rid, pids):
        tx.execute("DELETE FROM trial_role_projects WHERE role_id=?", (rid,))
        for pid in pids:
            tx.execute("INSERT INTO trial_role_projects(role_id, project_id) VALUES(?,?)", (rid, pid))

    def _drop_orphan_site_roles(self, tx, account, pids):
        """账号在这些项目里不再是 CRA 时，一并取消他在这些项目的中心分配（否则会按“只有中心角色”继续看到中心）。"""
        dropped = []
        for pid in set(pids):
            still = tx.execute(
                "SELECT 1 FROM trial_roles tr JOIN trial_role_projects trp ON trp.role_id=tr.id "
                "WHERE tr.account=? AND tr.role='CRA' AND tr.status='active' AND trp.project_id=?",
                (account, pid)).fetchone()
            if still:
                continue
            for r in tx.execute("SELECT sr.id, s.dir_name FROM site_roles sr JOIN sites s ON s.id=sr.site_id "
                                "WHERE sr.account=? AND sr.project_id=? AND sr.status='active'", (account, pid)).fetchall():
                tx.execute("UPDATE site_roles SET status='deleted', row_version=row_version+1, updated_at=?, "
                           "updated_by=? WHERE id=?", (now_iso(), tx.account, r['id']))
                dropped.append(r['dir_name'])
        if dropped:
            tx.audit('site_role_delete', '%s 不再是 CRA，同时取消中心分配：%s' % (account, '、'.join(dropped)),
                     target_type='site_role')
        return dropped

    def _bump_roles(self, tx, pids, kind, rid):
        tx.bump(None, ['roles'], kind, entity_type='role', entity_id=rid)
        for pid in sorted(set(pids)):
            tx.bump(pid, ['roles'], kind, entity_type='role', entity_id=rid)

    def create_trial(self, req):
        conn = req.conn
        v = self._validate_trial(conn, req.json())
        now, acc = now_iso(), req.session['account']
        with self.app.db.write(conn, acc) as tx:
            rid = self._insert_trial(tx, v, now)
            self._bump_roles(tx, v['project_ids'], 'role_create', rid)
            tx.audit('role_create', '新增项目层角色 %s %s' % (v['account'], v['role']), target_type='trial_role',
                     target_id=rid, ip=req.client_ip)
        return self._trial(conn, rid)

    def _insert_trial(self, tx, v, now):
        rid = new_id('tr')
        tx.execute("INSERT INTO trial_roles(id, account, display_name, role, permissions, created_at, created_by, "
                   "updated_at, updated_by) VALUES(?,?,?,?,?,?,?,?,?)",
                   (rid, v['account'], v['display_name'], v['role'], dumps(v['permissions']), now, tx.account,
                    now, tx.account))
        self._set_projects(tx, rid, v['project_ids'])
        return rid

    def update_trial(self, req):
        conn, rid = req.conn, req.params['rid']
        b = req.json()
        ver = expected_version(b)
        cur = self._trial(conn, rid)
        if not cur or cur['status'] != 'active':
            raise not_found('角色不存在')
        if 'permissions' in b and 'role' not in b:
            b['_role'] = cur['role']
        v = self._validate_trial(conn, b, partial=True)
        if 'role' in v and 'permissions' not in v and v['role'] != cur['role'] and not b.get('keep_permissions'):
            from .authz import default_permissions
            v['permissions'] = default_permissions(v['role'])
        sets = {k: (dumps(x) if k == 'permissions' else x) for k, x in v.items() if k != 'project_ids'}
        with self.app.db.write(conn, req.session['account']) as tx:
            if sets:
                cas_update(tx, 'trial_roles', rid, ver, sets, lambda i: self._trial(conn, i))
            else:
                cas_update(tx, 'trial_roles', rid, ver, {'status': 'active'}, lambda i: self._trial(conn, i))
            if 'project_ids' in v:
                self._set_projects(tx, rid, v['project_ids'])
            if cur['role'] == 'CRA':
                self._drop_orphan_site_roles(tx, cur['account'], cur['project_ids'])
            self._bump_roles(tx, cur['project_ids'] + v.get('project_ids', []), 'role_update', rid)
            tx.audit('role_update', '修改项目层角色 %s %s' % (cur['account'], cur['role']),
                     target_type='trial_role', target_id=rid, ip=req.client_ip)
        return self._trial(conn, rid)

    def delete_trial(self, req):
        conn, rid = req.conn, req.params['rid']
        ver = req.q('expected_version')
        cur = self._trial(conn, rid)
        if not cur or cur['status'] != 'active':
            raise not_found('角色不存在')
        if ver is None or not ver.isdigit():
            raise bad_request('缺少 expected_version', code='expected_version_required')
        with self.app.db.write(conn, req.session['account']) as tx:
            cas_update(tx, 'trial_roles', rid, int(ver), {'status': 'deleted'}, lambda i: self._trial(conn, i))
            if cur['role'] == 'CRA':
                self._drop_orphan_site_roles(tx, cur['account'], cur['project_ids'])
            self._bump_roles(tx, cur['project_ids'], 'role_delete', rid)
            tx.audit('role_delete', '删除项目层角色 %s %s' % (cur['account'], cur['role']),
                     target_type='trial_role', target_id=rid, ip=req.client_ip)
        return {'deleted': rid}

    # ================= 中心 CRA =================
    def _site_role(self, conn, rid):
        r = conn.execute(
            "SELECT sr.*, s.dir_name AS site_dir, p.code AS project_code FROM site_roles sr "
            "JOIN sites s ON s.id=sr.site_id JOIN projects p ON p.id=sr.project_id WHERE sr.id=?", (rid,)).fetchone()
        if not r:
            return None
        return {'id': r['id'], 'account': r['account'], 'project_id': r['project_id'], 'project_code': r['project_code'],
                'site_id': r['site_id'], 'site_dir': r['site_dir'], 'status': r['status'],
                'row_version': r['row_version'], 'updated_at': r['updated_at'], 'updated_by': r['updated_by']}

    def list_site(self, req):
        conn = req.conn
        pid = req.q('project')
        sql = "SELECT id FROM site_roles WHERE status='active'" + (" AND project_id=?" if pid else '')
        return [self._site_role(conn, r['id']) for r in conn.execute(sql + " ORDER BY project_id, site_id, account",
                                                                      (pid,) if pid else ())]

    def _check_site_role(self, conn, account, pid, sid):
        """与 v1.27 saveSiteRoles 相同：中心属于该项目；账号已在该项目配置为 CRA；同一中心不重复。"""
        s = conn.execute("SELECT * FROM sites WHERE id=? AND status='active'", (sid,)).fetchone()
        if not s or s['project_id'] != pid:
            raise ValueError('中心不存在或不属于该项目')
        if not conn.execute(
                "SELECT 1 FROM trial_roles tr JOIN trial_role_projects trp ON trp.role_id=tr.id "
                "WHERE tr.account=? AND tr.role='CRA' AND tr.status='active' AND trp.project_id=?",
                (account, pid)).fetchone():
            p = conn.execute("SELECT code FROM projects WHERE id=?", (pid,)).fetchone()
            raise ValueError('账号「%s」还没有在项目层角色里配置为 %s 的 CRA，请先添加' % (account, p['code'] if p else pid))
        if conn.execute("SELECT 1 FROM site_roles WHERE site_id=? AND account=? AND status='active'",
                        (sid, account)).fetchone():
            raise ValueError('账号「%s」已经负责中心 %s' % (account, s['dir_name']))
        return s

    def create_site_role(self, req):
        conn, b = req.conn, req.json()
        pid, sid = str(b.get('project_id') or ''), str(b.get('site_id') or '')
        try:
            account = norm_account(b.get('account'), 'CRA 账号')
            s = self._check_site_role(conn, account, pid, sid)
        except ValueError as e:
            raise ApiError(422, 'invalid', str(e))
        with self.app.db.write(conn, req.session['account']) as tx:
            rid = self._insert_site_role(tx, account, pid, sid)
            self._bump_roles(tx, [pid], 'site_role_create', rid)
            tx.audit('site_role_create', '中心 %s 分配 CRA %s' % (s['dir_name'], account), project_id=pid,
                     target_type='site_role', target_id=rid, ip=req.client_ip)
        return self._site_role(conn, rid)

    def _insert_site_role(self, tx, account, pid, sid):
        now = now_iso()
        rid = new_id('sr')
        tx.execute("INSERT INTO site_roles(id, account, project_id, site_id, created_at, created_by, updated_at, "
                   "updated_by) VALUES(?,?,?,?,?,?,?,?)", (rid, account, pid, sid, now, tx.account, now, tx.account))
        return rid

    def delete_site_role(self, req):
        conn, rid = req.conn, req.params['rid']
        cur = self._site_role(conn, rid)
        if not cur or cur['status'] != 'active':
            raise not_found('中心 CRA 分配不存在')
        ver = req.q('expected_version')
        if ver is None or not ver.isdigit():
            raise bad_request('缺少 expected_version', code='expected_version_required')
        with self.app.db.write(conn, req.session['account']) as tx:
            cas_update(tx, 'site_roles', rid, int(ver), {'status': 'deleted'}, lambda i: self._site_role(conn, i))
            self._bump_roles(tx, [cur['project_id']], 'site_role_delete', rid)
            tx.audit('site_role_delete', '中心 %s 取消 CRA %s' % (cur['site_dir'], cur['account']),
                     project_id=cur['project_id'], target_type='site_role', target_id=rid, ip=req.client_ip)
        return {'deleted': rid}

    # ================= 批量导入 =================
    def _project_lookup(self, conn):
        m = {}
        for r in conn.execute("SELECT id, code, dir_name FROM projects WHERE status='active'"):
            m[r['code'].lower()] = r['id']
            m[r['dir_name'].lower()] = r['id']
        return m

    def import_trial(self, req):
        """rows: [{account, name, role, projects, permissions}]。同账号同角色已存在 → 合并项目；
        permissions 留空 → 新建用角色默认、合并时保持原样。任何一行有错则整批不写入。"""
        conn, b = req.conn, req.json()
        rows = b.get('rows')
        if not isinstance(rows, list) or not rows:
            raise bad_request('没有要导入的行')
        if len(rows) > 2000:
            raise bad_request('一次最多导入 2000 行')
        plook = self._project_lookup(conn)
        plan, errors = [], []
        for i, r in enumerate(rows, 1):
            try:
                if not isinstance(r, dict):
                    raise ValueError('格式不正确')
                account = norm_account(r.get('account'))
                role = str(r.get('role') or '').strip().upper()
                if role not in ROLES:
                    raise ValueError('角色「%s」不正确，应为 %s' % (r.get('role') or '', '/'.join(ROLES)))
                names = split_list(r.get('projects'))
                if not names:
                    raise ValueError('没有填写项目')
                pids = []
                for n in names:
                    pid = plook.get(n.lower())
                    if not pid:
                        raise ValueError('项目「%s」不存在' % n)
                    pids.append(pid)
                perms_raw = r.get('permissions')
                perms = None if perms_raw in (None, '') else parse_permissions(perms_raw, role)
                name = clean_quote(str(r.get('name') or ''))[:100]
                plan.append({'row': i, 'account': account, 'role': role, 'project_ids': pids, 'permissions': perms,
                             'display_name': name})
            except ValueError as e:
                errors.append({'row': i, 'error': str(e)})
        result = {'total': len(rows), 'errors': errors, 'created': 0, 'merged': 0, 'dry_run': bool(b.get('dry_run'))}
        if errors or b.get('dry_run'):
            result['valid'] = len(plan)
            return result
        acc = req.session['account']
        touched = set()
        with self.app.db.write(conn, acc) as tx:
            for p in plan:
                ex = tx.execute("SELECT id FROM trial_roles WHERE account=? AND role=? AND status='active' "
                                "ORDER BY created_at LIMIT 1", (p['account'], p['role'])).fetchone()
                if ex:
                    rid = ex['id']
                    have = [x['project_id'] for x in tx.execute(
                        "SELECT project_id FROM trial_role_projects WHERE role_id=?", (rid,))]
                    self._set_projects(tx, rid, list(dict.fromkeys(have + p['project_ids'])))
                    sets = {}
                    if p['permissions'] is not None:
                        sets['permissions'] = dumps(p['permissions'])
                    if p['display_name']:
                        sets['display_name'] = p['display_name']
                    sets_sql = ''.join(', %s=?' % k for k in sets)
                    tx.execute("UPDATE trial_roles SET row_version=row_version+1, updated_at=?, updated_by=?%s "
                               "WHERE id=?" % sets_sql, [now_iso(), acc] + list(sets.values()) + [rid])
                    result['merged'] += 1
                else:
                    if p['permissions'] is None:
                        p['permissions'] = parse_permissions(None, p['role'])
                    self._insert_trial(tx, p, now_iso())
                    result['created'] += 1
                touched.update(p['project_ids'])
            self._bump_roles(tx, touched, 'role_import', None)
            tx.audit('role_import', '批量导入项目层角色：新增 %d，合并 %d' % (result['created'], result['merged']),
                     ip=req.client_ip)
        return result

    def import_site(self, req):
        """rows: [{account, project, site}]。site 可以是文件夹名、中心名或 site01 这样的编号。"""
        conn, b = req.conn, req.json()
        rows = b.get('rows')
        if not isinstance(rows, list) or not rows:
            raise bad_request('没有要导入的行')
        if len(rows) > 5000:
            raise bad_request('一次最多导入 5000 行')
        plook = self._project_lookup(conn)
        plan, errors, skipped, seen = [], [], 0, set()
        for i, r in enumerate(rows, 1):
            try:
                if not isinstance(r, dict):
                    raise ValueError('格式不正确')
                account = norm_account(r.get('account'), 'CRA 账号')
                pname = clean_quote(str(r.get('project') or ''))
                pid = plook.get(pname.lower())
                if not pid:
                    raise ValueError('项目「%s」不存在' % pname)
                sname = clean_quote(str(r.get('site') or ''))
                if not sname:
                    raise ValueError('没有填写中心')
                sid = self._match_site(conn, pid, sname)
                if (sid, account) in seen:
                    skipped += 1
                    continue
                seen.add((sid, account))
                try:
                    self._check_site_role(conn, account, pid, sid)
                except ValueError as e:
                    if '已经负责' in str(e):
                        skipped += 1
                        continue
                    raise
                plan.append((account, pid, sid))
            except ValueError as e:
                errors.append({'row': i, 'error': str(e)})
        result = {'total': len(rows), 'errors': errors, 'created': 0, 'skipped': skipped,
                  'dry_run': bool(b.get('dry_run'))}
        if errors or b.get('dry_run'):
            result['valid'] = len(plan)
            return result
        with self.app.db.write(conn, req.session['account']) as tx:
            for account, pid, sid in plan:
                self._insert_site_role(tx, account, pid, sid)
                result['created'] += 1
            self._bump_roles(tx, {p for _, p, _ in plan}, 'site_role_import', None)
            tx.audit('site_role_import', '批量导入中心 CRA：新增 %d，跳过 %d' % (result['created'], skipped),
                     ip=req.client_ip)
        return result

    def _match_site(self, conn, pid, sname):
        sites = conn.execute("SELECT id, dir_name, code, name, match_key FROM sites "
                             "WHERE project_id=? AND status='active'", (pid,)).fetchall()
        key = site_match_key(sname)
        hits = [s for s in sites if s['dir_name'] == sname or s['match_key'] == key]
        if not hits:
            low = sname.lower()
            hits = [s for s in sites if (s['code'] and s['code'].lower() == low) or (s['name'] and s['name'] == sname)]
        if not hits:
            raise ValueError('中心「%s」在该项目下不存在' % sname)
        if len(hits) > 1:
            raise ValueError('中心「%s」匹配到多个中心：%s，请写完整的文件夹名' % (
                sname, '、'.join(s['dir_name'] for s in hits)))
        return hits[0]['id']

    # ================= 管理员名单 =================
    def _admins(self, conn):
        fixed = list(self.cfg.admin_users)
        db = [r['account'] for r in conn.execute("SELECT account FROM users WHERE is_admin=1 ORDER BY account")]
        v = conn.execute("SELECT row_version, updated_at, updated_by FROM config_versions WHERE scope='admins'").fetchone()
        return {'fixed': fixed, 'accounts': [a for a in db if a not in fixed],
                'row_version': v['row_version'] if v else 0,
                'updated_at': v['updated_at'] if v else None, 'updated_by': v['updated_by'] if v else None}

    def get_admins(self, req):
        return self._admins(req.conn)

    def put_admins(self, req):
        conn, b = req.conn, req.json()
        ver = expected_version(b)
        raw = b.get('accounts')
        if not isinstance(raw, list):
            raise bad_request('accounts 必须是数组')
        try:
            accounts = sorted(set(norm_account(a) for a in raw if clean_quote(str(a or ''))))
        except ValueError as e:
            raise bad_request(str(e))
        if self.cfg.mx_service_user and self.cfg.mx_service_user in accounts:
            raise bad_request('只读服务账号不能设为管理员')
        cur = self._admins(conn)
        if cur['row_version'] != ver:
            raise conflict(cur)
        now, acc = now_iso(), req.session['account']
        with self.app.db.write(conn, acc) as tx:
            if ver == 0:
                tx.execute("INSERT INTO config_versions(scope, row_version, updated_at, updated_by) VALUES('admins',1,?,?)",
                           (now, acc))
            else:
                n = tx.execute("UPDATE config_versions SET row_version=row_version+1, updated_at=?, updated_by=? "
                               "WHERE scope='admins' AND row_version=?", (now, acc, ver)).rowcount
                if n != 1:
                    raise conflict(self._admins(conn))
            tx.execute("UPDATE users SET is_admin=0, updated_at=?, updated_by=? WHERE is_admin=1", (now, acc))
            for a in accounts:
                tx.execute("INSERT INTO users(account, is_admin, created_at, updated_at, updated_by) VALUES(?,1,?,?,?) "
                           "ON CONFLICT(account) DO UPDATE SET is_admin=1, updated_at=excluded.updated_at, "
                           "updated_by=excluded.updated_by", (a, now, now, acc))
            tx.bump(None, ['admins'], 'admins_update')
            tx.audit('admins_update', '管理员名单改为：%s' % ('、'.join(accounts) or '（只有装机管理员）'),
                     ip=req.client_ip)
        return self._admins(conn)

    # ================= 项目人员（非管理员也可读，限可见项目） =================
    def people(self, conn, pid):
        out = {}
        for r in conn.execute(
                "SELECT tr.account, tr.display_name, tr.role FROM trial_roles tr "
                "JOIN trial_role_projects trp ON trp.role_id=tr.id WHERE trp.project_id=? AND tr.status='active' "
                "ORDER BY tr.account", (pid,)):
            p = out.setdefault(r['account'], {'account': r['account'], 'display_name': '', 'roles': [], 'site_ids': []})
            if r['role'] not in p['roles']:
                p['roles'].append(r['role'])
            if r['display_name'] and not p['display_name']:
                p['display_name'] = r['display_name']
        for r in conn.execute("SELECT account, site_id FROM site_roles WHERE project_id=? AND status='active'", (pid,)):
            p = out.setdefault(r['account'], {'account': r['account'], 'display_name': '', 'roles': [], 'site_ids': []})
            if 'CRA' not in p['roles']:
                p['roles'].append('CRA')
            p['site_ids'].append(r['site_id'])
        return sorted(out.values(), key=lambda x: x['account'])
