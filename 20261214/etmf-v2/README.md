# eTMF v2（服务端权威版）

设计文档：`../refactor-design/`（ARCHITECTURE.md、MIGRATION.md、IMPLEMENTATION_PLAN.md）

| 目录 | 内容 |
|---|---|
| `server/etmf_app.py` | 服务入口（Python 3 标准库，无第三方依赖） |
| `server/etmf/` | 业务模块；`schema.sql` 以这里的为准（设计目录里的是评审时的副本） |
| `server/etmf/tmf_structure.json` | TMF 目录结构，由 `tools/extract_structure.py` 从 v1.27 前端生成，测试保证两边一致 |
| `tools/` | 备份、MxsDoc 探测、结构提取 |
| `deploy/` | systemd、Nginx 测试入口、安装/撤销脚本、测试页 |
| `tests/` | `cd tests && python3 -m unittest`（有 node 和基线 index.html 时，会额外跑前端对照测试） |
| `docs/` | 各阶段的部署与验收说明 |

当前进度：**已正式上线**（上线步骤见 `docs/上线步骤.md`；最近一次升级见 `docs/2026-12-16-修正与新功能.md`）（见 `docs/阶段3-部署与验收.md`；之前的阶段见 `docs/阶段1-部署与验收.md`、`docs/阶段2-部署与验收.md`）。

页面：`deploy/web-next/index.html` 由 `python3 tools/build_frontend.py` 生成（v1.27 原页面 `frontend/base-v1.27.html` + 补丁 + `frontend/compat.js`），不要直接改它；管理界面是 `deploy/web-next/admin.html`。
