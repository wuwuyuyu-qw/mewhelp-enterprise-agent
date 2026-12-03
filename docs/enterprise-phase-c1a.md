# MewHelp Enterprise Agent Phase C1a

C1a 将 `customer-support-readonly/SKILL.md` 作为 Enterprise 启动时显式选用的发布资源。服务端读取 UTF-8 字节并计算 SHA256。卷准入、运行回执和 Harness 使用同一个冻结配置。技能源码、文件虚拟路径、只读规则与动态工具禁用标记参与 `profile_digest`。

```mermaid
flowchart LR
    A[随构建交付的技能文件] --> B[SkillSnapshot 与 EnterpriseProfile]
    B --> C[卷准入及发布摘要校验]
    C --> D[父图 StateBackend]
    D --> E[SkillsMiddleware 发现与按需读取]
    E --> F[一次 mewhelp 委派]
    G[可信 RunContext] --> F
    F --> H[原业务图和只读 MCP]
    D --> I[现有父图 checkpoint]
    I --> J[原发布 Resume 校验]
```

新执行在首次调用时将技能预填到已有 `StateBackend`。Resume 只提交 `Command`，从原 checkpoint 校验技能正文与冻结快照一致。修改技能字节后生成不同的 `profile_digest`。已有发布与卷按 Phase B 的 revision、build、profile 和卷身份绑定恢复。

Skills 使用固定目录 `/skills` 和精确读路径 `/skills/customer-support-readonly/SKILL.md`。启动资产只允许名称、描述和流程正文。父图仍暴露 `read_file`、`write_todos`、`task`，Skills 没有工具 resolver。`files` 由 SubAgent 私有字段过滤，SDK 排除技能元数据、Todo 等内部字段。业务适配器唯一的公开状态输入是 `messages`。实际问题和客户身份沿用服务端 `RunContext`。审批、订单选择、工具权限和业务 Memory 使用各自既有入口。

## 离线验收

在现有锁定的 Python 环境执行 `python -B scripts/check_enterprise_harness.py`。默认 A/B 测试与启用 C1a 的测试一起运行。原核心入口为 `python -B scripts/check_agent_core.py --tests-only --compatible-course`。定向验收使用 Phase B 的检索错误、Milvus 恢复及 checkpoint 核验用例。

## 隔离 Compose

使用 [公开演示配置](../DEPLOY.md)。两个 API 固定启用只读 Skill 和父层预算，由同一镜像启动。业务冒烟检查实际派遣和完成，离线测试分别检查改变 Skill 后旧卷拒绝启动，及恢复后的四次父模型调用预算。

## 边界

技能正文占用一次现有模型循环，并随父图 checkpoint 留存。当前覆盖一个逻辑轮次、确定性模型和一个供审核的内置技能。原 Phase B 的 MySQL 与 SQLite 独立提交边界继续适用。
