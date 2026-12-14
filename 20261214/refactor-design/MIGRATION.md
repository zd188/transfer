# eTMF 数据迁移方案（含 dry-run、校验、回滚）

> ⚠ **已作废（2026-12-14，决定 D10）**：用户决定不迁移旧数据，新系统全新开始。本文件只保留作设计记录；切换与回滚以 `IMPLEMENTATION_PLAN.md` 为准。

配套：`ARCHITECTURE.md`、`schema.sql`、`IMPLEMENTATION_PLAN.md`

## 0. 原则（对应需求 §6.2）

1. **只读旧数据**：迁移工具只打开旧库的**副本**，并且用 `mode=ro` 只读方式打开。生产库 `/opt/etmf/data/etmf.db` 从头到尾不会被写一个字节。
2. **新库是新文件**：`/opt/etmf/data/etmf2.db`。目标库已经有业务数据时，工具拒绝执行（除非显式加 `--replace-target`，并且会先把旧目标备份一份）。
3. **服务器优先**：服务器 `state` 表里的数据是主来源。浏览器导出只用来补「服务器上完全没有」的内容，而且按类型区分哪些能自动补、哪些只进报告（§4.3）。
4. **派生数据不迁移**：`FileIndex`、`Scan`、仪表盘缓存、`etmf_summary_scan_v1`、`etmf_remark_fs:*` 全部丢弃，由服务端重建。
5. **什么都不丢**：无法自动落位的旧记录原样存进 `legacy_orphans`，并写进报告，等人工处理。每一条迁移出来的新记录都能通过 `legacy_map` 追溯回旧 key。
6. **dry-run 与正式迁移是同一份代码**：dry-run 会完整执行一遍迁移，写进一个临时库，统计完数量后丢弃这个临时库。所以 dry-run 报告的数字就是正式迁移的数字（验收项 15）。

---

## 1. 工具与命令一览

所有命令都只依赖 Python 3 标准库，在服务器上以普通用户身份运行，不需要 sudo（读备份副本时除外）。

```bash
# 1) 在线备份生产库 → 副本（安全，不锁库，旧服务照常运行）
sudo -u etmf python3 /opt/etmf/app/tools/etmf_backup.py \
     --src /opt/etmf/data/etmf.db --dst /opt/etmf/backup/legacy-$(date +%F-%H%M).db

# 2) 迁移前基线（用旧口径统计各项目数量，需要 MxsDoc 服务账号）
python3 tools/etmf_baseline.py --legacy-db /opt/etmf/backup/legacy-XXXX.db \
     --out /opt/etmf/migration/baseline.json

# 3) dry-run（不产生任何持久数据，只输出报告）
python3 tools/etmf_migrate.py dry-run \
     --legacy-db /opt/etmf/backup/legacy-XXXX.db \
     --local-exports /opt/etmf/migration/local-exports/ \
     --baseline /opt/etmf/migration/baseline.json \
     --report /opt/etmf/migration/dryrun-$(date +%F-%H%M)

# 4) 正式迁移（输入必须与指定的 dry-run 报告完全相同，否则拒绝执行）
python3 tools/etmf_migrate.py apply \
     --legacy-db /opt/etmf/backup/legacy-XXXX.db \
     --local-exports /opt/etmf/migration/local-exports/ \
     --target /opt/etmf/data/etmf2.db \
     --expect-report /opt/etmf/migration/dryrun-XXXX/report.json

# 5) 迁移后校验（新库 vs 旧库副本 vs 基线；扫描完成后再跑一次）
python3 tools/etmf_migrate.py verify \
     --legacy-db /opt/etmf/backup/legacy-XXXX.db --target /opt/etmf/data/etmf2.db \
     --baseline /opt/etmf/migration/baseline.json --report /opt/etmf/migration/verify-XXXX

# 6) 回滚辅助：把新库数据按旧 KV 格式导出到一个新的旧格式库（§7）
python3 tools/etmf_migrate.py export-legacy \
     --target /opt/etmf/data/etmf2.db --out /opt/etmf/migration/legacy-from-new.db
```

每次运行输出两个文件：`report.json`（机器可读，用于比对）和 `report.md`（中文，给人看）。

---

## 2. 迁移来源

| 来源 | 内容 | 获取方式 |
|---|---|---|
| S1 服务器 `state` 表 | 全部共享 key（主来源） | 上面第 1 步在线备份出副本。备份使用 `sqlite3.Connection.backup()`，WAL 模式下不阻塞旧服务 |
| S2 各账号浏览器导出 | 本机才有的数据：归档率趋势、可能没同步上去的元数据和占位 | §3 的导出脚本，每台电脑、每个账号一份 JSON |
| S3 MxsDoc 目录 | 文件真实存在情况、docId、大小 | 迁移完成后由服务端扫描器对账（§5），不在迁移工具里直接扫 |
| S4 基线 | 切换前旧口径下各项目的数字 | `etmf_baseline.py`：读旧库副本 + 用服务账号列 MxsDoc，**完全复刻** v1.27 的 `tallyStatus`/`dashStatsFromScan`/`dashArchiveRate` 口径 |

`source_digest` = 旧库副本的 SHA-256 + 各导出文件的 SHA-256（按文件名排序后拼接再哈希）。`apply` 会重新计算 digest，与 `--expect-report` 里记录的值比较，不一致就拒绝执行。这保证正式迁移用的输入就是 dry-run 时审过的那一份。

---

## 3. 浏览器 localStorage 导出（S2）

在**每台电脑、每个用过的账号**的浏览器里，打开 eTMF 页面，按 F12 打开控制台，粘贴下面这段（只读，不修改任何数据），然后把下载的 JSON 文件交给管理员：

```js
(() => {
  const keep = k => /^etmf_/.test(k) && !/^etmf_(scan_v|dash_v|summary_scan_v|file_index_v1|login_remember_v1)/.test(k);
  const items = {};
  for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (keep(k)) items[k] = localStorage.getItem(k); }
  const cfg = JSON.parse(localStorage.getItem('etmf_cfg') || '{}');
  const out = { format: 'etmf-local-export-v1', exportedAt: new Date().toISOString(), origin: location.origin,
                account: prompt('请输入你在这台电脑上使用的 eTMF 账号（邮箱）') || '', cfg, items };
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(out)], { type: 'application/json' }));
  a.download = 'etmf-local-' + (out.account || 'unknown') + '-' + Date.now() + '.json'; a.click();
})();
```

- 脚本**刻意排除** `etmf_login_remember_v1`（里面可能有明文密码）和各类派生缓存。
- 导出文件放进 `/opt/etmf/migration/local-exports/`，目录权限设为 700。迁移完成并验收后删除。

---

## 4. 映射规则

### 4.1 旧 key → 新表

| 旧 key | 新表 | 规则要点 |
|---|---|---|
| `etmf_projects` | `projects`、`sites`、`site_aliases` | 项目 `id` 原样保留；`code = name`（v1.27 已经统一为 code）。项目内 `sites[]` 的 `name` 就是真实文件夹名，计算 `match_key/identity_key/sort_no` |
| `etmf_site_rows` | `sites`（合并） | 用 `siteIdentityKey(rawName 或 code-name)` 与项目里的中心合并，逻辑与前端 `syncSitesFromRows` 完全一致；补 `code/name/cra_hint`；对不上的行新建中心（dir_name = rawName 或 `code-name`）；这一行用过的旧 id 写进 `site_aliases` |
| `etmf_admins`、`etmf_admin` | `users.is_admin` | 两个 key 取并集，账号转小写；`ETMF_ADMIN_USERS` 的账号运行时另外合并，不写库 |
| `etmf_roles_trial` | `trial_roles`、`trial_role_projects` | `projIds` 不存在时退回旧字段 `projId`；`permissions` 按 `normalizePermissionList` 处理：**字段不存在**时按角色给默认值，**空数组**保持全部关闭；中文标签（「文件审批」等）转成英文 key；指向不存在项目的 projId 进 orphans |
| `etmf_roles_site` | `site_roles` | 按 `siteName`（兼容旧的 `siteNames[0]`）用 `siteMatchKey` 匹配所属项目的中心；匹配不到的进 orphans（reason=`unknown_site`）；同一中心有多个 CRA 时全部保留，并在报告里提示 |
| `etmf_compliance_presets_v1` | `compliance_presets` | 展平 `{projId:{trial:{key:n}, site:{…}, siteSpecial:{siteId:{…}}}}`；`n` 取 `floor(max(0, n))`，0 不写入；`siteSpecial` 的 siteId 先查 `sites.id`，再查 `site_aliases`；`leaf_key` 必须在当前目录结构里存在，否则进 orphans |
| `etmf_delete_requests_v1` | `delete_requests` | v1.27 读取时已经过滤掉 `status==='approved'` 的条目，其余都按 `pending` 导入；`dirPath` 解析出项目、层面、中心；`fileName/fileType/placeholderId` 原样；文件类申请关联 `files.id`，找不到对应文件时状态记为 `obsolete` 并写报告 |
| `etmf_placeholder_v1:<目录>` | `placeholders`（open） | 目录经 `Placeholder.norm` 规范化后解析项目/层面/中心/分类；每个元素的 `id/name/at/by/role/scope/group` 原样；缺少 `scope` 的按 `common` 处理（与 `SitePlaceholder` 的判断一致）；同目录同名重复时保留最早的一条，其余进报告 |
| `etmf_closed_placeholder_v1:<目录>` | `placeholders`（closed） | `reason/at/by` 写入 `close_reason/closed_at/closed_by`；与 open 占位 id 相同时以 closed 为准（open 那条已经被关闭） |
| `etmf_remark_<docId>`、`etmf_remark_name:<文件名>` | `files`、`file_history`、`file_approvals` | 见 §4.2 |
| `etmf_audit` | `audit_logs`（source=`legacy_server`） | 原样逐条写入，`timestamp → at`，`user → account`（转小写）；能从 details 里识别出项目的写上 `project_id`，识别不出就留空 |
| `etmf_remark_fs:*` | 丢弃 | v1.27 临时的广播事件 |
| `etmf_archive_trend_v1`（仅 S2） | `archive_snapshots`（source=`legacy_local`） | 多份导出合并去重，键为 `(projectId, siteId, at)`；siteId 能解析成中心 id 的替换掉，解析不了的保留原值 |
| `etmf_cfg`（仅 S2） | `app_settings` | 只用来**核对**：各电脑的 `rootPath/reposId/serverUrl` 不一致时写进报告，由管理员决定以哪个为准 |

### 4.2 文件元数据（最复杂的部分）

```text
对每个 etmf_remark_* 值：
  1. Meta.decode：去掉 [[ETMF_META]] 前缀后解析 JSON。解析失败 → orphans(decode_error)
  2. 文件名 = m.fileName，没有就用 key 中 name: 后面的部分。还没有 → orphans(no_name)
  3. 目录 = Placeholder.norm(m.path)，没有就用 summaryMetaPath(m) 从 studyId/layer/siteId/cat1/2/3 还原
           还原失败（项目或中心不存在、分类编号不在结构里）→ orphans(no_path / unknown_project / unknown_site)
  4. 由目录解析 project/layer/site/cat（以目录为准；与 m.studyId 等字段冲突时写进报告）
  5. 按 (目录, 文件名) 分组

对每组（同一个文件的多个 key：docId key、name: key、多台电脑的副本）：
  当前状态：取「时间最新」的那条，时间 = max(reviewDate, 最后一条 approvals.date, 最后一条 history.date, uploadDate)
            时间相同时：服务器优先于本地导出，docId key 优先于 name: key
  审批历史：所有副本的 approvals[] 取并集，按 (date, by, action, comment) 去重，按 date 排序
            某个副本没有 approvals 但有 reviewedBy → 合成一条（synthesized=1），参与去重
  文件历史：所有副本的 history[] 取并集，按 (type, date, by, srcName) 去重；替换按时间顺序编号 replace_no=1..N
            字符串形式的旧历史 → kind='legacy_note'，原文写进 note
            没有 upload 记录但有 uploadDate → 补一条 upload（legacy=1）
  mx_doc_id：取非空的 docId；不同副本的 docId 不一致时写进报告
  其余字段：version/fdate/confidentiality/remarks/fileSize/uploadedBy 取「当前状态」那条
  status：draft 和空值统一成 submitted

  ⚠ name: 冲突：etmf_remark_name:X 的值如果只能还原出项目、却还原不出唯一目录
    （例如没有 path 且缺少 cat2），该 key 进 orphans(ambiguous_name)，不猜
```

迁移写入的 `files` 行：`source` 为 `legacy_server` 或 `legacy_local`，`present_in_mx=NULL`（未确认）。第一次全量扫描以后才会确认文件是否真实存在（§5）。

### 4.3 本地导出（S2）的补充规则

| 数据类型 | 服务器上**有**这个对象 | 服务器上**没有**这个对象 |
|---|---|---|
| 文件元数据 | 以服务器为准；本地副本只**合并历史**（审批和文件历史取并集），不覆盖状态 | 导入（`legacy_local`）。等扫描确认文件确实在 MxsDoc 上；扫描后不存在的，标记为 vanish |
| 打开的占位 | 以服务器为准 | **不自动导入**，进报告「仅本地存在的占位」。原因：可能是在服务器上已经被别人关掉、而本机没同步到的旧数据。管理员可以用 `--accept-local <清单文件>` 选择导入 |
| 已关闭的占位 | 以服务器为准 | 导入（只是历史记录，不影响统计） |
| 删除申请 | 以服务器为准 | 不导入，进报告（可能已经被处理掉） |
| 项目、中心、角色、管理员、合规预设 | 以服务器为准 | 不导入，进报告（配置以服务器为唯一来源） |
| 审计 | 合并去重，键为 `(timestamp, user, action, details)` | 导入（source=`legacy_local`）。旧服务器审计最多 500 条，本地副本可以补回被截掉的那部分 |
| 归档率趋势 | — | 导入（服务器上本来就没有这类数据） |

---

## 5. 迁移后的扫描对账

`apply` 完成后，在新服务**还没有对用户开放**的时候，执行一次全量扫描（`trigger=migration`）：

- 迁移出来的文件在 MxsDoc 里找到了 → `present_in_mx=1`，补上 `mx_doc_id/size/mx_modify_time`。
- MxsDoc 里有、库里没有的文件 → 新建，`source=scan`，状态 `submitted`（与 v1.27 统计口径一致：没有元数据的文件就算待审批）。
- 库里有、MxsDoc 里没有的文件 → 软删除，`deleted_by='migration-scan'`。这些是旧系统删除文件时没清干净的「幽灵元数据」。全部列进报告。
- 扫描失败的目录 → 不改动这个目录下的任何文件，只列进报告。**有失败目录时不允许进入切换步骤**，必须先排查并重扫成功。

扫描完成后再跑一次 `verify`，这一次的结果作为切换的放行依据。

---

## 6. dry-run 报告内容

`report.md` 的结构（`report.json` 里是同样的字段）：

```text
一、输入
   旧库副本路径、大小、SHA-256、state 行数、key 前缀分布
   本地导出文件清单（账号、导出时间、key 数）
   source_digest、工具版本

二、将迁移的数量（新库各表行数）
   项目 n / 中心 n（其中由中心配置表新建 n） / 中心别名 n
   管理员 n / 项目层角色 n（关联项目 n） / 中心 CRA n
   文件 n（按状态：待审批/已批准/已驳回/已归档；按来源：服务器/本地）
   审批记录 n（其中补全的 n） / 文件历史 n（上传/替换/其他）
   占位：打开 n / 已关闭 n
   删除申请：待审批 n / 已失效 n
   合规预设 n（按项目 × 类型）
   审计 n（服务器 / 本地补充） / 趋势快照 n

三、按项目明细（与基线对照，见 §8）
   项目 | 中心数 | 文件数(元数据) | 各状态数 | 打开占位 | 基线文件数 | 基线各状态 | 差异

四、冲突与跳过（每条都带旧 key、原因、原值摘要；完整原值在 JSON 里）
   orphans：decode_error / no_name / no_path / unknown_project / unknown_site / ambiguous_name / unknown_leaf
   同一文件多份元数据的状态分歧（列出各来源的状态和时间、最终采用哪一条）
   docId 不一致、studyId 与目录冲突
   仅本地存在：占位 / 删除申请 / 配置
   同一中心多个 CRA、角色指向不存在的项目
   各电脑 rootPath/reposId/serverUrl 不一致

五、安全相关提示
   没有任何角色、但近 90 天在审计里出现过的账号（决定 D3 生效后这些人会看不到项目）
   本地导出里发现的明文密码 key（脚本已排除；这里只报告是否存在、不输出内容）

六、结论
   PASS：没有阻断项，可以执行 apply
   BLOCK：存在阻断项（例如项目 id 重复、目录结构解析失败的比例超过阈值），列出原因
```

阻断阈值（可配置）：orphans 超过元数据总数的 2%，或任何一个项目解析失败，即为 BLOCK。

---

## 7. 回滚设计

| 时间点 | 回滚方式 | 数据影响 |
|---|---|---|
| apply 之前 | 什么都不用做 | 无 |
| apply 之后、切换之前 | 删掉 `etmf2.db`，或者直接不切换 | 无；旧系统一直在正常运行 |
| 切换之后（观察期） | ① 恢复旧的 Nginx 配置（安装时备份为 `etmf.conf.pre-v2`），解冻 `/api/state`；② 如果新系统已经产生了新数据：运行 `export-legacy` 生成「旧格式库」，经 `verify` 对比确认后，停旧服务 → 替换 `etmf.db` → 启动 | 旧前端回到切换前的功能；新系统期间产生的数据按旧格式带回。旧格式存不下的部分（被驳回的删除申请、已删除文件的审批历史、本地趋势以外的快照）留在 `etmf2.db`，不会丢 |
| 阶段 C 之后 | 同上，但新数据更多；保留 `export-legacy` 作为长期的只读导出接口 | 同上 |

`export-legacy` 的输出规则：`files` → `etmf_remark_<docId>`（没有 docId 时用 `etmf_remark_name:<文件名>`），值为 `[[ETMF_META]]{…}`，其中包含完整的 `approvals[]` 和 `history[]`；占位按目录分组还原；角色、项目、预设还原成原来的 JSON 形状；审计取最近 500 条。导出时**不碰**原 `etmf.db`，结果写到一个新文件里。

---

## 8. 校验（verify）

| 校验项 | 期望 |
|---|---|
| 项目数、中心数 | 新库 = 旧 `etmf_projects`（加上中心配置表新建的中心，报告里单列） |
| 角色、管理员数 | 新库 = 旧数据 - orphans |
| 元数据文件数、各状态数 | 新库（迁移刚完成、扫描之前）= dry-run 报告的数字，逐项完全相等 |
| 审批条数 | 新库 ≥ 旧库所有 approvals[] 去重后的条数（多出来的只能是 synthesized，并单列） |
| 占位条数 | open 和 closed 分别与旧数据相等（减去报告里列出的重复项） |
| 审计条数 | 新库 = 旧库条数 + 本地补充条数 |
| **扫描后**：各项目文件总数和各状态数 | 与基线 `baseline.json`（旧口径）的差异，必须**全部**能被报告里的「幽灵元数据 / 扫描新发现 / 扫描失败目录」解释，否则不放行 |
| 抽样 | 每个项目随机抽 20 个文件，逐字段比较旧 Meta 与新 DTO（状态、版本、日期、审批人、审批历史条数） |
| 约束 | `PRAGMA integrity_check`、`PRAGMA foreign_key_check` 都通过 |

---

## 9. 迁移工具的自测（在拿到生产数据之前先做完）

- **合成数据集**：根据 v1.27 代码里各个 key 的写入方式构造一份旧库，覆盖：两种 remark key、`name:` 跨目录同名冲突、只有 reviewedBy 没有 approvals、字符串形式的历史、中心 id 多种格式、中文权限标签、权限字段缺失与空数组、已关闭占位、待审批申请等。
- **口径一致性测试**：用 Node 直接执行从 `index.html` 里提取出来的 `siteMatchKey`、`siteIdentityKey`、`normDirName`、`stripSitePrefix`、`summaryMetaPath`、`normalizePermissionList`，与 Python 版本对同一组输入（包括所有真实中心名）逐字比较结果。
- **幂等**：对同一份输入跑两次 dry-run，报告必须逐字节相同（排除时间戳字段）。
- **dry-run 与 apply 一致**：apply 后统计新库各表行数，必须等于 dry-run 报告。
- **回滚往返**：旧库 → apply → export-legacy → 再 apply 到另一个新库，两个新库的业务内容必须相同（允许 synthesized 标记不同）。
