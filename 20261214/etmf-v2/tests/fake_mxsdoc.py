"""假 MxsDoc（标准库实现），供自动化测试使用。

实现 v1.27 用到的接口子集，内存文件系统，可注入失败。后续阶段逐步扩充（上传/删除/重命名等）。
"""
import email.parser
import email.policy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def parse_multipart(ctype, body):
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b'Content-Type: ' + ctype.encode() + b'\r\n\r\n' + body)
    out = {}
    for part in msg.iter_parts():
        name = part.get_param('name', header='content-disposition')
        payload = part.get_payload(decode=True) or b''
        fn = part.get_filename()
        out[name] = {'filename': fn, 'data': payload} if fn else payload.decode('utf-8')
    return out


class FakeMxsDoc:
    def __init__(self):
        self.users = {}                 # account -> password（明文，测试用）
        self.codes = {}                 # authCode -> account
        self.dirs = {'/': []}           # 目录路径 -> [ {name,type,id,size,remark} ]
        self.calls = []                 # (path, fields)
        self.blobs = {}                 # 文件 id -> 内容（测试用）
        self.downloads = 0
        self.connections = 0            # 收到的 TCP 连接数（测试连接复用）
        self.open_socks = []
        self.delay = 0.0                # 每个接口请求的模拟延迟（秒）
        self.active = self.max_active = 0
        self.call_counts = {}           # 接口路径 -> 调用次数
        self.stat_lock = threading.Lock()
        self.fail_next = {}             # 接口路径 -> 次数（返回 status=fail）
        self.next_id = 1000
        # 哪种原生改名方式可用（与生产一致：renameDoc.do 只认网页会话，用授权码调用返回「用户未登录」）
        # copy_rs = copyDocRS.do(isMove=1)；rs = renameDocRS.do；move_rs = moveDocRS.do；
        # query = renameDoc.do?authCode=；None = 都不行
        self.rename_via = 'copy_rs'
        self.lock = threading.Lock()
        self.server = None

    # ---- 测试辅助 ----
    def add_user(self, account, password):
        self.users[account] = password

    def mkdirs(self, path):
        parts = [p for p in path.split('/') if p]
        cur = ''
        for p in parts:
            parent = cur or '/'
            cur = cur + '/' + p
            self.dirs.setdefault(parent, [])
            if not any(x['name'] == p and x['type'] == 2 for x in self.dirs[parent]):
                self.dirs[parent].append({'name': p, 'type': 2, 'id': self._id()})
            self.dirs.setdefault(cur, [])

    def add_file(self, dir_path, name, data=b'x' * 100, remark='', file_id=None):
        self.mkdirs(dir_path)
        fid = file_id or self._id()
        self.dirs[dir_path].append({'name': name, 'type': 1, 'id': fid, 'size': len(data), 'remark': remark,
                                    'latestEditTime': 1})
        self.blobs[fid] = data
        return fid

    def remove(self, dir_path, name):
        self.dirs[dir_path] = [x for x in self.dirs[dir_path] if x['name'] != name]

    def names(self, dir_path):
        return sorted(x['name'] for x in self.dirs.get(dir_path, []))

    def _id(self):
        self.next_id += 1
        return self.next_id

    # ---- 接口实现 ----
    def handle(self, path, f, query_auth=False):
        self.calls.append((path, {k: v for k, v in f.items() if k not in ('pwd',)}))
        if self.fail_next.get(path):
            self.fail_next[path] -= 1
            return {'status': 'fail', 'msgInfo': '模拟失败'}
        if path == '/DocSystem/Bussiness/getAuthCode.do':
            import base64
            acc = f.get('userName', '')
            try:
                pwd = base64.b64decode(f.get('pwd', '')).decode('utf-8')
            except Exception:
                pwd = None
            if acc in self.users and self.users[acc] == pwd:
                code = 'code-%s-%d' % (acc, self._id())
                self.codes[code] = acc
                return {'status': 'ok', 'data': code}
            return {'status': 'fail', 'msgInfo': '用户名或密码错误'}
        if f.get('authCode') not in self.codes:
            return {'status': 'fail', 'msgInfo': '无效授权码: AuthCode [%s] on [127.0.0.1] not exists' % f.get('authCode')}
        if path == '/DocSystem/Repos/getSubDocListRS.do':
            p = (f.get('path') or '/').rstrip('/') or '/'
            if p not in self.dirs:
                return {'status': 'fail', 'msgInfo': '目录不存在'}
            out = []
            for x in self.dirs[p]:
                d = {k: v for k, v in x.items() if k != 'remark' or v}
                d.setdefault('docId', x['id'])
                d['path'] = p
                d.pop('id', None)                         # 真实 MxsDoc 列表里没有 id 字段，只有 docId
                out.append(d)
            return {'status': 'ok', 'data': out}
        if path == '/DocSystem/Doc/getDocRS.do':
            p = (f.get('path') or '/').rstrip('/') or '/'
            for x in self.dirs.get(p, []):
                if x['name'] == f.get('name'):
                    return {'status': 'ok', 'data': dict(x)}
            return {'status': 'fail', 'msgInfo': '文件不存在'}
        if path == '/DocSystem/Doc/addDocRS.do':
            parent = (f.get('path') or '/').rstrip('/') or '/'
            name = f.get('name') or ''
            if parent not in self.dirs:
                return {'status': 'fail', 'msgInfo': '父目录不存在'}
            if any(x['name'] == name for x in self.dirs[parent]):
                return {'status': 'fail', 'msgInfo': name + ' 已存在'}
            if str(f.get('type')) == '2':
                self.mkdirs((parent if parent != '/' else '') + '/' + name)
            else:
                self.dirs[parent].append({'name': name, 'type': 1, 'id': self._id(), 'size': 0, 'remark': ''})
            return {'status': 'ok', 'msgData': '1'}
        if path == '/DocSystem/Doc/uploadDocRS.do':
            d = (f.get('path') or '/').rstrip('/') or '/'
            if d not in self.dirs:
                return {'status': 'fail', 'msgInfo': '目录不存在'}
            up = f.get('uploadFile') or {}
            data = up.get('data', b'') if isinstance(up, dict) else b''
            name = f.get('name') or up.get('filename')
            old = next((x for x in self.dirs[d] if x['name'] == name and x['type'] == 1), None)
            if old:
                old.update(size=len(data), latestEditTime=old.get('latestEditTime', 0) + 1)
                self.blobs[old['id']] = data
                return {'status': 'ok', 'data': {'docId': old['id'], 'name': name}}
            item = {'name': name, 'type': 1, 'id': self._id(), 'size': len(data), 'latestEditTime': 1}
            self.blobs[item['id']] = data
            item['docId'] = item['id']
            self.dirs[d].append(item)
            return {'status': 'ok', 'data': {'docId': item['id'], 'name': name}}
        rename_paths = {'rs': '/DocSystem/Doc/renameDocRS.do', 'move_rs': '/DocSystem/Doc/moveDocRS.do',
                        'copy_rs': '/DocSystem/Doc/copyDocRS.do'}
        if path in rename_paths.values() and path != rename_paths.get(self.rename_via):
            return {'__http': 404}
        if path == '/DocSystem/Doc/renameDoc.do' and not (self.rename_via == 'query' and query_auth):
            return {'status': 'fail', 'msgInfo': '用户未登录，请先登录！'}
        if path in ('/DocSystem/Doc/deleteDocRS.do', '/DocSystem/Doc/renameDoc.do', '/DocSystem/Doc/getDocFileLinkRS.do',
                    '/DocSystem/Doc/renameDocRS.do', '/DocSystem/Doc/moveDocRS.do', '/DocSystem/Doc/copyDocRS.do'):
            if path.endswith('copyDocRS.do'):
                if str(f.get('isMove')) != '1' or f.get('srcPath') != f.get('dstPath'):
                    return {'status': 'fail', 'msgInfo': '假 MxsDoc 只实现同目录移动'}
                f = dict(f, path=f.get('srcPath'), name=f.get('srcName'))
            d = (f.get('path') or '/').rstrip('/') or '/'
            item = next((x for x in self.dirs.get(d, []) if x['name'] == f.get('name')), None)
            if not item:
                return {'status': 'fail', 'msgInfo': '文件不存在'}
            if path.endswith('deleteDocRS.do'):
                self.dirs[d].remove(item)
                if item['type'] == 2:
                    full = (d if d != '/' else '') + '/' + item['name']
                    for k in [k for k in self.dirs if k == full or k.startswith(full + '/')]:
                        del self.dirs[k]
                return {'status': 'ok'}
            if 'rename' in path or 'move' in path or 'copy' in path:
                new = f.get('dstName')
                if any(x['name'] == new for x in self.dirs[d]):
                    return {'status': 'fail', 'msgInfo': new + ' 已存在'}
                if item['type'] == 2:
                    base = (d if d != '/' else '') + '/'
                    old_full, new_full = base + item['name'], base + new
                    for k in [k for k in self.dirs if k == old_full or k.startswith(old_full + '/')]:
                        self.dirs[new_full + k[len(old_full):]] = self.dirs.pop(k)
                item['name'] = new
                return {'status': 'ok'}
            return {'status': 'ok', 'data': '/DocSystem/Doc/downloadDoc/fake/%s' % item['id']}
        return {'status': 'fail', 'msgInfo': '未实现的接口 ' + path}

    def start(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'          # 和真实 MxsDoc（Tomcat）一样支持长连接

            def setup(self):
                super().setup()
                fake.connections += 1
                fake.open_socks.append(self.connection)

            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                prefix = '/DocSystem/Doc/downloadDoc/fake/'
                data = None
                if path.startswith(prefix):
                    try:
                        data = fake.blobs.get(int(path[len(prefix):]))
                    except ValueError:
                        data = None
                if data is None:
                    self.send_response(404)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                fake.downloads += 1
                self.send_response(200)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                n = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(n)
                fields = parse_multipart(self.headers.get('Content-Type', ''), body)
                path = urlsplit(self.path).path
                with fake.stat_lock:
                    fake.active += 1
                    fake.max_active = max(fake.max_active, fake.active)
                    fake.call_counts[path] = fake.call_counts.get(path, 0) + 1
                try:
                    if fake.delay:
                        time.sleep(fake.delay)          # 模拟网络延迟（测并发上限）
                finally:
                    with fake.stat_lock:
                        fake.active -= 1
                with fake.lock:
                    res = fake.handle(urlsplit(self.path).path, fields, 'authCode=' in (urlsplit(self.path).query or ''))
                if res.get('__http'):
                    self.send_response(res['__http'])
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                data = json.dumps(res, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return 'http://127.0.0.1:%d' % self.server.server_address[1]

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
