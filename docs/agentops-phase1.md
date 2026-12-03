# AgentOps 后台作业

MySQL 保存运行状态与幂等令牌。Controller 调度，Redis/Celery 通知独立 Worker。Worker 在执行或恢复前复核作业快照。

消息重投、子进程异常和超时都可能产生未知效果。保留 unknown 给操作者核实，避免盲目重跑已有副作用的任务。

[`app/core/job_worker.py`](../app/core/job_worker.py) · [`app/core/job_controller.py`](../app/core/job_controller.py)
