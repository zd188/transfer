#!/usr/bin/env bash
# eTMF v2 正式上线：把生产入口（80 端口）从 v1.27 切到新服务。
# 用法：先用 install-phase1.sh 把最新程序装好并验收，然后在 etmf-v2 目录里执行
#        sudo bash deploy/golive.sh
#
# 这个脚本只做这些事：
#   1. 检查新服务正常运行
#   2. 备份：生产 Nginx 配置、生产页面目录、旧库、新库 → /opt/etmf/backup/golive-时间/
#   3. 新页面装到 /opt/etmf/web；生产 Nginx 配置改为指向新服务（监听地址沿用原配置）
#   4. 检查 Nginx 配置并重新加载；自检失败自动恢复原样
# 不删除任何东西：旧库、旧状态服务（8788）、旧代理（8787）都保留，回滚用 deploy/rollback-golive.sh
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then echo "请用 sudo 运行：sudo bash deploy/golive.sh"; exit 1; fi
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF=/etc/nginx/conf.d/etmf.conf
WEB=/opt/etmf/web
for f in deploy/web-next/index.html deploy/web-next/admin.html; do
    [[ -f "$SRC/$f" ]] || { echo "找不到 $SRC/$f，请在 etmf-v2 目录里运行"; exit 1; }
done
[[ -f "$CONF" ]] || { echo "找不到生产 Nginx 配置 $CONF，停止（请把 ls /etc/nginx/conf.d/ 的结果发给开发）"; exit 1; }

echo "== [1/5] 检查新服务 =="
systemctl is-active --quiet etmf-app || { echo "etmf-app 没有在运行，停止"; exit 1; }
HEALTH="$(curl -fsS --max-time 5 http://127.0.0.1:8790/api/health || true)"
echo "$HEALTH"
python3 - "$HEALTH" <<'PY'
import json, sys
try:
    h = json.loads(sys.argv[1])
    h = h.get("data", h)
except Exception:
    sys.exit("新服务健康检查失败，停止")
if h.get("status") != "ok" or not str(h.get("version", "")).startswith("2.0.0-phase3") or h.get("schema_version") != "2":
    sys.exit("新服务版本不对（需要 2.0.0-phase3、数据库版本 2），请先运行 install-phase1.sh 升级，停止")
print("新服务正常")
PY
if grep -Eq '^\s*listen\s+[^;]*\bssl\b' "$CONF"; then
    echo "生产配置使用 https（ssl），这个脚本只处理 http 部署，停止。请把 $CONF 发给开发。"; exit 1
fi
LISTENS="$(grep -E '^\s*listen\s' "$CONF" | sed -E 's/^\s+//' || true)"
[[ -n "$LISTENS" ]] || { echo "没在 $CONF 里找到 listen 配置，停止"; exit 1; }
echo "沿用生产监听地址："; echo "$LISTENS" | sed 's/^/    /'

echo
echo "上线后："
echo "  - 所有人打开 eTMF 都是新系统，需要重新登录（Ctrl+F5 强制刷新一次）"
echo "  - 新系统不导入 v1.27 的数据（决定 D10）：已有文件全部显示为「待审批」，"
echo "    v1.27 里的审批记录、缺失占位、删除申请、合规预设、操作日志都不带过来"
echo "  - 项目、中心、角色用测试入口里已经配置好的"
echo "  - 旧库和旧服务原样保留，随时可以用 deploy/rollback-golive.sh 切回 v1.27"
read -r -p "确认现在上线？请输入「上线」两个字：" OK
[[ "$OK" == "上线" ]] || { echo "已取消，什么都没改"; exit 0; }

TS="$(date +%Y%m%d-%H%M%S)"
BK="/opt/etmf/backup/golive-$TS"
echo "== [2/5] 备份到 $BK =="
mkdir -p "$BK"
cp -a "$CONF" "$BK/etmf.conf"
if [[ -d "$WEB" ]]; then cp -a "$WEB" "$BK/web"; fi
python3 - "$BK" <<'PY'
import os, sqlite3, sys
bk = sys.argv[1]
for src, name in (("/opt/etmf/data/etmf.db", "legacy-etmf.db"), ("/opt/etmf/data/etmf2.db", "etmf2.db")):
    if not os.path.exists(src):
        print("  （没有 %s，跳过）" % src)
        continue
    s = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
    d = sqlite3.connect(os.path.join(bk, name))
    s.backup(d)
    d.close(); s.close()
    print("  已备份 %s → %s" % (src, os.path.join(bk, name)))
PY
chmod -R go-rwx "$BK"
echo "$BK" > /opt/etmf/backup/golive-latest
ls -l "$BK"

restore() {
    echo "!! 自检失败，恢复原来的配置和页面"
    cp -a "$BK/etmf.conf" "$CONF"
    if [[ -d "$BK/web" ]]; then rm -rf "$WEB"; cp -a "$BK/web" "$WEB"; chmod -R a+rX "$WEB"; fi
    nginx -t && systemctl reload nginx
    echo "已恢复 v1.27。请把上面的输出发给开发。"
    exit 1
}

echo "== [3/5] 安装新页面到 $WEB =="
mkdir -p "$WEB"
install -m 0644 "$SRC/deploy/web-next/index.html" "$WEB/index.html"
install -m 0644 "$SRC/deploy/web-next/admin.html" "$WEB/admin.html"

echo "== [4/5] 改生产 Nginx 配置 =="
{
cat <<'HEAD'
# eTMF 生产入口：v2（golive.sh 生成）。原配置备份在 /opt/etmf/backup/golive-*/etmf.conf
upstream etmf_app_backend {
    server 127.0.0.1:8790;
    keepalive 16;
}

server {
HEAD
echo "$LISTENS" | sed 's/^/    /'
cat <<'BODY'
    server_name _;

    root /opt/etmf/web;
    index index.html;
    client_max_body_size 300m;

    location / {
        try_files $uri $uri/ /index.html;
        add_header Cache-Control "no-store";
    }

    location /api/ {
        proxy_pass http://etmf_app_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        # $http_host 带端口：服务端用它和浏览器 Origin 比对
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_request_buffering off;
        proxy_connect_timeout 10s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
BODY
} > "$CONF.new"
mv "$CONF.new" "$CONF"
nginx -t || restore
systemctl reload nginx

echo "== [5/5] 自检 =="
sleep 1
ADDR="$(echo "$LISTENS" | head -1 | sed -E 's/^listen\s+//; s/[ ;].*$//')"
case "$ADDR" in
    *:*) HOSTPORT="$ADDR" ;;
    *)   HOSTPORT="127.0.0.1:$ADDR" ;;
esac
HOSTPORT="${HOSTPORT/0.0.0.0/127.0.0.1}"
echo "访问 http://$HOSTPORT/"
curl -fsS --max-time 5 "http://$HOSTPORT/api/health" | grep -q '"status": *"ok"' || restore
curl -fsS --max-time 5 "http://$HOSTPORT/" | grep -q 'eTMF v2 compat' || restore
echo
echo "上线完成。"
echo "  备份：$BK"
echo "  回滚：cd $SRC && sudo bash deploy/rollback-golive.sh"
echo "请通知大家：打开 eTMF 后按 Ctrl+F5 强制刷新，用 MxsDoc 账号重新登录。"
