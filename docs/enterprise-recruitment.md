# MewHelp Enterprise Agent 面试版

Enterprise 提供独立 FastAPI 应用。Deep Agents 负责规划、Todo、只读 Skill、父层上下文及审批。唯一的 `mewhelp` 专业代理继续运行原 LangGraph 业务图、会话身份校验、RAG、MCP 和业务 Memory。

```mermaid
flowchart LR
    User[合成客户或管理员] --> API[认证与 Enterprise FastAPI]
    API --> Runs[(MySQL 绑定与执行日志)]
    API --> Events[SSE 与回放]
    Runs --> Dispatch[单槽持久化调度]
    Dispatch --> Parent[Deep Agents 规划、技能、上下文预算]
    Parent --> Approval{管理员审批}
    Approval --> Child[唯一 mewhelp LangGraph 子图]
    Child --> RAG[Milvus 混合检索与精排]
    Child --> MCP[统一 Tool Engine 与只读 MCP]
    Parent --> Store[(SQLite 根图和子图 Checkpoint)]
    Child --> Store
    Child --> Runs
    Runs --> Events
    Dispatch -.-> Trace[本地 OTLP Collector]
    RAG -.-> Trace
    MCP -.-> Trace
    Events -.-> Eval[合成回执 → Ragas 离线评测]
    Parent -. 可选 OpenAI 兼容入口 .-> Gateway[独立 LiteLLM Proxy]
```

## 零费用离线演示

使用 Linux Python 3.12 和主项目的锁定环境。从项目目录运行以下命令。脚本隔离测试配置和临时状态，请勿填入供应商凭据。

```bash
uv sync --locked
uv run --locked python -B scripts/check_enterprise_harness.py
uv run --locked python -B scripts/check_agent_core.py --tests-only --compatible-course
```

启动 OpenTelemetry Collector 0.144.0 并在另一个终端运行 Enterprise 用例。Collector 只绑定回环，退出使用 Ctrl+C。导出的业务数据字段使用合成输入。SDK 原生消息追踪在 Enterprise 执行期间关闭。

```bash
otelcol --config tests/enterprise/otel-collector.yml
# 在另一个终端运行
MEWHELP_TEST_OTLP_ENDPOINT=http://127.0.0.1:44318/v1/traces \
  uv run --locked python -B scripts/check_enterprise_harness.py -k trace_covers
```

导出合成回执到新目录，再从独立锁定环境运行 Ragas。评分脚本用独占创建模式写报告。比较历史时传入 `--baseline`，两次报告须有相同数据集与评分配置。

```bash
receipts="$(mktemp -d)"
MEWHELP_EVAL_RECEIPTS_DIR="$receipts" uv run --locked python -B scripts/check_enterprise_harness.py \
  -k 'trace_covers or business_order_interrupt'
uv run --project eval/enterprise --locked python -B eval/enterprise/score.py \
  --receipts "$receipts" --build synthetic-local --output "$receipts/report.json"
```

Context Precision 和 Recall 使用 Ragas 的 ID 匹配指标。Tool Call Accuracy、Citation Correctness、Task Success Rate 和 Recovery Success Rate 依据实际 API 回执验证。语义 Faithfulness 需要评审模型，Answer Relevancy 另需向量模型，默认报告将两项记为空。合成集只有三条，回执可用于回归，泛化效果需要独立样本评估。

## 隔离 Compose 与停止流程

[公开部署](../DEPLOY.md) 用公开镜像和依赖锁构建，随后用独立的 Compose 项目、命名卷与随机凭据启动。先跑真实 HTTP 冒烟，再按 [体验指南](recruitment-feature-tour.md) 演示。这条路径使用已冻结的 Skill 和父层预算。

LiteLLM 是单独的实验 Compose，只有合成上游，使用内部网络，默认无宿主端口。独立预取镜像后，在 Linux 上为本次项目生成临时密钥并运行探针。

```bash
export LITELLM_MASTER_KEY="sk-$(openssl rand -hex 32)"
gateway() { docker compose --env-file /dev/null -p mewhelp-gateway-demo -f tests/litellm/compose.yml "$@"; }
gateway up -d provider gateway
gateway --profile probe run --rm probe
gateway stop
```

现有模型入口继续使用应用的 OpenAI 兼容客户端。Gateway 的演示配置与 MewHelp 主依赖锁独立。在单进程实验中，限额组到达 RPM 阈值时返回 429，单请求超过 TPM 额度时在访问上游前拒绝。Harness 另有跨 Resume 的输入预算。跨进程持久额度、金额硬封顶、精确账单和线上容量需要单独验收。

## API 与持久化

Enterprise 使用既有 Bearer 认证及管理员角色。调用 `POST /api/enterprise/chat` 提交 UUID 幂等键和消息，查询 `GET /api/enterprise/runs/{run_id}`。断线后用 `GET /api/enterprise/runs/{run_id}/events` 和 `Last-Event-ID` 重连。审批和订单选择通过 `POST /api/enterprise/resume`，显式取消调用 `POST /api/enterprise/runs/{run_id}/cancel`。公开成功内容始终从业务子图校验结果生成。

预算启用后，父层用确定性估算计算系统提示、Skill 注入、消息和工具 schema，默认每次调用 16,000、逻辑轮次累计 48,000 估算输入 Token。优先缩短委派结果，再成组移除过往非关键工具往返。已完成模型调用的估算用量随根图状态持久化。委派前超限返回失败，已有委派迹象时保留 `unknown`。SQLite 和 MySQL 独立提交，崩溃时的外部调用结局需要证据。

可选的 `TraceSettings` 支持本地 OTLP 和显式 LangSmith 项目及密钥。配置 LangSmith 时，导出中省略会话及 run 标识。没有相关配置即可运行。追踪记录路由模板、执行状态、工具名、已测 Token 和耗时。每次恢复有独立的执行 Span。本进程中 HTTP 入队 Span 与脱离请求的执行 Span 通过 Span Link 关联。本地还可用 run ID 对照跨重启记录。LangSmith 云端接收仍待验证。

[完整 HTTP 与 SSE 契约](enterprise-phase-b.md#http-与-sse) · [Skill 冻结与隔离](enterprise-phase-c1a.md)

## 五个面试演示

| 场景 | 离线可重跑证据 | 讲解重点 |
| --- | --- | --- |
| 多步骤请求 | `-k delegates_trusted_input` | Todo 和一次委派，服务端传入原文及身份 |
| 检索引用与物流 | `-k 'projects_citations or logistics_uses or trace_covers'` | 混合检索、结构化引用、MCP 契约及分布式追踪 |
| 审批与订单权限 | `-k 'approval_is_durable or skill_release'` | 管理员审批、所有者校验、拒绝跨客户订单 |
| 崩溃与续跑 | `-k 'business_order_interrupt or recreated_parent'` | [本地测试]关闭并重启应用，从相同 checkpoint 恢复预算和执行 |
| 依赖异常 | `-k 'trace_covers or preserves_uncertainty'` | 向量异常分类、执行未知、Span 无业务载荷。对 `Milvus` 的容器重启演示沿用 Phase 2E 记录 |

## 技术栈、模块和源码问答

| 面试追问 | 源码入口 |
| --- | --- |
| 模型能再开子代理或获得新工具吗？ | [Harness 工厂](../app/harness/factory.py)、[可信身份和子图适配](../app/harness/business_adapter.py) |
| Skills 更新会影响断开的旧会话吗？ | [技能快照](../app/harness/skills.py)、[发布指纹与恢复准入](../app/harness/service.py) |
| 大模型怎样获得精简内容并保留工具协议？ | [父层上下文预算](../app/harness/context_budget.py)、[完整业务结果及 SSE](../app/harness/service.py) |
| 为什么重复 POST 不会重新调业务？ | [Enterprise Store](../app/harness/store.py)、[FastAPI 身份和订阅](../app/api/enterprise.py) |
| 工具重试和业务权限在哪里？ | [统一工具引擎](../app/tools/engine.py)、[检索错误](../app/core/retrieval_errors.py)、[Milvus 有界恢复](../app/kb/milvus_client.py) |
| 追踪怎样过滤敏感数据、评测怎样定位失败？ | [OTel 采集](../app/core/enterprise_tracing.py)、[Ragas 合成评测](../eval/enterprise/score.py) |
| 如何区分后台任务和 Agent 会话？ | [AgentOps Controller](../app/core/job_controller.py)、[Enterprise Store](../app/harness/store.py) |

基础依赖由主锁固定。Python 3.12、Deep Agents 0.7.43、LangChain 1.5.2、LangGraph 1.2.24、MCP 1.28.1、FastAPI、SQLAlchemy、MySQL、SQLite、Redis/Celery、Milvus、BGE-M3、BM25、RRF 和 Reranker。观测复用既有锁中的 OpenTelemetry 1.44.0 和 LangSmith 0.16.3。Ragas 0.4.3 使用独立 Python 环境。LiteLLM 镜像按 digest 固定。
