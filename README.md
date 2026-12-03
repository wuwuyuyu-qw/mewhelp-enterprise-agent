# MewHelp Enterprise Agent

MewHelp 是一个面向客服的 Agent 工程演示。它把 Deep Agents 的委派、只读 Skills、父层上下文预算与既有 LangGraph 业务图分开，业务图继续处理工单边界、物流、证据检索和用户身份。仓库保留原版客服 FastAPI 和页面，公开演示使用独立的 Enterprise 入口。

## 架构

```mermaid
flowchart LR
  UI[Enterprise Web] --> API[FastAPI · Auth · SSE]
  API --> SQL[(MySQL · Runs and SSE journal)]
  API --> H[Deep Agents · Skills · Budget · HITL]
  H --> G[LangGraph · MewHelp Subagent]
  H --> CP[(SQLite · Parent and child checkpoint)]
  G --> CP
  G --> R[Hybrid RAG · Dense · BM25 · RRF · Rerank]
  R --> M[(Milvus)]
  G --> T[Private MCP · Synthetic tools]
  H --> P[Deterministic parent]
  G --> F[Local deterministic provider]
```

- FastAPI 和 Pydantic 定义请求、身份及事件边界。SQLAlchemy 和 MySQL 保存业务记录、执行状态与 SSE 日志。
- Deep Agents 管理委派、只读技能、预算和人工审批。LangGraph 用服务器注入的用户身份调用业务图。根图和子图通过绑定到运行版本的 checkpoint 恢复。
- 检索走真实 Milvus、BM25、稠密向量、RRF 和重排接口。默认公开演示的 Chat、嵌入和重排响应来自**确定性测试替身**，只能处理文档中的固定场景。仓库的真实模型接口支持外部供应商和模型配置。
- MCP 工具通过私有 Compose 网络调用，只处理合成订单。Redis/Celery 的后台作业控制面独立于演示。
- OpenTelemetry 和可选 LangSmith 由 [追踪模块](app/core/enterprise_tracing.py) 提供，默认演示不导出 trace。[LiteLLM 实验](tests/litellm/compose.yml) 和 [Ragas 离线评测](eval/enterprise/) 分开使用，无需启用即可运行。

## 本地演示

安装 Linux 容器模式的 Docker Engine 和 Compose v2，另备 Python 3.12+ 生成凭据。首次构建需要访问公开镜像仓库和 PyPI。

```sh
python -m demo.generate_secrets
docker compose -f compose.demo.yml build provider
docker compose -f compose.demo.yml up -d --no-build --wait
```

- [A 常规咨询与物流](http://127.0.0.1:18400/enterprise) · [A API 文档](http://127.0.0.1:18400/docs)
- [B 审批与恢复](http://127.0.0.1:18401/enterprise) · [B API 文档](http://127.0.0.1:18401/docs)
- 登录 `alice` 或 `operator` 时，分别使用刚生成的 `.demo/secrets/alice`、`.demo/secrets/operator`。审批使用独立浏览器会话。
- A 问「D2D 合成软垫的材料标记是什么？」查看引用，或问「D2D 查询订单1001的物流状态」查看 MCP 工具事件。B 问「D2D 我要退款，请让我选择订单」演示审批和原用户选单。流程仅做合成调查。
- [部署与排错](DEPLOY.md) · [功能体验和源码导航](docs/recruitment-feature-tour.md) · [HTTP 协议](docs/enterprise-phase-b.md)

## 源码与测试

| 路径 | 职责 |
| --- | --- |
| `app/api/`、`app/static/` | 客服和 Enterprise API、原客服静态页 |
| `app/harness/` | Enterprise Web、Deep Agents 工厂、事件日志、技能、预算 |
| `app/graph/` | 业务图、状态和会话版本准入 |
| `app/core/`、`app/kb/`、`app/tools/` | 模型、上下文、检索、工具策略和适配 |
| `app/db/`、`sql/` | 业务仓储、AgentOps 记录和 MySQL 迁移 |
| `mcp_servers/`、`demo/` | 本地 MCP 与公开演示引导、冒烟脚本 |
| `tests/`、`eval/`、`docs/` | 测试、评测和架构文档 |

```sh
uv sync --locked --no-group ml --python 3.12
uv run --no-sync python scripts/check_agent_core.py --tests-only --compatible-course
uv run --no-sync python scripts/check_enterprise_harness.py
uv run --no-sync python -m demo.smoke
```

公开演示为单机进程，每个版本一个持久化 checkpoint 卷。版本与卷身份不符时启动或恢复会被拒绝。历史课程资产、真实模型质量及生产环境验收超出这条演示链路。界面入口以当前构建为准。

## 归属

本仓库公开源码供查看，暂未授予项目级开源许可。课程源码保留原作者署名，各第三方组件适用其各自的许可。 [NOTICE](NOTICE)
