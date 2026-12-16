"""2026-12-16：打开文件提速——服务端文件缓存（打开过 / 刚上传的文件再打开不经外网 MxsDoc）、Range 分段读取、预览类型。"""
import unittest

from test_phase3 import P, TRIAL, Phase3Base, q

D = P + '/' + TRIAL + '/03 缓存测试/03.01 缓存'


class FileCacheTests(Phase3Base):
    def setUp(self):
        self.mx.mkdirs(D)

    def dl(self, c, name, purpose='preview', headers=None):
        url = '/api/fs/download?path=%s&name=%s&purpose=%s' % (q(D), q(name), purpose)
        if headers:
            import http.client
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
            conn.request('GET', url, headers=dict(headers, Cookie=c.cookie))
            r = conn.getresponse()
            body = r.read()
            conn.close()
            return r.status, body, dict(r.getheaders())
        return self.raw_get(c, url)

    def test_second_open_served_from_cache(self):
        a = self.login('admin')
        data = bytes(range(256)) * 400
        self.mx.add_file(D, '大文件.pdf', data)
        n0 = self.mx.downloads
        st, body, h = self.dl(a, '大文件.pdf')
        self.assertEqual((st, body), (200, data))
        self.assertEqual(h['Content-Type'], 'application/pdf')            # 预览按扩展名给类型，浏览器能直接显示
        self.assertEqual(self.mx.downloads, n0 + 1)
        st, body, h = self.dl(a, '大文件.pdf', purpose='download')
        self.assertEqual((st, body), (200, data))
        self.assertEqual(self.mx.downloads, n0 + 1)                       # 第二次没有再从 MxsDoc 下载
        self.assertEqual(h.get('Accept-Ranges'), 'bytes')
        self.assertIn('attachment', h['Content-Disposition'])

    def test_range_request(self):
        a = self.login('admin')
        data = b'0123456789' * 100
        self.mx.add_file(D, 'r.pdf', data)
        self.dl(a, 'r.pdf')
        st, body, h = self.dl(a, 'r.pdf', headers={'Range': 'bytes=10-19'})
        self.assertEqual((st, body, h['Content-Range']), (206, data[10:20], 'bytes 10-19/1000'))
        st, body, _ = self.dl(a, 'r.pdf', headers={'Range': 'bytes=-5'})
        self.assertEqual((st, body), (206, data[-5:]))
        st, _, _ = self.dl(a, 'r.pdf', headers={'Range': 'bytes=5000-'})
        self.assertEqual(st, 416)

    def test_upload_warms_cache_and_replace_never_serves_old(self):
        pm = self.login('pm')
        self.ok(self.upload(pm, D, '新传.pdf', b'version-one'))
        n0 = self.mx.downloads
        st, body, _ = self.dl(pm, '新传.pdf')
        self.assertEqual((st, body), (200, b'version-one'))
        self.assertEqual(self.mx.downloads, n0)                           # 刚上传的文件，第一次打开就不经 MxsDoc
        self.ok(self.upload(pm, D, '新传.pdf', b'version-two!', mode='replace'))
        st, body, _ = self.dl(pm, '新传.pdf')
        self.assertEqual(body, b'version-two!')                           # 替换后不会读到旧内容

    def test_changed_in_mxsdoc_web_not_stale(self):
        a = self.login('admin')
        fid = self.mx.add_file(D, '外部改.pdf', b'old-content')
        self.dl(a, '外部改.pdf')
        item = next(x for x in self.mx.dirs[D] if x['id'] == fid)
        item.update(latestEditTime=item['latestEditTime'] + 1)           # 有人在 MxsDoc 网页上更新了文件
        self.mx.blobs[fid] = b'new-content'
        st, body, _ = self.dl(a, '外部改.pdf')
        self.assertEqual(body, b'new-content')

    def test_permission_still_checked_on_cache_hit(self):
        a = self.login('admin')
        self.mx.add_file(D, '权限.pdf', b'secret')
        self.dl(a, '权限.pdf')
        cra = self.login('cra')
        st, _, _ = self.dl(cra, '权限.pdf')
        self.assertEqual(st, 403)
        nodl = self.login('nodl')
        st, _, _ = self.dl(nodl, '权限.pdf', purpose='download')
        self.assertEqual(st, 403)                                         # 没有下载权限，缓存命中也不给下载

    def test_eviction_keeps_under_limit(self):
        from etmf.filecache import FileCache
        import os
        import tempfile
        d = tempfile.mkdtemp()
        fc = FileCache(d, 1)                                              # 上限 1MB，单文件最多 256KB
        src = os.path.join(d, 'src')
        with open(src, 'wb') as f:
            f.write(b'x' * 200 * 1024)
        for i in range(8):
            self.assertTrue(fc.put_file(fc.key('/d', 'f%d' % i, 1, 1), src, 200 * 1024))
        self.assertLessEqual(fc.info()['used_mb'], 1.0)
        self.assertIsNotNone(fc.get(fc.key('/d', 'f7', 1, 1)))           # 最新放进去的还在
        self.assertIsNone(fc.get(fc.key('/d', 'f0', 1, 1)))              # 最早的被淘汰
        self.assertIsNone(fc.writer('k', 300 * 1024))                    # 超过单文件上限不缓存


if __name__ == '__main__':
    unittest.main()
