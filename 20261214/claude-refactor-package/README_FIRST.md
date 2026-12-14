# 给 Claude 的资料包：先读我

这是一个 eTMF 文件管理系统的重构资料包，基线版本 `v1.27 · 2026-12-11`。

## 先读什么

1. `CLAUDE_REQUIREMENTS.md`：完整需求、前因后果、目标架构、迁移要求、验收标准。
2. `CURRENT_CODE/web/index.html`：当前线上前端，约 1.5 MB 单文件。先搜索 `SharedState`、`FileIndex`、`Scan`、`approvalRowsFromIndex`、`paintDashboard`、`_onRemoteChange`。
3. `CURRENT_CODE/server/etmf_state_server.py`：当前 SQLite 共享状态服务。
4. `CURRENT_CODE/server/etmf_proxy_server.py`：当前 MxsDoc 文件代理。
5. `CURRENT_CODE/deploy/`：systemd 与 Nginx 配置。
6. `CURRENT_CODE/docs/`：现有部署说明，可作为部署约束参考。

## 重要说明

- 当前版本不是目标架构，而是在“本地优先”架构上打同步补丁的结果。**不要继续在这个方向上堆补丁。**
- 生产数据库、SSH 密码、VPN 私钥不包含在资料包内。
- 迁移所需的真实数据（SQLite 备份、各账号 localStorage 导出）需要用户另行提供。
- 当前前端 `index.html` 是功能基线：现有角色权限、审批历史、缺失占位、合规检查、仪表盘、导出、预览等都不能回退。
- 目标是**服务器唯一权威数据源**，前端只读服务器结果；localStorage / IndexedDB 只做加速缓存。
- 必须继续支持单台 Ubuntu + Nginx + Python 3 + SQLite 部署，不引入 Docker/Redis/外部云。
- 验收必须用两个浏览器 Profile / 两台电脑、两个账号，验证上传、删除、替换、审批、占位、仪表盘都能自动同步。

## 建议 Claude 的回复顺序

1. 先给 `ARCHITECTURE.md` 和数据表/API 设计。
2. 再给迁移方案（dry-run、回滚、校验）。
3. 经用户确认后，分阶段实现，不要一次重写全部。
4. 每个阶段给出可运行代码、测试步骤和回滚方法。

## 当前代码校验

```text
CURRENT_CODE/web/index.html
SHA-256: 9c89c3e456c6b5829b4ddab8a2e77f2117ac4ce20888c4cf08e5d4a14ebf3fe4
版本: v1.27 · 2026-12-11
大小: 1,507,843 字节
```
