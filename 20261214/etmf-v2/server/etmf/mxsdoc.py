"""MxsDoc 客户端（服务端调用，浏览器不再直连）。

- 只允许访问配置的 MxsDoc 主机的 /DocSystem/ 路径（重定向也检查），防 SSRF。
- 请求格式与 v1.27 前端一致：multipart/form-data 表单，authCode 作为表单字段。
- ServiceReader：只读服务账号（决定 D1），只暴露 list_dir / get_doc，物理上不能写。
"""
import base64
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlparse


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

        self.opener = urllib.request.build_opener(
            SafeRedirect(), urllib.request.HTTPSHandler(context=_ssl_context(config.mx_insecure_tls)))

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
        req = urllib.request.Request(url, data=body, method='POST',
                                     headers={'Content-Type': ctype, 'Accept': 'application/json'})
        try:
            with self.opener.open(req, timeout=timeout or self.cfg.mx_timeout) as r:
                text = r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            raise MxError('network', 'MxsDoc 返回 HTTP %s' % e.code)
        except Exception as e:
            raise MxError('network', '无法连接 MxsDoc：%s: %s' % (type(e).__name__, e))
        try:
            data = json.loads(text)
        except ValueError:
            raise MxError('fail', 'MxsDoc 返回了非 JSON 内容：' + text[:200])
        if not isinstance(data, dict):
            raise MxError('fail', 'MxsDoc 返回格式异常')
        return data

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

    def list_dir(self, path):
        return self._call(self._client.list_dir, path)

    def get_doc(self, dir_path, name):
        return self._call(self._client.get_doc, dir_path, name)
