#!/usr/bin/env bash
# 回滚上线：生产入口（80 端口）切回 v1.27。
# 用法：sudo bash deploy/rollback-golive.sh            （用最近一次上线的备份）
#       sudo bash deploy/rollback-golive.sh <备份目录>
# 只恢复 Nginx 配置和页面目录；新服务、新库、旧库都不动。
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then echo "请用 sudo 运行"; exit 1; fi
BK="${1:-$(cat /opt/etmf/backup/golive-latest 2>/dev/null || true)}"
[[ -n "$BK" && -f "$BK/etmf.conf" ]] || { echo "找不到上线备份（$BK），停止"; exit 1; }
echo "将用 $BK 里的备份把生产入口切回 v1.27。"
read -r -p "确认回滚？输入 y 继续：" OK
[[ "$OK" == "y" || "$OK" == "Y" ]] || { echo "已取消"; exit 0; }

TS="$(date +%Y%m%d-%H%M%S)"
cp -a /etc/nginx/conf.d/etmf.conf "$BK/etmf.conf.v2-at-rollback-$TS"
cp -a "$BK/etmf.conf" /etc/nginx/conf.d/etmf.conf
if [[ -d "$BK/web" ]]; then
    rm -rf /opt/etmf/web
    cp -a "$BK/web" /opt/etmf/web
    chmod -R a+rX /opt/etmf/web
fi
systemctl is-active --quiet etmf-state || systemctl start etmf-state || true
systemctl is-active --quiet etmf-proxy || systemctl start etmf-proxy || true
nginx -t
systemctl reload nginx
echo "已切回 v1.27。请通知大家按 Ctrl+F5 刷新。"
echo "新系统（测试入口 8080）和新库仍保留，可以继续在测试入口排查问题。"
