#!/usr/bin/env bash
# 上线后更新正式页面：把测试入口（8080）验证过的页面装到正式入口（80）。
# 用法：在 etmf-v2 目录里执行   sudo bash deploy/publish-page.sh
#   - 先运行 install-phase1.sh 升级程序，在 8080 测试入口确认没问题，再运行本脚本
#   - 原来的正式页面先备份到 /opt/etmf/backup/page-时间/，出问题一条命令换回（脚本最后会显示）
set -euo pipefail
if [[ "${EUID}" -ne 0 ]]; then echo "请用 sudo 运行：sudo bash deploy/publish-page.sh"; exit 1; fi
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEB=/opt/etmf/web
[[ -f "$WEB/index.html" ]] || { echo "找不到正式页面 $WEB/index.html（还没有执行过 golive.sh？），停止"; exit 1; }
for f in index.html admin.html; do
    [[ -f "$SRC/deploy/web-next/$f" ]] || { echo "找不到 $SRC/deploy/web-next/$f，请在 etmf-v2 目录里运行"; exit 1; }
    cmp -s "$SRC/deploy/web-next/$f" "/opt/etmf/web-next/$f" || {
        echo "⚠ $f 和测试入口（/opt/etmf/web-next）上的不一样：请先运行 sudo bash deploy/install-phase1.sh 并在 8080 测试，停止"; exit 1; }
done
VER="$(curl -fsS http://127.0.0.1:8790/api/health || true)"
echo "当前服务：$VER"
read -r -p "确认把新页面发布到正式入口？输入 y 继续：" OK
[[ "$OK" == "y" || "$OK" == "Y" ]] || { echo "已取消"; exit 0; }
BK="/opt/etmf/backup/page-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BK"
cp -a "$WEB/index.html" "$WEB/admin.html" "$BK/" 2>/dev/null || cp -a "$WEB/index.html" "$BK/"
install -m 0644 "$SRC/deploy/web-next/index.html" "$WEB/index.html"
install -m 0644 "$SRC/deploy/web-next/admin.html" "$WEB/admin.html"
echo
echo "已发布。请大家按 Ctrl+F5 刷新页面。"
echo "原页面备份在：$BK"
echo "如需换回原页面：sudo install -m 0644 $BK/index.html $WEB/index.html && sudo install -m 0644 $BK/admin.html $WEB/admin.html"
