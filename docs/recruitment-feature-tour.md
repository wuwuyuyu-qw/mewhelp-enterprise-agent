# Enterprise 功能体验

按 [部署说明](../DEPLOY.md) 启动。[A](http://127.0.0.1:18400/enterprise) 无委派审批，[B](http://127.0.0.1:18401/enterprise) 演示管理员审批。登录名为 `alice` 和 `operator`，凭据由首次初始化随机生成。

| 操作 | 预期结果 | 接口及源码 |
| --- | --- | --- |
| A 用客户账户问「D2D 合成软垫的材料标记是什么？」 | 显示 D2D-CANARY-7 与合成知识引用 | `POST /api/enterprise/chat` · [API](../app/api/enterprise.py) · [检索](../app/core/retrieval.py) |
| A 问「D2D 查询订单1001的物流状态」 | 工具状态显示真实 MCP 调用，结果来自合成订单 | [业务工具](../app/tools/mcp_client.py) · [物流服务](../mcp_servers/logistics_server.py) |
| 发送消息后刷新页面 | 浏览器恢复已知运行索引，以序号续订去重 | `GET /api/enterprise/runs/{run_id}/events` · [SSE 事件存储](../app/harness/store.py) |
| B 用客户账户问「D2D 我要退款，请让我选择订单」 | 等待委派审批，显示本次短期交接信息 | [Harness 工厂](../app/harness/factory.py) |
| B 换独立会话登录管理员，粘贴交接信息并批准 | 看到最小审批摘要，原客户页面出现订单卡 | `GET /api/enterprise/approvals/{run_id}` · `POST /api/enterprise/resume` |
| 原客户点击自己的订单 | 完成合成售后调查，保留 SSE 结局 | [身份与版本](../app/graph/session_binding.py) · [运行服务](../app/harness/service.py) |

审批拒绝也可通过 B 的管理员页面体验。整个流程使用合成订单和本地模型替身。遇到加载问题先查 A/B 的 `/readyz`，再查 Compose 服务日志和 [HTTP 冒烟脚本](../demo/smoke.py)。
