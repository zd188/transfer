#!/usr/bin/env bash
# 撤销阶段 1：停服务、去掉测试入口。不删除数据和配置（etmf2.db、/etc/etmf/etmf.env、备份都保留）。
# 生产（:80、etmf-proxy、etmf-state、旧 etmf.db）从未被修改，无需恢复。
set -euo pipefail
if [[ "${EUID}" -ne 0 ]]; then echo "请用 sudo 运行"; exit 1; fi
systemctl disable --now etmf-app 2>/dev/null || true
systemctl disable --now etmf-backup.timer 2>/dev/null || true
rm -f /etc/nginx/conf.d/etmf-test.conf
nginx -t && systemctl reload nginx
echo "已停止 etmf-app、备份定时器，已移除测试入口 :8080。"
echo "保留：/opt/etmf/app、/opt/etmf/data/etmf2.db、/etc/etmf/etmf.env、/opt/etmf/backup。"
echo "如需彻底清除测试数据：sudo rm -f /opt/etmf/data/etmf2.db*"
