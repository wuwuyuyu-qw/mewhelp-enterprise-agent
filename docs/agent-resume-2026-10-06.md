# RAG 证据覆盖与版本恢复

复现检索失败时固定语料版本、嵌入、查询和结果协议。关键条款缺失时进入拒答或转人工路径。

续跑持久化会话须使用匹配的构建、配置和 checkpoint。更换模式后使用新的隔离会话和卷。

[`app/graph/session_binding.py`](../app/graph/session_binding.py)
