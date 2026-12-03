# 会话一致性与向量连接恢复

普通轮次和 Resume 都应核验服务端身份、绑定的版本/构建及 checkpoint 卷。版本不匹配时在业务执行前拒绝。

Milvus 恢复路径仅对可安全重试的只读连接失效操作进行有限重试。检查向量故障、模型不可用与业务检索分支各自的错误分类。

[`app/graph/session_binding.py`](../app/graph/session_binding.py) · [`app/kb/milvus_client.py`](../app/kb/milvus_client.py)
