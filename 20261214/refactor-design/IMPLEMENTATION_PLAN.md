# eTMF 重构：分阶段实施计划、验收与回滚

配套：`ARCHITECTURE.md`、`schema.sql`、`MIGRATION.md`

## 0. 总体节奏

> **2026-12-14 调整（决定 D10：不迁移旧数据）**
> - 阶段 0 的旧库备份、浏览器导出不再需要；阶段 2–4 中「迁移工具」部分全部取消。
> - 阶段 2 改为：项目/中心由服务端从 MxsDoc 自动发现 + 管理员在新界面配置角色（支持 CSV/Excel 批量导入）。
> - 阶段 7 改为：首次全量扫描 → 管理员配置角色 → 切换 Nginx。没有数据迁移步骤，停写窗口缩短为约 10 分钟。
> - 回滚：恢复旧 Nginx 配置即可，旧库从未被改动；新系统期间产生的审批记录不会带回旧系统（旧系统也无此需求）。
> - **阶段 2 实际交付（2026-12-14）**：服务端部分按计划完成（发现、权限、角色/管理员接口、批量导入、建目录）。前端改为在测试入口提供独立的管理界面；**v1.27 完整页面的切换整体移到阶段 3 之后**：v1.27 的文件浏览依赖旧代理，只切配置页会出现「配置来自新库、文件来自旧通道」的混合状态，不利于验收。
> - **阶段 2 已验收（2026-12-14）**。阶段 3 前置：用 `tools/mx_write_probe.py` 实测上传、同名替换、下载链接、重命名、删除的返回格式。
> - 阶段 2 新增一条规则：删除 CRA 角色或把 CRA 改成其他角色时，同时取消该账号在相关项目的中心分配（v1.27 会残留，导致仍能看到中心）。

```text
阶段 0  冻结基线 + 拿到数据          生产不变
阶段 1  服务端骨架 + 认证             生产不变（新服务只在测试入口）
阶段 2  项目 / 中心 / 角色             生产不变
阶段 3  文件元数据 + 文件操作 + 审批   生产不变
阶段 4  占位 / 申请 / 合规 / 审计 / 趋势  生产不变
阶段 5  服务端扫描 + 目录树 + 统计      生产不变
阶段 6  事件推送 + 前端缓存降级         生产不变（测试入口上做双客户端验收）
阶段 7  正式迁移 + 切换（需求里的阶段 B）  ← 唯一一次影响生产的步骤
阶段 8  观察 2 周 + 下线旧补丁（阶段 C）
```

- 阶段 1 到 6 期间，生产环境的 v1.27 照常使用。新系统运行在**测试入口**（Nginx 单独开一个端口，例如 `:8080`，只在内网或 VPN 内可达），数据来自旧库副本的迁移结果，可以随时删掉重来。
- 每个阶段结束时交付：可运行的代码、自动化测试、手工验收步骤、本阶段的回滚方法。你确认这个阶段之后，我再开始下一个。
- 前端改动从阶段 2 开始，按页面逐个切到新 API；每个阶段结束时，测试入口上的新前端都是**可以完整使用**的（还没切换的页面暂时读迁移进来的快照，并在页面上明确标注）。

**测试基础设施**（阶段 1 就建好，之后每个阶段都在上面加用例）：

- `tests/fake_mxsdoc.py`：标准库实现的假 MxsDoc，支持 `getAuthCode`、`getSubDocListRS`、`uploadDocRS`、`deleteDocRS`、`renameDoc`、`getDocRS`、`getDocFileLinkRS`、`addDocRS`，可以注入失败和延迟。
- `tests/test_*.py`：`python3 -m unittest`，不依赖任何第三方包。
- `tests/two_clients.py`：用两个账号的两个会话，模拟 A 操作、B 通过 SSE 收到事件并拉到一致数据；断言时延不超过 5 秒。
- `tests/load_20.py`：20 个并发会话混合读写，断言没有 500、没有 `database is locked`、没有重复写入。

---

## 阶段 0：冻结基线、拿到数据（你来执行，我提供命令和脚本）

| 步骤 | 命令或动作 |
|---|---|
| 0.1 备份 | `sudo mkdir -p /opt/etmf/backup && sudo cp -a /opt/etmf/web /opt/etmf/backup/web-v1.27 && sudo cp /etc/nginx/conf.d/etmf.conf /opt/etmf/backup/ && sudo cp /etc/systemd/system/etmf-*.service /opt/etmf/backup/` |
| 0.2 旧库在线备份 | `MIGRATION.md` §1 第 1 步（不影响旧服务运行） |
| 0.3 浏览器导出 | 每个账号运行 `MIGRATION.md` §3 的脚本，收集 JSON 文件 |
| 0.4 环境信息 | `python3 --version; df -h /opt; nginx -v; cat /etc/nginx/conf.d/etmf.conf; curl -sS -o /dev/null -w '%{http_code}\n' https://db0.tjrbiosciences.com/DocSystem/` |
| 0.5 决定 | `ARCHITECTURE.md` §12 的 D1 到 D9 |

**验收**：我拿到旧库副本、导出文件、环境信息，并且你确认了各项决定。
**回滚**：不涉及。

---

## 阶段 1：服务端骨架 + 认证

**交付**

- `etmf_app.py` 和 `etmf/{config,db,http,auth,authz,mxsdoc,structure,paths,events}.py`
- 建表与升级：启动时如果库不存在就执行 `schema.sql`；`schema_meta.schema_version` 用于以后升级
- 接口：`/api/auth/login|logout|me`、`/api/bootstrap`（这一阶段只返回用户信息）、`/api/health`、`/api/fs/health`
- 登录限速、CSRF、Origin 校验、Cookie Secure 自动判断
- `deploy/etmf-app.service`（`User=etmf`、`ProtectSystem=strict`、`ReadWritePaths=/opt/etmf/data /opt/etmf/backup`、`PrivateTmp=yes`、`EnvironmentFile=/etc/etmf/etmf.env`）
- `deploy/nginx-etmf-test.conf`（测试入口 `:8080`：新前端 + `/api/` → 8790；`/api/events` 单独关缓冲）
- `tools/etmf_backup.py` + `deploy/etmf-backup.{service,timer}`（每天 02:30 在线备份，保留 14 天，备份完成后做 `integrity_check`）
- `structure.py` 与前端 `TRIAL_STRUCTURE/SITE_STRUCTURE` 的一致性测试；`paths.py` 与前端 `siteMatchKey` 等函数的 Node 对照测试
- 实测 MxsDoc（问题 Q2）：authCode 有效期、各接口的响应格式，结果写进 `docs/mxsdoc-notes.md`

**自动化测试**：登录成功和失败；错误密码限速；未登录访问 → 401；不带 CSRF 的 POST → 403；伪造 `X-ETMF-User` 无效；会话过期；登出后 token 失效；服务重启后会话仍然有效。

**验收（你在测试入口上做）**：见 `etmf-v2/docs/阶段1-部署与验收.md` 第四节（登录、本地存储无密码和授权码、未登录写请求 401、服务账号不能登录、限速、重启后会话保持、备份）。

**回滚**：`sudo systemctl disable --now etmf-app`，删掉测试入口的 Nginx 配置后 `reload`。生产不受影响。

---

## 阶段 2：项目 / 中心 / 角色（含迁移工具第一部分）

**交付**

- `services/projects.py`、`services/roles.py`；`authz.py` 完整实现 `ARCHITECTURE.md` §5 的全部规则
- 接口：项目、中心、people、admins、trial-roles、site-roles，以及各自的批量导入；`bootstrap` 补全 capabilities
- 服务端的项目/中心发现（根目录扫描）+ `init-dirs`（服务端建目录）
- `tools/etmf_migrate.py`：dry-run 和 apply 中**配置类**数据（projects、site_rows、admins、roles、compliance presets 先只导入不使用）；合成数据集测试
- 前端：项目配置、中心配置、角色配置、管理员设置四个页面切到新 API；项目下拉、导航权限改用 bootstrap；删除 `etmf_projects`/`etmf_site_rows`/`etmf_roles_*`/`etmf_admins` 的本地读写

**自动化测试**：每条权限规则一个用例（admin、PM、APM、CTA、QC、只有 trial CRA、只有 site CRA、没有角色 × D3 的两种设置）；非 admin 写配置 → 403；角色并发修改 → 409；用旧库副本做配置迁移，数量与 dry-run 一致。

**验收**

1. 用旧库副本跑 dry-run，你审阅 `report.md`（项目、中心、角色数量，orphans）。
2. A（admin）在测试入口上把 B 的 CRA 中心从 site01 改成 site02；B 切换项目或刷新后，只能看到 site02（需求验收 6）。
3. B 用 curl 请求 site01 的接口 → 403（验收 8）。

**回滚**：同阶段 1。测试库可以随时删除后重新迁移。

---

## 阶段 3：文件元数据、文件操作、审批

**交付**

- `services/files.py`：文件列表、详情、元数据编辑、审批（CAS）；上传、替换、重命名、删除走 `ARCHITECTURE.md` §6.3 的顺序；`file_ops` 幂等与启动时对账；下载流式转发
- 上传：请求体流式落到临时文件，再以流式 multipart 转发；同时上传数上限；磁盘余量检查
- 迁移工具第二部分：`etmf_remark_*` → files、history、approvals（`MIGRATION.md` §4.2），以及 name: 冲突处理
- 前端：`API.*` 中涉及文件的方法改为调用 `/api/files/*`；`Compat` 适配层；文件列表、元数据弹窗、审批弹窗、上传页、替换、重命名、删除、下载、预览切到新 API；审批队列、退回文件页改用 `/api/approvals/queue` 和 `/api/summary/rejected`；删除 `Meta.save`、`FileIndex`、`reconcileFileIndexFromRemarks`

**自动化测试**

- MxsDoc 上传失败 → 业务表没有变化；成功 → 文件、历史、审计、revision 都在同一个事务里写入
- 同一个 `client_op_id` 重试 → 不会重复上传
- 在「MxsDoc 成功、写库之前」模拟进程崩溃 → 重启后对账补齐
- 两人同时审批同一文件 → 一个成功，一个 409；审批历史两条都不会被覆盖
- 驳回后替换 → 状态变成待审批，审批历史保留，新增「第 1 次替换」
- CRA 直接删除 → 422（必须走申请）；非 admin 删除待审批文件 → 422
- 300 MB 上传时进程内存不超过 100 MB

**验收**

- 测试入口上做需求验收 1 到 4 中**不依赖实时推送**的部分（B 端手动刷新后数据一致）。
- 用旧库副本的元数据迁移结果，抽查 10 个文件的审批历史与 v1.27 页面上显示的一致。

**回滚**：同阶段 1。

---

## 阶段 4：占位、删除申请、合规、审计、趋势

**交付**

- `services/{placeholders,delete_requests,compliance,audit,trend}.py` 以及对应接口
- 申请的批准和驳回保留历史；占位的 closed/fulfilled/deleted 状态；上传后同名占位自动变为 fulfilled
- 合规检查在服务端计算；快照数字由服务端生成
- 迁移工具第三部分：占位、已关闭占位、申请、预设、审计、趋势，以及本地导出的合并规则（`MIGRATION.md` §4.3）
- 前端：缺失文件页、目录内占位行、中心占位页、删除申请页、合规页、审计页、趋势弹窗切到新 API；删除 `Audit.log/persist`、`Placeholder`/`ClosedPlaceholder`/`DeleteRequests` 的本地存储

**自动化测试**：重复占位 → 409；同一目标重复申请 → 返回已有的那条；两个审批人同时批准同一申请 → 一个 409；申请人无 `opApprove` 时不能批准；合规计算结果与 v1.27 公式对照；审计账号来自会话（请求里伪造账号无效）。

**验收**：需求验收 5（A 新增或关闭占位，B 刷新后一致）；删除申请完整走一遍（CRA 申请 → PM 批准 → 文件删除，申请保留为已批准）。

**回滚**：同阶段 1。

---

## 阶段 5：服务端扫描、目录树、统计、仪表盘

**交付**

- `scanner.py`：调度器、项目级任务去重、全局并发上限、目录对账（`ARCHITECTURE.md` §7.2）、发现项目和中心、`scan_runs` 和 `scan_dirs`
- 接口：`/api/tree`、`/api/dashboard`、`/api/summary/badges`、`/api/export/files`、`/api/scan`、`/api/scan/status`
- 统计视图和按 revision 失效的内存缓存
- `tools/etmf_baseline.py`（旧口径基线）；`verify` 的扫描后对照
- 前端：目录树（圆点、数量、「目录尚未创建」提示、非标准目录）、仪表盘、导出、侧栏徽标切到新 API；删除 `Scan`、`scanLayer`、`scanProjects*`、`dashCache*` 等全部浏览器端扫描代码

**自动化测试**：在假 MxsDoc 里直接增删文件（模拟绕过 eTMF 的操作）→ 对账后数据正确；列目录失败 → 该目录的文件保持不变；同一项目的扫描请求并发 10 次 → 只执行 1 个任务；仪表盘、目录树、汇总页三处的数字在同一 revision 下完全一致。

**验收**

- 测试入口：仪表盘与缺失页、退回页的数字一致；扫描运行期间页面可以正常操作（验收 14）。
- 对旧库副本做完整的迁移和扫描，`verify` 结果与基线的差异全部能被解释。
- 有缓存时单项目仪表盘首屏不超过 2 秒。

**回滚**：同阶段 1。

---

## 阶段 6：事件推送、前端缓存降级、双客户端验收

**交付**

- `events.py`：`change_log` → SSE（Last-Event-ID 续传、reset、按可见范围过滤、心跳）；`/api/changes` 轮询；`change_log` 每天清理
- 前端 `Sync` 和 `Store`：按 scope 失效、150 ms 合并、断线重连补齐、切换项目时检查 revision、IndexedDB 缓存带 revision
- 删除 `SharedState`、`Storage.prototype` 钩子、`notifyFsChange`、`invalidateFsCaches` 等全部旧同步代码；首次启动时清理旧本地数据（`ARCHITECTURE.md` §8.4）
- `tests/two_clients.py`、`tests/load_20.py`

**验收（需求 §9 全部条目，在测试入口上用两台电脑、两个账号完成）**

| # | 步骤 | 期望 |
|---|---|---|
| 1 | A 上传 1 个文件；B 停在仪表盘或目录页，不做任何操作 | 5 秒内：B 的当前目录出现该文件，总数 +1，待审批 +1，目录树圆点更新，审计里有记录 |
| 2 | A 删除 1 个文件 | 5 秒内：B 端文件消失，总数和对应状态数 -1，没有幽灵记录 |
| 3 | A 替换 1 个已驳回文件 | 5 秒内：B 端状态变为待审批，审批历史保留并新增替换记录，从退回列表移除，出现在审批队列 |
| 4 | A 审批通过或驳回 | 5 秒内：B 端审批队列、退回文件、仪表盘同步；历史里有账号、角色、时间、备注 |
| 5 | A 新增或关闭占位 | 5 秒内：B 端缺失列表和数量一致 |
| 6 | A 修改 B 的角色 | B 端导航和项目范围即时更新；越权的数据看不到 |
| 7 | 未登录 curl 任意写接口 | 401 |
| 8 | CRA 请求未授权中心的文件或审批 | 403 |
| 9 | 普通账号伪造 `X-ETMF-User: <管理员>` 写管理员配置 | 403 |
| 10 | B 清空网站数据（F12 → Application → Clear site data），重新登录 | 所有数据完整恢复，页面不空 |
| 11 | `sudo systemctl restart etmf-app` | 数据、会话、审批历史都在；页面自动重连 |
| 12 | 用备份恢复到另一个路径，启动一个临时实例 | 项目、文件、审批、占位数量一致 |
| 13 | `python3 tests/load_20.py` | 没有 locked、没有 500、没有重复写入 |
| 14 | 扫描 100 个以上目录期间正常操作 | 不阻塞；失败目录有明确提示 |
| 补 | B 断网 1 分钟期间 A 做了 3 个操作，然后 B 恢复网络 | B 自动补齐，不显示旧快照 |

**回滚**：同阶段 1。

---

## 阶段 7：正式迁移与切换（唯一影响生产的步骤）

选一个下班后的时段，预计停写 30 到 60 分钟（主要时间花在全量扫描上）。**提前一天通知所有用户。**

```text
T-1 天  在测试入口上用最新的旧库副本完整演练一遍下面的全部步骤，记录每一步的耗时
T-0
  7.1  再次发消息提醒：现在开始停写（v1.27 页面本身没有公告功能）
  7.2  冻结旧写入：
         sudo cp /etc/nginx/conf.d/etmf.conf /etc/nginx/conf.d/etmf.conf.pre-v2   （作为回滚用的原配置）
         在 /api/state 的 location 里加入： limit_except GET HEAD { deny all; }
         sudo nginx -t && sudo systemctl reload nginx
       → 旧前端仍然可以打开和查看，写入失败（这个时段内的上传也会失败，所以必须提前通知）
  7.3  在线备份旧库 → legacy-final.db（MIGRATION.md §1 第 1 步）
  7.4  dry-run → 审阅报告（结论必须是 PASS）
  7.5  apply --expect-report …
  7.6  全量扫描（trigger=migration）→ 必须没有失败目录
  7.7  verify → 放行
  7.8  切换：
         安装新前端到 /opt/etmf/web；v1.27 复制到 /opt/etmf/web-legacy
         Nginx 改为目标拓扑（ARCHITECTURE.md §2.1）：/ → 新前端，/api/ → 8790，
         /legacy/ → 旧前端，/api/state 继续只读，/proxy 只给 /legacy/ 使用
         sudo nginx -t && sudo systemctl reload nginx
  7.9  管理员用两个账号快速跑一遍阶段 6 验收表的 1、3、4、7、10
  7.10 通知用户：强制刷新（Ctrl+F5）后重新登录
```

**切换后 30 分钟内发现问题的回滚**（只需要几分钟）

```bash
sudo cp /etc/nginx/conf.d/etmf.conf.pre-v2 /etc/nginx/conf.d/etmf.conf   # 这份配置里没有 limit_except，等于同时解冻
sudo cp -a /opt/etmf/web-legacy/. /opt/etmf/web/
sudo nginx -t && sudo systemctl reload nginx
```

这段时间里新系统产生的写入（很少）按 `MIGRATION.md` §7 的方式带回旧库，或者让用户在旧系统里重做一遍。

---

## 阶段 8：观察期与收尾（需求里的阶段 C）

- **观察 2 周**：每天看 `/api/health`、`journalctl -u etmf-app`、扫描失败目录、409 的次数；第 1 周每天对比一次 verify。
- **回滚**仍然可用：`MIGRATION.md` §7 中「切换之后」那一行。
- 2 周后无回归：
  - 停用旧代理：`sudo systemctl disable --now etmf-proxy`；Nginx 删除 `/proxy` 和 `/legacy/`。
  - 旧状态服务保持只读运行，或者停掉；旧 `etmf.db` **永久保留**，权限改为只读。
  - 去掉前端的 `Compat` 适配层（单独做一次小版本，同样走测试入口验收）。
  - 更新 `install-etmf.sh`（新架构的一键安装与升级）和两份部署文档（零基础版）。
  - 交付变更清单：改了哪些文件、数据库迁移了什么、怎样回滚。

---

## 附：每个阶段统一的「完成定义」

1. `python3 -m unittest` 全部通过，新增的用例覆盖本阶段的权限规则和冲突规则。
2. 测试入口上手工验收通过，并且你签字确认。
3. 提供本阶段的变更清单（文件、接口、表结构）和回滚步骤。
4. 生产环境 v1.27 不受影响（阶段 7 之前）。
5. 没有引入第三方 Python 包或前端构建依赖；`index.html` 仍然是单文件，可以直接部署。
