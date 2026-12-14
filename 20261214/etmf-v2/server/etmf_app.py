#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eTMF 新服务入口（Python 3 标准库，无第三方依赖）。

启动：python3 etmf_app.py
配置：环境变量，见 deploy/etmf.env.example
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from etmf.app import App, APP_VERSION  # noqa: E402
from etmf.config import Config  # noqa: E402


def main():
    cfg = Config.from_env()
    app = App(cfg)
    srv = app.make_server()
    app.start_background()
    print('[app] eTMF %s listening on http://%s:%d db=%s mx=%s service_account=%s' % (
        APP_VERSION, cfg.listen_host, cfg.listen_port, cfg.db_path, cfg.mx_base_url,
        cfg.mx_service_user or '(未配置)'), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
