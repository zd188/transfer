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

当前进度：**阶段 2**（见 `docs/阶段2-部署与验收.md`；阶段 1 见 `docs/阶段1-部署与验收.md`）。
