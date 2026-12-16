"""MxsDoc 客户端（服务端调用，浏览器不再直连）。

- 只允许访问配置的 MxsDoc 主机的 /DocSystem/ 路径（重定向也检查），防 SSRF。
- 请求格式与 v1.27 前端一致：multipart/form-data 表单，authCode 作为表单字段。
- ServiceReader：只读服务账号（决定 D1），只暴露 list_dir / get_doc，物理上不能写。
"""
import base64
import http.client
import json
import os
import queue
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlencode, urlparse


def is_auth_code_error(msg):
    """实测（2026-12-14）：授权码无效/过期时 msgInfo 为 "无效授权码: AuthCode [...] on [ip] not exists"。"""
    m = str(msg or '')
    return '无效授权码' in m or ('AuthCode' in m and 'not exists' in m)


class MxError(Exception):
    """kind: network（连不上/超时） | auth（账号或密码错误） | auth_code（授权码无效/过期） | fail（业务失败）"""

    def __init__(self, kind, message, raw=None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.raw = raw


def _ssl_context(insecure):
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    for path in ('/etc/ssl/certs/ca-certificates.crt', '/etc/ssl/cert.pem', '/etc/pki/tls/certs/ca-bundle.crt'):
        if os.path.exists(path):
            try:
                return ssl.create_default_context(cafile=path)
            except Exception:
                pass
    return ssl.create_default_context()


def encode_multipart(fields):
    boundary = '----etmf' + uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        if v is None:
            continue
        out.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n' % (boundary, k)).encode('utf-8'))
        out.append(str(v).encode('utf-8'))
        out.append(b'\r\n')
    out.append(('--%s--\r\n' % boundary).encode('utf-8'))
    return b''.join(out), 'multipart/form-data; boundary=' + boundary


def encode_password(pwd):
    # 等价于前端 btoa(unescape(encodeURIComponent(pwd)))：UTF-8 字节的 base64
    return base64.b64encode(pwd.encode('utf-8')).decode('ascii')


# 只读接口：可以复用长连接，连接被 MxsDoc 关掉时自动重试一次
READ_PATHS = frozenset(('/DocSystem/Bussiness/getAuthCode.do', '/DocSystem/Repos/getSubDocListRS.do',
                        '/DocSystem/Doc/getDocRS.do', '/DocSystem/Doc/getDocFileLinkRS.do'))
_STALE_ERRORS = (http.client.RemoteDisconnected, http.client.CannotSendRequest, http.client.BadStatusLine,
                 BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class _ConnPool:
    """到 MxsDoc 的长连接池。原来每个请求都新建 TCP（https 还要重新握手），仪表盘扫几百个目录时很慢。"""

    def __init__(self, base, ctx, size=16):
        u = urlparse(base)
        self.https = u.scheme == 'https'
        self.host = u.hostname
        self.port = u.port
        self.ctx = ctx
        self.size = size
        self.q = queue.LifoQueue()

    def new(self, timeout):
        if self.https:
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self.ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def get(self, timeout):
        try:
            c = self.q.get_nowait()
        except queue.Empty:
            return self.new(timeout), False
        c.timeout = timeout
        if c.sock is not None:
            c.sock.settimeout(timeout)
        return c, True

    def put(self, c):
        if self.q.qsize() < self.size:
            self.q.put(c)
        else:
            c.close()

    def close_all(self):
        while True:
            try:
                self.q.get_nowait().close()
            except queue.Empty:
                return


class MxClient:
    def __init__(self, config):
        self.cfg = config
        self.base = config.mx_base_url.rstrip('/')
        self.host = config.mx_allowed_host
        client = self

        class SafeRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not client._allowed(newurl):
                    raise urllib.error.HTTPError(newurl, code, 'redirect blocked', headers, fp)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        ctx = _ssl_context(config.mx_insecure_tls)
        self.opener = urllib.request.build_opener(SafeRedirect(), urllib.request.HTTPSHandler(context=ctx))
        self.pool = _ConnPool(self.base, ctx)
        # 保护 MxsDoc：所有人、所有接口加起来同时最多 N 个请求，多出来的排队等待
        self.max_concurrency = int(getattr(config, 'mx_max_concurrency', 8) or 8)
        self.gate = threading.BoundedSemaphore(self.max_concurrency)
        self.stats = {'calls': 0, 'waited': 0}

    def _allowed(self, url):
        u = urlparse(url)
        return u.scheme in ('http', 'https') and (u.hostname or '').lower() == self.host \
            and (u.path or '').startswith('/DocSystem/')

    def url(self, path):
        return self.base + path

    def post(self, path, fields, timeout=None):
        url = self.url(path)
        if not self._allowed(url):
            raise MxError('fail', '目标地址不在白名单内')
        body, ctype = encode_multipart(fields)
        headers = {'Content-Type': ctype, 'Accept': 'application/json'}
        timeout = timeout or self.cfg.mx_timeout
        try:
            if not self.gate.acquire(blocking=False):
                self.stats['waited'] += 1
                if not self.gate.acquire(timeout=timeout):
                    raise MxError('network', 'MxsDoc 繁忙（排队超时），请稍后重试')
            try:
                self.stats['calls'] += 1
                text = self._post_pooled(url, path in READ_PATHS, body, headers, timeout)
            finally:
                self.gate.release()
        except MxError:
            raise
        except Exception as e:
            raise MxError('network', '无法连接 MxsDoc：%s: %s' % (type(e).__name__, e))
        try:
            data = json.loads(text)
        except ValueError:
            raise MxError('fail', 'MxsDoc 返回了非 JSON 内容：' + text[:200])
        if not isinstance(data, dict):
            raise MxError('fail', 'MxsDoc 返回格式异常')
        return data

    def _post_pooled(self, url, readonly, body, headers, timeout):
        """只读接口复用连接池；写接口每次用新连接（不会因为重试而重复执行）。遇到重定向交给 urllib 处理（白名单检查）。"""
        u = urlparse(url)
        target = u.path + ('?' + u.query if u.query else '')
        for attempt in (0, 1):
            if readonly:
                conn, reused = self.pool.get(timeout)
            else:
                conn, reused = self.pool.new(timeout), False
            try:
                conn.request('POST', target, body=body, headers=headers)
                r = conn.getresponse()
                data = r.read()
            except _STALE_ERRORS:
                conn.close()
                if reused and attempt == 0:
                    continue                        # 池里的连接已被 MxsDoc 关闭：换新连接重试一次
                raise
            except Exception:
                conn.close()
                raise
            if r.will_close:
                conn.close()
            else:
                self.pool.put(conn)
            if r.status in (301, 302, 303, 307, 308):
                req = urllib.request.Request(url, data=body, method='POST', headers=headers)
                try:
                    with self.opener.open(req, timeout=timeout) as rr:
                        return rr.read().decode('utf-8', 'replace')
                except urllib.error.HTTPError as e:
                    raise MxError('network', 'MxsDoc 返回 HTTP %s' % e.code)
            if r.status >= 400:
                raise MxError('network', 'MxsDoc 返回 HTTP %s' % r.status)
            return data.decode('utf-8', 'replace')

    # ---- 具体接口 ----
    def get_auth_code(self, user, pwd):
        r = self.post('/DocSystem/Bussiness/getAuthCode.do',
                      {'userName': user, 'pwd': encode_password(pwd), 'type': 1})
        if r.get('status') == 'ok' and r.get('data'):
            return str(r['data'])
        raise MxError('auth', r.get('msgInfo') or '账号或密码不正确', raw=r)

    def list_dir(self, auth_code, path):
        r = self.post('/DocSystem/Repos/getSubDocListRS.do',
                      {'reposId': self.cfg.mx_repos_id, 'path': path or '/', 'authCode': auth_code})
        if r.get('status') != 'ok':
            msg = r.get('msgInfo') or ('目录读取失败：' + (path or '/'))
            raise MxError('auth_code' if is_auth_code_error(msg) else 'fail', msg, raw=r)
        items = r.get('data') or []
        for x in items:
            if x.get('id') is None:
                x['id'] = x.get('fileId', x.get('docId', x.get('uid')))
        return items

    def get_doc(self, auth_code, dir_path, name):
        p = dir_path or ''
        if p and not p.endswith('/'):
            p += '/'
        r = self.post('/DocSystem/Doc/getDocRS.do',
                      {'reposId': self.cfg.mx_repos_id, 'path': p, 'name': name, 'authCode': auth_code})
        if r.get('status') != 'ok' or not r.get('data'):
            if is_auth_code_error(r.get('msgInfo')):
                raise MxError('auth_code', r.get('msgInfo'), raw=r)
            return None
        d = r['data']
        if d.get('id') is None:
            d['id'] = d.get('fileId', d.get('docId', d.get('uid')))
        return d


    def add_dir(self, auth_code, parent, name):
        """新建文件夹（addDocRS type=2）。成功条件与 v1.27 ensureDir 相同：status=ok 或 msgData=='1'。"""
        r = self.post('/DocSystem/Doc/addDocRS.do',
                      {'reposId': self.cfg.mx_repos_id, 'path': parent, 'name': name, 'type': 2,
                       'authCode': auth_code})
        if r.get('status') == 'ok' or str(r.get('msgData')) == '1':
            return True
        msg = r.get('msgInfo') or '后端拒绝创建'
        raise MxError('auth_code' if is_auth_code_error(msg) else 'fail', msg, raw=r)

    def _ok_or_raise(self, r, default_msg):
        if r.get('status') == 'ok':
            return r
        msg = r.get('msgInfo') or default_msg
        raise MxError('auth_code' if is_auth_code_error(msg) else 'fail', msg, raw=r)

    def upload(self, auth_code, dir_path, name, fileobj, size, commit_msg=''):
        """上传（uploadDocRS）。fileobj 流式读取，不整份放进内存。同名时 MxsDoc 覆盖原文件（替换）。
        返回 MxsDoc 的 data（可能含 docId / id）。"""
        url = self.url('/DocSystem/Doc/uploadDocRS.do')
        b = '----etmf' + uuid.uuid4().hex
        fields = {'authCode': auth_code, 'reposId': self.cfg.mx_repos_id, 'path': dir_path, 'name': name,
                  'size': size, 'type': 1}
        if commit_msg:
            fields['commitMsg'] = commit_msg
        head = b''.join(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode('utf-8')
                        for k, v in fields.items())
        fn = name.replace('"', '_').replace('\r', '').replace('\n', '')
        head += ('--%s\r\nContent-Disposition: form-data; name="uploadFile"; filename="%s"\r\n'
                 'Content-Type: application/octet-stream\r\n\r\n' % (b, fn)).encode('utf-8')
        tail = ('\r\n--%s--\r\n' % b).encode('utf-8')

        def body():
            yield head
            while True:
                chunk = fileobj.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
            yield tail

        req = urllib.request.Request(url, data=body(), method='POST', headers={
            'Content-Type': 'multipart/form-data; boundary=' + b, 'Accept': 'application/json',
            'Content-Length': str(len(head) + size + len(tail))})
        try:
            with self.opener.open(req, timeout=max(self.cfg.mx_timeout, 600)) as r:
                text = r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            raise MxError('network', 'MxsDoc 返回 HTTP %s' % e.code)
        except Exception as e:
            raise MxError('network', '上传到 MxsDoc 失败：%s: %s' % (type(e).__name__, e))
        try:
            data = json.loads(text)
        except ValueError:
            raise MxError('fail', 'MxsDoc 返回了非 JSON 内容：' + text[:200])
        self._ok_or_raise(data, '上传失败')
        return data.get('data') if isinstance(data.get('data'), dict) else {}

    def delete(self, auth_code, dir_path, name, is_dir=False):
        p = dir_path if dir_path.endswith('/') else dir_path + '/'
        self._ok_or_raise(self.post('/DocSystem/Doc/deleteDocRS.do', {
            'reposId': self.cfg.mx_repos_id, 'path': p, 'name': name, 'type': 2 if is_dir else 1,
            'authCode': auth_code}), '删除失败')

    # 重命名的「原生」方式（2026-12 发现 renameDoc.do 只认网页登录会话，用授权码调用返回「用户未登录」）。
    # copy_rs 是 MxsDoc 开放接口文档第 6 条：copyDocRS.do，isMove=1 = 移动/重命名，认授权码。
    # 其余为备选；依次尝试，调用后由调用方读目录确认真的改名了；成功的方式记住，之后直接用。
    RENAME_METHODS = ('copy_rs', 'copy_rs_noslash', 'rs', 'move_rs', 'query')

    def rename(self, auth_code, dir_path, name, new_name, is_dir=False, method=None):
        """method: copy_rs = copyDocRS.do（isMove=1，官方文档的重命名方式）；rs = renameDocRS.do；move_rs = moveDocRS.do（同目录移动 = 改名）；
        query = renameDoc.do 且授权码同时放在网址参数里。返回 MxsDoc 的响应；接口不存在或不认授权码时
        抛 MxError(kind='unsupported')，调用方换下一种。"""
        p = dir_path if dir_path.endswith('/') else dir_path + '/'
        fields = {'reposId': self.cfg.mx_repos_id, 'path': p, 'name': name, 'dstName': new_name,
                  'type': 2 if is_dir else 1, 'commitMsg': '重命名: %s -> %s' % (name, new_name),
                  'authCode': auth_code}
        method = method or 'copy_rs'
        if method in ('copy_rs', 'copy_rs_noslash'):
            path = '/DocSystem/Doc/copyDocRS.do'
            if method == 'copy_rs_noslash':
                p = p.rstrip('/') or '/'
            fields = {'reposId': self.cfg.mx_repos_id, 'srcPath': p, 'srcName': name, 'dstPath': p,
                      'dstName': new_name, 'isMove': 1, 'authCode': auth_code,
                      'commitMsg': '重命名: %s -> %s' % (name, new_name)}
        elif method == 'rs':
            path = '/DocSystem/Doc/renameDocRS.do'
        elif method == 'move_rs':
            path = '/DocSystem/Doc/moveDocRS.do'
            fields['dstPath'] = p
        elif method == 'query':
            path = '/DocSystem/Doc/renameDoc.do?' + urlencode({'authCode': auth_code})
        else:
            raise MxError('fail', '未知的重命名方式：%s' % method)
        try:
            r = self.post(path, fields)
        except MxError as e:
            if e.kind == 'network' and ('HTTP 404' in e.message or 'HTTP 405' in e.message):
                raise MxError('unsupported', '%s：接口不存在' % method)
            if e.kind == 'fail' and '非 JSON' in e.message:
                raise MxError('unsupported', '%s：接口不可用' % method)
            raise
        if r.get('status') == 'ok':
            return r
        msg = r.get('msgInfo') or '重命名失败'
        if is_auth_code_error(msg):
            raise MxError('auth_code', msg, raw=r)
        if '未登录' in msg or '未登陆' in msg or '请先登录' in msg:
            raise MxError('unsupported', '%s：%s' % (method, msg), raw=r)
        raise MxError('fail', msg, raw=r)

    def file_link(self, auth_code, dir_path, name):
        """getDocFileLinkRS：返回 /DocSystem/... 相对链接（用户确认可重复使用）。"""
        p = dir_path if dir_path.endswith('/') else dir_path + '/'
        r = self._ok_or_raise(self.post('/DocSystem/Doc/getDocFileLinkRS.do', {
            'reposId': self.cfg.mx_repos_id, 'path': p, 'name': name, 'urlStyle': 'REST',
            'authCode': auth_code}), '获取下载链接失败')
        link = r.get('data')
        if not isinstance(link, str) or not link:
            raise MxError('fail', '获取下载链接失败')
        return link

    def open_link(self, link):
        """打开下载链接，返回 HTTP 响应对象（调用方负责 close）。只允许白名单主机的 /DocSystem/ 路径。"""
        url = link if link.startswith('http') else self.url(link if link.startswith('/') else '/' + link)
        if not self._allowed(url):
            raise MxError('fail', '下载地址不在白名单内')
        try:
            return self.opener.open(urllib.request.Request(url, method='GET'), timeout=max(self.cfg.mx_timeout, 600))
        except urllib.error.HTTPError as e:
            raise MxError('network', 'MxsDoc 下载返回 HTTP %s' % e.code)
        except Exception as e:
            raise MxError('network', '从 MxsDoc 下载失败：%s: %s' % (type(e).__name__, e))


LOCK_HINTS = ('锁定', '稍后重试', 'locked', '正在新增')


def is_lock_msg(msg):
    m = str(msg or '').lower()
    return any(h.lower() in m for h in LOCK_HINTS)


class ServiceReader:
    """只读服务账号。只提供读接口；授权码缓存，失效后自动重新登录一次。"""

    def __init__(self, client, user, password):
        self._client = client
        self.user = user
        self._password = password
        self._code = None
        self._lock = threading.Lock()
        self.last_login_at = None
        self.cache_seconds = float(getattr(client.cfg, 'mx_list_cache_seconds', 30.0) or 0)
        self._cache = {}               # 目录 → (时间, 条目)
        self._inflight = {}            # 目录 → 正在读取（同一目录同时只读一次）
        self._cache_lock = threading.Lock()

    @property
    def configured(self):
        return bool(self.user and self._password)

    def _auth(self, refresh=False):
        if not self.configured:
            raise MxError('auth', '未配置只读服务账号（ETMF_MX_SERVICE_USER / ETMF_MX_SERVICE_PASSWORD）')
        with self._lock:
            if refresh or not self._code:
                self._code = self._client.get_auth_code(self.user, self._password)
                self.last_login_at = time.time()
            return self._code

    def _call(self, fn, *args):
        try:
            return fn(self._auth(), *args)
        except MxError as e:
            if e.kind != 'auth_code':
                raise
            # 授权码过期：重新登录后重试一次
            return fn(self._auth(refresh=True), *args)

    def list_dir(self, path, fresh=False):
        """读目录。同一目录在缓存时间内只真正读一次 MxsDoc（多人同时打开仪表盘时只读一次）；
        fresh=True 跳过缓存（上传前判断同名等必须看实时结果的地方）。返回副本，调用方可以随意修改。"""
        ttl = self.cache_seconds
        if ttl <= 0:
            return self._call(self._client.list_dir, path)
        now = time.monotonic()
        with self._cache_lock:
            hit = self._cache.get(path)
            if not fresh and hit and now - hit[0] < ttl:
                return [dict(x) for x in hit[1]]
            flight = self._inflight.get(path)
            if flight is None or fresh:
                flight = self._inflight[path] = {'event': threading.Event(), 'owner': True}
                mine = True
            else:
                mine = False
        if not mine:
            # 别人正在读同一个目录：等他读完直接用结果
            flight['event'].wait(self._client.cfg.mx_timeout + 5)
            with self._cache_lock:
                hit = self._cache.get(path)
                if hit and time.monotonic() - hit[0] < ttl:
                    return [dict(x) for x in hit[1]]
            return self._call(self._client.list_dir, path)
        try:
            items = self._call(self._client.list_dir, path)
            with self._cache_lock:
                self._cache[path] = (time.monotonic(), [dict(x) for x in items])
                if len(self._cache) > 20000:
                    cutoff = time.monotonic() - ttl
                    for k in [k for k, v in self._cache.items() if v[0] < cutoff]:
                        del self._cache[k]
            return items
        finally:
            with self._cache_lock:
                if self._inflight.get(path) is flight:
                    del self._inflight[path]
            flight['event'].set()

    def invalidate(self, path, recursive=False):
        """目录内容被 eTMF 改动后（上传、删除、重命名、建目录）立即作废缓存。"""
        p = path.rstrip('/') or '/'
        with self._cache_lock:
            for k in list(self._cache):
                kk = k.rstrip('/') or '/'
                if kk == p or (recursive and kk.startswith(p + '/')):
                    del self._cache[k]

    def get_doc(self, dir_path, name):
        return self._call(self._client.get_doc, dir_path, name)

    def file_link(self, dir_path, name):
        return self._call(self._client.file_link, dir_path, name)
