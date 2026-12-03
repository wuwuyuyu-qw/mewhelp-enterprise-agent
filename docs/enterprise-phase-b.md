# MewHelp Enterprise Agent Phase B

Enterprise 以独立 FastAPI 应用运行。每个新会话执行一个逻辑轮次，期间可以审批或选择订单再续跑。服务端从认证和消息记录还原 `RunContext`，顶层 Deep Agents 只委派给 `mewhelp`。业务图沿用原检索、工具权限、订单归属和答复校验。

```mermaid
flowchart LR
    Client --> Enterprise[Enterprise FastAPI]
    Enterprise --> MySQL[MySQL 会话绑定与执行日志]
    MySQL --> Worker[进程内单执行槽]
    Worker --> Harness[Deep Agents]
    Harness --> Business[mewhelp 适配器与原业务图]
    Business --> Services[只读 MCP 与 RAG]
    Harness --> SQLite[Enterprise SQLite 卷]
    Business --> SQLite
    Worker --> MySQL
    MySQL --> SSE[客户端查询与 SSE]
```

## HTTP 与 SSE

以下接口使用现有 `/api/auth/login` 签发的 Bearer Token。客户端为每项命令生成 UUID。请求失败或断线后可以带同一个 `request_id` 重试原命令。

| 接口 | 请求与响应 |
|---|---|
| `POST /api/enterprise/chat` | `request_id`、`message`，重试可附上服务端已签发的 `conversation_id`。返回 SSE，`Location` 指向查询接口，`X-Run-Id` 为执行 ID。 |
| `GET /api/enterprise/runs/{run_id}` | owner 获取 `run_id`、`conversation_id`、`revision_id`、`status`、`last_event_id` 与适用的 `pause`、`result`、`error`。 |
| `GET /api/enterprise/runs/{run_id}/events` | owner 使用 `Last-Event-ID` 回放该游标之后的记录。 |
| `POST /api/enterprise/resume` | 提交 `request_id`、`run_id`、`conversation_id`、`interrupt_id`、`kind`。`select_order` 由 owner 提交 `order_id`，返回 SSE。`tool_approval` 由管理员提交 `decisions`，其中有一条 `{"type":"approve"}` 或 `{"type":"reject"}`，返回 `202` 控制回执。 |
| `POST /api/enterprise/runs/{run_id}/cancel` | owner 提交 `request_id`，返回 `202` 和当前状态。 |

预检失败使用 `401`、`403`、`404`、`409`、`422` 或 `503`。相同键与相同载荷返回原执行。不同载荷重用键、另开同会话轮次及消费过期中断返回 `409`。管理员审批的业务身份仍取自原 owner。

SSE `id` 为 `run_id:seq`。每条命名事件携带 `v`、`run_id`、`seq` 和 `payload`。

| 事件 | 公开载荷 |
|---|---|
| `status`、`tool` | 执行状态，或工具名和成功／失败状态。 |
| `delta`、`citations`、`logistics_decision`、`actions` | 经业务校验的答复分片、引用、物流判断和可展示建议。 |
| `approval`、`interrupt` | 本轮中断 ID、类型和允许的决策或归属过滤后的订单选项。 |
| `done`、`error` | 确认完成的会话与终止原因，或固定错误码及错误文案。 |

执行期间即发进度。答复通过业务校验后提交并分片。客户端断开不会取消执行，开新连接时可携游标重读。重连会重见部分帧时以 `id` 去重。`[DONE]` 是连接结束标记，暂停、失败与成功都可以结束连接。

## Checkpoint 与执行回执

根图使用 `enterprise:<conversation_id>` 和 Enterprise 专属 SQLite 卷。适配器和业务图继承 saver，并使用每次调用的子命名空间。启动核对实际构建、配置摘要、Harness 策略、checkpoint 格式和卷标识，并持有文件独占锁。恢复前同时核对 SQL 会话绑定、用户消息锚点和 saver 中的中断记录。管理员批准时恢复原 owner。业务前置读取可以在节点恢复时重新执行。

MySQL 在一笔事务中准入命令、会话绑定、用户消息和首个事件。恢复命令只能领取一次暂停。`queued` 表示该段尚未开始，`running` 表示已记录一次执行尝试。`paused` 表示 checkpoint 已读回并提交暂停回执。`completed` 表示真实业务结果已校验并提交。已开始执行且缺少回执的段在重启后保留 `unknown`。显式取消未开始或已暂停的执行会终止后续段。运行中的取消及超时保留不确定结果。

## 公开演示验收

使用 [独立 Compose 与冒烟脚本](../DEPLOY.md)。公开测试使用真实 MySQL、Milvus、FastAPI、LangGraph 和 MCP，输入及模型响应来自确定性替身。检查 RAG 引用、工具记录、断线回放和审批后恢复。离线测试额外覆盖执行结局不确定、取消、技能变化和错卷恢复。

## 运行边界

MySQL 与 SQLite 独立提交，回执缺失时需要核对已存在的审计和消息。即使同步写 checkpoint，也无法对已发出的外部调用提供 exactly-once。当前文件锁适用于单主机的受管本地卷。不同构建之间的恢复、复制卷接管、长期事件保留策略、普通多轮历史与线上供应商兼容性仍需各自验收。
