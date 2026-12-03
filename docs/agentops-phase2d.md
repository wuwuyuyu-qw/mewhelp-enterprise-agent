# 隔离业务链路验收设计

将实际 LangGraph、FastAPI、MySQL、Milvus 和 MCP 部署在一套隔离服务里。模型端点使用确定性 Chat、嵌入和重排替身，业务数据由合成输入生成。

同时检查交叉会话、暂停恢复和向量服务重启。旧 queued/unknown 作业先核对版本、状态和副作用再决定后续动作。

[`compose.demo.yml`](../compose.demo.yml) · [`demo/smoke.py`](../demo/smoke.py)
