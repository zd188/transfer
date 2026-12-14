-- 阶段 3：过渡用的共享键值（缺失占位、删除申请、合规预设、审计等，在阶段 4 迁到正式表后删除）
CREATE TABLE compat_state (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL DEFAULT ''
);
