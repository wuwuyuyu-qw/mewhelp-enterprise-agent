# 会话固定版本与隔离切换

会话在首次准入时绑定版本，竞争创建须保持已有结果。启动新的运行实例时，从固定快照导入配置。

路由演练分别观察期望版本、实例身份和会话固定版本。等待中的会话保留原 checkpoint，由对应版本继续。

[`app/rehearsal`](../app/rehearsal) · [`app/graph/session_binding.py`](../app/graph/session_binding.py)
