#!/usr/bin/env bash
# eTMF v1.0 一键部署脚本（Ubuntu / Debian）
# 用法：在解压后的部署包目录里执行
#   sudo bash install-etmf.sh
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "请用 sudo 运行：sudo bash install-etmf.sh"
    exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HTML="${ROOT_DIR}/eTMF_System（SQLite共享版）.html"
PROXY_PY="${ROOT_DIR}/deploy/etmf_proxy_server.py"
STATE_PY="${ROOT_DIR}/deploy/etmf_state_server.py"
PROXY_UNIT="${ROOT_DIR}/deploy/etmf-proxy.service"
STATE_UNIT="${ROOT_DIR}/deploy/etmf-state.service"

for f in "$HTML" "$PROXY_PY" "$STATE_PY" "$PROXY_UNIT" "$STATE_UNIT"; do
    if [[ ! -f "$f" ]]; then
        echo "找不到文件：$f"
        echo "请确认你是在解压后的部署包根目录里运行这个脚本。"
        exit 1
    fi
done

if ! command -v apt-get >/dev/null 2>&1; then
    echo "这个脚本只支持 Ubuntu / Debian。"
    echo "如果 IT 装的是 CentOS / Rocky / AlmaLinux，请把系统类型发给我，我给你另一套命令。"
    exit 1
fi

echo "============================================================"
echo " eTMF v1.0 一键部署"
echo "============================================================"
echo
echo "脚本会做这些事："
echo "  1. 安装 nginx、python3、curl"
echo "  2. 创建 etmf 系统用户和 /opt/etmf 目录"
echo "  3. 复制前端、代理、共享状态服务和 systemd 配置"
echo "  4. 生成 Nginx 配置并启动两个后台服务"
echo "  5. 做一次健康检查"
echo

read -r -p "管理员邮箱 [默认 zhangdie@tgrx.local]: " ADMIN
ADMIN="${ADMIN:-zhangdie@tgrx.local}"

read -r -p "Nginx 监听地址 [回车=0.0.0.0；建议填 WireGuard 地址，如 10.8.0.1]: " BIND_IP
BIND_IP="${BIND_IP:-0.0.0.0}"

echo
echo "管理员：${ADMIN}"
echo "监听地址：${BIND_IP}:80"
echo
read -r -p "确认开始部署？输入 y 继续：" CONFIRM
if [[ "${CONFIRM}" != "y" && "${CONFIRM}" != "Y" ]]; then
    echo "已取消。"
    exit 0
fi

echo
echo "[1/7] 安装系统软件..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y nginx python3 curl ca-certificates

echo "[2/7] 创建用户和目录..."
if ! id etmf >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin etmf
fi
mkdir -p /opt/etmf/web /opt/etmf/proxy /opt/etmf/state /opt/etmf/data

echo "[3/7] 复制程序文件..."
systemctl stop etmf-proxy etmf-state 2>/dev/null || true
install -m 0644 "$HTML" /opt/etmf/web/index.html
install -m 0644 "$PROXY_PY" /opt/etmf/proxy/etmf_proxy_server.py
install -m 0644 "$STATE_PY" /opt/etmf/state/etmf_state_server.py
install -m 0644 "$PROXY_UNIT" /etc/systemd/system/etmf-proxy.service
install -m 0644 "$STATE_UNIT" /etc/systemd/system/etmf-state.service

# 把默认管理员写进 systemd 配置
sed -i "s|^Environment=ETMF_ADMIN_USERS=.*|Environment=ETMF_ADMIN_USERS=${ADMIN}|" /etc/systemd/system/etmf-state.service

chown -R etmf:etmf /opt/etmf
chmod 755 /opt/etmf /opt/etmf/web /opt/etmf/proxy /opt/etmf/state /opt/etmf/data
chmod 644 /opt/etmf/web/index.html

echo "[4/7] 生成 Nginx 配置..."
if [[ -f /etc/nginx/conf.d/etmf.conf ]]; then
    cp "/etc/nginx/conf.d/etmf.conf" "/etc/nginx/conf.d/etmf.conf.bak.$(date +%Y%m%d-%H%M%S)"
fi

cat > /etc/nginx/conf.d/etmf.conf <<'NGINX'
upstream etmf_proxy_backend {
    server 127.0.0.1:8787;
    keepalive 16;
}

upstream etmf_state_backend {
    server 127.0.0.1:8788;
    keepalive 8;
}

server {
    listen __BIND_IP__:80;
    server_name _;

    root /opt/etmf/web;
    index index.html;
    client_max_body_size 300m;

    location / {
        try_files $uri $uri/ /index.html;
        add_header Cache-Control "no-store";
    }

    location /api/ {
        proxy_pass http://etmf_state_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_request_buffering off;
        proxy_buffering off;
        proxy_connect_timeout 10s;
        proxy_read_timeout 60s;
        proxy_send_timeout 60s;
    }

    location /proxy {
        proxy_pass http://etmf_proxy_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_request_buffering off;
        proxy_buffering off;
        proxy_connect_timeout 10s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
NGINX

sed -i "s|__BIND_IP__|${BIND_IP}|g" /etc/nginx/conf.d/etmf.conf

# Ubuntu 默认站点会抢占 80 端口；新机器上直接禁用。
if [[ -L /etc/nginx/sites-enabled/default ]]; then
    rm -f /etc/nginx/sites-enabled/default
fi

echo "[5/7] 启动共享状态服务..."
systemctl daemon-reload
systemctl enable --now etmf-proxy etmf-state

echo "[6/7] 检查 Nginx 配置并重载..."
nginx -t
systemctl enable nginx
systemctl reload nginx

echo "[7/7] 健康检查..."
sleep 1
echo
echo "--- 文件代理 ---"
curl -fsS http://127.0.0.1:8787/health || true
echo
echo "--- 共享状态 ---"
curl -fsS http://127.0.0.1:8788/api/health || true
echo
echo
SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [[ "${BIND_IP}" == "0.0.0.0" ]]; then
    ACCESS_IP="${SERVER_IP:-服务器IP}"
else
    ACCESS_IP="${BIND_IP}"
fi

echo "============================================================"
echo " 部署完成"
echo "============================================================"
echo "浏览器访问：http://${ACCESS_IP}/"
echo
echo "如果是远程访问，请先连上 WireGuard，再用上面的地址打开。"
echo "第一次打开时，用管理员账号 ${ADMIN} 登录一次，系统会把当前浏览器里的项目/角色/预设写入空数据库。"
echo
echo "查看日志："
echo "  sudo journalctl -u etmf-state -f"
echo "  sudo journalctl -u etmf-proxy -f"
echo "  sudo journalctl -u nginx -f"
echo
echo "如果打不开，先检查："
echo "  sudo systemctl status etmf-proxy etmf-state nginx"
echo "  sudo ss -lntp | grep -E ':80|:8787|:8788'"
echo
