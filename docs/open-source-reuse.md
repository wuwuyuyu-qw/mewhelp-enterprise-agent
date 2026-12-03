# 开源复用记录

更新：2026-10-05。原则：先复用成熟框架和库，再自写本项目的业务约束、证据模型和实验逻辑。保留来源、固定依赖、检查兼容性；不为追求技术栈数量增加框架。

## 本轮追加：PyMilvus现有检索组件

自写政策实验直接调用课程已有向量/中文BM25/混合RRF/重排路径，不复制上游源文件、不新增检索框架。实际运行与原锁文件均为PyMilvus3.0.0；查阅GitHub `v3.0.0` tag解析到提交[`f63a1aa2816205c165f04d33e658b06e9b1cee11`](https://github.com/milvus-io/pymilvus/tree/f63a1aa2816205c165f04d33e658b06e9b1cee11)，核实[RRFRanker](https://github.com/milvus-io/pymilvus/blob/f63a1aa2816205c165f04d33e658b06e9b1cee11/pymilvus/client/abstract.py)默认k=60及[Apache2.0许可证](https://github.com/milvus-io/pymilvus/blob/f63a1aa2816205c165f04d33e658b06e9b1cee11/LICENSE)。分发依赖时保留相应许可/通知；不取得课程源码公开分发权。

RRF和BM25属于现有课程及SDK能力，个人新增是自写版本/审批/范围语料、精确正文绑定、可复核召回指标、已知事实条件下政策诊断及错例分析。联合分流复用原结构化模型适配器、有界工具执行器和OpenEvals评分，不另造Agent框架。详见 [RAG实测](rag-development-experiment-2026-10-05.md)及 [联合分流实测](joint-triage-experiment-2026-10-05.md)。

## 1. 本轮实际采用

| 来源 | 固定版本 / 许可证 | 实际复用 | 本项目自己负责 |
| --- | --- | --- | --- |
| [LangChain OpenEvals](https://github.com/langchain-ai/openevals) | PyPI `openevals==0.2.0`；MIT | `create_async_llm_as_judge` 的输入格式化、异步调用与结构化输出解析 | 共同工具证据适配、四项业务 rubric、引用验证、匿名来源绑定、公平配对和未知保留 |
| [LangChain](https://github.com/langchain-ai/langchain) | 使用原有锁定版本；MIT | `RunnableLambda.with_retry`、已有 ChatOpenAI 和 UsageMetadataCallbackHandler | 哪些失败可重试、最多两次、整条 deadline、有效失败不重试、用量缺测不补零 |
| 本项目已有课程组件 | 保留课程来源与私有边界 | LangGraph、MCP、录制/审阅、工具返回契约及运行入口 | 个人新增部分按设计与实际实验单独说明 |
| [LangGraph 工具循环组件](https://github.com/langchain-ai/langgraph/blob/main/libs/prebuilt/langgraph/prebuilt/tool_node.py) | 既有 `langgraph==1.2.9` / `langgraph-prebuilt==1.1.0`；MIT | 直接导入 `langgraph.prebuilt.tools_condition`，判断模型回复是否提出工具调用；复用已有 StateGraph、结构化输出与消息 reducer | 业务核查清单、当前证据决定的工具开放集合、执行侧再校验、停止/缺证据策略与对照实验 |

新依赖放在可选 `eval` 组，服务运行不要求安装 OpenEvals。本轮只新增 OpenEvals 0.2.0 的锁定条目，已有包版本未变；安装到独立临时实验环境。CI 的离线依赖步骤启用 `eval`，远端 CI 尚未运行。

## 2. 来源与完整性

查阅的 GitHub main 提交：[`bf12ad47d8520fad85f820f4245bcb0b8c9c4954`](https://github.com/langchain-ai/openevals/tree/bf12ad47d8520fad85f820f4245bcb0b8c9c4954)。检查了该提交的 MIT 许可证及 Python 异步评测接口；main 标识 0.2.1，但当时不可安装，因此采用实际发布的 **0.2.0**。不把 main 提交冒充安装包对应提交。

锁文件中的安装包摘要：

- wheel SHA256：`2bce5964be9d162e3d38c2dfd026739156e1ac521536ade6b8e2f0a89b632f2c`。
- sdist SHA256：`7e95fa64625be53eaa8c657d7f69b842a52bda10bdf3bb91781c7d09a385b069`。

具体来源与摘要保存于 [uv.lock](../uv.lock)。安装的是依赖包，没有复制整个上游仓库或自行维护其评测实现。

MIT 许可允许复用，要求保留版权与许可通知；分发依赖时保留安装包中的许可。已检查上游 [LICENSE](https://github.com/langchain-ai/openevals/blob/bf12ad47d8520fad85f820f4245bcb0b8c9c4954/LICENSE)，也核实已安装 0.2.0 的包元数据为 MIT，包内许可证版权声明为 `Copyright (c) 2025 LangChain, Inc.`。该依赖许可**不授予 MewHelp 课程源码公开分发权**，课程源码继续私有。

## 3. 为什么选择这一种复用

现有项目已经使用 LangChain / LangGraph。OpenEvals 可以直接接受同一套 ChatOpenAI 客户端和自定义输出 schema，不需要引入第二套 Agent 编排框架、远程评测数据库或 SaaS 账号。

业务质量不能交给库的默认“正确性分数”：本项目需要检查订单归属证据、物流时效、政策条件和后台动作断言。这些业务判断由本项目明确建模，库处理通用调用与解析。

本次 DeepSeek 接口用流式函数调用取得结构化评分；这是提供方兼容适配，仅当前配置实际验证。不能宣称所有 OpenAI 兼容接口都已验证。

## 4. 使用边界与验证

- [本地接口测试](../tests/agent_core/test_common_judge_openevals.py) 直接调用已安装 OpenEvals 的真实接口，模型为本地 stub，禁止网络；另有证据和重试边界测试。
- 模型调用必须显式运行评分命令；导入、帮助和本地比较不会调用模型或读应用配置。
- 关闭 LangSmith tracing 上传；使用本地合成记录，仅将评审所需材料发送给现有授权模型提供方。
- 保留失败、未知和调用尝试。模型评分不能冒充独立人工评审，也不能证明后台任务完成。

实际试点与可复现命令见 [共同回答评测](common-visible-evaluation-2026-10-05.md)。

后续复用同样先检查许可证、维护状态、锁定版本和已有技术栈的兼容性。可用现有 LangGraph、检索和 OpenEvals 完成的功能，优先沿用；新增依赖必须有具体任务收益。

## 5. 本轮复合任务的追加记录

本轮实际查阅了 LangGraph 的 `tools_condition` 实现与 [MIT 许可证](https://github.com/langchain-ai/langgraph/blob/main/LICENSE)，核实安装的 `langgraph-prebuilt` 1.1.0 包元数据和包内许可证同为 MIT。采用原锁文件中已有依赖，未升级、未新增编排库，也没有复制上游源文件。查阅 main 用于理解组件，不将其冒充已安装包的对应提交。

原锁定 wheel SHA256：`51e311747d755b751d5c6b39b0c1446124d3a7643d2515017e6714b323508fc9`。实际 API 已在离线图编译与路由检查中调用。

工具执行继续走本项目已有的统一引擎，因为它包含服务端身份注入、MCP 允许表、返回契约和业务依赖；直接换成默认并行 ToolNode 会绕过这些检查。复用框架的工具循环判断，自写的是业务准入规则。实验开关 `COMPOUND_AGENT_ENABLED` 默认关闭，只有显式的复合任务实验开启。

提供方兼容继续复用课程 `get_chat_model(thinking=False)`，没有另造HTTP客户端。实际开发诊断先后暴露 required工具选择与思考模式冲突、工具交换后切回思考模式冲突；整轮模式和历史压缩标记由本项目处理，保留两轮失败。复用现有共同证据适配与OpenEvals评审实际答复，未再增加评测框架。设计、实测代价与尚未解决的误路由见 [复合任务实验](compound-agent-experiment-2026-10-05.md)。

## 6. 教程与拒答实验的复用

2026-10-06继续使用锁定的PyMilvus检索路径和OpenEvals四项评分，未增加依赖或复制新的上游源文件。自写的是来源编号契约、原始问题范围、开发数据与绑定记录；批量评分复用已有[评审适配器](../scripts/judge_common_answers.py)。初次把RunnableBinding交给OpenEvals被拒，修复为实际BaseChatModel并补离线契约检查；原失败保留。[实验与限制](rag-answerability-experiment-2026-10-06.md)。
