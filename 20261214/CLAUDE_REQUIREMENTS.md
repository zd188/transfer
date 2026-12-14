# eTMF 多人共享版：从「浏览器本地优先」重构为「服务端权威」

版本基线：`v1.27 · 2026-12-11`  
适用对象：接手重构的 Claude / 全栈工程师  
文档性质：需求说明 + 现状说明 + 验收标准，不是现有代码的补丁清单

---

## 1. 一句话目标

把现在“每台电脑各自用 localStorage 当数据库、前端自己算索引和统计”的 eTMF，改造成：

> **服务器是唯一权威数据源，前端只通过 API 读写；localStorage / IndexedDB 只作为加速缓存，不能参与业务判断。**

改造后，A 电脑/账号做任何通过 eTMF 界面完成的操作，B 电脑/账号不需要点目录、不需要手动刷新，就能在几秒内看到一致结果。

---

## 2. 前因后果

### 2.1 系统最初怎么来的

这套 eTMF 最早是一个**单文件静态 HTML**工具，目标是让一个人在本机快速管理临床试验 TMF 文件：

- 文件本体放在公司现有的 MxsDoc 网盘。
- 浏览器通过一个 Python CORS 代理访问 MxsDoc 的 `/DocSystem/` 接口。
- 项目、中心、角色、审批、占位符、文件元数据等，直接存在浏览器 `localStorage`。
- 文件列表、目录树、仪表盘统计，由前端实时请求 MxsDoc 后自己计算，并缓存在 `localStorage` / `IndexedDB`。

这个模式对“一个人用”非常合适：不需要后端、不需要数据库、部署简单、改起来快。

### 2.2 后来怎么变成多人系统的

系统逐步被要求支持 20 人左右、不同角色、不同中心、远程访问。于是加了三样东西：

1. **SQLite 共享状态服务**：把一部分 `localStorage` key 同步到服务器。
2. **SSE 推送**：状态服务写库后通知所有浏览器拉取快照。
3. **文件操作广播（v1.27 的临时补丁）**：上传/删除/替换/重命名后，写一个 `etmf_remark_fs:<projectId>` 事件，让其他电脑清缓存重扫。

但系统的“骨架”仍然是本地优先：

- 数据源不唯一：MxsDoc 一套、服务器 KV 一套、每台电脑 localStorage 一套、IndexedDB 一套。
- 大量“派生数据”仍在前端计算：`FileIndex`、目录树红点、扫描缓存、仪表盘统计、审批队列。
- SQLite 只同步原始 key，不同步由这些 key 算出来的索引和统计。
- MxsDoc 没有 webhook/事件，文件变更只能靠重新扫描。

所以会出现这些现象：

- 缺失文件能同步，因为占位符是直接读 localStorage 原始 key。
- 退回文件/审批队列不同步，因为它们读的是前端 `FileIndex`；索引不重建就一直是旧数据。
- 必须点进某个目录，触发一次文件列表加载，索引才更新。
- 仪表盘和缺失/退回页数字对不上，因为一个读扫描缓存，一个读实时汇总。
- 上传/删除/替换后，另一台电脑的文件列表和统计还是旧快照。

### 2.3 结论

这不是“某个同步 bug 没修好”，而是：

> **单机本地优先的架构，被拿来承担多人实时共享的目标。**

继续在当前前端上打补丁可以短期可用，但每加一个功能就会多一条同步链路，长期维护成本会持续上升。重构的目标不是“再修一个同步点”，而是把权威数据层收到服务器。

---

## 3. 当前系统全貌

### 3.1 部署拓扑

```text
用户浏览器
  ├─ /                → Nginx → /opt/etmf/web/index.html（单文件前端）
  ├─ /proxy?u=...     → Nginx → 127.0.0.1:8787（Python CORS 代理）→ MxsDoc /DocSystem/
  └─ /api/state...    → Nginx → 127.0.0.1:8788（Python 状态服务）→ SQLite
```

- 服务器：公司内网 Ubuntu 24.04.5 LTS，单机。
- 前端：约 1.5 MB 单文件 HTML，无构建步骤。
- 文件存储：MxsDoc（`db0.tjrbiosciences.com`），不是本项目自建。
- 共享状态：`/opt/etmf/data/etmf.db`，SQLite，WAL。
- 服务管理：systemd `etmf-proxy`、`etmf-state`、`nginx`。
- 远程访问：公司 WireGuard（不是本系统自建）。

### 3.2 当前状态服务的数据模型

目前只有一个 KV 表：

```sql
CREATE TABLE state (
  key         TEXT PRIMARY KEY,
  value       TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  updated_by  TEXT
);
```

`value` 基本是 `localStorage` 原字符串，很多是 JSON。没有外键、没有版本号、没有业务约束。

当前共享 key 前缀：

```text
etmf_projects
etmf_site_rows
etmf_roles_trial
etmf_roles_site
etmf_admins
etmf_admin
etmf_compliance_presets_v1
etmf_delete_requests_v1
etmf_placeholder_v1:*
etmf_closed_placeholder_v1:*
etmf_remark_*
etmf_remark_name:*
etmf_audit
```

当前 API：

```text
GET    /api/health
GET    /api/state                     # 全量快照
GET    /api/state/<key>               # 单 key
PUT    /api/state/<key>               # 写 key
DELETE /api/state/<key>               # 删 key
POST   /api/state/batch               # 批量写
POST   /api/state/seed                # 空库初始化
GET    /api/state/events              # SSE，写库后通知
```

### 3.3 当前前端的关键对象

在 `CURRENT_CODE/web/index.html` 里搜索这些符号：

| 符号 | 作用 | 当前问题 |
|---|---|---|
| `SharedState` | 与 `/api/state` 同步 localStorage key；SSE 拉取 | 只同步原始 key，不同步派生数据 |
| `FileIndex` | IndexedDB 中的文件索引，审批/退回页读它 | 由前端扫描生成，不是服务器权威 |
| `Scan` | 目录扫描缓存，目录树/统计用 | 每台电脑各自一份，文件变更后易过期 |
| `summaryMetaPath` | 从文件元数据拼出 TMF 路径 | 依赖前端项目/中心配置 |
| `summaryRejectedRows` | 退回文件汇总 | 依赖 localStorage 元数据 + FileIndex |
| `approvalRowsFromIndex` | 审批队列 | 依赖 FileIndex，新上传/删除不自动出现 |
| `paintDashboard` | 仪表盘绘制 | 混用扫描缓存和实时汇总 |
| `_onRemoteChange` | 收到 SSE 后的刷新入口 | v1.27 仍在按页面逐个补刷新 |
| `reconcileFileIndexFromRemarks` | v1.26 加的本地索引重建 | 仍是前端补丁，不是服务端权威 |
| `notifyFsChange` | v1.27 加的文件操作广播 | 借用了 `etmf_remark_` 前缀，属于临时方案 |

### 3.4 当前安全债务（必须在重构中解决）

- `/api/state` 写接口只信任请求头 `X-ETMF-User`，没有真正的登录会话校验。
- 管理员判断依赖这个可伪造的请求头；普通用户理论上可以伪装管理员写 `etmf_roles_*`。
- 前端权限控制不能作为安全边界，服务端必须重新判断。
- 登录密码/`authCode` 只应短暂存在于登录流程，不应长期明文落 localStorage。

---

## 4. 重构目标

### 4.1 必须达到

1. **单一权威数据源**
   - 项目/中心、角色/管理员、审批状态与历史、占位符、删除申请、合规预设、审计、文件元数据、文件索引、目录统计、仪表盘统计，全部以服务器数据库为准。
   - 前端不得把 localStorage 中旧值当作业务事实。
   - 清空某台电脑的 localStorage 后重新登录，所有数据必须从服务器完整恢复。

2. **前端只读服务器结果**
   - 列表、汇总、审批队列、仪表盘数字由服务器 API 返回。
   - localStorage / IndexedDB 仅用于加速显示，必须可丢弃、可重建。
   - 不再由前端“扫描所有目录后自己算全局统计”。

3. **所有文件操作可感知**
   - 通过 eTMF 界面上传、删除、替换、重命名、改状态、审批、占位、删除申请后，其他在线客户端自动收到变更。
   - 目标：B 端不点目录、不手动刷新，5 秒内看到一致结果。
   - 断线期间发生的操作，B 端下次登录/切项目时能补齐，不显示旧快照。

4. **权限在服务端**
   - 每个 API 请求都校验会话、账号、项目、中心、角色。
   - CRA 只能看授权中心；PM/APM/CTA 按项目；管理员全量。
   - 前端隐藏按钮只是体验，不是权限。

5. **可运维**
   - 仍部署在现有单台 Ubuntu、Nginx、Python 3、SQLite 上。
   - 不引入 Docker/Kubernetes/Redis/Kafka/外部云。
   - 有自动备份、恢复步骤、迁移脚本、回滚方案。
   - 20 人规模可用。

### 4.2 明确不做

- 不替换 MxsDoc，不把文件本体迁到新存储。
- 不做离线多人编辑；断网时最多只读缓存/提示。
- 不接 AD/飞书/SSO；继续用 MxsDoc 账号体系，但会话由本系统服务端管理。
- 不做 UI 大改版；保留现有页面结构、字段、状态色、交互习惯。
- 不要求引入前端框架或 npm 构建；如果拆分代码，最终必须仍能产出**一个可直接部署的 `index.html`**。
- 不直接操作生产数据库；迁移必须可 dry-run、可备份、可回滚。

---

## 5. 建议的目标架构

> 以下是建议，Claude 可以在设计文档中调整，但必须满足第 4 节目标。

### 5.1 服务分层

```text
浏览器（静态 HTML/JS）
  ├─ /api/auth/*         登录、会话、当前用户
  ├─ /api/projects/*     项目/中心/角色
  ├─ /api/files/*        文件元数据、审批、状态、索引查询
  ├─ /api/placeholders/* 缺失占位
  ├─ /api/delete-requests/*
  ├─ /api/compliance/*
  ├─ /api/dashboard/*    服务端聚合统计
  ├─ /api/events         SSE：项目 revision 变化
  └─ /proxy              MxsDoc 文件接口（上传/下载/目录）
```

- 文件二进制仍走 `/proxy` → MxsDoc。
- 文件元数据、状态、审批、索引、统计走新的服务端 API。
- 文件操作完成后，服务端在同一个业务事务/操作序列里更新元数据并递增 `project_revision`，再发 SSE。
- 目录扫描是**服务端后台任务**，不是每次浏览器打开都全量扫。

### 5.2 数据表建议

至少包含：

```text
users                 账号、显示名、是否管理员、状态
sessions              会话 token、账号、过期时间、CSRF
projects              项目 id/code/name/has_trial
sites                 中心 id/project_id/code/name
trial_roles           项目层角色：account/project/role
site_roles            中心层 CRA：account/project/site/role
files                 文件元数据：project/layer/site/path/name/doc_id/
                      status/version/fdate/upload_date/modify_date/
                      size/confidentiality/updated_at/updated_by
file_approvals        审批历史：file_id/action/account/role/comment/at
file_replacements     替换历史/首次上传/第 N 次替换
placeholders          缺失占位：path/name/scope/status/reason/created_by
delete_requests       删除/关闭申请：type/status/project/path/name/reason
compliance_presets    Trial 通用/Site 通用/中心特殊
audit_logs            审计
scan_runs             扫描任务/状态/耗时
scan_stats            按项目/中心/目录的统计快照
project_revisions     每个项目的 revision、最后变更时间、变更类型
```

具体要求：

- 关键外键、唯一约束、索引必须建。
- `files` 以 `project_id + layer + site_id + path + name` 唯一。
- 审批历史只能追加，不能覆盖。
- 状态变更使用乐观锁（`version` 或 `updated_at` + CAS），不能静默后写覆盖。
- 所有写操作记录 `updated_by` 和 `updated_at`。
- 软删除/删除标记按业务需要设计，保证审计可追溯。

### 5.3 API 设计要求

- 所有写接口必须登录 + CSRF 校验 + 服务端权限校验。
- 列表/汇总接口支持分页，不要把全项目 2700 个文件一次返回给每个页面。
- `GET /api/bootstrap` 只返回当前用户需要的项目/中心/角色，不返回全量。
- `GET /api/files` 支持 `project/layer/site/path/status` 过滤。
- `GET /api/dashboard?project=...` 返回服务端聚合结果，前端不再自己 sum。
- `POST /api/files/{id}/status` 或审批接口：服务端 CAS 更新，追加审批历史，递增 revision。
- 上传/删除/替换/重命名：文件操作成功后调用服务端“提交元数据/变更”接口；如果 MxsDoc 操作失败，不产生业务变更。
- `GET /api/events?project=...`：SSE 推送 `revision` / 变更类型；客户端收到后按项目拉取对应数据，不再靠本地 diff 猜。
- 保留 5 秒轮询作为 SSE 兜底。

### 5.4 前端改造要求

- `SharedState` 从“业务数据源”降级为“只读缓存 + 会话状态”。
- 删除/禁用所有把 localStorage 当权威判断的代码路径。
- `FileIndex` 不再由浏览器扫描全项目生成；改为服务端索引查询结果的前端缓存。
- `Scan` 只缓存服务端返回的目录树/统计，不再自己扫全量。
- `summaryRejectedRows`、`approvalRowsFromIndex`、`paintDashboard` 改成读 API 结果。
- 登录后只拉当前用户可见范围；项目切换拉项目快照。
- 任何本地缓存必须有版本号/过期时间，服务端 revision 变化即失效。
- 保留现有 UI：TMF 目录、文件列表、审批弹窗、缺失/退回页、仪表盘、合规检查、导出、预览等。

### 5.5 认证与权限

- 登录仍用 MxsDoc 账号密码；服务端验证后建立本系统会话。
- 会话用 HttpOnly、Secure、SameSite Cookie 或签名 token；不要长期把密码放 localStorage。
- 服务端维护 `users`/角色；管理员列表以数据库为准。
- 所有 API 按“账号 + 项目 + 中心 + 角色”判断。
- 前端隐藏按钮只做体验；直接 curl 未授权接口必须返回 401/403。
- 审计记录真实操作账号，不信任客户端传的账号。

---

## 6. 迁移要求

### 6.1 迁移来源

- 服务器 SQLite `state` 表（当前共享 key）。
- 各账号浏览器 localStorage 的导出（可能存在分叉数据）。
- MxsDoc 现有目录/文件（用于重建文件索引）。

### 6.2 迁移原则

1. **先备份**：SQLite、`/opt/etmf/web`、迁移前数据库快照。
2. **服务器现有 `state` 优先**：它已经是多人共享后的相对权威版本；浏览器本地数据只作为缺失项补充，不能反向覆盖服务器。
3. **派生数据不迁移**：`FileIndex`、`Scan`、`dash` 缓存全部丢弃，服务端重建。
4. **审批历史不能丢**：从 `etmf_remark_*` 的 JSON 中解析 `history/approvals`，逐条写入。
5. **迁移工具必须支持 dry-run**：输出将迁移的项目/中心/角色/文件/审批/占位数量、冲突清单、跳过原因。
6. **迁移后校验**：项目数、中心数、文件数、各状态数、审批条数、占位条数、审计条数与迁移前对比。
7. **可回滚**：保留旧 `state` 表和旧前端，出问题能切回。

### 6.3 兼容策略

建议分阶段：

- 阶段 A：新服务端上线，旧前端仍读旧 `/api/state`，新旧双写/只读校验。
- 阶段 B：新前端切读新 API；旧 `/api/state` 保留只读兼容。
- 阶段 C：确认无回归后，停止旧同步补丁；保留只读导出接口。

禁止一次性删掉旧数据后直接上新前端。

---

## 7. 文件索引、扫描与统计

这是本次重构最容易低估的部分。

当前事实：

- MxsDoc `getSubDocListRS.do` 不支持递归，只能逐目录列。
- 浏览器同源 HTTP/1.1 每 origin 最多 6 条连接，前端并发再高也没用。
- 项目可能有 100+ 目录、2000+ 文件；全量扫描一次要几秒。
- 目前仪表盘缓存 1 小时，扫描缓存 24 小时，容易与实时状态冲突。

重构要求：

1. **服务端扫描**
   - 后台任务按项目/中心扫描，写入 `scan_stats` / `files`。
   - 支持增量：只重扫变更目录或按 revision 触发。
   - 扫描任务去重、限并发、可观测（进度、耗时、失败目录）。

2. **服务端统计**
   - 文件总数、待审批、已批准、已驳回、已归档、缺失、归档率，全部服务端聚合。
   - 不要把 2700 个文件明细返回给仪表盘再前端 sum。
   - 统计结果带 `revision` / `computed_at`，前端明确知道是否过期。

3. **前端只读缓存**
   - 页面首次打开可先显示缓存快照，但必须随后用服务端结果覆盖。
   - revision 变化立即失效；不能靠 1 小时 TTL 猜。
   - 目录树红点、文件列表、汇总页使用同一份服务端 revision。

4. **性能目标**
   - 20 人同时在线，普通页面操作不触发全量扫描。
   - 单项目仪表盘首屏 ≤ 2 秒（有缓存时），无缓存后台扫描不阻塞页面。
   - 文件操作后的增量刷新 ≤ 5 秒可见。
   - 单次扫描不产生重复请求；服务端可限制每项目同时 1 个扫描任务。

---

## 8. 实时同步与冲突

### 8.1 事件模型

- 每个项目一个 `revision`，任何业务写操作递增。
- SSE 推送 `{projectId, revision, changedScopes, at}`。
- 客户端收到后只拉取受影响 scope：
  - 文件列表：当前目录；
  - 审批/退回/缺失：项目汇总；
  - 仪表盘：项目统计；
  - 项目/角色：项目配置。
- 断线重连后先拉最新 revision 快照，不能只依赖事件流。

### 8.2 冲突规则

- 文件状态：CAS + 版本号；旧版本写入返回 409，前端提示“已被其他账号修改，请刷新”。
- 审批历史：追加，不覆盖。
- 项目/角色配置：低频写，服务端串行化；冲突返回 409 并显示当前值。
- 删除/替换：以服务端操作结果为准；MxsDoc 失败不能写业务状态。
- 不允许“后写静默覆盖”关键审批结论。

---

## 9. 验收标准

必须用两个浏览器 Profile / 两台电脑、两个账号，选同一个项目验收。

### 9.1 基础一致性

1. A 上传 1 个文件；B 不点目录、不刷新，5 秒内：
   - 当前目录文件列表出现新文件；
   - 文件总数 +1；
   - 待审批 +1；
   - 目录树对应目录圆点/数量更新；
   - 审计出现记录。
2. A 删除 1 个文件；B 5 秒内：
   - 文件消失；
   - 文件总数 -1；
   - 相关状态数 -1；
   - 不出现幽灵记录。
3. A 替换 1 个已驳回文件；B 5 秒内：
   - 状态变待审批；
   - 审批历史保留并新增替换记录；
   - 退回文件列表移除该条；
   - 审批队列出现该条。
4. A 审批通过/驳回；B 5 秒内：
   - 审批队列、退回文件、仪表盘同步；
   - 审批历史完整，含账号/角色/时间/备注。
5. A 新增/关闭占位；B 5 秒内缺失文件列表和数量一致。
6. A 修改项目/中心/角色；B 切项目或收到事件后一致；无权限账号看不到越权数据。

### 9.2 权限与安全

7. 未登录直接请求任意写 API：401。
8. CRA 账号请求未授权中心文件/审批：403。
9. 普通账号伪造 `X-ETMF-User` 为管理员：不能写管理员配置。
10. 前端清空 localStorage 后重新登录：所有业务数据从服务器恢复，页面不空。

### 9.3 稳定性

11. 重启 `etmf-state` / 新服务后，数据、会话、审批历史不丢。
12. 备份恢复后，项目/文件/审批/占位数量一致。
13. 20 个并发用户/请求下，无 SQLite locked、无 500、无重复写。
14. 扫描 100+ 目录不阻塞普通页面；失败目录有明确提示。

### 9.4 迁移

15. dry-run 报告数量与实际迁移后一致。
16. 迁移前后项目数、中心数、文件数、各状态数、审批条数、占位条数对得上。
17. 旧前端可作为回滚入口，旧 `state` 数据保留。

---

## 10. 交付物

Claude 需要交付：

1. `ARCHITECTURE.md`：目标架构、数据流、权限模型、同步模型、取舍说明。
2. `schema.sql` + 迁移脚本：建表、索引、旧 `state` 导入、dry-run、校验。
3. 服务端代码：认证、项目/中心/角色、文件元数据/审批、占位、删除申请、合规、仪表盘、SSE、扫描任务。
4. 前端改造后的 `index.html`（或可构建出单文件的源码）：保留现有 UI 和交互；本地缓存降级。
5. 自动化测试：
   - 服务端单元/集成测试；
   - 双客户端同步验收脚本或明确手工步骤；
   - 权限越权测试；
   - 迁移 dry-run/回滚测试。
6. 部署/升级/备份/回滚文档：面向不熟悉 Linux 的使用者，命令可复制。
7. 一份“变更清单”：改了哪些文件、数据库迁移了什么、如何回滚。

不要交付：
- 生产数据库密码、SSH 密码、VPN 私钥；
- 未说明的破坏性迁移；
- 只给设计不给可运行代码；
- 继续在前端堆同步补丁。

---

## 11. 工作方式要求

1. **先读代码，再设计**：不要假设当前实现；以 `CURRENT_CODE/web/index.html` 为准。
2. **先出设计评审**：架构、表结构、API、迁移、权限，确认后再大改。
3. **分阶段提交**：每阶段可运行、可回滚；不要一次性重写全部。
4. **保留现有功能**：角色权限、审批历史、缺失占位、合规检查、导出、预览、仪表盘、远程访问都不能回退。
5. **不要直接操作生产库**：迁移脚本只生成/演练；上线由用户执行，先备份。
6. **中文界面/中文文档**：用户是中文使用者；代码注释可中英混合。
7. **单机部署优先**：不引入额外中间件；Python 标准库优先；SQLite WAL 足够。
8. **安全优先**：服务端权限、会话、CSRF、审计；不要信任客户端身份。

---

## 12. 需要 Claude 先确认/自行查清的点

1. MxsDoc 登录接口能否由服务端验证账号密码并换会话？现有前端 `API.auth` 的请求/响应格式是什么？
2. MxsDoc 文件接口是否支持服务端批量列目录、获取 docId、上传/删除/重命名？现有 `/proxy` 已转发哪些路径？
3. 现有 SQLite `state` 数据中，`etmf_remark_*` 的 JSON 实际结构、审批历史字段是否完全一致？
4. 是否存在多个浏览器 localStorage 分叉数据需要导入？需要用户提供导出文件。
5. 服务器当前是否已有自动备份、磁盘余量、systemd 权限限制？迁移前必须确认。
6. 是否存在公司网络限制导致服务端不能直接访问 MxsDoc？现有代理是浏览器→Nginx→MxsDoc，服务端扫描需要同样的网络可达性。

---

## 13. 当前代码与文件清单

```text
CURRENT_CODE/
  web/
    index.html                        当前 v1.27 前端（1,507,843 字节）
  server/
    etmf_state_server.py              SQLite 共享状态服务 + SSE
    etmf_proxy_server.py              MxsDoc CORS 代理
  deploy/
    etmf-state.service                systemd：状态服务
    etmf-proxy.service                systemd：文件代理
    nginx-etmf.conf                   Nginx 站点模板
    nginx-etmf-domain.conf            域名版 Nginx 模板（未部署）
  docs/
    README-部署说明.md                现有部署说明
    零基础部署手册.md                 面向非 Linux 用户的部署步骤
  install-etmf.sh                     一键安装脚本（需按新架构重写）
```

当前前端 SHA-256：

```text
9c89c3e456c6b5829b4ddab8a2e77f2117ac4ce20888c4cf08e5d4a14ebf3fe4
```

当前版本标识：

```text
v1.27 · 2026-12-11
```

---

## 14. 最小可行重构顺序（建议）

> 目的是让 Claude 不要一上来重写全部；按可验收的切片推进。

**第 0 步：冻结基线**
- 备份当前 SQLite、前端、systemd、Nginx。
- 导出所有账号 localStorage 共享 key，作为迁移样本。
- 记录当前项目数/中心数/文件数/状态数/审批数，作为迁移校验基线。

**第 1 步：认证与服务端骨架**
- 会话、登录、用户、管理员、权限中间件。
- 保留旧 `/api/state` 只读兼容。
- 先让新 API 可登录、可返回当前用户。

**第 2 步：项目/中心/角色**
- 迁到关系表；服务端权限判断。
- 前端项目配置页切新 API。
- 验收：A 改角色，B 看不到越权中心。

**第 3 步：文件元数据与审批**
- `files`、`file_approvals`、`file_replacements`。
- 文件列表/审批/退回页切服务端查询。
- 验收：审批/状态/替换同步，历史完整。

**第 4 步：占位/删除申请/合规/审计**
- 迁入关系表。
- 验收：缺失页、删除申请、合规预设同步。

**第 5 步：文件索引与统计**
- 服务端扫描器 + `scan_stats` + `dashboard` API。
- 前端不再自己全量 scan/sum。
- 验收：仪表盘与列表数字一致，扫描不阻塞。

**第 6 步：事件与缓存**
- 项目 revision + SSE + 断线重连快照。
- 前端缓存全部带 revision，收到事件失效。
- 验收：A 上传/删除/替换/审批，B 5 秒内自动更新。

**第 7 步：迁移与切换**
- dry-run → 正式迁移 → 双读校验 → 切前端 → 观察 → 下线旧同步补丁。

---

## 15. 最后给 Claude 的提醒

这不是“给现有 localStorage 同步再加几个 key”的任务。  
如果只在现有前端上继续加 `notifyFsChange`、`reconcileFileIndexFromRemarks` 这类补丁，短期能过验收，长期仍然会出现新的不一致。

请把这次工作当成**数据层重构**：

- 先定义权威数据模型；
- 再让所有读写走服务端；
- 再把前端缓存降级；
- 最后用双客户端验收证明一致性。

用户没有 IT 支持，所有部署、备份、迁移、排错都要能由用户自己按文档完成。方案必须简单、可运行、可回滚，不要引入额外基础设施。

> （注：部分内容由豆包 AI 生成）