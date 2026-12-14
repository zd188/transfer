#!/usr/bin/env bash
# eTMF v2 测试入口安装 / 升级脚本（Ubuntu）。文件名保留 phase1，阶段 2 及以后的升级也用它
# 用法：在 etmf-v2 目录里执行   sudo bash deploy/install-phase1.sh
#
# 只做这些事，不碰生产：
#   - 程序装到 /opt/etmf/app（旧版本先改名保留为 /opt/etmf/app.prev-时间）
#   - 新库 /opt/etmf/data/etmf2.db（由服务首次启动时创建；旧 etmf.db 不动）
#   - systemd：etmf-app.service、etmf-backup.timer
#   - Nginx：新增 /etc/nginx/conf.d/etmf-test.conf（端口 8080）；不修改 etmf.conf
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then echo "请用 sudo 运行：sudo bash deploy/install-phase1.sh"; exit 1; fi
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for f in server/etmf_app.py server/etmf/schema.sql tools/etmf_backup.py deploy/etmf-app.service \
         deploy/nginx-etmf-test.conf deploy/etmf.env.example deploy/web-next/index.html deploy/web-next/admin.html; do
    [[ -f "$SRC/$f" ]] || { echo "找不到 $SRC/$f，请在 etmf-v2 目录里运行"; exit 1; }
done

echo "== 检查环境 =="
python3 - <<'PY'
import sys, sqlite3
assert sys.version_info >= (3, 10), "需要 Python 3.10 以上，当前 %s" % sys.version
v = tuple(int(x) for x in sqlite3.sqlite_version.split('.'))
assert v >= (3, 35, 0), "需要 SQLite 3.35 以上，当前 %s" % sqlite3.sqlite_version
print("Python", sys.version.split()[0], "SQLite", sqlite3.sqlite_version, "OK")
PY
command -v nginx >/dev/null || { echo "没有安装 nginx"; exit 1; }
id etmf >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin etmf

read -r -p "测试入口监听地址 [回车=0.0.0.0；建议与生产相同，如 WireGuard 地址]: " BIND_IP
BIND_IP="${BIND_IP:-0.0.0.0}"
read -r -p "确认安装 / 升级 eTMF v2 到测试端口 ${BIND_IP}:8080？输入 y 继续：" OK
[[ "$OK" == "y" || "$OK" == "Y" ]] || { echo "已取消"; exit 0; }

TS="$(date +%Y%m%d-%H%M%S)"
echo "== [1/6] 安装程序 =="
mkdir -p /opt/etmf/data /opt/etmf/backup /opt/etmf/web-next /etc/etmf
systemctl stop etmf-app 2>/dev/null || true
if [[ -d /opt/etmf/app ]]; then mv /opt/etmf/app "/opt/etmf/app.prev-$TS"; echo "旧版本已保留：/opt/etmf/app.prev-$TS"; fi
mkdir -p /opt/etmf/app
cp -a "$SRC/server" "$SRC/tools" /opt/etmf/app/
find /opt/etmf/app -name '__pycache__' -prune -exec rm -rf {} +
install -m 0644 "$SRC/deploy/web-next/index.html" /opt/etmf/web-next/index.html
install -m 0644 "$SRC/deploy/web-next/admin.html" /opt/etmf/web-next/admin.html
chown -R root:root /opt/etmf/app /opt/etmf/web-next
chmod -R a+rX /opt/etmf/app /opt/etmf/web-next
chown etmf:etmf /opt/etmf/data /opt/etmf/backup
chmod 750 /opt/etmf/backup

echo "== [2/6] 配置文件 /etc/etmf/etmf.env =="
if [[ -f /etc/etmf/etmf.env ]]; then
    echo "已存在，保留原配置（如需修改：sudo nano /etc/etmf/etmf.env）"
else
    install -m 0600 -o root -g root "$SRC/deploy/etmf.env.example" /etc/etmf/etmf.env
    read -r -p "装机管理员账号 [默认 zhangdie@tgrx.local]: " ADMIN
    ADMIN="${ADMIN:-zhangdie@tgrx.local}"
    read -r -s -p "只读服务账号 1@tgrx.local 的密码（输入时不显示）: " SVC_PW; echo
    python3 - "$ADMIN" "$SVC_PW" <<'PY'
import sys, re
admin, pw = sys.argv[1], sys.argv[2]
p = '/etc/etmf/etmf.env'
s = open(p, encoding='utf-8').read()
esc = pw.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$')
s = re.sub(r'^ETMF_MX_SERVICE_PASSWORD=.*$', lambda m: 'ETMF_MX_SERVICE_PASSWORD="%s"' % esc, s, flags=re.M)
s = re.sub(r'^ETMF_ADMIN_USERS=.*$', lambda m: 'ETMF_ADMIN_USERS=' + admin, s, flags=re.M)
open(p, 'w', encoding='utf-8').write(s)
PY
    unset SVC_PW
    chmod 600 /etc/etmf/etmf.env
fi

echo "== [3/6] systemd =="
install -m 0644 "$SRC/deploy/etmf-app.service" /etc/systemd/system/etmf-app.service
install -m 0644 "$SRC/deploy/etmf-backup.service" /etc/systemd/system/etmf-backup.service
install -m 0644 "$SRC/deploy/etmf-backup.timer" /etc/systemd/system/etmf-backup.timer
systemctl daemon-reload
systemctl enable --now etmf-app
systemctl enable --now etmf-backup.timer

echo "== [4/6] Nginx 测试入口 :8080 =="
[[ -f /etc/nginx/conf.d/etmf-test.conf ]] && cp /etc/nginx/conf.d/etmf-test.conf "/opt/etmf/backup/etmf-test.conf.$TS"
sed "s|__BIND_IP__|${BIND_IP}|g" "$SRC/deploy/nginx-etmf-test.conf" > /etc/nginx/conf.d/etmf-test.conf
if ! nginx -t; then
    echo "Nginx 配置检查失败，已撤销测试入口配置（生产不受影响）"
    rm -f /etc/nginx/conf.d/etmf-test.conf
    exit 1
fi
systemctl reload nginx

echo "== [5/6] 健康检查 =="
for i in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS http://127.0.0.1:8790/api/health; then echo; break; fi
    sleep 1
done
TEST_IP="${BIND_IP}"; [[ "$TEST_IP" == "0.0.0.0" ]] && TEST_IP=127.0.0.1
curl -fsS "http://${TEST_IP}:8080/api/health" >/dev/null && echo "测试入口 OK" || echo "⚠ 测试入口未通，请看：sudo journalctl -u etmf-app -n 50"

echo "== [6/6] 防火墙提示 =="
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    echo "检测到 ufw 防火墙已启用。如测试电脑打不开 8080，执行：sudo ufw allow 8080/tcp"
fi

IP="${BIND_IP}"; [[ "$IP" == "0.0.0.0" ]] && IP="$(hostname -I | awk '{print $1}')"
echo
echo "安装完成。测试页面：http://${IP}:8080/"
echo "日志：sudo journalctl -u etmf-app -f"
echo "卸载/回滚：sudo bash $SRC/deploy/uninstall-phase1.sh"
