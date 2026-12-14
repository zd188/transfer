"""极简 HTTP 框架（标准库）：路由、请求解析、统一 JSON 响应和错误码。"""
import json
import re
import sys
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit, unquote

from .util import dumps


class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def bad_request(msg, code='bad_request', **kw):
    return ApiError(400, code, msg, **kw)


def unauthorized(msg='请先登录', code='unauthorized'):
    return ApiError(401, code, msg)


def forbidden(msg='当前账号没有权限执行此操作', code='forbidden'):
    return ApiError(403, code, msg)


def not_found(msg='资源不存在'):
    return ApiError(404, 'not_found', msg)


class Response:
    def __init__(self, data=None, status=200, headers=None, raw=None, content_type=None, stream=None, length=None,
                 on_close=None):
        self.data = data
        self.status = status
        self.headers = list(headers or [])
        self.raw = raw                    # 非 JSON 响应体（bytes）
        self.content_type = content_type
        self.stream = stream              # 流式响应体：可迭代的 bytes 块（下载用）
        self.length = length              # 流式响应的总长度；未知时发送后关闭连接
        self.on_close = on_close          # 流式发送结束（成功或失败）后调用，用于关闭上游连接

    def set_cookie(self, value):
        self.headers.append(('Set-Cookie', value))
        return self


class Request:
    def __init__(self, handler, app):
        self.h = handler
        self.app = app
        self.method = handler.command
        parts = urlsplit(handler.path)
        self.path = parts.path            # 原始路径：路由按原始路径匹配，参数再解码（key 里可能有 %2F）
        self.query = parse_qs(parts.query, keep_blank_values=True)
        self.headers = handler.headers
        self.params = {}
        self.conn = None
        self.session = None              # 由 auth 填充：dict(account, csrf_token, is_admin, ...)
        self._body = None
        self._access = None              # 权限计算结果（每个请求一次）

    def q(self, name, default=None):
        v = self.query.get(name)
        return v[0] if v else default

    @property
    def client_ip(self):
        # 新服务只监听 127.0.0.1，前面只有 Nginx，可以信任 X-Real-IP
        return (self.headers.get('X-Real-IP') or self.h.client_address[0] or '').strip()

    @property
    def is_https(self):
        return (self.headers.get('X-Forwarded-Proto') or '').lower() == 'https'

    def cookie(self, name):
        raw = self.headers.get('Cookie')
        if not raw:
            return None
        c = SimpleCookie()
        try:
            c.load(raw)
        except Exception:
            return None
        m = c.get(name)
        return m.value if m else None

    def body(self, limit):
        if self._body is not None:
            return self._body
        if (self.headers.get('Transfer-Encoding') or '').lower() == 'chunked':
            raise ApiError(411, 'length_required', '请求必须带 Content-Length')
        try:
            n = int(self.headers.get('Content-Length') or '0')
        except ValueError:
            raise bad_request('Content-Length 无效')
        if n < 0:
            raise bad_request('Content-Length 无效')
        if n > limit:
            raise ApiError(413, 'too_large', '请求体过大')
        self._body = self.h.rfile.read(n) if n else b''
        return self._body

    def save_body_to(self, fileobj, limit, chunk=256 * 1024):
        """把请求体流式写入 fileobj（上传用），返回字节数。超过 limit → 413。"""
        if (self.headers.get('Transfer-Encoding') or '').lower() == 'chunked':
            raise ApiError(411, 'length_required', '请求必须带 Content-Length')
        try:
            n = int(self.headers.get('Content-Length') or '0')
        except ValueError:
            raise bad_request('Content-Length 无效')
        if n < 0:
            raise bad_request('Content-Length 无效')
        if n > limit:
            raise ApiError(413, 'too_large', '文件超过上传上限（%d MB）' % (limit // 1024 // 1024))
        left = n
        while left > 0:
            b = self.h.rfile.read(min(chunk, left))
            if not b:
                self._body = b''
                self.h.close_connection = True
                raise bad_request('上传中断，请重试', code='incomplete')
            fileobj.write(b)
            left -= len(b)
        self._body = b''
        return n

    def json(self):
        raw = self.body(self.app.config.max_json_bytes)
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise bad_request('请求体不是合法的 JSON')
        if not isinstance(data, dict):
            raise bad_request('请求体必须是 JSON 对象')
        return data


class Route:
    def __init__(self, method, pattern, fn, auth=True, csrf=True, admin=False):
        self.method = method
        self.fn = fn
        self.auth = auth
        self.csrf = csrf
        self.admin = admin
        rx = re.sub(r'\{(\w+)\}', r'(?P<\1>[^/]+)', pattern)
        self.rx = re.compile('^' + rx + '$')


class Router:
    def __init__(self):
        self.routes = []

    def add(self, method, pattern, **kw):
        def deco(fn):
            self.routes.append(Route(method, pattern, fn, **kw))
            return fn
        return deco

    def match(self, method, path):
        allowed = False
        for r in self.routes:
            m = r.rx.match(path)
            if not m:
                continue
            allowed = True
            if r.method == method or (method == 'HEAD' and r.method == 'GET'):
                return r, {k: unquote(v) for k, v in m.groupdict().items()}
        if allowed:
            raise ApiError(405, 'method_not_allowed', '不支持的请求方法')
        raise not_found('接口不存在')


SECURITY_HEADERS = [
    ('X-Content-Type-Options', 'nosniff'),
    ('Cache-Control', 'no-store'),
    ('Referrer-Policy', 'same-origin'),
]


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'eTMFApp/2'
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            sys.stdout.write('[app] %s %s\n' % (self.address_string(), fmt % args))
            sys.stdout.flush()

        def _send(self, resp):
            if resp.stream is not None:
                return self._send_stream(resp)
            if resp.raw is not None:
                body = resp.raw
                ctype = resp.content_type or 'application/octet-stream'
            else:
                body = dumps(resp.data).encode('utf-8')
                ctype = 'application/json; charset=utf-8'
            self.send_response(resp.status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            for k, v in SECURITY_HEADERS:
                self.send_header(k, v)
            for k, v in resp.headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _send_stream(self, resp):
            try:
                self.send_response(resp.status)
                self.send_header('Content-Type', resp.content_type or 'application/octet-stream')
                if resp.length is not None:
                    self.send_header('Content-Length', str(resp.length))
                else:
                    self.send_header('Connection', 'close')
                    self.close_connection = True
                for k, v in SECURITY_HEADERS:
                    self.send_header(k, v)
                for k, v in resp.headers:
                    self.send_header(k, v)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        for chunk in resp.stream:
                            if chunk:
                                self.wfile.write(chunk)
                    except Exception as e:      # 响应头已发出，只能断开连接让浏览器知道下载不完整
                        self.close_connection = True
                        sys.stdout.write('[app] 流式响应中断：%s\n' % e)
            finally:
                if resp.on_close:
                    try:
                        resp.on_close()
                    except Exception:
                        pass

        def _dispatch(self):
            req = Request(self, app)
            try:
                route, params = app.router.match(req.method, req.path)
                req.params = params
                with app.db.session() as conn:
                    req.conn = conn
                    app.auth.guard(req, route)
                    result = route.fn(req)
                    if not isinstance(result, Response):
                        result = Response({'ok': True, 'data': result})
                    elif result.raw is None and result.data is None:
                        result.data = {'ok': True}
                    self._drain(req)      # 处理函数没读的请求体也要读掉，否则 keep-alive 下一个请求会错位
                    self._send(result)
            except ApiError as e:
                err = {'code': e.code, 'message': e.message}
                err.update(e.extra)
                self._drain(req)
                self._send(Response({'ok': False, 'error': err}, status=e.status))
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                traceback.print_exc()
                self._drain(req)
                self._send(Response({'ok': False, 'error': {'code': 'internal', 'message': '服务器内部错误，请联系管理员查看日志'}}, status=500))

        def _drain(self, req):
            # 出错时把没读完的请求体读掉（小于 1MB），避免 keep-alive 连接错位；更大的直接关连接
            if req._body is None:
                try:
                    n = int(self.headers.get('Content-Length') or '0')
                except ValueError:
                    n = 0
                if 0 < n <= 1024 * 1024:
                    self.rfile.read(n)
                elif n > 0:
                    self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _dispatch

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
