# MxsDoc 接口实测记录（问题 Q2）

实测时间：2026-12-14，服务器 192.168.1.149，`tools/mx_probe.py`，账号 `1@tgrx.local`（只读服务账号）。

## 结论

| 项目 | 实测结果 | 对实现的影响 |
|---|---|---|
| 服务器能否访问 MxsDoc | 能（`https://db0.tjrbiosciences.com`，登录 172 ms） | Q1 已确认 |
| `getAuthCode.do` 返回 | `{status:"ok", data:<授权码，10 位字符串>, dataEx:[该账号可访问的 4 个仓库]}` | 与前端用法一致 |
| 授权码无效/过期时 | `status:"fail"`，`msgInfo:"无效授权码: AuthCode [xxx] on [172.18.170.218] not exists"` | 按「无效授权码」识别过期 → 服务账号自动重新登录一次；用户会话返回 `401 mx_reauth`（`mxsdoc.is_auth_code_error`） |
| 授权码与来源 IP | 提示里带 MxsDoc 看到的来源 IP（172.18.170.218），**推测授权码与来源 IP 绑定** | 授权码只在服务端获取、只在服务端使用，与设计一致；浏览器不需要也不应该持有 |
| 根目录 | 10 个子目录，全部是文件夹（`type=2`） | 项目发现：每个文件夹视为一个项目 |
| 目录列表条目字段 | `docId`（无 `id`）、`pid`、`name`、`path`、`type`、`size`、`createTime`、`latestEditTime`（均为毫秒时间戳整数）、`level`、`vid` 等 | `id` 取 `docId`；`mx_modify_time` 取 `latestEditTime`；**列表里没有 `remark` 字段** |
| 列根目录耗时 | 350 ms | 单项目约 190 个目录，并发 8 时全量扫描约 10 秒，后台运行可接受 |

## 重要推论：MxsDoc 上没有 eTMF 元数据

目录列表不带 `remark`，所以文件的审批状态、历史等 **eTMF 元数据只存在于旧状态库（和各浏览器的 localStorage）里**，MxsDoc 上没有任何副本。因此：

- 迁移时旧 `state` 表是元数据的唯一来源，必须完整迁移（`MIGRATION.md` §4.2）。
- 扫描新发现的文件（MxsDoc 上有、库里没有）一律按「待审批」处理，与 v1.27 的统计口径一致。

## 尚未确认（阶段 3 之前补测）

- 文件条目的字段、`getDocRS.do` 的返回：这次探测沿着第一个子目录往下找，没有找到文件。`mx_probe.py` 已改成广度优先查找，阶段 3 开始前再运行一次。
- `uploadDocRS.do` 的响应是否带 docId：需要在测试目录里实际上传一次，阶段 3 进行。
