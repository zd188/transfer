# eTMF v1.0 公司服务器部署说明（SQLite 共享状态 + WireGuard）

## 本包包含哪些部署文件

核心是这 7 个文件；另外附带 `install-etmf.sh` 和 `零基础部署手册.md`，给不熟悉 Linux 的同事直接照着做。

```text
eTMF_System（SQLite共享版）.html   # 前端页面，部署时改名为 index.html
deploy/etmf_proxy_server.py         # 同源 CORS 代理：转发 MxsDoc 文件接口
deploy/etmf_state_server.py         # 共享状态服务：SQLite，保存项目/角色/审批/合规预设等
deploy/etmf-proxy.service           # systemd：文件代理
deploy/etmf-state.service           # systemd：共享状态服务
deploy/nginx-etmf.conf              # Nginx 站点配置模板
deploy/README-部署说明.md           # 本说明
```

`eTMF服务器部署包-SQLite共享版-小白一键版.zip` 已经把这些文件打成一个包；解压后在根目录执行 `sudo bash install-etmf.sh` 即可。

## 1. 这套架构在做什么

```text
浏览器
  ├─ /          → Nginx → 静态 HTML（单文件前端）
  ├─ /proxy     → 127.0.0.1:8787 → MxsDoc 文件接口（目录/上传/下载）
  └─ /api/      → 127.0.0.1:8788 → SQLite 共享状态服务
```

- **MxsDoc 只负责文件和目录**，继续用现有网盘。
- **SQLite 负责共享状态**：项目/中心、角色和管理员、审批状态、删除/占位申请、合规检查预设、审计日志。
- 前端仍然用 localStorage 做本地缓存；启动时从 `/api/state` 拉服务器快照，写入时按 key 增量同步到 SQLite。
- 所有服务只监听 `127.0.0.1`，由 Nginx 对内提供服务。

## 2. 服务器准备

要求：

- 公司内网 Linux 服务器，能访问 `https://db0.tjrbiosciences.com`
- 已安装 `nginx`、`python3`；SQLite 用 Python 标准库，不用额外安装数据库
- 一个内网域名（推荐），例如 `etmf.company.com`；没有内网 DNS 时可以直接用 WireGuard 虚拟 IP
- HTTPS 证书，覆盖实际访问的域名/IP（公司内部 CA 签发即可）

Debian/Ubuntu 示例：

```bash
sudo apt update
sudo apt install -y nginx python3
sudo useradd --system --no-create-home --shell /usr/sbin/nologin etmf || true
sudo mkdir -p /opt/etmf/web /opt/etmf/proxy /opt/etmf/state /opt/etmf/data
```

把文件放进去：

```bash
sudo cp 'eTMF_System（SQLite共享版）.html' /opt/etmf/web/index.html
sudo cp deploy/etmf_proxy_server.py /opt/etmf/proxy/
sudo cp deploy/etmf_state_server.py /opt/etmf/state/
sudo cp deploy/etmf-proxy.service /etc/systemd/system/
sudo cp deploy/etmf-state.service /etc/systemd/system/
sudo chown -R etmf:etmf /opt/etmf
sudo systemctl daemon-reload
sudo systemctl enable --now etmf-proxy etmf-state
```

检查两个服务：

```bash
curl http://127.0.0.1:8787/health
curl http://127.0.0.1:8788/api/health
```

分别应返回 `"status": "ok"` / `"ok": true`。

> 如果发行版的 Python 不在 `/usr/bin/python3`，改两个 `.service` 里的 `ExecStart`。
> 如果你的首个管理员不是 `zhangdie@tgrx.local`，把 `deploy/etmf-state.service` 里的 `ETMF_ADMIN_USERS` 改成实际管理员账号（逗号分隔），再启动服务。

## 3. 配置 Nginx

```bash
sudo cp deploy/nginx-etmf.conf /etc/nginx/conf.d/etmf.conf
```

编辑 `/etc/nginx/conf.d/etmf.conf`：

- 把 `etmf.example.com` 改成实际域名
- 证书路径改成公司证书路径
- `root /opt/etmf/web;` 保持不变
- 如果只允许 WireGuard 访问，把 `listen 443 ssl http2;` 改成 `listen <WireGuard地址>:443 ssl http2;`，或用防火墙限制来源网段

Nginx 必须保留两个 location：

- `/proxy` → 文件代理 `127.0.0.1:8787`
- `/api/` → 共享状态服务 `127.0.0.1:8788`

检查并重载：

```bash
sudo nginx -t
sudo systemctl reload nginx
```

## 4. WireGuard 远程访问

软件部署不变，网络侧注意：

1. Nginx 的 443 必须监听 WireGuard 客户端能到达的地址，例如 `listen 10.8.0.1:443 ssl http2;`，或用防火墙只放行 `wg0` 网段。
2. WireGuard 客户端的 `AllowedIPs` 要包含服务器地址/内网段；split tunnel 时尤其要加。
3. 访问地址优先用公司内网域名；没有 DNS 时用 `https://10.8.0.1`，但证书必须包含该 IP 的 SAN。
4. 不要在公网开放 80/443；`8787`、`8788` 只监听 `127.0.0.1`，不要对外。
5. 登录密码在请求里只是 Base64，不是加密；即使是 WireGuard 内网，也建议 Nginx 终点用 HTTPS。

## 5. 前端代理地址

`eTMF_System（SQLite共享版）.html` 已改为：

- 通过 `http://` 或 `https://` 打开、且主机名不是 `localhost/127.0.0.1` 时，自动使用当前站点根地址作为代理地址。
- 前端请求 `https://etmf.company.com/proxy?u=...`，Nginx 转发到 `127.0.0.1:8787`。
- 直接双击本地 HTML 时，仍回退到 `http://localhost:8787`。

**注意：** 共享状态服务只在“通过内网域名或 WireGuard IP 打开”时启用；用 `localhost/127.0.0.1` 打开会退化为纯本地缓存，适合开发调试，不适合验收多人共享。

如果浏览器以前打开过本地版，`localStorage` 里可能存着 `http://localhost:8787`。服务器版会自动替换；仍异常时，到“系统设置 → 代理地址”改成站点根地址，例如：

```text
https://etmf.company.com
```

程序会自动在后面拼 `/proxy`。

## 6. 首次初始化共享数据

部署后第一次打开，建议由**管理员账号**操作：

1. 先确认 SQLite 是空库：`curl http://127.0.0.1:8788/api/health`，`rows` 应为 `0`。
2. 用管理员账号从内网域名登录，打开一次页面。
3. 前端会把当前浏览器里的项目/中心、角色、合规预设等共享键写入空库，作为初始数据。
4. 之后所有浏览器都以服务器为准；空库的 seed 入口会自动关闭，不会反复覆盖。

如果第一个打开的人不是管理员，空库不会被写入；等管理员打开即可。也可以由管理员在页面里重新保存一次项目/角色/预设。

## 7. 验证清单

服务器本机：

```bash
curl http://127.0.0.1:8787/health
curl http://127.0.0.1:8788/api/health
sudo journalctl -u etmf-proxy -f
sudo journalctl -u etmf-state -f
```

远程同事浏览器（先连 WireGuard）：

1. 打开 `https://etmf.company.com/`
2. 登录页能看到服务器地址和代理地址
3. 用 MxsDoc 账号登录
4. 打开 TMF 目录，上传/下载一个小文件
5. 用两个浏览器分别登录，测试：
   - 管理员改一个项目/角色，另一个浏览器刷新/等待约 20 秒后应同步
   - 设置一次合规预设，另一个浏览器打开合规检查应看到相同值
   - 对同一个文件做审批，另一个浏览器刷新审批队列应看到相同状态

如果登录报“代理已启用但无法连通”，检查：

- `systemctl status etmf-proxy etmf-state`
- Nginx 是否把 `/proxy` 转到 `127.0.0.1:8787`、`/api/` 转到 `127.0.0.1:8788`
- 服务器能否访问 `https://db0.tjrbiosciences.com`

## 8. 备份与升级

SQLite 数据库在：

```text
/opt/etmf/data/etmf.db
```

建议每天备份（有 sqlite3 CLI 时）：

```bash
sudo sqlite3 /opt/etmf/data/etmf.db ".backup '/opt/etmf/data/etmf-$(date +%F).db'"
```

没有 sqlite3 CLI 时，先停服务再复制：

```bash
sudo systemctl stop etmf-state
sudo cp /opt/etmf/data/etmf.db /opt/etmf/data/etmf-$(date +%F).db
sudo systemctl start etmf-state
```

升级前端只需替换 HTML：

```bash
sudo cp '新的 eTMF_System.html' /opt/etmf/web/index.html
sudo chown etmf:etmf /opt/etmf/web/index.html
```

Nginx 对 `index.html` 设置了 `no-store`，用户普通刷新即可拿到新页面。状态服务代码或表结构变更时才需要重启：

```bash
sudo systemctl restart etmf-state
```

## 9. 共享范围与限制

**已放到 SQLite 的共享数据：**

| 数据 | localStorage key |
|---|---|
| 项目、中心配置 | `etmf_projects`、`etmf_site_rows` |
| 项目/中心角色、管理员 | `etmf_roles_trial`、`etmf_roles_site`、`etmf_admins`、`etmf_admin` |
| 审批状态/备注 | `etmf_remark_*`、`etmf_remark_name:*` |
| 删除申请、占位、已关闭占位 | `etmf_delete_requests_v1`、`etmf_placeholder_v1:*`、`etmf_closed_placeholder_v1:*` |
| 合规检查预设 | `etmf_compliance_presets_v1` |
| 审计日志 | `etmf_audit` |

**仍留在每台电脑本地的：** 侧栏宽度、预览缓存、文件索引/扫描缓存、登录“记住账号”等，这些是每台电脑的 UI/缓存数据，不需要共享。

**限制：**

- 同步粒度是 localStorage key。同一个 key 被两个人同时改，仍是“后写覆盖先写”；角色/管理员这种低频配置影响不大，审批备注按文件分 key，冲突面小。
- 当前状态服务按 `X-ETMF-User` 做轻量管理员校验（角色/管理员 key 只有管理员能写），没有接公司 SSO；接口只应通过 WireGuard 访问，不要暴露公网。
- SQLite 适合十几到几十人、低并发审批。以后要做多实例、高可用或更复杂的报表，再换 PostgreSQL。
