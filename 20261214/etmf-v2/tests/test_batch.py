"""2026-12-16 修正：重命名走 MxsDoc 原生授权码接口（copyDocRS.do isMove=1）、管理员批量重命名、管理员批量归档。"""
import unittest

from test_phase3 import P, TRIAL, Phase3Base

LEAF = P + '/' + TRIAL + '/02 研究者手册/02.01 研究者手册'
PARENT = P + '/' + TRIAL + '/02 研究者手册'


class RenameMethodTests(Phase3Base):
    def setUp(self):
        self.mx.mkdirs(LEAF)

    def tearDown(self):
        self.mx.rename_via = 'copy_rs'
        self.app.files._rename_method = None
        self.app.config.mx_rename_method = 'auto'

    def calls_to(self, suffix):
        return [p for p, _ in self.mx.calls if p.endswith(suffix)]

    def test_uses_copyDocRS_with_isMove(self):
        a = self.login('admin')
        self.ok(self.upload(a, LEAF, 'r1.pdf', b'x'))
        before = len(self.calls_to('renameDoc.do'))
        self.ok(a.request('POST', '/api/fs/rename', {'path': LEAF, 'name': 'r1.pdf', 'new_name': 'r1-新.pdf'}))
        self.assertIn('r1-新.pdf', self.mx.names(LEAF))
        f = [f for p, f in self.mx.calls if p.endswith('copyDocRS.do')][-1]
        self.assertEqual((str(f['isMove']), f['srcName'], f['dstName']), ('1', 'r1.pdf', 'r1-新.pdf'))
        self.assertEqual(len(self.calls_to('renameDoc.do')), before)               # 不再调用只认网页会话的旧接口
        self.assertEqual(self.app.files._rename_method, 'copy_rs')

    def test_falls_back_and_remembers(self):
        self.mx.rename_via = 'move_rs'
        a = self.login('admin')
        self.ok(self.upload(a, LEAF, 'r2.pdf', b'x'))
        self.ok(a.request('POST', '/api/fs/rename', {'path': LEAF, 'name': 'r2.pdf', 'new_name': 'r2b.pdf'}))
        self.assertEqual(self.app.files._rename_method, 'move_rs')
        n = len(self.calls_to('copyDocRS.do'))
        self.ok(a.request('POST', '/api/fs/rename', {'path': LEAF, 'name': 'r2b.pdf', 'new_name': 'r2c.pdf'}))
        self.assertEqual(len(self.calls_to('copyDocRS.do')), n)           # 记住了能用的方式，不再逐个尝试
        self.assertIn('r2c.pdf', self.mx.names(LEAF))

    def test_no_native_method_reports_clearly(self):
        self.mx.rename_via = None
        a = self.login('admin')
        self.ok(self.upload(a, LEAF, 'r3.pdf', b'x'))
        st, p = a.request('POST', '/api/fs/rename', {'path': LEAF, 'name': 'r3.pdf', 'new_name': 'r3b.pdf'})
        self.assertEqual(st, 422, p)
        self.assertIn('MxsDoc 网页上改名', p['error']['message'])
        self.assertIn('r3.pdf', self.mx.names(LEAF))
        self.assertIsNotNone(self.row(LEAF, 'r3.pdf'))                     # 库里没有误改

    def test_fixed_method_from_config(self):
        self.app.config.mx_rename_method = 'rs'
        a = self.login('admin')
        self.ok(self.upload(a, LEAF, 'r4.pdf', b'x'))
        st, _ = a.request('POST', '/api/fs/rename', {'path': LEAF, 'name': 'r4.pdf', 'new_name': 'r4b.pdf'})
        self.assertEqual(st, 422)                                         # 固定成 rs，但假 MxsDoc 只支持 copy_rs
        self.mx.rename_via = 'rs'
        self.ok(a.request('POST', '/api/fs/rename', {'path': LEAF, 'name': 'r4.pdf', 'new_name': 'r4b.pdf'}))


class BatchRenameTests(Phase3Base):
    def setUp(self):
        self.D = LEAF + '-批量改名-' + self._testMethodName          # 每个测试用自己的文件夹，互不影响
        self.mx.mkdirs(self.D)
        for n in ('V1.0_方案.pdf', 'V1.0_附件.pdf', '其它.pdf'):
            self.mx.add_file(self.D, n)

    def test_batch_rename_and_metadata_follow(self):
        a = self.login('admin')
        self.ls(a, self.D)
        st, p = a.request('POST', '/api/fs/batch-rename?op=b1', {'path': self.D, 'items': [
            {'name': 'V1.0_方案.pdf', 'new_name': 'V2.0_方案.pdf'},
            {'name': 'V1.0_附件.pdf', 'new_name': 'V2.0_附件.pdf'}]})
        self.assertEqual(st, 200, p)
        self.assertEqual((p['data']['ok'], p['data']['failed']), (2, 0))
        self.assertEqual(self.mx.names(self.D), ['V2.0_方案.pdf', 'V2.0_附件.pdf', '其它.pdf'])
        self.assertIsNotNone(self.row(self.D, 'V2.0_方案.pdf'))
        self.assertIsNone(self.row(self.D, 'V1.0_方案.pdf'))
        with self.app.db.session() as conn:
            self.assertTrue(conn.execute("SELECT 1 FROM audit_logs WHERE action='batch_rename'").fetchone())

    def test_validation_is_all_or_nothing(self):
        a = self.login('admin')
        st, p = a.request('POST', '/api/fs/batch-rename', {'path': self.D, 'items': [
            {'name': 'V1.0_方案.pdf', 'new_name': '新.pdf'},
            {'name': 'V1.0_附件.pdf', 'new_name': '新.pdf'},                # 两个改成同一个名字
            {'name': '其它.pdf', 'new_name': 'V1.0_方案.pdf'}]})           # 改成已有的名字
        self.assertEqual(st, 409, p)
        self.assertEqual(len(p['error']['problems']), 2)
        self.assertEqual(self.mx.names(self.D), ['V1.0_方案.pdf', 'V1.0_附件.pdf', '其它.pdf'])   # 一个都没改

    def test_admin_only_and_leaf_only(self):
        pm = self.login('pm')
        st, _ = pm.request('POST', '/api/fs/batch-rename', {'path': self.D, 'items': [
            {'name': '其它.pdf', 'new_name': 'x.pdf'}]})
        self.assertEqual(st, 403)
        a = self.login('admin')
        st, p = a.request('POST', '/api/fs/batch-rename', {'path': PARENT, 'items': [
            {'name': 'x', 'new_name': 'y'}]})
        self.assertEqual(st, 400)
        self.assertIn('最后一级文件夹', p['error']['message'])


class BatchArchiveTests(Phase3Base):
    def setUp(self):
        self.D = LEAF + '-批量归档-' + self._testMethodName          # 每个测试用自己的文件夹，互不影响
        self.mx.mkdirs(self.D)
        for n in ('a.pdf', 'b.pdf', 'c.pdf', 'd.pdf'):
            self.mx.add_file(self.D, n)

    def test_archive_any_unarchived_status(self):
        a = self.login('admin')
        items = {x['name']: x for x in self.ls(a, self.D)}
        # b 先批准、c 先驳回：都可以直接批量归档（用户决定：所有未归档的都可以）
        for n, stt in (('b.pdf', 'approved'), ('c.pdf', 'rejected')):
            self.ok(a.request('POST', '/api/fs/meta', {'path': self.D, 'name': n,
                                                       'meta': {'status': stt, '_rv': items[n]['etmfRv']}}))
        items = {x['name']: x for x in self.ls(a, self.D)}
        st, p = a.request('POST', '/api/fs/batch-archive', {'path': self.D, 'comment': '年度归档', 'items': [
            {'name': n, 'rv': items[n]['etmfRv']} for n in ('a.pdf', 'b.pdf', 'c.pdf')]})
        self.assertEqual(st, 200, p)
        self.assertEqual(p['data']['ok'], 3)
        for n, frm in (('a.pdf', 'submitted'), ('b.pdf', 'approved'), ('c.pdf', 'rejected')):
            r = self.row(self.D, n)
            self.assertEqual((r['status'], r['reviewed_by'], r['review_comment']), ('archived', 'zhangdie@tgrx.local', '年度归档'))
            with self.app.db.session() as conn:
                ap = conn.execute("SELECT * FROM file_approvals WHERE file_id=? ORDER BY id DESC LIMIT 1", (r['id'],)).fetchone()
            self.assertEqual((ap['action'], ap['from_status']), ('archived', frm))
        self.assertEqual(self.row(self.D, 'd.pdf')['status'], 'submitted')    # 没勾选的不动
        meta = self.meta_of({x['name']: x for x in self.ls(a, self.D)}['a.pdf'])
        self.assertEqual(meta['status'], 'archived')                          # 页面看到的元数据同步变化

    def test_stale_version_and_already_archived_skipped(self):
        a = self.login('admin')
        items = {x['name']: x for x in self.ls(a, self.D)}
        self.ok(a.request('POST', '/api/fs/batch-archive', {'path': self.D, 'items': [{'name': 'a.pdf'}]}))
        st, p = a.request('POST', '/api/fs/batch-archive', {'path': self.D, 'items': [
            {'name': 'a.pdf'}, {'name': 'b.pdf', 'rv': items['b.pdf']['etmfRv'] + 5}, {'name': 'c.pdf'}]})
        self.assertEqual(st, 200, p)
        res = {r['name']: r for r in p['data']['results']}
        self.assertFalse(res['a.pdf']['ok'])
        self.assertIn('其他人修改', res['b.pdf']['error'])
        self.assertTrue(res['c.pdf']['ok'])
        self.assertEqual(self.row(self.D, 'b.pdf')['status'], 'submitted')

    def test_admin_only(self):
        pm = self.login('pm')
        st, _ = pm.request('POST', '/api/fs/batch-archive', {'path': self.D, 'items': [{'name': 'a.pdf'}]})
        self.assertEqual(st, 403)


if __name__ == '__main__':
    unittest.main()
