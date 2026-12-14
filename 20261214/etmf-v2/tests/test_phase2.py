"""阶段 2：项目/中心发现、权限规则（ARCHITECTURE.md §5）、角色/管理员接口、乐观锁、批量导入、建目录。"""
import unittest

from helpers import ADMIN, ROOT, AppTestCase
from etmf import structure

TRIAL = structure.TRIAL_FOLDER
SITE = structure.SITE_FOLDER
USERS = ['pm', 'pm1', 'qc', 'cra', 'cra2', 'cra3', 'siteonly', 'nobody']


class Phase2Base(AppTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for u in USERS:
            cls.mx.add_user(u + '@tgrx.local', u + '-pw')
        cls.mx.mkdirs(ROOT + '/P1/' + TRIAL)
        cls.mx.mkdirs(ROOT + '/P1/' + SITE + '/site01-北京大学人民医院')
        cls.mx.mkdirs(ROOT + '/P1/' + SITE + '/site02-上海瑞金医院')
        cls.mx.mkdirs(ROOT + '/P2/' + SITE + '/site01-广州中山')
        cls.app.projects.discover()

    def login(self, who):
        c = self.client()
        acc = ADMIN if who == 'admin' else who + '@tgrx.local'
        st, p = c.login(acc, 'admin-pw' if who == 'admin' else who + '-pw')
        self.assertEqual(st, 200, p)
        return c

    def ok(self, resp, status=200):
        st, p = resp
        self.assertEqual(st, status, p)
        return p.get('data') if isinstance(p, dict) else p

    def pid(self, code):
        with self.app.db.session() as conn:
            return conn.execute("SELECT id FROM projects WHERE code=? AND status='active'", (code,)).fetchone()[0]

    def sid(self, code, dir_prefix):
        with self.app.db.session() as conn:
            return conn.execute("SELECT id FROM sites WHERE project_id=? AND dir_name LIKE ? AND status='active'",
                                (self.pid(code), dir_prefix + '%')).fetchone()[0]

    def boot(self, c):
        return self.ok(c.request('GET', '/api/bootstrap'))


class DiscoverTests(Phase2Base):
    def test_discover_creates_projects_and_sites(self):
        a = self.login('admin')
        projs = {p['code']: p for p in self.ok(a.request('GET', '/api/projects?all=1'))}
        self.assertLessEqual({'P1', 'P2'}, set(projs))
        self.assertTrue(projs['P1']['has_trial'] and projs['P1']['has_site_folder'])
        self.assertFalse(projs['P2']['has_trial'])
        sites = projs['P1']['sites']
        self.assertEqual([s['code'] for s in sites], ['site01', 'site02'])
        self.assertEqual(sites[0]['name'], '北京大学人民医院')

    def test_discover_idempotent_and_new_folder(self):
        r = self.app.projects.discover()
        self.assertEqual(r['projects_new'], [])
        self.mx.mkdirs(ROOT + '/P3')
        a = self.login('admin')
        r = self.ok(a.request('POST', '/api/projects/discover'))
        self.assertEqual(r['projects_new'], ['P3'])

    def test_archived_project_not_revived(self):
        self.mx.mkdirs(ROOT + '/P9')
        self.app.projects.discover()
        a = self.login('admin')
        p = [x for x in self.ok(a.request('GET', '/api/projects?all=1')) if x['code'] == 'P9'][0]
        self.ok(a.request('PATCH', '/api/projects/' + p['id'], {'status': 'archived', 'expected_version': p['row_version']}))
        r = self.app.projects.discover()
        self.assertNotIn('P9', r['projects_new'])
        codes = [x['code'] for x in self.ok(a.request('GET', '/api/projects'))]
        self.assertNotIn('P9', codes)

    def test_non_admin_cannot_discover_or_manage(self):
        c = self.login('nobody')
        for m, path, body in [('POST', '/api/projects/discover', {}), ('GET', '/api/admin/trial-roles', None),
                              ('PUT', '/api/admin/admins', {'accounts': [], 'expected_version': 0}),
                              ('POST', '/api/projects', {'code': 'X'})]:
            st, p = c.request(m, path, body)
            self.assertEqual(st, 403, (path, p))


class PermissionRuleTests(Phase2Base):
    """每条权限规则一个用例。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        a = cls.client(cls)
        a.login(ADMIN, 'admin-pw')
        cls.a = a

    def add_role(self, account, role, codes, perms=None):
        body = {'account': account, 'role': role, 'project_ids': [self.pid(c) for c in codes]}
        if perms is not None:
            body['permissions'] = perms
        return self.ok(self.a.request('POST', '/api/admin/trial-roles', body))

    def test_admin_sees_all(self):
        b = self.boot(self.a)
        self.assertEqual(b['nav_role'], 'admin')
        self.assertGreaterEqual(len(b['projects']), 2)
        for p in b['projects']:
            self.assertTrue(p['full'])
            self.assertEqual(len(p['perms']), 6)

    def test_pm_full_access_only_own_project(self):
        self.add_role('pm1@tgrx.local', 'PM', ['P1'])
        c = self.login('pm1')
        b = self.boot(c)
        self.assertEqual(b['nav_role'], 'manager')
        self.assertEqual([p['code'] for p in b['projects']], ['P1'])
        p1 = b['projects'][0]
        self.assertTrue(p1['full'])
        self.assertEqual(len(p1['sites']), 2)
        self.assertEqual(p1['perms'], ['upload', 'replace', 'download', 'fileApprove'])
        st, _ = c.request('GET', '/api/projects/%s/sites' % self.pid('P2'))
        self.assertEqual(st, 404)

    def test_qc_custom_permissions(self):
        self.add_role('qc@tgrx.local', 'QC', ['P2'], perms='下载、操作审批')
        b = self.boot(self.login('qc'))
        self.assertEqual(b['projects'][0]['perms'], ['download', 'opApprove'])
        self.assertTrue(b['projects'][0]['full'])

    def test_cra_sees_only_assigned_site_and_switch(self):
        """验收 6/8：CRA 从 site01 改到 site02，立即只能看到 site02；请求 site01 所在项目的其他中心拿不到。"""
        self.add_role('cra@tgrx.local', 'CRA', ['P1'])
        c = self.login('cra')
        p1 = self.boot(c)['projects'][0]
        self.assertFalse(p1['full'])
        self.assertEqual(p1['sites'], [])                       # 只有项目层 CRA、没分配中心
        s1, s2 = self.sid('P1', 'site01'), self.sid('P1', 'site02')
        sr = self.ok(self.a.request('POST', '/api/admin/site-roles',
                                    {'account': 'cra@tgrx.local', 'project_id': self.pid('P1'), 'site_id': s1}))
        b = self.boot(c)
        self.assertEqual(b['nav_role'], 'cra')
        self.assertEqual([s['id'] for s in b['projects'][0]['sites']], [s1])
        self.assertEqual(b['projects'][0]['perms'], ['upload', 'replace', 'download'])
        # 改到 site02
        self.ok(self.a.request('DELETE', '/api/admin/site-roles/%s?expected_version=%d' % (sr['id'], sr['row_version'])))
        self.ok(self.a.request('POST', '/api/admin/site-roles',
                               {'account': 'cra@tgrx.local', 'project_id': self.pid('P1'), 'site_id': s2}))
        sites = self.ok(c.request('GET', '/api/projects/%s/sites' % self.pid('P1')))
        self.assertEqual([s['id'] for s in sites], [s2])
        acc = self.ok(c.request('GET', '/api/me/access'))
        self.assertEqual(acc['projects'][self.pid('P1')]['sites'], [s2])

    def test_removing_cra_role_drops_site_assignments(self):
        r = self.add_role('cra3@tgrx.local', 'CRA', ['P2'])
        self.ok(self.a.request('POST', '/api/admin/site-roles', {'account': 'cra3@tgrx.local', 'project_id': self.pid('P2'),
                                                                 'site_id': self.sid('P2', 'site01')}))
        c = self.login('cra3')
        self.assertEqual(len(self.boot(c)['projects'][0]['sites']), 1)
        # 角色改成 PM → 中心分配一并取消（PM 本来就看全部中心）
        r = self.ok(self.a.request('PATCH', '/api/admin/trial-roles/' + r['id'], {'role': 'PM', 'expected_version': r['row_version']}))
        left = [x for x in self.ok(self.a.request('GET', '/api/admin/site-roles')) if x['account'] == 'cra3@tgrx.local']
        self.assertEqual(left, [])
        self.ok(self.a.request('DELETE', '/api/admin/trial-roles/%s?expected_version=%d' % (r['id'], r['row_version'])))
        self.assertEqual(self.boot(c)['projects'], [])

    def test_site_role_requires_trial_cra(self):
        st, p = self.a.request('POST', '/api/admin/site-roles', {'account': 'cra2@tgrx.local',
                                                                 'project_id': self.pid('P1'),
                                                                 'site_id': self.sid('P1', 'site01')})
        self.assertEqual(st, 422, p)
        self.assertIn('CRA', p['error']['message'])

    def test_site_only_role_gets_cra_defaults(self):
        """旧数据形态：只有中心角色、没有项目层角色 → 只看该中心，CRA 默认权限。"""
        from etmf.util import now_iso
        with self.app.db.session() as conn, self.app.db.write(conn, 'test') as tx:
            tx.execute("INSERT INTO site_roles(id, account, project_id, site_id, created_at, updated_at) "
                       "VALUES('sr_t','siteonly@tgrx.local',?,?,?,?)",
                       (self.pid('P2'), self.sid('P2', 'site01'), now_iso(), now_iso()))
        b = self.boot(self.login('siteonly'))
        self.assertEqual(b['nav_role'], 'cra')
        self.assertEqual([p['code'] for p in b['projects']], ['P2'])
        self.assertEqual(b['projects'][0]['perms'], ['upload', 'replace', 'download'])
        self.assertFalse(b['projects'][0]['full'])

    def test_no_role_sees_nothing(self):
        b = self.boot(self.login('nobody'))
        self.assertEqual(b['projects'], [])
        self.assertFalse(b['has_any_role'])
        st, _ = self.login('nobody').request('GET', '/api/projects/%s/people' % self.pid('P1'))
        self.assertEqual(st, 404)

    def test_archived_project_hidden(self):
        self.add_role('cra2@tgrx.local', 'PM', ['P2'])
        c = self.login('cra2')
        self.assertEqual([p['code'] for p in self.boot(c)['projects']], ['P2'])
        with self.app.db.session() as conn, self.app.db.write(conn, 'test') as tx:
            tx.execute("UPDATE projects SET status='archived' WHERE id=?", (self.pid('P2'),))
        try:
            self.assertEqual(self.boot(c)['projects'], [])
        finally:
            with self.app.db.session() as conn, self.app.db.write(conn, 'test') as tx:
                tx.execute("UPDATE projects SET status='active' WHERE code='P2'")

    def test_people(self):
        self.add_role('pm@tgrx.local', 'APM', ['P2'])
        ppl = self.ok(self.a.request('GET', '/api/projects/%s/people' % self.pid('P2')))
        self.assertIn('pm@tgrx.local', [x['account'] for x in ppl])


class LegacyOpenAccessTests(Phase2Base):
    config_overrides = {'legacy_open_access': True}

    def test_no_role_legacy_switch(self):
        b = self.boot(self.login('nobody'))
        self.assertEqual(sorted(p['code'] for p in b['projects']), ['P1', 'P2'])
        self.assertEqual(b['projects'][0]['perms'], ['upload', 'replace', 'download'])


class ConflictAndAdminsTests(Phase2Base):
    def test_role_concurrent_edit_409(self):
        a = self.login('admin')
        r = self.ok(a.request('POST', '/api/admin/trial-roles',
                              {'account': 'pm@tgrx.local', 'role': 'PM', 'project_ids': [self.pid('P1')]}))
        v = r['row_version']
        self.ok(a.request('PATCH', '/api/admin/trial-roles/' + r['id'], {'display_name': '张三', 'expected_version': v}))
        st, p = a.request('PATCH', '/api/admin/trial-roles/' + r['id'], {'display_name': '李四', 'expected_version': v})
        self.assertEqual(st, 409)
        self.assertEqual(p['error']['current']['display_name'], '张三')

    def test_role_change_resets_default_permissions(self):
        a = self.login('admin')
        r = self.ok(a.request('POST', '/api/admin/trial-roles',
                              {'account': 'qc@tgrx.local', 'role': 'PM', 'project_ids': [self.pid('P1')]}))
        r = self.ok(a.request('PATCH', '/api/admin/trial-roles/' + r['id'], {'role': 'CRA', 'expected_version': r['row_version']}))
        self.assertEqual(r['permissions'], ['upload', 'replace', 'download'])

    def test_invalid_permission_rejected(self):
        a = self.login('admin')
        st, p = a.request('POST', '/api/admin/trial-roles', {'account': 'x@tgrx.local', 'role': 'PM',
                                                            'project_ids': [self.pid('P1')], 'permissions': ['root']})
        self.assertEqual(st, 400)

    def test_admins_list(self):
        a = self.login('admin')
        cur = self.ok(a.request('GET', '/api/admin/admins'))
        self.assertEqual(cur['fixed'], [ADMIN])
        new = self.ok(a.request('PUT', '/api/admin/admins', {'accounts': ['PM@tgrx.local'],
                                                              'expected_version': cur['row_version']}))
        self.assertEqual(new['accounts'], ['pm@tgrx.local'])
        b = self.boot(self.login('pm'))
        self.assertTrue(b['user']['is_admin'])
        self.assertEqual(len(b['projects']), 2)
        st, p = a.request('PUT', '/api/admin/admins', {'accounts': [], 'expected_version': cur['row_version']})
        self.assertEqual(st, 409)
        st, p = a.request('PUT', '/api/admin/admins', {'accounts': ['1@tgrx.local'], 'expected_version': new['row_version']})
        self.assertEqual(st, 400)
        self.ok(a.request('PUT', '/api/admin/admins', {'accounts': [], 'expected_version': new['row_version']}))
        self.assertFalse(self.boot(self.login('pm'))['user']['is_admin'])

    def test_changes_are_logged(self):
        with self.app.db.session() as conn:
            n_audit = conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action LIKE 'role_%'").fetchone()[0]
            n_change = conn.execute("SELECT COUNT(*) FROM change_log WHERE scopes LIKE '%roles%'").fetchone()[0]
        a = self.login('admin')
        self.ok(a.request('POST', '/api/admin/trial-roles',
                          {'account': 'cra2@tgrx.local', 'role': 'CTA', 'project_ids': [self.pid('P2')]}))
        with self.app.db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action LIKE 'role_%'").fetchone()[0],
                             n_audit + 1)
            self.assertGreater(conn.execute("SELECT COUNT(*) FROM change_log WHERE scopes LIKE '%roles%'").fetchone()[0],
                               n_change)


class ImportTests(Phase2Base):
    def test_trial_import_validation_then_apply_and_merge(self):
        a = self.login('admin')
        rows = [{'account': 'cra@tgrx.local', 'name': '王五', 'role': 'cra', 'projects': 'P1'},
                {'account': 'pm@tgrx.local', 'role': 'BOSS', 'projects': 'P1'},
                {'account': 'qc@tgrx.local', 'role': 'QC', 'projects': 'P1，P404'}]
        r = self.ok(a.request('POST', '/api/admin/trial-roles/import', {'rows': rows}))
        self.assertEqual([e['row'] for e in r['errors']], [2, 3])
        self.assertEqual(r['created'], 0)                               # 有错整批不写
        rows[1]['role'] = 'PM'
        rows[2]['projects'] = 'P1、P2'
        r = self.ok(a.request('POST', '/api/admin/trial-roles/import', {'rows': rows, 'dry_run': True}))
        self.assertEqual((r['errors'], r['valid'], r['created']), ([], 3, 0))
        r = self.ok(a.request('POST', '/api/admin/trial-roles/import', {'rows': rows}))
        self.assertEqual((r['created'], r['merged']), (3, 0))
        r = self.ok(a.request('POST', '/api/admin/trial-roles/import',
                              {'rows': [{'account': 'cra@tgrx.local', 'role': 'CRA', 'projects': 'P2',
                                         'permissions': '上传 下载'}]}))
        self.assertEqual(r['merged'], 1)
        roles = [x for x in self.ok(a.request('GET', '/api/admin/trial-roles')) if x['account'] == 'cra@tgrx.local']
        self.assertEqual(len(roles), 1)
        self.assertEqual(len(roles[0]['project_ids']), 2)
        self.assertEqual(roles[0]['permissions'], ['upload', 'download'])
        self.assertEqual(roles[0]['display_name'], '王五')
        # 中心 CRA：按编号、按文件夹名；重复行跳过；不是 CRA 的报错
        r = self.ok(a.request('POST', '/api/admin/site-roles/import', {'rows': [
            {'account': 'cra@tgrx.local', 'project': 'P1', 'site': 'site01'},
            {'account': 'cra@tgrx.local', 'project': 'P1', 'site': 'site02-上海瑞金医院'},
            {'account': 'cra@tgrx.local', 'project': 'P1', 'site': 'site01-北京大学人民医院'},
        ]}))
        self.assertEqual((r['errors'], r['created'], r['skipped']), ([], 2, 1))
        r = self.ok(a.request('POST', '/api/admin/site-roles/import', {'rows': [
            {'account': 'pm@tgrx.local', 'project': 'P1', 'site': 'site01'},
            {'account': 'cra@tgrx.local', 'project': 'P1', 'site': 'site99'}]}))
        self.assertEqual([e['row'] for e in r['errors']], [1, 2])


class InitDirsTests(Phase2Base):
    def test_create_project_and_site_with_dirs(self):
        a = self.login('admin')
        r = self.ok(a.request('POST', '/api/projects', {'code': 'NEW-001', 'pname': '新试验'}))
        d = r['init_dirs']
        self.assertEqual(d['errors'], [])
        n_trial = sum(1 + len(c['items']) + sum(len(i.get('subItems') or []) for i in c['items'])
                      for c in structure.TRIAL)
        self.assertEqual(d['created'], 3 + n_trial)                    # 项目根 + Trial + Site 文件夹
        self.assertIn(ROOT + '/NEW-001/' + TRIAL, self.mx.dirs)
        pid = r['project']['id']
        st, p = a.request('POST', '/api/projects', {'code': 'NEW-001'})
        self.assertEqual(st, 409)
        s = self.ok(a.request('POST', '/api/projects/%s/sites' % pid, {'dir_name': 'site01-测试医院'}))
        self.assertEqual(s['site']['code'], 'site01')
        self.assertGreater(s['init_dirs']['created'], 90)
        again = self.ok(a.request('POST', '/api/projects/%s/init-dirs' % pid))
        self.assertEqual((again['created'], again['errors']), (0, []))
        st, p = a.request('POST', '/api/projects/%s/sites' % pid, {'dir_name': 'Site01 - 测试医院'})
        self.assertEqual(st, 409)                                      # siteMatchKey 相同视为同一中心
        st, p = a.request('POST', '/api/projects', {'code': 'bad/name'})
        self.assertEqual(st, 400)

    def test_lock_retry(self):
        from etmf.mxtree import TreeBuilder
        from etmf.mxsdoc import MxError

        class Stub:
            n = 0

            def list_dir(self, code, path):
                return []

            def add_dir(self, code, parent, name):
                Stub.n += 1
                if Stub.n < 3:
                    raise MxError('fail', '目录被锁定，请稍后重试')
                return True

        t = TreeBuilder(Stub(), 'c', sleep=lambda s: None)
        self.assertEqual(t.ensure('/a', 'b'), 'created')
        self.assertEqual(Stub.n, 3)


if __name__ == '__main__':
    unittest.main()
