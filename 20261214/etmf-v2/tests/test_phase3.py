"""阶段 3：文件列表与对账、上传 / 替换（D11）、审批（乐观锁）、下载 / 预览权限、删除与重命名规则、
幂等重试、共享状态兼容接口、数据库升级。"""
import http.client
import json
import os
import sqlite3
import tempfile
import unittest
import urllib.parse

from helpers import ADMIN, ROOT, AppTestCase
from etmf import structure

TRIAL = structure.TRIAL_FOLDER
SITE = structure.SITE_FOLDER
P = ROOT + '/P1'
TDIR = P + '/' + TRIAL + '/01 方案/01.02 主方案及修订案汇总表'
S1 = P + '/' + SITE + '/site01-北京医院/01 方案及方案依从性/01.01 中心方案签字页 (PI)'
S2 = P + '/' + SITE + '/site02-上海医院/01 方案及方案依从性/01.01 中心方案签字页 (PI)'
q = urllib.parse.quote


class Phase3Base(AppTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for u in ('pm', 'cra', 'qc', 'nodl', 'other'):
            cls.mx.add_user(u + '@tgrx.local', u + '-pw')
        cls.mx.add_file(TDIR, '方案v1.pdf', b'trial-pdf-content')
        cls.mx.add_file(S1, '签字页.pdf', b'site1-content')
        cls.mx.add_file(S2, '签字页.pdf', b'site2-content')
        cls.app.projects.discover()
        a = cls.client(cls)
        a.login(ADMIN, 'admin-pw')
        cls.a = a
        with cls.app.db.session() as conn:
            cls.pid = conn.execute("SELECT id FROM projects WHERE code='P1'").fetchone()[0]
            cls.s1 = conn.execute("SELECT id FROM sites WHERE dir_name LIKE 'site01%'").fetchone()[0]
        for acc, role, perms in (('pm', 'PM', None), ('cra', 'CRA', None), ('qc', 'QC', None),
                                 ('nodl', 'PM', ['upload', 'replace'])):
            body = {'account': acc + '@tgrx.local', 'role': role, 'project_ids': [cls.pid]}
            if perms is not None:
                body['permissions'] = perms
            st, p = a.request('POST', '/api/admin/trial-roles', body)
            assert st == 200, p
        st, p = a.request('POST', '/api/admin/site-roles', {'account': 'cra@tgrx.local', 'project_id': cls.pid,
                                                           'site_id': cls.s1})
        assert st == 200, p

    def login(self, who):
        c = self.client()
        st, p = c.login(ADMIN if who == 'admin' else who + '@tgrx.local', 'admin-pw' if who == 'admin' else who + '-pw')
        self.assertEqual(st, 200, p)
        return c

    def ok(self, resp, status=200):
        st, p = resp
        self.assertEqual(st, status, p)
        return p.get('data') if isinstance(p, dict) and 'data' in p else p

    def ls(self, c, path):
        return self.ok(c.request('GET', '/api/fs/list?path=' + q(path)))

    def upload(self, c, path, name, data, mode='new', op=None, src=None):
        url = '/api/fs/upload?path=%s&name=%s&mode=%s' % (q(path), q(name), mode)
        if op:
            url += '&op=' + op
        if src:
            url += '&src=' + q(src)
        return c.request('POST', url, raw=data, headers={'Content-Type': 'application/octet-stream'})

    def raw_get(self, c, url):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        conn.request('GET', url, headers={'Cookie': c.cookie})
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, body, dict(r.getheaders())

    def meta_of(self, item):
        return json.loads(item['remark'][len('[[ETMF_META]]'):]) if item.get('remark') else None

    def row(self, path, name):
        with self.app.db.session() as conn:
            return conn.execute("SELECT * FROM files WHERE dir_path=? AND name=? AND deleted_at IS NULL",
                                (path, name)).fetchone()


class ListAndScopeTests(Phase3Base):
    def test_list_registers_files_once(self):
        c = self.login('pm')
        items = self.ls(c, TDIR)
        self.assertEqual([x['name'] for x in items], ['方案v1.pdf'])
        self.assertIsNone(items[0].get('remark'))                   # 扫描发现、未处理过 = 无元数据（按待审批）
        r = self.row(TDIR, '方案v1.pdf')
        self.assertEqual((r['status'], r['source'], r['layer'], r['cat1'], r['cat2']),
                         ('submitted', 'scan', 'trial', '01', '01.02'))
        with self.app.db.session() as conn:
            n = conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]
        self.ls(c, TDIR)
        with self.app.db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0], n)   # 无差异不写库

    def test_cra_scope(self):
        c = self.login('cra')
        st, _ = c.request('GET', '/api/fs/list?path=' + q(TDIR))
        self.assertEqual(st, 403)
        self.assertEqual([x['name'] for x in self.ls(c, S1)], ['签字页.pdf'])
        st, _ = c.request('GET', '/api/fs/list?path=' + q(S2))
        self.assertEqual(st, 403)
        self.assertEqual([x['name'] for x in self.ls(c, P + '/' + SITE)], ['site01-北京医院'])
        self.assertEqual([x['name'] for x in self.ls(c, P)], [SITE])
        self.assertEqual([x['name'] for x in self.ls(c, ROOT)], ['P1'])
        r = self.row(S1, '签字页.pdf')
        self.assertEqual((r['layer'], r['site_id']), ('site', self.s1))

    def test_tree_reads_whole_layer_with_scope(self):
        cra, pm = self.login('cra'), self.login('pm')
        site1 = P + '/' + SITE + '/site01-北京医院'
        dirs = self.ok(cra.request('GET', '/api/fs/tree?path=' + q(site1)))['dirs']
        self.assertIn(S1, dirs)
        self.assertEqual([x['name'] for x in dirs[S1]], ['签字页.pdf'])
        self.assertEqual(dirs[S1][0]['path'], S1)
        self.assertIsNotNone(self.row(S1, '签字页.pdf'))                         # 顺带登记
        st, _ = cra.request('GET', '/api/fs/tree?path=' + q(P + '/' + TRIAL))
        self.assertEqual(st, 403)                                                  # CRA 不能读项目层
        st, _ = cra.request('GET', '/api/fs/tree?path=' + q(P + '/' + SITE + '/site02-上海医院'))
        self.assertEqual(st, 403)                                                  # 不负责的中心
        st, _ = pm.request('GET', '/api/fs/tree?path=' + q(P))
        self.assertEqual(st, 400)                                                  # 只能按层读
        dirs = self.ok(pm.request('GET', '/api/fs/tree?path=' + q(P + '/' + TRIAL)))['dirs']
        self.assertIn(TDIR, dirs)
        self.assertNotIn(S1, dirs)

    def test_no_role_sees_nothing(self):
        c = self.login('other')
        self.assertEqual(self.ls(c, ROOT), [])
        st, _ = c.request('GET', '/api/fs/list?path=' + q(S1))
        self.assertEqual(st, 404)

    def test_path_traversal_rejected(self):
        c = self.login('pm')
        st, _ = c.request('GET', '/api/fs/list?path=' + q(S1 + '/../../..'))
        self.assertEqual(st, 400)

    def test_vanish_and_restore(self):
        c = self.login('admin')
        d = P + '/' + TRIAL + '/02 知情同意书 招募广告 受试者日记卡'
        fid = self.mx.add_file(d, 'icf.docx', b'icf')
        self.ls(c, d)
        self.assertIsNotNone(self.row(d, 'icf.docx'))
        self.mx.remove(d, 'icf.docx')
        self.ls(c, d)
        self.assertIsNone(self.row(d, 'icf.docx'))
        self.mx.add_file(d, 'icf.docx', b'icf', file_id=fid)
        self.ls(c, d)
        with self.app.db.session() as conn:
            kinds = [x[0] for x in conn.execute(
                "SELECT h.kind FROM file_history h JOIN files f ON f.id=h.file_id WHERE f.name='icf.docx' ORDER BY h.id")]
        self.assertEqual(kinds, ['discover', 'vanish', 'restore'])


class UploadApproveTests(Phase3Base):
    def test_upload_duplicate_replace_approve_flow(self):
        cra, pm = self.login('cra'), self.login('pm')
        res = self.ok(self.upload(cra, S1, '中心报告.pdf', b'v1', src='报告-原名.pdf'))
        self.assertTrue(res['docId'])
        self.assertEqual(self.mx.blobs[int(res['docId'])], b'v1')
        m = res['meta']
        self.assertEqual((m['status'], m['uploadedBy'], m['uploadedRole'], m['layer'], m['siteId']),
                         ('submitted', 'cra@tgrx.local', 'CRA', 'site', self.s1))
        # D11：同名上传失败
        st, p = self.upload(cra, S1, '中心报告.pdf', b'v1-again')
        self.assertEqual(st, 409)
        self.assertEqual(p['error']['code'], 'exists')
        self.assertIn('替换', p['error']['message'])
        self.assertEqual(self.mx.blobs[int(res['docId'])], b'v1')                  # 原文件没被覆盖
        # 审批：PM 批准
        item = [x for x in self.ls(pm, S1) if x['name'] == '中心报告.pdf'][0]
        m = self.meta_of(item)
        m2 = dict(m, status='approved', reviewComment='OK')
        out = self.ok(pm.request('POST', '/api/fs/meta', {'path': S1, 'name': '中心报告.pdf', 'meta': m2}))
        self.assertEqual((out['meta']['status'], out['meta']['reviewedBy']), ('approved', 'pm@tgrx.local'))
        self.assertEqual(out['meta']['approvals'][-1]['role'], 'PM')
        # 用旧版本再审批 → 409
        st, p = pm.request('POST', '/api/fs/meta', {'path': S1, 'name': '中心报告.pdf',
                                                    'meta': dict(m, status='rejected')})
        self.assertEqual(st, 409)
        # CRA 没有审批权限
        cur = out['meta']
        st, p = cra.request('POST', '/api/fs/meta', {'path': S1, 'name': '中心报告.pdf',
                                                     'meta': dict(cur, status='rejected')})
        self.assertEqual(st, 403)
        # 替换：覆盖原文件，状态回到待审批，历史累计
        out = self.ok(self.upload(cra, S1, '中心报告.pdf', b'v2', mode='replace', src='新版.pdf'))
        self.assertEqual(self.mx.blobs[int(res['docId'])], b'v2')
        m = out['meta']
        self.assertEqual((m['status'], m['reviewedBy']), ('submitted', ''))
        self.assertEqual([h['type'] for h in m['history']], ['upload', 'replace'])
        self.assertEqual(m['history'][1]['srcName'], '新版.pdf')
        self.assertEqual([a['action'] for a in m['approvals']], ['approved'])     # 审批历史保留
        # 替换一个不存在的文件
        st, _ = self.upload(cra, S1, '没有这个.pdf', b'x', mode='replace')
        self.assertEqual(st, 404)

    def test_approve_scanned_file_without_meta(self):
        # 扫描发现、没有元数据的文件：页面用列表里的 etmfRv 作为版本号审批
        pm = self.login('pm')
        d = P + '/' + TRIAL + '/03 研究者手册'
        self.mx.add_file(d, 'IB.pdf', b'ib')
        item = self.ls(pm, d)[0]
        self.assertIsNone(item.get('remark'))
        st, p = pm.request('POST', '/api/fs/meta', {'path': d, 'name': 'IB.pdf', 'meta': {'status': 'approved'}})
        self.assertEqual(st, 409)                                                  # 不带版本号不行
        out = self.ok(pm.request('POST', '/api/fs/meta', {'path': d, 'name': 'IB.pdf',
                                                          'meta': {'status': 'approved', '_rv': item['etmfRv']}}))
        self.assertEqual(out['meta']['status'], 'approved')
        self.assertIsNotNone(self.ls(pm, d)[0].get('remark'))                     # 审批后有了元数据

    def test_upload_permissions(self):
        cra = self.login('cra')
        st, _ = self.upload(cra, TDIR, 'x.pdf', b'x')
        self.assertEqual(st, 403)                                                  # CRA 不能传项目层
        st, _ = self.upload(cra, S2, 'x.pdf', b'x')
        self.assertEqual(st, 403)                                                  # 不负责的中心
        other = self.login('other')
        st, _ = self.upload(other, S1, 'x.pdf', b'x')
        self.assertEqual(st, 404)

    def test_idempotent_retry(self):
        pm = self.login('pm')
        before = sum(1 for c in self.mx.calls if c[0].endswith('uploadDocRS.do'))
        a = self.ok(self.upload(pm, TDIR, '幂等.pdf', b'abc', op='op-123'))
        b = self.ok(self.upload(pm, TDIR, '幂等.pdf', b'abc', op='op-123'))
        self.assertEqual(a['etmfFileId'], b['etmfFileId'])
        self.assertEqual(sum(1 for c in self.mx.calls if c[0].endswith('uploadDocRS.do')), before + 1)

    def test_meta_edit_and_history(self):
        pm = self.login('pm')
        self.ok(self.upload(pm, TDIR, '备注.pdf', b'x'))
        out = self.ok(pm.request('POST', '/api/fs/meta', {'path': TDIR, 'name': '备注.pdf',
                                                          'meta': {'remarks': '补充说明', 'history': [], 'status': 'submitted'}}))
        self.assertEqual(out['meta']['remarks'], '补充说明')
        with self.app.db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM file_history WHERE kind='meta_edit'").fetchone()[0], 1)

    def test_mx_auth_code_expired_on_write(self):
        pm = self.login('pm')
        with self.app.db.session() as conn, self.app.db.write(conn) as tx:
            tx.execute("UPDATE sessions SET mx_auth_code='expired' WHERE account='pm@tgrx.local'")
        st, p = self.upload(pm, TDIR, '过期.pdf', b'x')
        self.assertEqual((st, p['error']['code']), (401, 'mx_reauth'))


class DownloadDeleteRenameTests(Phase3Base):
    def test_download_and_preview_permissions(self):
        pm, nodl, cra = self.login('pm'), self.login('nodl'), self.login('cra')
        st, body, h = self.raw_get(pm, '/api/fs/download?path=%s&name=%s' % (q(TDIR), q('方案v1.pdf')))
        self.assertEqual((st, body), (200, b'trial-pdf-content'))
        self.assertIn("attachment; filename*=UTF-8''", h['Content-Disposition'])
        st, _, _ = self.raw_get(nodl, '/api/fs/download?path=%s&name=%s' % (q(TDIR), q('方案v1.pdf')))
        self.assertEqual(st, 403)
        st, body, h = self.raw_get(nodl, '/api/fs/download?path=%s&name=%s&purpose=preview' % (q(TDIR), q('方案v1.pdf')))
        self.assertEqual((st, body), (200, b'trial-pdf-content'))                # D9 默认：预览不要求下载权限
        st, _, _ = self.raw_get(cra, '/api/fs/download?path=%s&name=%s&purpose=preview' % (q(S2), q('签字页.pdf')))
        self.assertEqual(st, 403)

    def test_delete_rules(self):
        pm, cra, a = self.login('pm'), self.login('cra'), self.login('admin')
        self.ok(self.upload(cra, S1, '待删.pdf', b'x'))
        st, p = cra.request('POST', '/api/fs/delete', {'path': S1, 'name': '待删.pdf'})
        self.assertEqual(st, 403)
        st, p = pm.request('POST', '/api/fs/delete', {'path': S1, 'name': '待删.pdf'})
        self.assertEqual(st, 403)                                                  # 待审批：非管理员不能直接删
        self.assertIn('删除申请', p['error']['message'])
        item = [x for x in self.ls(pm, S1) if x['name'] == '待删.pdf'][0]
        self.ok(pm.request('POST', '/api/fs/meta', {'path': S1, 'name': '待删.pdf',
                                                    'meta': dict(self.meta_of(item), status='approved')}))
        self.ok(pm.request('POST', '/api/fs/delete', {'path': S1, 'name': '待删.pdf'}))
        self.assertNotIn('待删.pdf', self.mx.names(S1))
        self.assertIsNone(self.row(S1, '待删.pdf'))
        st, _ = pm.request('POST', '/api/fs/delete', {'path': S1, 'name': '01.01 中心方案签字页 (PI)', 'type': 2})
        self.assertEqual(st, 403)                                                  # 文件夹：管理员或操作审批
        self.ok(self.upload(cra, S1, '管理员删.pdf', b'x'))
        self.ok(a.request('POST', '/api/fs/delete', {'path': S1, 'name': '管理员删.pdf'}))

    def test_rename(self):
        pm, cra = self.login('pm'), self.login('cra')
        self.ok(self.upload(pm, TDIR, '旧名.pdf', b'x'))
        self.ok(self.upload(pm, TDIR, '占用.pdf', b'y'))
        st, p = pm.request('POST', '/api/fs/rename', {'path': TDIR, 'name': '旧名.pdf', 'new_name': '占用.pdf'})
        self.assertEqual(st, 409)
        self.ok(pm.request('POST', '/api/fs/rename', {'path': TDIR, 'name': '旧名.pdf', 'new_name': '新名.pdf'}))
        self.assertIn('新名.pdf', self.mx.names(TDIR))
        r = self.row(TDIR, '新名.pdf')
        self.assertEqual(r['uploaded_by'], 'pm@tgrx.local')                       # 元数据跟着走
        st, _ = pm.request('POST', '/api/fs/rename', {'path': P + '/' + TRIAL, 'name': '01 方案', 'new_name': 'x', 'type': 2})
        self.assertEqual(st, 403)
        st, _ = cra.request('POST', '/api/fs/rename', {'path': TDIR, 'name': '新名.pdf', 'new_name': 'z.pdf'})
        self.assertEqual(st, 403)


class StateCompatTests(Phase3Base):
    def state(self, c, rev=None):
        h = {'X-If-Rev': rev} if rev else {}
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        conn.request('GET', '/api/state', headers=dict(h, Cookie=c.cookie))
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, (json.loads(body) if body else None), r.getheader('X-State-Rev')

    def test_state_filtered_and_conditional(self):
        cra, pm = self.login('cra'), self.login('pm')
        self.ok(self.upload(pm, TDIR, '项目层.pdf', b'x'))
        self.ok(self.upload(cra, S1, '中心1.pdf', b'x'))
        st, data, rev = self.state(cra)
        self.assertEqual(st, 200)
        items = {x['key']: x['value'] for x in data['items']}
        projs = json.loads(items['etmf_projects'])
        self.assertEqual([p['code'] for p in projs], ['P1'])
        self.assertEqual([s['name'] for s in projs[0]['sites']], ['site01-北京医院'])
        remarks = [json.loads(v[len('[[ETMF_META]]'):])['fileName'] for k, v in items.items()
                   if k.startswith('etmf_remark_') and not k.startswith('etmf_remark_fs:')]
        self.assertIn('中心1.pdf', remarks)
        self.assertNotIn('项目层.pdf', remarks)                                    # CRA 看不到项目层文件的元数据
        self.assertIn('etmf_remark_fs:' + self.pid, items)
        roles = json.loads(items['etmf_roles_site'])
        self.assertEqual([r['siteName'] for r in roles], ['site01-北京医院'])
        st, data, rev2 = self.state(cra, rev)
        self.assertEqual((st, rev2), (204, rev))
        self.ok(self.upload(pm, S1, '新变化.pdf', b'x'))
        st, data, rev3 = self.state(cra, rev)
        self.assertEqual(st, 200)
        self.assertNotEqual(rev3, rev)

    def test_state_writes(self):
        cra = self.login('cra')
        key1 = 'etmf_placeholder_v1:' + S1
        key2 = 'etmf_placeholder_v1:' + S2
        self.ok(cra.request('PUT', '/api/state/' + q(key1, safe=''), {'value': '[{"name":"缺失.pdf"}]'}))
        st, _ = cra.request('PUT', '/api/state/' + q(key2, safe=''), {'value': '[]'})
        self.assertEqual(st, 403)
        st, p = cra.request('PUT', '/api/state/etmf_projects', {'value': '[]'})
        self.assertEqual((st, p.get('ignored')), (200, True))
        st, data, _ = self.state(cra)
        items = {x['key']: x['value'] for x in data['items']}
        self.assertEqual(items[key1], '[{"name":"缺失.pdf"}]')
        self.assertNotEqual(items['etmf_projects'], '[]')
        self.ok(cra.request('DELETE', '/api/state/' + q(key1, safe='')))
        st, data, _ = self.state(cra)
        self.assertNotIn(key1, {x['key'] for x in data['items']})
        other = self.login('other')
        st, _ = other.request('PUT', '/api/state/etmf_audit', {'value': '[]'})
        self.assertEqual(st, 403)
        self.ok(cra.request('POST', '/api/state/seed', {'items': [{'key': 'etmf_projects', 'value': '[]'}]}))


class MxConnectionPoolTests(Phase3Base):
    def test_reads_reuse_connections_and_survive_stale_ones(self):
        svc = self.app.service
        svc.list_dir(TDIR)                                   # 预热（含服务账号登录）
        before = self.mx.connections
        for _ in range(20):
            svc.list_dir(TDIR)
        self.assertLessEqual(self.mx.connections - before, 1, '只读请求应复用长连接')
        # MxsDoc 把空闲连接关掉了：下一次请求自动换新连接重试，不报错
        for sock in list(self.mx.open_socks):
            try:
                sock.shutdown(2)
            except OSError:
                pass
        self.assertEqual([x['name'] for x in svc.list_dir(TDIR)][:1], ['方案v1.pdf'])

    def test_writes_use_fresh_connection(self):
        pm = self.login('pm')
        self.ls(pm, TDIR)
        before = self.mx.connections
        self.ok(pm.request('POST', '/api/fs/rename', {'path': TDIR, 'name': '方案v1.pdf', 'new_name': '方案v1-改名.pdf'}))
        self.ok(pm.request('POST', '/api/fs/rename', {'path': TDIR, 'name': '方案v1-改名.pdf', 'new_name': '方案v1.pdf'}))
        # 两次重命名各用一条新连接（加上列目录可能复用旧连接）
        self.assertGreaterEqual(self.mx.connections - before, 2)
        self.assertIn('方案v1.pdf', self.mx.names(TDIR))


class MxProtectionTests(Phase3Base):
    """保护 MxsDoc：同一目录缓存期内只读一次；所有人加起来同时最多 N 个请求。"""
    LIST_CACHE_SECONDS = 30
    LIST = '/DocSystem/Repos/getSubDocListRS.do'

    def n_list(self):
        return self.mx.call_counts.get(self.LIST, 0)

    def test_same_dir_read_once_and_fresh_after_etmf_write(self):
        pm = self.login('pm')
        d = P + '/' + TRIAL + '/04 管理当局批件'
        self.mx.mkdirs(d); self.mx.dirs.setdefault(d, [])
        self.ls(pm, d)
        n = self.n_list()
        for _ in range(5):
            self.ls(pm, d)
        self.assertEqual(self.n_list(), n, '缓存期内重复读同一目录不应再访问 MxsDoc')
        # 通过 eTMF 上传后立刻能看到（缓存被作废）
        self.ok(self.upload(pm, d, '批件.pdf', b'x'))
        self.assertIn('批件.pdf', [x['name'] for x in self.ls(pm, d)])
        # 有人直接在 MxsDoc 网页上放了同名文件：列表可能还是缓存，但上传前的同名检查读实时结果
        self.mx.add_file(d, '网页上传.pdf', b'y')
        st, p = self.upload(pm, d, '网页上传.pdf', b'z')
        self.assertEqual((st, p['error']['code']), (409, 'exists'))

    def test_concurrent_reads_share_one_request(self):
        from concurrent.futures import ThreadPoolExecutor
        svc = self.app.service
        d = P + '/' + TRIAL + '/05 项目管理'
        self.mx.mkdirs(d); self.mx.dirs.setdefault(d, [])
        svc.list_dir(TDIR)                                   # 预热登录
        self.mx.delay = 0.3
        try:
            n = self.n_list()
            with ThreadPoolExecutor(10) as ex:
                res = list(ex.map(lambda _: svc.list_dir(d), range(10)))
            self.assertEqual(self.n_list() - n, 1, '10 人同时读同一目录只访问 MxsDoc 一次')
            self.assertTrue(all(r == [] for r in res))
        finally:
            self.mx.delay = 0

    def test_global_concurrency_limit(self):
        from concurrent.futures import ThreadPoolExecutor
        svc = self.app.service
        dirs = []
        for i in range(30):
            d = '%s/%s/zz-并发测试-%02d' % (P, TRIAL, i)
            self.mx.mkdirs(d); self.mx.dirs.setdefault(d, []); dirs.append(d)
        svc.list_dir(TDIR)
        self.mx.delay = 0.1
        self.mx.max_active = 0
        try:
            with ThreadPoolExecutor(30) as ex:
                list(ex.map(lambda d: svc.list_dir(d, fresh=True), dirs))
        finally:
            self.mx.delay = 0
        limit = self.app.mx.max_concurrency
        self.assertLessEqual(self.mx.max_active, limit)
        self.assertGreaterEqual(self.mx.max_active, 2)       # 确实是并行的，只是有上限


class FrontendBuildTests(unittest.TestCase):
    def test_patches_apply(self):
        import subprocess, sys
        tool = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools', 'build_frontend.py')
        r = subprocess.run([sys.executable, tool, '--check'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_committed_page_is_up_to_date(self):
        import importlib.util
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location('build_frontend', os.path.join(repo, 'tools', 'build_frontend.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with open(os.path.join(repo, 'deploy', 'web-next', 'index.html'), encoding='utf-8') as f:
            self.assertEqual(f.read(), mod.build(), '页面没有重新生成：请运行 python3 tools/build_frontend.py')


class UpgradeTests(unittest.TestCase):
    def test_v1_database_upgrades_with_backup(self):
        from etmf.db import Database, SCHEMA_FILE
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, 'old.db')
        conn = sqlite3.connect(path)
        with open(SCHEMA_FILE, encoding='utf-8') as f:
            conn.executescript(f.read())
        conn.execute("INSERT INTO users(account, created_at, updated_at) VALUES('keep@x', 't', 't')")
        conn.commit()
        conn.close()
        bdir = os.path.join(tmp, 'backup')
        Database(path).init_schema(bdir)
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0], '2')
        self.assertEqual(conn.execute("SELECT account FROM users").fetchone()[0], 'keep@x')
        conn.execute("SELECT * FROM compat_state").fetchall()
        conn.close()
        backups = os.listdir(bdir)
        self.assertEqual(len(backups), 1)
        b = sqlite3.connect(os.path.join(bdir, backups[0]))
        self.assertEqual(b.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0], '1')
        b.close()
        Database(path).init_schema(bdir)                         # 再启动一次：不重复升级、不重复备份
        self.assertEqual(len(os.listdir(bdir)), 1)


if __name__ == '__main__':
    unittest.main()
