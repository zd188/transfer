#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eTMF 公司服务器版 CORS 代理（Python 3 标准库，无第三方依赖）

与本地版 代理.py 的区别：
1. 默认只监听 127.0.0.1，供同一个 Nginx 反向代理调用；
2. 增加目标地址白名单，避免被当成任意 URL 的开放代理 / SSRF 跳板；
3. 限制请求体大小与超时时间，适配大文件上传。

启动：
  python3 etmf_proxy_server.py
环境变量：
  LISTEN_HOST=127.0.0.1
  LISTEN_PORT=8787
  ALLOWED_TARGET_HOSTS=db0.tjrbiosciences.com
  ALLOWED_TARGET_PATH_PREFIXES=/DocSystem/
  PROXY_TIMEOUT=300
  MAX_BODY_BYTES=314572800
  CORS_ORIGIN=*            # 同源部署可保持 *；如只允许公司域名可填 https://etmf.example.com
  PROXY_INSECURE_TLS=0     # 仅后端证书自签且无法安装 CA 时临时设为 1
"""

import os
import sys
import json
import ssl
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

LISTEN_HOST = os.environ.get("LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8787"))
PROXY_TIMEOUT = float(os.environ.get("PROXY_TIMEOUT", "300"))
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES", str(300 * 1024 * 1024)))
CORS_ORIGIN = os.environ.get("CORS_ORIGIN", "*")
INSECURE_TLS = os.environ.get("PROXY_INSECURE_TLS", "") in ("1", "true", "yes")

ALLOWED_TARGET_HOSTS = [
    x.strip().lower()
    for x in os.environ.get("ALLOWED_TARGET_HOSTS", "db0.tjrbiosciences.com").split(",")
    if x.strip()
]
ALLOWED_TARGET_PATH_PREFIXES = [
    x.strip()
    for x in os.environ.get("ALLOWED_TARGET_PATH_PREFIXES", "/DocSystem/").split(",")
    if x.strip()
]

DROP_REQ_HEADERS = {
    "host", "origin", "referer", "connection", "proxy-connection",
    "content-length", "transfer-encoding", "accept-encoding", "keep-alive",
    "upgrade", "te", "trailer",
}
DROP_RES_HEADERS = {
    "connection", "transfer-encoding", "content-length", "keep-alive",
    "access-control-allow-origin", "access-control-allow-methods",
    "access-control-allow-headers", "access-control-expose-headers",
    "content-encoding",
}


def target_allowed(raw):
    """只允许白名单主机和白名单路径，防止被当成开放代理。"""
    try:
        u = urlparse(raw)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        if u.hostname.lower() not in ALLOWED_TARGET_HOSTS:
            return False
        path = u.path or "/"
        if ALLOWED_TARGET_PATH_PREFIXES:
            return any(path.startswith(p) for p in ALLOWED_TARGET_PATH_PREFIXES)
        return True
    except Exception:
        return False


def make_ssl_context():
    if INSECURE_TLS:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx, "insecure"

    candidates = []
    try:
        import certifi
        candidates.append(("certifi", certifi.where()))
    except Exception:
        pass
    for path in (
        "/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ):
        if os.path.exists(path):
            candidates.append((path, path))
    for name, path in candidates:
        try:
            return ssl.create_default_context(cafile=path), name
        except Exception:
            continue
    return ssl.create_default_context(), "default"


ssl_ctx, SSL_CA_SOURCE = make_ssl_context()


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跟随重定向，但重定向后的目标也必须通过白名单检查。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not target_allowed(newurl):
            raise urllib.error.HTTPError(
                newurl, code, "redirect target blocked by eTMF proxy allowlist", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


opener = urllib.request.build_opener(
    SafeRedirectHandler(),
    urllib.request.HTTPSHandler(context=ssl_ctx),
)


class Handler(BaseHTTPRequestHandler):
    server_version = "eTMFProxyServer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("[proxy] " + (fmt % args) + "\n")
        sys.stdout.flush()

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", CORS_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Expose-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self._handle()

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_PATCH(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _handle(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/health", "/ping"):
            self._json(200, {
                "status": "ok",
                "service": "etmf-proxy-server",
                "port": LISTEN_PORT,
                "python": sys.executable,
                "ssl_ca": SSL_CA_SOURCE,
                "allowed_hosts": ALLOWED_TARGET_HOSTS,
                "allowed_path_prefixes": ALLOWED_TARGET_PATH_PREFIXES,
            })
            return
        if parsed.path != "/proxy":
            self._json(404, {"status": "fail", "msgInfo": "仅支持 /health 和 /proxy?u=目标地址"})
            return

        target = (parse_qs(parsed.query).get("u", [""])[0] or "").strip()
        if not target:
            self._json(400, {"status": "fail", "msgInfo": "缺少 u 参数（要转发的完整目标地址）"})
            return
        if not target_allowed(target):
            self._json(403, {
                "status": "fail",
                "msgInfo": "目标地址不在代理白名单内",
                "target": target,
                "hint": "检查 ALLOWED_TARGET_HOSTS 和 ALLOWED_TARGET_PATH_PREFIXES。",
            })
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length > MAX_BODY_BYTES:
            self._json(413, {"status": "fail", "msgInfo": "请求体超过代理限制"})
            return
        body = self.rfile.read(length) if length > 0 else None

        headers = {}
        for k, v in self.headers.items():
            if k.lower() in DROP_REQ_HEADERS:
                continue
            headers[k] = v
        headers["Accept-Encoding"] = "identity"

        req = urllib.request.Request(target, data=body, headers=headers, method=self.command)
        try:
            resp = opener.open(req, timeout=PROXY_TIMEOUT)
            status = getattr(resp, "status", 200)
            resp_headers = resp.headers
            data = resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            resp_headers = e.headers
            data = e.read()
        except Exception as e:
            detail = "%s: %s" % (type(e).__name__, e)
            print("[proxy] 转发失败 -> %s\n        原因: %s" % (target, detail))
            sys.stdout.flush()
            self._json(502, {
                "status": "fail",
                "msgInfo": "代理转发失败: %s（目标：%s）" % (detail, target),
                "detail": detail,
                "target": target,
                "hint": "若为 SSL 证书错误，请安装公司 CA；临时可设 PROXY_INSECURE_TLS=1。",
            })
            return

        self.send_response(status)
        for k, v in resp_headers.items():
            if k.lower() in DROP_RES_HEADERS:
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


def main():
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    print("=" * 60)
    print("  eTMF 服务器版代理已启动")
    print("  监听: http://%s:%d" % (LISTEN_HOST, LISTEN_PORT))
    print("  健康检查: http://%s:%d/health" % (LISTEN_HOST, LISTEN_PORT))
    print("  白名单主机: %s" % ", ".join(ALLOWED_TARGET_HOSTS))
    print("  白名单路径: %s" % ", ".join(ALLOWED_TARGET_PATH_PREFIXES))
    print("  SSL CA: %s" % SSL_CA_SOURCE)
    print("=" * 60)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n代理已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
