# 发布意图与隔离验证

发布记录保留操作者、版本摘要与构建标识。Controller 收到请求后核验独立实例加载回执。

隔离回执的 verified 只证明演练对象的验证结果。创建一次新的受控发布可以选择旧版本，历史快照保持不可变。

[`app/core/release_reconcile.py`](../app/core/release_reconcile.py) · [`app/core/release_identity.py`](../app/core/release_identity.py)
