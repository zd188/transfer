# eTMF 服务端权威架构设计（评审稿 v1）

- 基线：`v1.27 · 2026-12-11`（`index.html` SHA-256 `9c89c3e4…3fe4`，已核对一致）
- 范围：数据层重构。UI 结构、字段、状态色、交互习惯保持不变
- 配套文件：`schema.sql`（建表）、`MIGRATION.md`（迁移与 dry-run）、`IMPLEMENTATION_PLAN.md`（分阶段实施、验收、回滚）
- 状态：**待确认**。§12 列出需要你拍板的决定，确认后才开始写代码

---

## 0. 读代码后确认的现状（设计依据）

以下是读 `index.html`、两个 Python 服务和部署配置后确认的事实，与需求文档有出入或需要补充的地方用 ⚠ 标出。

| # | 现状 | 对设计的影响 |
|---|---|---|
| 1 | 登录：前端直接调 MxsDoc `getAuthCode.do`（`userName`、`pwd`=base64、`type=1`），拿到的 `authCode` 放在浏览器内存，之后每个 `/proxy` 请求都带上 | 服务端可以用同一个接口验证账号密码，换成本系统会话；`authCode` 改为只在服务端保存 |
| 2 | ⚠ 勾选「记住登录」后，**明文密码**写进 `localStorage['etmf_login_remember_v1']` | 必须删除。改成只记账号，会话靠 Cookie 保持 |
| 3 | 文件元数据存在 `etmf_remark_<docId>` 和 `etmf_remark_name:<文件名>` 两种 key，值为 `[[ETMF_META]]{json}` | ⚠ `name:` key 只按文件名、不含目录，不同目录同名文件会互相覆盖。迁移时要按 `path`/`studyId+layer+siteId+cat` 还原目录，还原不了的进人工清单 |
| 4 | 没有元数据的文件，统计时按「待审批」算（`tallyStatus` 默认 `draft→submitted`） | 服务端扫描发现的新文件默认 `submitted`，口径不变 |
| 5 | 审批：`approvals[]` 追加，同时覆盖 `status/reviewedBy/reviewDate/reviewComment`；替换：状态改回 `submitted`，`history[]` 追加 `replace` | 拆成 `files`（当前状态）+ `file_approvals`（只追加）+ `file_history`（只追加） |
| 6 | 项目和中心是**每个用户登录时**由浏览器扫 MxsDoc 根目录自动发现的（`scanProjects`），然后写回共享 key | ⚠ 任何账号都能写 `etmf_projects`、`etmf_site_rows`（不在 `ADMIN_PREFIXES` 里）。新版改为服务端扫描发现，只有管理员能改 |
| 7 | 中心 id 不稳定：`site_1` / `site_row_<hash>` / `site_s<hash>` 都有；CRA 角色按**中心名**（`siteMatchKey`）匹配，不按 id | 新版 `sites` 用稳定 id，旧 id 进 `site_aliases`；迁移时用与前端逐字相同的 `siteMatchKey`/`siteIdentityKey` 匹配 |
| 8 | ⚠ 没配置任何角色的账号能看到**全部项目**，并有上传/替换/下载权限（`projectAccess`：`!model.hasAny → full`） | 这是安全缺口。**已决定（D3）**：新版默认看不到任何项目 |
| 9 | 删除规则：管理员可直接删；非管理员删「待审批」文件必须走申请；CRA 删任何文件或文件夹都要走申请；其他角色删非待审批文件可以直接删 | 服务端照搬这套规则 |
| 10 | 删除申请被批准后从数组里**直接删掉**，只剩审计文本 | 新版保留整条申请记录（状态改为 approved/rejected） |
| 11 | 占位：`etmf_placeholder_v1:<目录>` 是打开的占位，`etmf_closed_placeholder_v1:<目录>` 是灰色「已关闭」行；管理员可「彻底删除」 | 合并成一张 `placeholders` 表，用 `status` 区分 open / closed / fulfilled / deleted |
| 12 | 审计：一个 JSON 数组，上限 500 条，每台电脑「读 → 改 → 整体写回」 | ⚠ 多人同时写会互相覆盖、丢记录。新版每条审计单独插入，由服务端写 |
| 13 | ⚠ 归档率趋势快照 `etmf_archive_trend_v1` **只存在本机**，从未共享 | 新版存服务端；旧快照只能从各电脑的 localStorage 导出里收集 |
| 14 | 合规检查：「已有文件数」= 末级目录里的直接文件数，不区分状态；预设值 = 通用 + 中心特殊 | 服务端用同一口径计算 |
| 15 | 仪表盘：归档率 = `archived / (total + missing)` 四舍五入；missing = 范围内打开的占位数 | 写成 SQL 视图 `v_scope_stats`，所有页面共用一个口径 |
| 16 | 上传前端生成文件名 `项目_中心或study_分类号_名称_V版本_日期.ext`；同名上传等于覆盖，并继承旧历史 | 文件名规则保留在前端（用户上传前要预览）；服务端再校验一遍，同名按「重新上传」处理并继承历史 |
| 17 | 部署：`install-etmf.sh` 默认 HTTP `:80`（WireGuard 内网）；域名 HTTPS 配置存在但「未部署」 | Cookie 的 `Secure` 标志要按实际协议决定（§5.2） |
| 18 | 两个 Python 服务都是标准库 `ThreadingHTTPServer`；代理把整个请求体读进内存（最大 300 MB） | 新服务继续只用标准库；上传改为落临时文件再流式转发，不整块读进内存 |

---

## 1. 目标与原则

1. **唯一权威**：业务事实只存在于服务器 SQLite（新库 `etmf2.db`）。MxsDoc 只存文件本体；文件的存在与否由服务端扫描和服务端文件操作写进库里。
2. **前端只读服务器结果**：列表、目录树、汇总、审批队列、仪表盘数字都由 API 返回。浏览器缓存必须带 `revision`，可以随时丢弃。
3. **写操作走服务端事务**：每个写操作都在一个 SQLite 事务里完成：「业务写入 + 审计 + revision 加一 + 变更日志」。涉及 MxsDoc 的操作，先由服务端调 MxsDoc，成功后才写业务数据。
4. **权限在服务端**：每个请求都从会话取得真实账号，再判断「项目 + 层面 + 中心 + 权限点」。
5. **只用现有设施**：Ubuntu + Nginx + Python 3 标准库 + SQLite（WAL）。不引入任何第三方包、Docker、Redis、外部云。
6. **不碰旧数据**：新库是新文件，旧 `etmf.db` 和旧服务原样保留，用来回滚。

---

## 2. 部署拓扑

### 2.1 目标拓扑（切换后）

```text
浏览器（单文件 index.html）
  │  Cookie: etmf_sid (HttpOnly; SameSite=Strict)   Header: X-CSRF-Token
  ▼
Nginx :80/:443
  ├─ /                 → /opt/etmf/web/index.html（新前端）
  ├─ /legacy/          → /opt/etmf/web-legacy/index.html（v1.27，只读回滚入口，见 §11）
  ├─ /api/state        → 127.0.0.1:8788  旧状态服务（切换后 Nginx 只放行 GET）
  ├─ /api/events       → 127.0.0.1:8790  新服务 SSE（单独 location，关缓冲、长超时）
  ├─ /api/             → 127.0.0.1:8790  新服务 etmf-app
  └─ /proxy            → 127.0.0.1:8787  旧代理（只给 /legacy/ 用；阶段 C 下线）

etmf-app（新，Python 3 标准库，单进程多线程）
  ├─ HTTP API（认证、项目、角色、文件、占位、申请、合规、仪表盘、审计）
  ├─ MxsDoc 网关（服务端持有 authCode；上传/删除/替换/重命名/建目录/下载）
  ├─ 扫描调度器（后台线程；每项目同一时间最多 1 个任务；全局并发上限）
  ├─ SSE 推送中心（读 change_log）
  └─ SQLite /opt/etmf/data/etmf2.db（WAL）

etmf-backup.timer（新，systemd 定时器，每天在线备份 etmf2.db）
```

### 2.2 为什么合成一个进程，而不是「状态服务 + 代理」两个

- 「MxsDoc 操作成功才写业务数据」要求文件操作和数据库写入在同一段服务端代码里完成；分在两个进程就要跨进程协调。
- `authCode` 只在服务端保存的前提是：所有 MxsDoc 调用都由持有会话的那个进程发出。
- 单进程内可以用进程内的锁串行化 SQLite 写入和同一文件的并发操作，不需要外部锁服务。
- 20 人的规模，`ThreadingHTTPServer` 每连接一个线程就够了（SSE 每个标签页占 1 个线程，60 个以内没有压力）。

代价：上传大文件会占用 app 进程的一个线程和临时磁盘空间。用「流式落盘 + 流式转发」控制内存，并限制同时上传数（默认 4 个，可配置）。

### 2.3 进程内模块划分（`/opt/etmf/app/`）

```text
etmf_app.py          入口：读配置、建表/升级、启动 HTTP + 调度器
etmf/config.py       环境变量 → 配置对象
etmf/db.py           连接工厂、PRAGMA、写锁、事务辅助（tx() 上下文：自动 revision+1 + change_log）
etmf/auth.py         登录、会话、CSRF、限速
etmf/authz.py        权限模型（§5），纯函数，单测全覆盖
etmf/structure.py    TMF 目录结构常量（与前端 TRIAL_STRUCTURE/SITE_STRUCTURE 逐项一致，带一致性测试）
etmf/paths.py        路径规范化、路径 ↔ 项目/层面/中心/分类 互相解析、siteMatchKey 等（与前端逐字等价）
etmf/mxsdoc.py       MxsDoc 客户端（getAuthCode/list/upload/delete/rename/getDoc/link/addDir），白名单与超时
etmf/services/*.py   projects, roles, files, placeholders, delete_requests, compliance, dashboard, audit, trend
etmf/scanner.py      扫描调度与目录对账（§7）
etmf/events.py       SSE 与 /api/changes
etmf/http.py         路由、JSON 编解码、错误码、请求体限制
tools/etmf_migrate.py   迁移（dry-run / apply / verify / export-legacy）
tools/etmf_backup.py    在线备份（sqlite3.Connection.backup，不依赖 sqlite3 命令行）
tools/etmf_baseline.py  迁移前基线：用旧口径统计各项目数量（见 MIGRATION.md §2）
tests/               unittest + 假 MxsDoc 服务器（标准库实现）
```

---

## 3. 数据模型

完整 DDL 见 `schema.sql`（已在 SQLite 3.46 上建表，并跑过约束冒烟测试：重复文件、非法状态、版本号跳号、改审批历史、重复待审批申请、重复扫描任务都会被拒绝）。下面只说明设计意图。

### 3.1 表一览

| 表 | 作用 | 来自旧数据 |
|---|---|---|
| `users` | 账号、显示名、是否管理员、状态 | `etmf_admins`/`etmf_admin` + 角色表里出现的账号 + 登录 |
| `sessions` | 会话（只存 token 的哈希）、CSRF、服务端保存的 MxsDoc authCode | 新增 |
| `login_attempts` | 登录失败限速 | 新增 |
| `app_settings` | rootPath、reposId、serverUrl、扫描间隔等 | 原来在每台电脑的 `etmf_cfg` |
| `projects` / `sites` / `site_aliases` | 项目、中心、旧中心 id 映射 | `etmf_projects`、`etmf_site_rows` |
| `trial_roles` / `trial_role_projects` | 项目层角色（一行可关联多个项目）+ 权限点 | `etmf_roles_trial` |
| `site_roles` | 中心 CRA | `etmf_roles_site` |
| `config_versions` | 整组保存类配置（管理员名单、合规预设）的版本号 | 新增 |
| `files` | 文件元数据与当前状态（服务器权威） | `etmf_remark_*` + 服务端扫描 |
| `file_history` | 上传、第 N 次替换、重命名、删除、扫描发现……（只追加） | `history[]` |
| `file_approvals` | 审批历史（只追加） | `approvals[]`，或只有 `reviewedBy` 时补一条 |
| `file_ops` | MxsDoc 操作日志：幂等与崩溃对账 | 新增 |
| `placeholders` | 缺失占位（open/closed/fulfilled/deleted） | `etmf_placeholder_v1:*`、`etmf_closed_placeholder_v1:*` |
| `delete_requests` | 删除/关闭申请（保留历史） | `etmf_delete_requests_v1` |
| `compliance_presets` | 合规预设，展平到末级目录 | `etmf_compliance_presets_v1` |
| `archive_snapshots` | 归档率趋势 | 各电脑本机 `etmf_archive_trend_v1` |
| `audit_logs` | 审计（只追加） | `etmf_audit` |
| `scan_runs` / `scan_dirs` | 扫描任务、目录存在性/失败原因/非标准目录 | 新增（取代浏览器的 `Scan`、`scanMap`） |
| `project_revisions` / `change_log` | 每项目 revision、全局变更序号（同步核心） | 新增 |
| `migration_runs` / `legacy_map` / `legacy_orphans` | 迁移记录、旧 key 追溯、无法落位的旧数据 | 新增 |

### 3.2 关键约束

- **文件唯一性**：`(project_id, layer, site_id, dir_path, name)` 在未删除记录里唯一（部分唯一索引）。软删除后允许同名重新上传，旧记录和它的审批历史都保留。
- **审批、文件历史、审计只追加**：触发器禁止 UPDATE 和 DELETE。
- **乐观锁**：`files`、`placeholders`、`delete_requests` 都有 `row_version`，触发器强制每次更新必须正好加 1，防止应用层漏写 CAS。
- **待审批申请去重**：同一目标同一时间只能有一条 `pending` 申请。
- **扫描去重**：同一项目、同一范围同一时间只能有一个 `queued` 或 `running` 的扫描任务。
- **层面一致性**：`layer='site'` 必须有 `site_id`，`layer='trial'` 必须没有。

### 3.3 统计不建物化表（偏离需求建议的说明）

需求建议建 `scan_stats` 统计快照表。本设计**不物化统计数字**，而是从 `files` 和 `placeholders` 实时聚合（视图 `v_dir_file_counts`、`v_dir_missing_counts`、`v_scope_stats`），理由：

- 数据量很小：单项目约 2,700 个文件，全库预计 1 万到 5 万行。按项目做带索引的 GROUP BY 在毫秒级。
- 物化表本身就是「派生数据」。它会和明细不一致，这正是这次重构要消灭的问题。
- 服务端按 `(项目, revision)` 在内存里缓存聚合结果，revision 一变就失效。

`scan_dirs` 只保存「目录是否存在、最近一次列目录的时间和失败原因、非标准目录」这类**只有扫描才能知道**的信息，不保存任何数字。

如果压测发现慢，再加物化表，并在同一个写事务里维护它。这只是一个优化开关，不改 API。

---

## 4. 认证与会话

### 4.1 登录流程

```text
POST /api/auth/login {account, password}
  1. 限速：同账号 15 分钟内失败 ≥ 10 次，或同 IP ≥ 30 次 → 429
  2. 服务端调 MxsDoc getAuthCode.do（userName, pwd=base64, type=1）
  3. 失败 → 401，记 login_attempts（不记密码）
  4. 成功 → upsert users；生成 32 字节随机 token 和 csrf_token；
            sessions 写入 sha256(token)、csrf、mx_auth_code、过期时间
  5. 响应 Set-Cookie: etmf_sid=<token>; HttpOnly; SameSite=Strict; Path=/; [Secure]
     响应体：{user, csrf_token, capabilities}（不含 authCode）
  6. 密码在服务端只存在于这次请求的内存里，不落盘、不写日志
```

- 会话过期：空闲 12 小时（访问时滑动续期，每分钟最多写一次库），绝对 7 天。两个时长都可配置。
- `POST /api/auth/logout`：吊销会话，清 Cookie。
- MxsDoc 的 authCode 失效时（MxsDoc 返回未授权），API 返回 `401 {code:"mx_reauth"}`，前端跳回登录页。authCode 的有效期需要实测（§12 问题 Q2）。
- 「记住登录」复选框保留，含义改为「记住账号」，**不再保存密码**。会话能保持 7 天，日常基本不用重新输密码。
- 管理员：`users.is_admin=1`，再并上环境变量 `ETMF_ADMIN_USERS`（装机兜底管理员，与现在相同）。

### 4.2 CSRF 与来源校验

- 所有非 GET 请求都必须带 `X-CSRF-Token`，与会话里的值做常量时间比较，不一致返回 403。
- 同时检查 `Origin`（没有就看 `Referer`）的主机名必须等于 `Host`。
- Cookie 用 `SameSite=Strict`。三层防护叠加。
- 不再输出 `Access-Control-Allow-Origin: *`。新服务只接受同源请求。

### 4.3 Cookie 的 Secure 标志

现在的部署是 HTTP（WireGuard 内网 `:80`），而带 `Secure` 的 Cookie 在 HTTP 下浏览器不会发送。**已确认（Q4）：生产用 HTTP 访问**。因此配置 `ETMF_COOKIE_SECURE=auto`（默认值）：Nginx 传来的 `X-Forwarded-Proto` 是 https 时才加 `Secure`；当前 HTTP 下不加，以后启用 HTTPS 时不用改代码。

风险提示：HTTP 下，登录密码和会话 Cookie 在公司内网里是明文传输的（经 WireGuard 远程访问的那一段由 VPN 加密）。这与现状相同（现在的密码也是 base64 明文经 `/proxy` 传输），不是新引入的问题，但建议以后启用已经准备好的域名 HTTPS 配置。

---

## 5. 权限模型（服务端）

### 5.1 规则（与 v1.27 前端逐条对应）

```text
is_admin(acc)                          = users.is_admin 或 acc ∈ ETMF_ADMIN_USERS

project_access(acc, P):
  admin                                → 全部可见（项目层 + 全部中心）
  acc 在 P 有 trial_role，角色 ∈ {PM,APM,CTA,QC} → 项目层 + 全部中心
  acc 在 P 只有 trial_role 角色 CRA，或只有 site_roles → 只看 site_roles 里分配的中心，看不到项目层
  acc 没有任何角色                        → 不可见（已决定 D3；旧版是全部可见）

permissions(acc, P):                    取值 upload/replace/download/fileApprove/opApprove/snapshotSave
  admin                                → 全部
  在 P 有 trial_role                    → 这些行勾选权限的并集
                                          （旧数据未设置权限字段时按角色默认：
                                            CRA=上传/替换/下载；其余=上传/替换/下载/文件审批）
  在 P 只有 site_role                   → CRA 默认（上传/替换/下载）
  没有任何角色                           → 无任何权限（已决定 D3；旧版有上传/替换/下载）
```

### 5.2 每个操作的服务端判定

| 操作 | 条件 |
|---|---|
| 读文件、目录树、汇总、仪表盘 | `project_access` 覆盖该路径（项目层要求 full；中心要求该中心在授权范围内） |
| 上传 | 路径可见 + `upload` |
| 替换 | 路径可见 + `replace` |
| 下载 | 路径可见 + `download` |
| 预览（内置预览、MxsDoc 网页预览链接） | 路径可见即可（与 v1.27 相同：预览不检查 `download`）。注意：内置预览拿到的也是文件内容，是否收紧到需要 `download`，见 §12 D9 |
| 审批（批准/驳回/归档） | 路径可见 + `fileApprove` |
| 直接删除文件 | admin；或非 CRA、且文件状态不是「待审批」 |
| 提交删除/关闭申请 | 路径可见（CRA 和非管理员的情形与 v1.27 相同） |
| 批准/驳回删除/关闭申请 | `opApprove`（对申请所属项目） |
| 重命名 | 路径可见 + `replace`（v1.27 没有单独的权限点；如果你希望收紧，§12 D6） |
| 新增占位（目录内） | 路径可见（与 v1.27 相同） |
| 关闭、彻底删除占位 | admin 直接处理；其他人提交申请 |
| 中心批量占位（中心占位页） | admin |
| 保存归档率快照 | `snapshotSave`；数字由**服务端计算**，不接受客户端传来的数字 |
| 项目、中心、角色、管理员、合规预设、建目录 | admin（合规预设现在任何能进合规页的人都能改；新版建议只允许 admin 和项目 PM。§12 D5） |
| 审计查看 | admin 看全部；其他人只看自己可见项目的记录 |

- 路径归属由 `paths.classify(dir_path)` 解析，**不信任客户端传来的 project/site 参数**。解析不出项目的路径只有 admin 能访问。
- 接口返回的列表在 SQL 层就按可见范围过滤（`WHERE project_id IN (...) AND (layer='trial' AND full) OR site_id IN (...)`）。不是先查出来再在内存里删。
- 无权限返回 403，未登录返回 401。伪造 `X-ETMF-User` 头没有任何作用（新服务不读这个头）。

### 5.3 前端如何拿到权限

`GET /api/bootstrap` 返回 `capabilities`：每个可见项目的 `{full, sites:[…], perms:[…]}`，以及导航用的角色（admin/manager/cra/other）。前端用它控制按钮显示和导航，逻辑与 `navAllowed` 相同。这只影响体验，真正的权限判断仍在服务端。

---

## 6. API 设计

### 6.1 通用约定

- 基础路径 `/api`，JSON（UTF-8）。成功 `{"ok":true,"data":…,"revision":{"<pid>":n}}`；失败 `{"ok":false,"error":{"code":"…","message":"中文提示","current":…}}`。
- 状态码：400 参数错 / 401 未登录或 `mx_reauth` / 403 无权限 / 404 / 409 版本冲突（`current` 带当前值）/ 413 太大 / 422 业务规则不允许 / 429 限速 / 502 MxsDoc 失败 / 503 维护模式。
- 写接口必须带 `X-CSRF-Token`；修改已有记录必须带 `expected_version`。
- 文件操作接口接受 `client_op_id`（UUID）做幂等：同一个 id 重试时直接返回第一次的结果。
- 列表接口分页：`page`（从 1 开始）、`page_size`（默认 200，最大 1000）、`sort`、`dir`；响应带 `total`。
- 每个读接口的响应都带 `revision`。

### 6.2 接口清单

**认证 / 启动**

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | 登录，建会话 |
| POST | `/api/auth/logout` | 登出 |
| GET | `/api/auth/me` | 当前用户、csrf_token |
| GET | `/api/bootstrap` | 当前用户可见的项目/中心、capabilities、全局设置（rootPath/reposId/serverUrl，预览链接用）、各项目 revision、目录结构版本号、最新 change seq。**只返回当前用户可见的范围** |

**项目 / 中心 / 角色（写操作仅 admin）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/projects` | 可见项目（admin 可加 `?all=1`） |
| POST / PATCH / DELETE | `/api/projects[/{id}]` | 新建、修改、归档（软删除） |
| POST | `/api/projects/import` | 批量导入（CSV/XLSX 仍由前端 SheetJS 解析，提交解析后的行） |
| POST | `/api/projects/{id}/init-dirs` | 服务端在 MxsDoc 建标准目录（取代前端 `initProjectDirs`） |
| POST | `/api/projects/discover` | 立即从 MxsDoc 根目录发现项目和中心（平时由调度器定时做） |
| GET / POST / PATCH / DELETE | `/api/projects/{id}/sites[/{sid}]` | 中心 |
| POST | `/api/sites/import`、`/api/sites/{sid}/init-dirs` | 批量导入、建中心目录 |
| GET | `/api/projects/{id}/people` | 项目内账号、姓名、角色（汇总页 CRA 列、审批人角色展示用；非 admin 也可读，只限可见项目） |
| GET / PUT | `/api/admin/admins` | 管理员名单（整组保存，带 `expected_version`） |
| GET / POST / PATCH / DELETE | `/api/admin/trial-roles[/{id}]` | 项目层角色 |
| GET / POST / PATCH / DELETE | `/api/admin/site-roles[/{id}]` | 中心 CRA |
| POST | `/api/admin/trial-roles/import`、`/api/admin/site-roles/import` | 批量导入 |

**目录树 / 文件**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tree?project=&layer=&site=` | 整棵标准目录树：每个节点 `{exists, files, filesTotal, status{…}, statusDirect{…}, missing}`、非标准目录、扫描新鲜度。**取代浏览器的 `Scan`/`scanMap`/目录圆点** |
| GET | `/api/files?project=&layer=&site=&dir=&status=&q=&page=` | 文件列表 / 搜索。打开目录时服务端顺带触发一次节流的目录对账（§7.2） |
| GET | `/api/files/{id}` | 文件详情 + `history[]` + `approvals[]` |
| PATCH | `/api/files/{id}` | 编辑元数据（备注等），带 `expected_version` |
| POST | `/api/files/upload?…` | 上传（请求体是原始文件字节，见 §6.3） |
| POST | `/api/files/{id}/replace` | 替换（请求体是原始字节，带 `expected_version`） |
| POST | `/api/files/{id}/rename` | 重命名 `{new_name, expected_version}` |
| POST | `/api/files/{id}/delete` | 直接删除（满足 §5.2 条件时） |
| POST | `/api/files/{id}/approval` | 审批 `{action: approved|rejected|archived, comment, expected_version}` |
| GET | `/api/files/{id}/download` | 服务端流式转发 MxsDoc 文件（支持 `?inline=1` 给内置预览） |
| GET | `/api/fs/browse?path=` | 只读浏览非标准目录（权限按路径判断） |
| GET | `/api/fs/health` | MxsDoc 连通性诊断（取代前端 `testConn`/`diagConn`） |

**汇总 / 审批队列 / 仪表盘 / 合规 / 导出**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/summary/badges?project=` | 待审批、已驳回、缺失、待处理申请数（侧栏徽标） |
| GET | `/api/summary/missing?project=&page=` | 缺失文件页（打开的占位） |
| GET | `/api/summary/rejected?project=&page=` | 退回文件页 |
| GET | `/api/approvals/queue?project=&page=&sort=` | 审批队列。**取代 `approvalRowsFromIndex`** |
| GET | `/api/dashboard?project=` | Trial 一行 + 各中心一行（数字服务端聚合）+ `computed_at` + 扫描状态 |
| GET | `/api/export/files?project=` | 导出用全量明细（只在用户点「导出」时调用，前端照旧用 SheetJS 生成 xlsx） |
| GET | `/api/compliance/presets?project=` | 合规预设 |
| PUT | `/api/compliance/presets/{project}/{kind}[/{site}]` | 保存一组预设 `{values, expected_version}` |
| GET | `/api/compliance/report?project=&layer=&site=` | 合规检查结果（服务端计算，同时写审计 `compliance`） |
| GET | `/api/trend?project=&site=` | 归档率趋势 |
| POST | `/api/trend/snapshot?project=` | 保存快照（服务端按当前统计生成） |

**占位 / 申请**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/placeholders?project=&dir=&status=` | 占位（目录内列表包含 open 和 closed 两种行） |
| POST | `/api/placeholders` | 新增 `{dir_path, name}`，或批量 `{targets:[…], name, scope, grp}`（中心占位页） |
| POST | `/api/placeholders/{id}/close` | 管理员关闭 `{reason}` |
| POST | `/api/placeholders/{id}/delete` | 管理员彻底删除（软删 `status=deleted`） |
| GET | `/api/placeholders/site-tree?project=&scope=&site=` | 中心占位页的计数树 |
| GET | `/api/delete-requests?project=&status=` | 申请列表 |
| POST | `/api/delete-requests` | 提交申请 `{type, file_id|placeholder_id, reason}` |
| POST | `/api/delete-requests/{id}/approve` | 批准 `{resolution: deleted|closed|hard_deleted}` |
| POST | `/api/delete-requests/{id}/reject`、`/cancel` | 驳回、申请人撤回 |

**同步 / 扫描 / 审计 / 运维**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/events` | SSE（§8） |
| GET | `/api/changes?since=<seq>` | 轮询兜底，返回 `seq` 之后与当前用户相关的变更 |
| POST | `/api/scan?project=&scope=` | 手动刷新（任务去重；已有任务时返回那个任务） |
| GET | `/api/scan/status?project=` | 进度、耗时、失败目录 |
| GET | `/api/audit?project=&action=&page=` | 审计 |
| GET | `/api/health` | 健康检查（库、MxsDoc、调度器、磁盘余量） |
| GET | `/api/admin/legacy-export` | admin：按旧 KV 格式导出（回滚用，§11） |

### 6.3 文件操作的服务端顺序（「MxsDoc 失败就不产生业务变更」）

以上传为例，替换、删除、重命名都是同一个模式：

```text
POST /api/files/upload?project=&layer=&site=&cat1=&cat2=&cat3=&name=&doc_name=&version=&fdate=&placeholder_id=&client_op_id=
Content-Type: application/octet-stream   Content-Length: N   （文件原始字节）

 1. 会话 + CSRF + 权限（upload，且路径归属与参数一致）
 2. 用 structure.py 算出目标目录；校验文件名（非法字符、长度、前缀与项目/中心一致）
 3. client_op_id 已存在 → 直接返回上次结果（幂等）
 4. file_ops 插入 state=started（独立小事务）
 5. 请求体流式写入临时文件（检查磁盘余量；超过上限返回 413）
 6. 流式 multipart 转发到 MxsDoc uploadDocRS（用会话里的 authCode）
      失败 → file_ops=mx_failed，返回 502，业务表不变
 7. getDocRS 取 docId、size、修改时间 → file_ops=mx_ok
 8. 一个写事务：
      files upsert（同名未删除 → 当作重新上传：状态回到 submitted，history 追加 reupload，继承旧历史）
      file_history 追加 upload
      placeholder_id 或同目录同名的打开占位 → fulfilled（等同旧 pruneExisting）
      同文件的待审批删除申请 → obsolete
      audit_logs 追加
      project_revisions +1，change_log 追加 {scopes:[files,tree,approvals,missing,dashboard], dir_paths:[目录]}
    → file_ops=committed
 9. 返回新文件 DTO + revision
```

**崩溃恢复**：服务启动时，以及之后每 5 分钟，检查 `file_ops` 里停在 `started`/`mx_ok`/`commit_failed` 的记录，向 MxsDoc 查实际结果，补写业务数据或标记失败（`reconciled`）。即使漏掉，目录扫描也会把文件补进来（`source='scan'`），状态是待审批，不会让文件「凭空消失」。

**同一文件的并发操作**：进程内按 `file_id`（新上传按 `dir_path|name`）加锁。再加上第 1 步和第 8 步各做一次 `row_version` 检查：两个人同时替换或审批同一个文件，后到的人得到 409 和当前值。

### 6.4 文件 DTO 与前端兼容层

前端渲染函数（`renderFiles`、`showMeta`、`showApproval` 等）读的是 `f.remark` 解码出来的 Meta 对象。为了**不改 UI 代码**，过渡期前端有一个适配函数：把服务端 DTO 转回旧的 `{id, name, path, size, type, remark: Meta.encode({...})}` 形状。这样渲染代码一行不动，只换数据来源。阶段 C 之后再逐步去掉这一层。

---

## 7. 扫描、索引与统计

### 7.1 服务端扫描器

- **身份**（已决定 D1）：专用只读服务账号 `1@tgrx.local`。账号和密码只写在服务器的 `/etc/etmf/etmf.env`（权限 600，属主 root:etmf）里，变量名 `ETMF_MX_SERVICE_USER` / `ETMF_MX_SERVICE_PASSWORD`，不进代码库、不进数据库、不写日志。这个账号**只用来列目录和读文件信息**：代码层面，服务账号的 MxsDoc 客户端只开放 list/getDoc 两种调用，上传、删除、替换、重命名、建目录一律用操作人自己会话里的 authCode。这个账号不能登录 eTMF 界面（`users.status='disabled'`，登录时直接拒绝），以免被当作普通账号使用。
- **调度**：
  - 项目/中心发现：每 10 分钟列一次根目录和各项目的 `TMF Site` 目录，取代每个浏览器登录时都扫一遍。
  - 全量对账：每个项目每 30 分钟一次（可配），在低峰时段错开执行。
  - 目录对账：用户打开目录时触发，同一目录 30 秒内最多一次（§7.2）。
  - 手动刷新：仪表盘或目录页的「刷新」按钮 → `POST /api/scan`。
  - 文件操作之后**不需要**全量扫描，因为业务数据已经在事务里写好了。
- **限流**：每个项目同一时间最多 1 个任务（唯一索引保证）；对 MxsDoc 的全局并发上限默认 8；单个请求超时 30 秒，失败重试 2 次，指数退避。
- **可观测**：`scan_runs` 记录进度、耗时、新增/更新/消失文件数；`scan_dirs.list_error` 记录失败目录；`/api/scan/status` 和仪表盘上显示「上次扫描 xx 分钟前，失败目录 n 个」。
- **不阻塞页面**：扫描在后台线程里跑。页面总是先拿到数据库里的当前结果；扫描写入变化后 revision 加一，页面通过 SSE 自动更新。

### 7.2 目录对账算法（一次 list 一个目录）

```text
MxsDoc 列出的文件 M，库里该目录未删除的文件 D（按 name 对应）：
  name ∈ M 且 ∉ D → 插入 files（source=scan，status 取 MxsDoc remark 中的 [[ETMF_META]] status，没有则 submitted）
                    file_history 追加 discover；同名打开的占位 → fulfilled
  name ∈ D 且 ∉ M → 如果 created_at 在 2 分钟宽限期内则跳过（MxsDoc 最终一致）；
                    否则软删除（deleted_by='scan'），file_history 追加 vanish
  两边都有        → 刷新 mx_doc_id / size / mx_modify_time（不动 status）
  列目录失败       → 只记 scan_dirs.list_error，绝不当成空目录处理（沿用 v1.27 的教训）
有任何变化 → 同一事务里 revision +1，change_log 记录 {scopes:[files,tree,…], dir_paths:[该目录]}
```

子目录：标准结构里的目录更新 `scan_dirs.exists_in_mx`；不在标准结构里的目录记为 `is_standard=0`（对应旧的「额外目录」提示）。

### 7.3 统计口径（一处定义，所有页面共用）

| 数字 | 定义 |
|---|---|
| 文件总数 total | 范围内未删除的 `files` 行数 |
| 待审批 / 已批准 / 已驳回 / 已归档 | 按 `files.status` 计数 |
| 缺失 missing | 范围内 `placeholders.status='open'` 的行数 |
| 归档率 | `round(100 × archived / (total + missing))` |
| 目录圆点 | 本目录直接计数 `statusDirect`；`status` 为本目录及所有子目录合计（与 v1.27 的 `mergeStatus` 相同） |
| 合规「已有」 | 末级目录里的直接文件数，不区分状态（与 v1.27 相同） |

仪表盘、目录树、缺失页、退回页、审批队列全部来自同一组 SQL。同一个 revision 下不可能出现数字对不上的情况。

---

## 8. 实时同步

### 8.1 revision 与变更日志

- 每个写事务都执行 `project_revisions.revision += 1`，并插入一条 `change_log`：`{seq, project_id, revision, scopes, dir_paths, kind, entity, account, at}`。全局配置（管理员、角色、项目列表）记在 `project_id='_global'` 下。
- `seq` 全局单调递增，同时用作 SSE 的 event id 和轮询游标。
- `change_log` 保留 30 天，每天清理一次。

### 8.2 SSE

```text
GET /api/events          （Nginx：proxy_buffering off; proxy_read_timeout 1h）
  → 连接时校验会话；带 Last-Event-ID 时从该 seq 之后补发（断线期间的变更不丢）
  → 如果请求的 seq 已经被清理，发 event: reset → 前端重新拉 bootstrap 和当前页面
  → 只推送当前用户可见项目的事件（以及 _global）
  → 每 15 秒发一次 : ping；会话过期时发 event: auth 后断开
data: {"seq":1234,"project":"proj_xxx","revision":88,"scopes":["files","tree","approvals","dashboard"],
       "dirs":["/文件管理系统-eTMF/P1/临床试验主文件夹（TMF Trial)/05 项目管理/05.02 监查计划以及更新"],
       "kind":"upload","by":"a@tgrx.local","at":"…"}
```

实现方式：写事务提交后，把 `seq` 通知给进程内的条件变量；每个 SSE 线程被唤醒后，从 `change_log` 读出新行，过滤后推送。不需要额外的消息组件。

### 8.3 客户端处理

```text
收到事件 e：
  如果 e.revision ≤ 本地已知的该项目 revision → 忽略（自己刚写过的已经在写响应里更新了）
  按 scopes 让缓存失效，只重新拉当前页面需要的数据：
    files     → 当前目录在 e.dirs 中时，重新拉 /api/files?dir=
    tree      → 重新拉 /api/tree（目录树圆点、数量）
    approvals / rejected / missing → 当前页是对应汇总页时重新拉；侧栏徽标总是拉 /api/summary/badges
    dashboard → 当前页是仪表盘时重新拉 /api/dashboard
    config / roles → 重新拉 /api/bootstrap（权限变化后导航立即更新）
  多个事件在 150 ms 内合并成一次请求
```

- **兜底轮询**：SSE 断开时，每 5 秒调一次 `GET /api/changes?since=`；SSE 正常时每 60 秒调一次核对。
- **断线重连 / 页面重新可见 / 切换项目**：先拉最新 revision，与本地缓存的 revision 比较，不一致就重新拉，绝不直接显示旧快照。
- **自己的写操作**：写接口的响应里带更新后的实体和新 revision，前端立刻更新界面，不等 SSE。

时延预算：A 端写事务提交 → SSE 推送不超过 100 ms → B 端合并等待 150 ms → 拉取不超过 300 ms。正常情况 1 秒内可见，远低于 5 秒的要求。轮询兜底时最多 5 秒多一点。

### 8.4 浏览器缓存（只用来加速）

- 存储：IndexedDB 一个库 `etmf_cache_v2`，key 为 `账号|项目|查询`，value 为 `{revision, at, data}`。
- 页面打开时可以先显示缓存，但必须带上「正在同步」的提示；随后用服务端结果覆盖。revision 不一致的缓存立即作废。
- 登出或切换账号时清空。清空缓存或换电脑后重新登录，所有数据都从服务器恢复（验收项 10）。
- 删除的旧本地存储：`etmf_file_index_v1`、IndexedDB `etmf_system_db_v1`、`etmf_scan_v3:*`、`etmf_dash_v3:*`、`etmf_summary_scan_v1:*`、所有共享 key 的本地副本、`etmf_login_remember_v1` 里的密码。这些都由新前端在首次启动时清理。
- 保留在本机的只有 UI 偏好：折叠状态、排序、列宽等（`etmf_site_group_collapsed_v1` 之类）。

---

## 9. 冲突规则

| 对象 | 规则 |
|---|---|
| 文件状态、审批 | CAS：`UPDATE … WHERE id=? AND row_version=?`；影响 0 行 → 409，带当前状态和最新审批记录，前端提示「已被其他账号修改，请刷新」。审批历史只追加 |
| 替换、删除、重命名 | 调 MxsDoc 之前和写库时各检查一次 `row_version`，同时持有进程内文件锁。以服务端最终结果为准；MxsDoc 失败不写业务数据 |
| 占位 | 同目录同名只能有一个打开的占位（唯一索引）；关闭、删除带 CAS |
| 删除申请 | 同一目标只能有一条待审批（唯一索引）；批准和驳回带 CAS，两个审批人同时操作时后到的得到 409 |
| 项目、中心、角色 | 逐行 CAS；整组保存类（管理员名单、一组合规预设）用 `config_versions` 做 CAS；409 时返回当前值，前端显示差异后让用户重新提交 |
| 「后写静默覆盖」 | 所有更新接口都强制要求 `expected_version`，缺少时返回 400，从机制上杜绝 |

所有写入都经过进程内的单写锁，并使用 `BEGIN IMMEDIATE`，所以不会出现 `SQLITE_BUSY` 或 `database is locked`。读操作在 WAL 模式下与写并发，互不阻塞。

---

## 10. 前端改造

### 10.1 原则

- 页面结构、DOM id、CSS、文案、弹窗、表格列、状态色**全部不动**。改的只是「数据从哪里来、写到哪里去」。
- 交付物仍然是**一个可以直接部署的 `index.html`**。建议把业务脚本拆成 `web/src/*.js` 源文件，用一个标准库写的 `tools/build_web.py` 拼成单文件（SheetJS 原样内联）。这样审阅和比对改动更容易。如果你更想继续直接改单文件，也可以（§12 D7）。

### 10.2 新增模块

| 模块 | 职责 |
|---|---|
| `Api` | `fetch` 封装：自动带 CSRF；401 跳登录页；409 统一提示；`client_op_id` 生成；上传进度（XHR） |
| `Store` | 按 revision 管理缓存（内存 + IndexedDB），`get(query)` 先返回缓存再刷新 |
| `Sync` | SSE + 轮询兜底 + 重连补齐，按 scope 分发失效通知 |
| `Compat` | 服务端 DTO → 旧形状 `f.remark` 的适配（§6.4） |

### 10.3 被替换或删除的旧路径

| 旧 | 新 |
|---|---|
| `SharedState`、`Storage.prototype.setItem/removeItem` 钩子、`_onRemoteChange` | 删除；改用 `Sync` |
| `API.auth/req/list/upload/delDoc/rename/getLink/download/addDir/docInfo` 直连 `/proxy` | 改调 `/api/auth/*`、`/api/files/*`、`/api/projects/*/init-dirs`；浏览器不再持有 authCode |
| `Meta.save`/`API.editRemark`/`getLocalRemark`/`injectMeta`（元数据写 localStorage） | 删除；元数据来自 `/api/files` |
| `FileIndex`、`reconcileFileIndexFromRemarks`、`ensureIndexRemark`、`catalog` IndexedDB | 删除；改用 `/api/approvals/queue`、`/api/summary/*`、`/api/export/files` |
| `Scan`、`scanLayer`、`scanProjectSummaries`、`scanProjects`、`scanCurrentTree`、`maybeAutoScanTree` | 删除；改用 `/api/tree`、`/api/scan` |
| `dashCache*`、`shiftScanStatus*`、`bumpScanStatusByPath`、`applyRemote*Diff`、`notifyFsChange`、`invalidateFsCaches`、`removeFileMetadata` | 删除（服务端统一计算，没有需要手工修正的本地数字） |
| `loadDashboard`/`paintDashboard`、`renderDashSiteTable` 的数据部分 | 改调 `/api/dashboard`，渲染部分不变 |
| `summaryMissingRows`/`summaryRejectedRows`/`approvalRowsFromIndex` | 改调 API，返回的行结构与现在相同 |
| `Placeholder`/`ClosedPlaceholder`/`DeleteRequests`/`SitePlaceholder` 的读写 | 读写都改成 API；`counts/aggregate` 由 `/api/tree` 的 `missing` 字段提供 |
| `compliancePreset*`、`runCompliance` 的数据部分 | 改用 `/api/compliance/*` |
| `Trend`、`saveDashboardSnapshot` | 改用 `/api/trend` |
| `Audit.log/persist/load` | `log` 删除（服务端自己记）；页面改调 `/api/audit` |
| `loadProjects/saveProjects/loadSiteRows/saveSiteRows/loadRoles/saveRolesPersist/syncSitesFromRows` | 读来自 bootstrap，写改调管理 API；`syncSitesFromRows` 的合并逻辑移到服务端 |
| `saveRememberedLogin` 保存密码 | 只记账号 |
| 「系统设置」页的 serverUrl/proxyUrl/rootPath | 改为只读展示（由服务端 `app_settings` 统一配置，admin 可改） |

---

## 11. 兼容、切换与回滚（摘要）

详细步骤见 `IMPLEMENTATION_PLAN.md`。

- **阶段 A（并行影子运行）**：新服务上线，使用独立的库和端口。Nginx 新增一个**测试入口**（单独端口，如 `:8080`，只在内网/VPN 可达），提供新前端 + 新 API，数据来自旧库副本的迁移结果；生产入口 `:80` 完全不变。迁移工具反复对旧库副本做 dry-run，比对数量。
- **阶段 B（切换）**：先冻结旧状态服务的写入（Nginx 对 `/api/state` 只放行 GET/HEAD），做最终迁移，校验，然后切换新前端。旧前端放到 `/legacy/` 作为只读的回滚入口。
- **阶段 C（收尾）**：观察 2 周无回归后，下线旧代理和旧前端的写能力；旧 `state` 表永久保留，只读。
- **回滚**：切回旧的 Nginx 配置，解冻 `/api/state`。切换之后在新系统里产生的数据，用 `etmf_migrate.py export-legacy` 按旧 KV 格式写回旧库的**副本**，再由你决定是否替换旧库。

---

## 12. 需要你确认的决定与问题

### 12.1 决定（每项都附了建议）

已决定：D1、D3、Q4、D10、D11（2026-12-14）。

> **D11（2026-12-14）：同名文件。** 「替换」= 同名上传覆盖 MxsDoc 上的原文件（MxsDoc 保留历史版本），eTMF 记录保留并追加一条替换历史。「上传」时目标目录已有同名文件 → 该文件上传失败，提示「文件已存在，如需更新请使用替换」，同批其他文件照常上传。服务端在上传前实时列一次目标目录判断（不信任前端），前端选文件后也先提示一次，避免白传大文件。v1.27 是静默覆盖并合并历史，这里有意收紧。上传返回的文件编号按 v1.27 的做法读取（`data.docId` / `data.id`），没有时再查一次文件信息。

> **D10（2026-12-14）：不迁移旧数据，全新开始。** 新系统不读取旧 `etmf.db` 和浏览器数据：项目和中心从 MxsDoc 文件夹自动发现；角色、管理员、合规预设由管理员在新系统里重新配置（可用批量导入）；所有现存文件以「待审批」状态开始；审批历史、占位、删除申请、审计从新系统上线时开始记录。旧库保持原样，作为只读档案和回滚入口。`MIGRATION.md` 因此只保留 §7 回滚部分有效，其余作废。其余各项未另行说明的，按「建议」一栏执行；如需改动，在对应阶段开始前提出即可。

| # | 决定 | 建议 |
|---|---|---|
| D1 | 服务端扫描用什么身份？ | ✅ **已决定：只读服务账号 `1@tgrx.local`**（见 §7.1）。原建议：专用 MxsDoc 服务账号（只读全部项目目录即可，上传/删除仍用操作人自己的 authCode，审计和 MxsDoc 日志里记的都是真人）。不配置的话，后台定时扫描无法运行，只能在用户打开目录或点刷新时，用该用户的 authCode 扫描该用户可见的范围 |
| D2 | 会话时长 | 空闲 12 小时、绝对 7 天 |
| D3 | 没有配置任何角色的账号 | ✅ **已决定：默认看不到任何项目**（修复越权）。迁移报告会列出「最近 90 天在审计里出现过、但没有角色」的账号，切换前由管理员补角色。如果需要平滑过渡，可以临时打开 `ETMF_LEGACY_OPEN_ACCESS=1`，保留旧行为 |
| D4 | 「记住登录」 | 只记账号，不再保存密码 |
| D5 | 谁能改合规预设 | admin + 该项目的 PM（现在是任何能进合规页的人） |
| D6 | 重命名权限 | 沿用 `replace` 权限；重命名标准结构里的文件夹只允许 admin |
| D7 | 前端源码组织 | 拆成 `web/src/*.js`，用 `build_web.py` 生成单文件 `index.html` |
| D8 | 目录对账宽限期、全量扫描间隔 | 2 分钟、30 分钟，可配置 |
| D9 | 内置预览是否要求 `download` 权限 | 保持现状（不要求），避免回退；如果有保密要求再收紧 |

### 12.2 需要你提供或在服务器上确认的信息

| # | 问题 | 怎么确认 |
|---|---|---|
| Q1 | ✅ 已确认能访问。服务器能否直接访问 MxsDoc？ | `curl -sS https://db0.tjrbiosciences.com/DocSystem/ -o /dev/null -w '%{http_code}'` |
| Q2 | MxsDoc 的 authCode 有效期多长、过期时返回什么；`getDocRS` 是否返回 remark；`uploadDocRS` 的响应里是否带 docId | ✅ 部分确认（2026-12-14）：过期提示「无效授权码」、目录列表无 remark 字段、id 字段名为 docId。详见 `etmf-v2/docs/mxsdoc-notes.md`；getDocRS 和上传响应在阶段 3 前补测 |
| Q3 | 是否有人绕过 eTMF、直接在 MxsDoc 网页上传或删除文件？频率高不高？ | 决定全量扫描间隔 |
| Q4 | 当前生产是 HTTP（IP:80）还是 HTTPS（域名）？ | ✅ 已确认：HTTP |
| Q5 | 各账号浏览器的 localStorage 导出，尤其是**归档率趋势**（只在本机） | 我会提供一段在浏览器控制台运行的导出脚本（MIGRATION.md §3） |
| Q6 | 服务器 Python 版本、磁盘余量、是否已有备份 | `python3 --version; df -h /opt; ls /opt/etmf/data` |
| Q7 | 生产 `state` 表的一份**副本**（不是原库），用于 dry-run | MIGRATION.md §2 给出了在线备份命令 |
