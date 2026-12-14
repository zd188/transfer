-- =====================================================================
-- eTMF 服务端权威数据层  schema v1
-- 目标库：/opt/etmf/data/etmf2.db（新文件；旧 /opt/etmf/data/etmf.db 不动）
-- 运行环境：Ubuntu 24.04 自带 Python 3.12 / SQLite 3.45（需 >= 3.35：RETURNING、部分索引、JSON1）
--
-- 连接级 PRAGMA（由应用每次建连接时执行，不写在这里）：
--   PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
--   PRAGMA foreign_keys=ON;  PRAGMA busy_timeout=5000;
--
-- 约定：
--   * 时间一律 UTC ISO-8601 毫秒字符串，如 2026-12-14T08:00:00.123Z
--   * 账号一律小写存储（MxsDoc 登录名，不区分大小写）
--   * row_version：乐观锁版本号，每次更新 +1；写接口必须带 expected row_version（CAS）
--   * 业务记录不物理删除，用 status / deleted_at 软删除，保证审计可追溯
--   * 追加型历史表（审批、文件历史、审计、变更日志）由触发器禁止 UPDATE/DELETE
-- =====================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------
-- 0. 元信息
-- ---------------------------------------------------------------------
CREATE TABLE schema_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);
INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1');

-- 低频全局配置（rootPath、reposId、扫描间隔等）。服务端读取，前端只读。
CREATE TABLE app_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    row_version INTEGER NOT NULL DEFAULT 1,
    updated_at  TEXT NOT NULL,
    updated_by  TEXT
);

-- ---------------------------------------------------------------------
-- 1. 账号与会话
-- ---------------------------------------------------------------------
CREATE TABLE users (
    account       TEXT PRIMARY KEY CHECK (account = lower(account) AND length(account) BETWEEN 1 AND 200),
    display_name  TEXT NOT NULL DEFAULT '',
    is_admin      INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    first_login_at TEXT,
    last_login_at  TEXT,
    row_version   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    updated_by    TEXT
);

-- 会话：浏览器只拿到随机 token（HttpOnly Cookie），库里只存 SHA-256。
-- mx_auth_code 是 MxsDoc 授权码，只在服务端使用，永远不下发给浏览器。
CREATE TABLE sessions (
    token_hash    TEXT PRIMARY KEY,               -- hex(sha256(token))
    account       TEXT NOT NULL REFERENCES users(account),
    csrf_token    TEXT NOT NULL,
    mx_auth_code  TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    idle_expires_at TEXT NOT NULL,                -- 空闲超时（默认 12 小时，访问时滑动）
    abs_expires_at  TEXT NOT NULL,                -- 绝对超时（默认 7 天）
    revoked_at    TEXT,
    ip            TEXT,
    user_agent    TEXT
);
CREATE INDEX idx_sessions_account ON sessions(account);
CREATE INDEX idx_sessions_expiry  ON sessions(abs_expires_at);

-- 登录失败限速（防暴力猜密码）
CREATE TABLE login_attempts (
    id          INTEGER PRIMARY KEY,
    account     TEXT NOT NULL,
    ip          TEXT,
    ok          INTEGER NOT NULL CHECK (ok IN (0, 1)),
    at          TEXT NOT NULL
);
CREATE INDEX idx_login_attempts ON login_attempts(account, at);

-- ---------------------------------------------------------------------
-- 2. 项目 / 中心
--    id 沿用旧前端生成的 id（proj_xxx / site_xxx），保证合规预设、删除申请、
--    趋势快照等旧数据里的引用可以直接对上；新建的用服务端生成的同格式 id。
-- ---------------------------------------------------------------------
CREATE TABLE projects (
    id            TEXT PRIMARY KEY,
    code          TEXT NOT NULL,                   -- 项目编号，同时也是 MxsDoc 文件夹名
    dir_name      TEXT NOT NULL,                   -- MxsDoc 根目录下真实文件夹名（目前 = code）
    pname         TEXT NOT NULL DEFAULT '',        -- 试验简称
    description   TEXT NOT NULL DEFAULT '',
    has_trial     INTEGER NOT NULL DEFAULT 0 CHECK (has_trial IN (0, 1)),
    has_site_folder INTEGER NOT NULL DEFAULT 0 CHECK (has_site_folder IN (0, 1)),
    remote_seen_at TEXT,                           -- 最近一次扫描在 MxsDoc 看到该文件夹的时间
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    row_version   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    created_by    TEXT,
    updated_at    TEXT NOT NULL,
    updated_by    TEXT
);
CREATE UNIQUE INDEX uq_projects_code ON projects(code) WHERE status = 'active';
CREATE UNIQUE INDEX uq_projects_dir  ON projects(dir_name) WHERE status = 'active';

CREATE TABLE sites (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    dir_name      TEXT NOT NULL,                   -- 真实中心文件夹名（如 site01-北京大学人民医院）
    code          TEXT NOT NULL DEFAULT '',        -- 展示用编号（site01）
    name          TEXT NOT NULL DEFAULT '',        -- 展示用名称（北京大学人民医院）
    match_key     TEXT NOT NULL,                   -- 与前端 siteMatchKey() 完全相同的归一化键
    identity_key  TEXT NOT NULL,                   -- 与前端 siteIdentityKey() 相同
    cra_hint      TEXT NOT NULL DEFAULT '',        -- 旧中心配置表里的 CRA 文本（仅展示兜底）
    sort_no       INTEGER NOT NULL DEFAULT 1000000000,  -- siteNum()，用于 site01→site10 自然排序
    remote_seen_at TEXT,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    row_version   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    created_by    TEXT,
    updated_at    TEXT NOT NULL,
    updated_by    TEXT
);
CREATE UNIQUE INDEX uq_sites_dir   ON sites(project_id, dir_name) WHERE status = 'active';
CREATE INDEX        idx_sites_match ON sites(project_id, match_key);

-- 旧数据里同一中心可能出现过多个 id（site_1 / site_row_xxx / site_s_xxx），全部映射到一个 site。
CREATE TABLE site_aliases (
    alias_id    TEXT PRIMARY KEY,
    site_id     TEXT NOT NULL REFERENCES sites(id),
    source      TEXT NOT NULL                       -- legacy_projects / legacy_site_rows / scan ...
);

-- ---------------------------------------------------------------------
-- 3. 角色与权限
--    规则与 v1.27 前端完全一致（见 ARCHITECTURE.md §5），只是改由服务端判断。
-- ---------------------------------------------------------------------
CREATE TABLE trial_roles (
    id            TEXT PRIMARY KEY,                -- 沿用旧 tr_xxx
    account       TEXT NOT NULL CHECK (account = lower(account)),
    display_name  TEXT NOT NULL DEFAULT '',
    role          TEXT NOT NULL CHECK (role IN ('PM', 'APM', 'CTA', 'CRA', 'QC')),
    permissions   TEXT NOT NULL DEFAULT '[]'       -- JSON 数组，取值见下方 CHECK
                  CHECK (json_valid(permissions) AND json_type(permissions) = 'array'),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
    row_version   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    created_by    TEXT,
    updated_at    TEXT NOT NULL,
    updated_by    TEXT
);
CREATE INDEX idx_trial_roles_account ON trial_roles(account) WHERE status = 'active';
-- permissions 合法值：upload replace download fileApprove opApprove snapshotSave
CREATE TRIGGER trg_trial_roles_perm_ins BEFORE INSERT ON trial_roles
WHEN EXISTS (SELECT 1 FROM json_each(NEW.permissions)
             WHERE value NOT IN ('upload','replace','download','fileApprove','opApprove','snapshotSave'))
BEGIN SELECT RAISE(ABORT, 'invalid permission key'); END;
CREATE TRIGGER trg_trial_roles_perm_upd BEFORE UPDATE OF permissions ON trial_roles
WHEN EXISTS (SELECT 1 FROM json_each(NEW.permissions)
             WHERE value NOT IN ('upload','replace','download','fileApprove','opApprove','snapshotSave'))
BEGIN SELECT RAISE(ABORT, 'invalid permission key'); END;

-- 一行角色可以关联多个项目（对应旧数据 projIds[]）
CREATE TABLE trial_role_projects (
    role_id     TEXT NOT NULL REFERENCES trial_roles(id),
    project_id  TEXT NOT NULL REFERENCES projects(id),
    PRIMARY KEY (role_id, project_id)
);
CREATE INDEX idx_trp_project ON trial_role_projects(project_id);

CREATE TABLE site_roles (
    id            TEXT PRIMARY KEY,                -- 沿用旧 sr_xxx
    account       TEXT NOT NULL CHECK (account = lower(account)),
    project_id    TEXT NOT NULL REFERENCES projects(id),
    site_id       TEXT NOT NULL REFERENCES sites(id),
    role          TEXT NOT NULL DEFAULT 'CRA' CHECK (role = 'CRA'),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
    row_version   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    created_by    TEXT,
    updated_at    TEXT NOT NULL,
    updated_by    TEXT
);
CREATE UNIQUE INDEX uq_site_roles ON site_roles(site_id, account) WHERE status = 'active';
CREATE INDEX idx_site_roles_account ON site_roles(account) WHERE status = 'active';

-- 管理员名单、合规预设等“整组一起保存”的配置，用组版本号做 CAS
CREATE TABLE config_versions (
    scope       TEXT PRIMARY KEY,                  -- 'admins' / 'compliance:<project_id>' ...
    row_version INTEGER NOT NULL DEFAULT 1,
    updated_at  TEXT NOT NULL,
    updated_by  TEXT
);

-- ---------------------------------------------------------------------
-- 4. 文件元数据（服务器权威）
--    唯一性：同一目录下未删除的同名文件只能有一条。
--    dir_path 已经包含 项目/层面/中心，额外冗余 project_id/layer/site_id 用于过滤与权限。
-- ---------------------------------------------------------------------
CREATE TABLE files (
    id            INTEGER PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    layer         TEXT NOT NULL CHECK (layer IN ('trial', 'site')),
    site_id       TEXT REFERENCES sites(id),
    cat1          TEXT NOT NULL DEFAULT '',        -- TMF 一级分类编号，如 '05'
    cat2          TEXT NOT NULL DEFAULT '',        -- '05.02'
    cat3          TEXT NOT NULL DEFAULT '',        -- '06.01.03'（仅 Site 06 有三级）
    dir_path      TEXT NOT NULL,                   -- 规范化目录路径（无结尾 /）
    name          TEXT NOT NULL,
    mx_doc_id     TEXT NOT NULL DEFAULT '',        -- MxsDoc docId，预览/下载用
    status        TEXT NOT NULL DEFAULT 'submitted'
                  CHECK (status IN ('submitted', 'approved', 'rejected', 'archived')),
    version_label TEXT NOT NULL DEFAULT '',        -- 文件版本（如 1.0 / NA）
    fdate         TEXT NOT NULL DEFAULT '',        -- 文件日期（如 20260101 / NA）
    confidentiality TEXT NOT NULL DEFAULT 'internal',
    remarks       TEXT NOT NULL DEFAULT '',
    size          INTEGER NOT NULL DEFAULT 0,
    uploaded_by   TEXT NOT NULL DEFAULT '',
    uploaded_role TEXT NOT NULL DEFAULT '',
    upload_date   TEXT NOT NULL DEFAULT '',
    mx_modify_time TEXT NOT NULL DEFAULT '',       -- MxsDoc 返回的修改时间
    reviewed_by   TEXT NOT NULL DEFAULT '',        -- 当前审批结论（历史在 file_approvals）
    review_date   TEXT NOT NULL DEFAULT '',
    review_comment TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT 'etmf'
                  CHECK (source IN ('etmf', 'scan', 'legacy_server', 'legacy_local')),
    present_in_mx INTEGER CHECK (present_in_mx IN (0, 1)),   -- NULL = 迁移后尚未扫描确认
    last_seen_scan_id INTEGER,
    row_version   INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    updated_by    TEXT NOT NULL DEFAULT '',
    deleted_at    TEXT,
    deleted_by    TEXT,
    delete_reason TEXT,
    CHECK ((layer = 'site') = (site_id IS NOT NULL))
);
CREATE UNIQUE INDEX uq_files_live ON files(project_id, layer, ifnull(site_id, ''), dir_path, name)
    WHERE deleted_at IS NULL;
CREATE INDEX idx_files_dir     ON files(dir_path) WHERE deleted_at IS NULL;
CREATE INDEX idx_files_status  ON files(project_id, status, layer, site_id) WHERE deleted_at IS NULL;
CREATE INDEX idx_files_docid   ON files(mx_doc_id) WHERE mx_doc_id <> '';

-- 文件历史：首次上传 / 第 N 次替换 / 重命名 / 删除 / 扫描发现 等。只追加。
-- （需求里的 file_replacements 即本表 kind='replace' 的行，replace_no = 第 N 次替换）
CREATE TABLE file_history (
    id          INTEGER PRIMARY KEY,
    file_id     INTEGER NOT NULL REFERENCES files(id),
    kind        TEXT NOT NULL CHECK (kind IN (
                    'upload', 'reupload', 'replace', 'rename', 'meta_edit',
                    'delete', 'discover', 'vanish', 'restore', 'legacy_note')),
    replace_no  INTEGER,                           -- kind='replace' 时为 1,2,3...
    src_name    TEXT,                              -- 替换时用户选择的本地文件名
    old_name    TEXT,                              -- 重命名前名称
    new_name    TEXT,
    account     TEXT NOT NULL DEFAULT '',
    role        TEXT NOT NULL DEFAULT '',
    at          TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    legacy      INTEGER NOT NULL DEFAULT 0 CHECK (legacy IN (0, 1))
);
CREATE INDEX idx_file_history_file ON file_history(file_id, at);

-- 审批历史：只追加，不覆盖。
CREATE TABLE file_approvals (
    id          INTEGER PRIMARY KEY,
    file_id     INTEGER NOT NULL REFERENCES files(id),
    action      TEXT NOT NULL CHECK (action IN ('approved', 'rejected', 'archived', 'submitted')),
    from_status TEXT,
    to_status   TEXT NOT NULL,
    account     TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT '',
    comment     TEXT NOT NULL DEFAULT '',
    at          TEXT NOT NULL,
    file_row_version INTEGER,                      -- 审批生效后的 files.row_version
    legacy      INTEGER NOT NULL DEFAULT 0 CHECK (legacy IN (0, 1)),
    synthesized INTEGER NOT NULL DEFAULT 0 CHECK (synthesized IN (0, 1))  -- 旧数据只有 reviewedBy 时补出来的
);
CREATE INDEX idx_file_approvals_file ON file_approvals(file_id, at);

-- 文件操作日志：MxsDoc 调用前登记、调用后更新，用于幂等重试和崩溃后对账。
CREATE TABLE file_ops (
    id          INTEGER PRIMARY KEY,
    client_op_id TEXT UNIQUE,                      -- 前端生成的幂等键（重试不会重复上传/删除）
    kind        TEXT NOT NULL CHECK (kind IN ('upload', 'replace', 'delete', 'rename', 'mkdir')),
    account     TEXT NOT NULL,
    project_id  TEXT,
    dir_path    TEXT NOT NULL,
    name        TEXT NOT NULL,
    new_name    TEXT,
    file_id     INTEGER REFERENCES files(id),
    state       TEXT NOT NULL CHECK (state IN ('started', 'mx_ok', 'committed', 'mx_failed', 'commit_failed', 'reconciled')),
    error       TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX idx_file_ops_state ON file_ops(state) WHERE state IN ('started', 'mx_ok', 'commit_failed');

-- ---------------------------------------------------------------------
-- 5. 缺失占位（合并旧 etmf_placeholder_v1 与 etmf_closed_placeholder_v1）
-- ---------------------------------------------------------------------
CREATE TABLE placeholders (
    id          TEXT PRIMARY KEY,                  -- 沿用旧 ph_xxx
    project_id  TEXT NOT NULL REFERENCES projects(id),
    layer       TEXT NOT NULL CHECK (layer IN ('trial', 'site')),
    site_id     TEXT REFERENCES sites(id),
    dir_path    TEXT NOT NULL,
    name        TEXT NOT NULL,
    scope       TEXT NOT NULL DEFAULT 'special' CHECK (scope IN ('common', 'special')),
    grp         TEXT NOT NULL DEFAULT '',          -- 中心通用占位批次号（旧 group）
    status      TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed', 'fulfilled', 'deleted')),
    -- open=缺失计数；closed=灰色“已关闭”行，不计数；fulfilled=已上传同名文件；deleted=彻底删除（仅审计可见）
    close_reason TEXT NOT NULL DEFAULT '',
    created_by  TEXT NOT NULL DEFAULT '',
    created_role TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    closed_by   TEXT,
    closed_at   TEXT,
    fulfilled_file_id INTEGER REFERENCES files(id),
    row_version INTEGER NOT NULL DEFAULT 1,
    updated_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL DEFAULT '',
    CHECK ((layer = 'site') = (site_id IS NOT NULL))
);
-- 同一目录同名只能有一个“打开”的占位
CREATE UNIQUE INDEX uq_placeholders_open ON placeholders(dir_path, name) WHERE status = 'open';
CREATE INDEX idx_placeholders_proj ON placeholders(project_id, status, layer, site_id);
CREATE INDEX idx_placeholders_dir  ON placeholders(dir_path, status);

-- ---------------------------------------------------------------------
-- 6. 删除 / 关闭申请
--    旧版审批后直接从数组里删掉，历史只剩审计文本；新版保留整条记录。
-- ---------------------------------------------------------------------
CREATE TABLE delete_requests (
    id          TEXT PRIMARY KEY,                  -- 沿用旧 dr_xxx
    type        TEXT NOT NULL CHECK (type IN ('file', 'placeholder')),
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled', 'failed', 'obsolete')),
    resolution  TEXT CHECK (resolution IN ('deleted', 'closed', 'hard_deleted')),
    project_id  TEXT NOT NULL REFERENCES projects(id),
    layer       TEXT NOT NULL CHECK (layer IN ('trial', 'site')),
    site_id     TEXT REFERENCES sites(id),
    cat1        TEXT NOT NULL DEFAULT '',
    cat2        TEXT NOT NULL DEFAULT '',
    cat3        TEXT NOT NULL DEFAULT '',
    dir_path    TEXT NOT NULL,
    target_name TEXT NOT NULL,                     -- 文件名 / 占位名
    file_type   INTEGER NOT NULL DEFAULT 1 CHECK (file_type IN (1, 2)),   -- 2 = 文件夹
    file_id     INTEGER REFERENCES files(id),
    placeholder_id TEXT REFERENCES placeholders(id),
    reason      TEXT NOT NULL,
    requester   TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    decided_by  TEXT,
    decided_at  TEXT,
    decision_comment TEXT NOT NULL DEFAULT '',
    row_version INTEGER NOT NULL DEFAULT 1,
    updated_at  TEXT NOT NULL,
    CHECK ((type = 'placeholder') = (placeholder_id IS NOT NULL))
);
-- 同一目标同时只能有一条待审批申请（对应旧 DeleteRequests.sameTarget）
CREATE UNIQUE INDEX uq_delreq_pending ON delete_requests(type, dir_path, target_name, file_type, ifnull(placeholder_id, ''))
    WHERE status = 'pending';
CREATE INDEX idx_delreq_proj ON delete_requests(project_id, status);

-- ---------------------------------------------------------------------
-- 7. 合规预设（旧 etmf_compliance_presets_v1 嵌套 JSON 展平）
--    kind: trial = Trial 通用；site = Site 通用；siteSpecial = 中心特殊（site_id 非空）
-- ---------------------------------------------------------------------
CREATE TABLE compliance_presets (
    project_id  TEXT NOT NULL REFERENCES projects(id),
    kind        TEXT NOT NULL CHECK (kind IN ('trial', 'site', 'siteSpecial')),
    site_id     TEXT NOT NULL DEFAULT '',          -- 非 siteSpecial 时为 ''
    leaf_key    TEXT NOT NULL,                     -- 如 '05|05.02' 或 '06|06.01|06.01.03'
    required_count INTEGER NOT NULL CHECK (required_count >= 0),
    updated_at  TEXT NOT NULL,
    updated_by  TEXT,
    PRIMARY KEY (project_id, kind, site_id, leaf_key),
    CHECK ((kind = 'siteSpecial') = (site_id <> ''))
);

-- ---------------------------------------------------------------------
-- 8. 归档率趋势快照（旧版只在本机 localStorage，未共享）
-- ---------------------------------------------------------------------
CREATE TABLE archive_snapshots (
    id          INTEGER PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    site_id     TEXT NOT NULL,                     -- 旧数据可能是中心名；能解析的换成 sites.id
    site_name   TEXT NOT NULL DEFAULT '',
    site_code   TEXT NOT NULL DEFAULT '',
    at          TEXT NOT NULL,
    stamp       TEXT NOT NULL,                     -- 'YYYY-MM-DD HH:MM'（本地时间，旧格式）
    date        TEXT NOT NULL,                     -- 'YYYY-MM-DD'
    rate        INTEGER NOT NULL,
    archived    INTEGER NOT NULL,
    total       INTEGER NOT NULL,
    missing     INTEGER NOT NULL,
    created_by  TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'etmf' CHECK (source IN ('etmf', 'legacy_local'))
);
CREATE UNIQUE INDEX uq_snapshots ON archive_snapshots(project_id, site_id, at);

-- ---------------------------------------------------------------------
-- 9. 审计日志（只追加）
-- ---------------------------------------------------------------------
CREATE TABLE audit_logs (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    account     TEXT NOT NULL,                     -- 服务端会话里的真实账号，不信任客户端
    action      TEXT NOT NULL,                     -- upload/download/approve/reject/archived/delete/edit/rename/request/compliance/snapshot/login/logout/config/scan...
    details     TEXT NOT NULL DEFAULT '',
    project_id  TEXT,
    target_type TEXT,                              -- file / placeholder / delete_request / project / site / role / config
    target_id   TEXT,
    ip          TEXT,
    source      TEXT NOT NULL DEFAULT 'app' CHECK (source IN ('app', 'legacy_server', 'legacy_local', 'system'))
);
CREATE INDEX idx_audit_at      ON audit_logs(at);
CREATE INDEX idx_audit_project ON audit_logs(project_id, at);
CREATE INDEX idx_audit_action  ON audit_logs(action, at);

-- ---------------------------------------------------------------------
-- 10. 扫描（服务端后台任务）
-- ---------------------------------------------------------------------
CREATE TABLE scan_runs (
    id          INTEGER PRIMARY KEY,
    project_id  TEXT REFERENCES projects(id),      -- NULL = 根目录项目/中心发现
    scope       TEXT NOT NULL DEFAULT 'project',   -- project / trial / site:<site_id> / dir:<path> / discover
    trigger     TEXT NOT NULL CHECK (trigger IN ('schedule', 'manual', 'dir_open', 'post_op', 'migration', 'startup')),
    status      TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'ok', 'partial', 'failed', 'cancelled')),
    requested_by TEXT,
    queued_at   TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    dirs_planned INTEGER NOT NULL DEFAULT 0,
    dirs_done   INTEGER NOT NULL DEFAULT 0,
    dirs_failed INTEGER NOT NULL DEFAULT 0,
    files_seen  INTEGER NOT NULL DEFAULT 0,
    files_added INTEGER NOT NULL DEFAULT 0,
    files_updated INTEGER NOT NULL DEFAULT 0,
    files_vanished INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);
-- 每个项目同一时间最多一个排队/运行中的全量扫描（任务去重）
CREATE UNIQUE INDEX uq_scan_active ON scan_runs(ifnull(project_id, '*'), scope)
    WHERE status IN ('queued', 'running');
CREATE INDEX idx_scan_runs_proj ON scan_runs(project_id, queued_at);

-- 目录状态：存在性、最近列目录时间、失败原因、非标准（额外）目录。
-- 文件数/状态数不在这里存，统一由 files + placeholders 实时聚合（见 ARCHITECTURE.md §7.3）。
CREATE TABLE scan_dirs (
    dir_path    TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    layer       TEXT NOT NULL CHECK (layer IN ('trial', 'site')),
    site_id     TEXT REFERENCES sites(id),
    parent_path TEXT NOT NULL,
    cat1        TEXT NOT NULL DEFAULT '',
    cat2        TEXT NOT NULL DEFAULT '',
    cat3        TEXT NOT NULL DEFAULT '',
    is_standard INTEGER NOT NULL CHECK (is_standard IN (0, 1)),  -- 0 = 标准结构外的额外目录
    exists_in_mx INTEGER CHECK (exists_in_mx IN (0, 1)),          -- NULL = 未检查
    last_listed_at TEXT,
    last_scan_id INTEGER,
    list_error  TEXT,
    list_error_at TEXT
);
CREATE INDEX idx_scan_dirs_proj ON scan_dirs(project_id, layer, site_id);

-- ---------------------------------------------------------------------
-- 11. 修订号与变更日志（同步模型核心）
--     任何业务写操作在同一事务内：project_revisions.revision + 1，并写一条 change_log。
--     change_log.seq 全局单调递增，作为 SSE 的 event id 和轮询游标。
-- ---------------------------------------------------------------------
CREATE TABLE project_revisions (
    project_id  TEXT PRIMARY KEY,                  -- '_global' = 全局配置（管理员、角色、项目列表）
    revision    INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL,
    last_scopes TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(last_scopes))
);

CREATE TABLE change_log (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT NOT NULL,                     -- 或 '_global'
    revision    INTEGER NOT NULL,
    scopes      TEXT NOT NULL CHECK (json_valid(scopes)),   -- ["files","tree","approvals",...]
    dir_paths   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(dir_paths)),
    kind        TEXT NOT NULL,                     -- upload / approve / placeholder_add / scan ...
    entity_type TEXT,
    entity_id   TEXT,
    account     TEXT,
    at          TEXT NOT NULL
);
CREATE INDEX idx_change_log_proj ON change_log(project_id, seq);

-- ---------------------------------------------------------------------
-- 12. 迁移记录与旧数据追溯
-- ---------------------------------------------------------------------
CREATE TABLE migration_runs (
    id          INTEGER PRIMARY KEY,
    mode        TEXT NOT NULL CHECK (mode IN ('dry_run', 'apply', 'verify', 'export_legacy')),
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    tool_version TEXT NOT NULL,
    source_digest TEXT NOT NULL,                   -- 旧库副本 + 本地导出文件的 SHA-256 汇总
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    report      TEXT CHECK (report IS NULL OR json_valid(report))
);

-- 旧 key → 新记录 的映射，任何一条新数据都能追溯到旧 key
CREATE TABLE legacy_map (
    legacy_key  TEXT NOT NULL,                     -- 如 etmf_remark_12345 / etmf_placeholder_v1:<path>#ph_xx
    source      TEXT NOT NULL,                     -- server / local:<account>
    entity_type TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    migration_run_id INTEGER NOT NULL REFERENCES migration_runs(id),
    PRIMARY KEY (legacy_key, source, entity_type, entity_id)
);

-- 无法自动落位的旧数据原样保存，绝不丢弃，供管理员人工处理
CREATE TABLE legacy_orphans (
    id          INTEGER PRIMARY KEY,
    legacy_key  TEXT NOT NULL,
    source      TEXT NOT NULL,
    reason      TEXT NOT NULL,                     -- no_path / unknown_project / unknown_site / ambiguous_name / decode_error / local_only ...
    raw_value   TEXT NOT NULL,
    migration_run_id INTEGER NOT NULL REFERENCES migration_runs(id),
    resolved_at TEXT,
    resolved_by TEXT,
    resolution  TEXT
);

-- ---------------------------------------------------------------------
-- 13. 只追加表的保护触发器
-- ---------------------------------------------------------------------
CREATE TRIGGER trg_file_approvals_no_update BEFORE UPDATE ON file_approvals
BEGIN SELECT RAISE(ABORT, 'file_approvals is append-only'); END;
CREATE TRIGGER trg_file_approvals_no_delete BEFORE DELETE ON file_approvals
BEGIN SELECT RAISE(ABORT, 'file_approvals is append-only'); END;

CREATE TRIGGER trg_file_history_no_update BEFORE UPDATE ON file_history
BEGIN SELECT RAISE(ABORT, 'file_history is append-only'); END;
CREATE TRIGGER trg_file_history_no_delete BEFORE DELETE ON file_history
BEGIN SELECT RAISE(ABORT, 'file_history is append-only'); END;

CREATE TRIGGER trg_audit_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER trg_audit_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;

-- change_log 允许按时间清理（保留 30 天），但不允许改内容
CREATE TRIGGER trg_change_log_no_update BEFORE UPDATE ON change_log
BEGIN SELECT RAISE(ABORT, 'change_log is append-only'); END;

-- 文件一旦软删除，不允许再改业务字段（只能通过 restore 流程清 deleted_at）
CREATE TRIGGER trg_files_deleted_frozen BEFORE UPDATE ON files
WHEN OLD.deleted_at IS NOT NULL AND NEW.deleted_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'file is deleted'); END;

-- row_version 只能递增 1（防止应用层漏写 CAS）
CREATE TRIGGER trg_files_rowver BEFORE UPDATE ON files
WHEN NEW.row_version <> OLD.row_version + 1
BEGIN SELECT RAISE(ABORT, 'files.row_version must increase by 1'); END;
CREATE TRIGGER trg_placeholders_rowver BEFORE UPDATE ON placeholders
WHEN NEW.row_version <> OLD.row_version + 1
BEGIN SELECT RAISE(ABORT, 'placeholders.row_version must increase by 1'); END;
CREATE TRIGGER trg_delreq_rowver BEFORE UPDATE ON delete_requests
WHEN NEW.row_version <> OLD.row_version + 1
BEGIN SELECT RAISE(ABORT, 'delete_requests.row_version must increase by 1'); END;

-- ---------------------------------------------------------------------
-- 14. 统计视图（仪表盘 / 目录树 / 汇总页共用同一口径）
-- ---------------------------------------------------------------------
-- 每个目录的直接文件状态数
CREATE VIEW v_dir_file_counts AS
SELECT project_id, layer, site_id, dir_path,
       COUNT(*)                                        AS files,
       SUM(status = 'submitted')                       AS submitted,
       SUM(status = 'approved')                        AS approved,
       SUM(status = 'rejected')                        AS rejected,
       SUM(status = 'archived')                        AS archived
FROM files
WHERE deleted_at IS NULL
GROUP BY project_id, layer, site_id, dir_path;

-- 每个目录的打开占位数（= 缺失文件数）
CREATE VIEW v_dir_missing_counts AS
SELECT project_id, layer, site_id, dir_path, COUNT(*) AS missing
FROM placeholders
WHERE status = 'open'
GROUP BY project_id, layer, site_id, dir_path;

-- 层面/中心级汇总：仪表盘一行 = 一个 scope
-- 口径与 v1.27 dashStatsFromScan + dashArchiveRate 一致：
--   归档率 = archived / (total + missing)，四舍五入取整
CREATE VIEW v_scope_stats AS
WITH f AS (
    SELECT project_id, layer, ifnull(site_id, '') AS site_key,
           COUNT(*) AS total,
           SUM(status = 'submitted') AS pending,
           SUM(status = 'approved')  AS approved,
           SUM(status = 'rejected')  AS rejected,
           SUM(status = 'archived')  AS archived
    FROM files WHERE deleted_at IS NULL
    GROUP BY project_id, layer, ifnull(site_id, '')
), m AS (
    SELECT project_id, layer, ifnull(site_id, '') AS site_key, COUNT(*) AS missing
    FROM placeholders WHERE status = 'open'
    GROUP BY project_id, layer, ifnull(site_id, '')
), k AS (
    SELECT project_id, layer, site_key FROM f
    UNION
    SELECT project_id, layer, site_key FROM m
)
SELECT k.project_id, k.layer, k.site_key,
       ifnull(f.total, 0)    AS total,
       ifnull(f.pending, 0)  AS pending,
       ifnull(f.approved, 0) AS approved,
       ifnull(f.rejected, 0) AS rejected,
       ifnull(f.archived, 0) AS archived,
       ifnull(m.missing, 0)  AS missing,
       CASE WHEN ifnull(f.total, 0) + ifnull(m.missing, 0) > 0
            THEN CAST(round(100.0 * ifnull(f.archived, 0) / (ifnull(f.total, 0) + ifnull(m.missing, 0))) AS INTEGER)
            ELSE 0 END       AS archive_rate
FROM k
LEFT JOIN f ON f.project_id = k.project_id AND f.layer = k.layer AND f.site_key = k.site_key
LEFT JOIN m ON m.project_id = k.project_id AND m.layer = k.layer AND m.site_key = k.site_key;
