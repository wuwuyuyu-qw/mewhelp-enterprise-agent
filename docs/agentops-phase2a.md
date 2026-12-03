# Agent 注册与配置草稿

注册表把逻辑 Agent、不可变配置版本和运行时观测分开。配置体经过白名单校验和摘要，草稿创建通过请求号做幂等。

保存版本并未改变任何已运行图。配置内的秘密由环境或专用密钥注入负责。

[`app/schemas/agent_registry.py`](../app/schemas/agent_registry.py) · [`app/db/agent_repository.py`](../app/db/agent_repository.py)
