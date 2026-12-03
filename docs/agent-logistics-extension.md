# 物流异常 Agent：个人扩展说明

这份文档用于解释本次扩展的设计、证据与边界。项目原型是《AI Agent 智能客服实战》配套的 MewHelp；**课程已有能力与本次新增能力应分别表述**。目前先完成 Agent 的异常识别与取证，可靠建单闭环是下一阶段。

## 原有基础与新增部分

| 来源 | 能力 |
| --- | --- |
| 课程原有 | FastAPI 聊天入口、LangGraph 分流和 ReAct 环、订单和物流工具、MCP 接入、RAG、`interrupt/resume`、MySQL 工单表、工具审计及课程评估脚本。 |
| 本次新增 | 独立的物流异常分支：结构化提取用户诉求、从用户原话核对订单号、顺序查询订单和物流、按证据作确定性判断、生成可展示的证据链与工具轨迹。新增固定物流案例、60 条合成标注数据及回放对比脚本。 |
| 本次加固 | 远程 MCP 工具按本地“服务名 + 工具名”允许表开放，发现与执行双重拦截；工具故障返回可分类的 `error_code`，服务并行发现，故障时不猜测物流结果。 |

不要把课程已有的 LangGraph、MCP、RAG 或工单表写成个人从零实现的成果。面试重点讲自己如何把不稳定的模型理解与可核验的业务事实分开，以及如何用固定案例证明行为。

## 请求如何流转

```mermaid
flowchart LR
    U[用户物流问题] --> R[现有意图分流]
    R --> E[诉求提取]
    E --> O{原话中有唯一订单号?}
    O -- 否 --> Q[追问订单号]
    O -- 是 --> G{订单归属?}
    G -- 否 --> D[拒绝查询]
    G -- 是 --> T[query_order]
    T --> M[query_logistics MCP]
    M --> P[必要时 query_faq 政策]
    P --> J[程序证据判定]
    J --> N[正常：不建议建单]
    J --> H[证据不足/工具故障：人工核对]
    J --> A[明确异常：建议建单并展示证据]
```

实现位置：`app/graph/logistics.py` 负责提取与调查，`app/logistics_agent/decision.py` 负责纯函数判定，`app/tools/business.py` 和 `mcp_servers/logistics_server.py` 提供可复现的合成订单与物流轨迹。`3001` 是超过 48 小时未更新，`3002` 是已签收，`3003` 是近期正常更新；原课程的 `1001/2002` 演示仍可使用。

模型只负责识别用户声称的问题并辅助生成简短摘要。订单号须能从用户原话找到；订单归属、物流状态、连续未更新时长来自程序和工具。程序把订单号与物流单号串联，核对工具返回的物流单号，再判定 `no_ticket`、`offer_ticket`、`clarify`、`deny` 或 `human_review`。已签收未收到需要用户原话有明确表述；运输停滞需要可信的小时数达到演示阈值 48。**模型输出本身不是物流事实，也不能单独决定异常。**

每次物流判断包含 `reason`、`order_id`、`issue_type`、`evidence` 和 `tool_trace`，通过聊天流的 `logistics_decision` 事件发给页面。证据标明来自订单、物流或知识库；工具轨迹记录结果状态、耗时、重试次数和错误类别。页面展示的是可回查的判断依据，不应把模型摘要当成核验结论。

## 工具权限与失败路径

`app/tools/registry.py` 只允许 `logistics/query_logistics`、`aftersales/query_warranty` 和 `aftersales/query_return_status` 这三个已审查的远程查询工具。MCP 服务新报出一个工具时，不能因为名称或描述声称“只读”就自动取得权限。`app/tools/mcp_client.py` 在发现时过滤，`app/tools/engine.py` 在执行时复核；坏工具定义不会隐藏其他工具，两台服务并行发现但结果顺序固定。

订单或物流工具失败、返回格式不对、单号不匹配时，物流分支转为 `human_review`，不把失败解释成“正常配送”，也不自动建议异常工单。工具引擎区分参数错误、权限拒绝、超时、网络错误和执行错误；`ToolRun.trace` 不含原始参数或密钥。可用断开 MCP、延迟响应、伪造未知工具等方式演示故障回退，相关离线测试在 `tests/tools/` 与 `tests/graph/`。

## 60 条合成案例如何评估

数据集 `tests/data/logistics_agent_cases.jsonl` 共有 **60 条**：正常、停滞、签收未收到、缺订单号、非本人订单五组，各 12 条；`dev` 40 条用于调规则，`test` 20 条留作最终报告。数据只包含合成账号、订单和表述，没有实习公司的接口、客户或内部文档。

在课程原版和候选版**分别启动完整依赖**后，用相同测试集、模型配置和服务版本回放；先记录代码提交 ID、模型、环境与运行时间。以下命令以当前运行的服务为例，两次运行需要分别指向各自版本，不能对同一版连续运行后称为“前后对比”：

```bash
python scripts/eval_logistics_agent.py --split test --label baseline \
  --output data/logistics_eval/baseline.json
python scripts/eval_logistics_agent.py --split test --label candidate \
  --require-explicit --output data/logistics_eval/candidate.json
python scripts/compare_logistics_eval.py \
  data/logistics_eval/baseline.json data/logistics_eval/candidate.json \
  --output data/logistics_eval/comparison.json
```

需要逐条审阅错误样例，并报告决策准确率、异常类型准确率、证据覆盖率、订单号准确率、正常件误建议、非本人订单误建议、工具失败与延迟。`dev` 可另跑并用于修改，最终以未参与调参的 `test` 报告为准。原版没有明确的 `logistics_decision` 事件，脚本只能从答复或中断**启发式推断**原版决策；原版的证据和工具轨迹也不可与新版直接等价比较。比较脚本会发出相应警告。SSE 当前不暴露 token 用量，报告中的 `token_cost` 为 `null`，不能自行填写成本改善数字。

若 Docker、MySQL、Milvus、MCP 或上游模型未就绪，可以运行纯函数和工具层离线测试，但**不能宣称已完成端到端评测**。只有真实服务回放生成的报告、对应运行条件和失败样例齐备后，才能在简历写实测指标。

## 当前边界与下一阶段

- 目前 HTTP 请求里的 `user_id` 仍由客户端提交。模拟订单归属检查用于展示 Agent 的程序约束，**不是可信身份认证**；不能声称已实现生产级越权防护。
- `offer_ticket` 是建议及证据预览。课程原有建单入口仍在，但本次尚未把确认、身份校验、幂等和证据持久化接成新的可靠闭环；不要把“建议建单”说成“已安全建单”。
- 下一阶段先接本地合成账号和服务端身份、会话归属；再把确认后的提交统一到幂等建单服务，保存证据快照及简短处理记录。工单是 Agent 结论的交接终点，优先把 Agent 的误判与故障回退评清楚，再扩展工单流程。
