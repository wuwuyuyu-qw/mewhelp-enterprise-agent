# 公开演示部署

在一个可写的项目副本中运行，使用 Docker Compose v2 和 Python 3.12+。演示依赖 Linux 容器，Milvus 同时依赖 etcd、本地对象存储路径和 RocksMQ。建议为 Docker 分配至少 6 GiB 内存并留出镜像与数据卷空间。需要访问 GHCR、Docker Hub、Quay 和 PyPI。

## 配置与启动顺序

默认端口为 18400、18401。若端口冲突，可设置 `DEMO_A_PORT`、`DEMO_B_PORT` 环境变量，或从 [模板](.env.example) 创建自己的 `.env`。支持通过 `DEMO_SECRETS_DIR` 指定私有凭据目录。若在 `.env` 里更改目录，也要在生成凭据和执行冒烟脚本时传入相同目录。

```sh
python -m demo.generate_secrets
docker compose -p mewhelp-public-demo -f compose.demo.yml build provider
docker compose -p mewhelp-public-demo -f compose.demo.yml up -d --no-build --wait
docker compose -p mewhelp-public-demo -f compose.demo.yml ps -a
```

若有多个演示，显式传不同的 `-p` 和本机端口，并为各自生成凭据。构建由同一份锁文件创建项目专用应用镜像。MySQL、etcd、Milvus 和确定性 Provider 先就绪，`init` 建表、索引合成语料和建立版本绑定后，两个 API 再启动。对外只发布 A/B 的回环端口。

## 验收与排错

1. `init` 应以退出码 0 结束。先用 `docker compose -p mewhelp-public-demo -f compose.demo.yml logs init` 定位建表、凭据检查、向量写入或版本身份错误。
2. A/B 的 `/readyz` 检查存储和执行器。真正业务就绪还需要冒烟脚本验证 RAG、MCP、SSE 和审批。
3. 在本机同步非 ML 依赖后运行 `uv run --no-sync python -m demo.smoke`。需要验证重启恢复时，先加 `--pause-file .demo/approval.json`，重启 `api-b` 并等待其 `/readyz`，再用 `--continue-from .demo/approval.json`。该文件含本地审批交接信息，应留在忽略目录。
4. 镜像下载失败时先检查 Docker daemon 的 DNS 和 registry 代理。Milvus 未就绪时看 `logs etcd vector`，并检查可用内存。Web 健康通过而工具失败时，看 `logs logistics aftersales`，以返回的业务工具事件复核。
5. 更新源码或技能可能改变版本身份。恢复历史演示时使用创建卷时的构建和技能。并行验收新构建用新项目名和新卷。

## 停止与再次启动

```sh
docker compose -p mewhelp-public-demo -f compose.demo.yml stop
docker compose -p mewhelp-public-demo -f compose.demo.yml up -d --no-build --wait
```

停止会保留本地凭据、MySQL、Milvus 及 checkpoint 数据。发布候选阶段以本 Compose 作为 Enterprise 启动入口。原版后台作业 overlay 用于独立开发，相关资料见 [AgentOps](docs/agentops-phase1.md)。
