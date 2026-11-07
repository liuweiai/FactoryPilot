# Java＋Agent 版本运行说明

## 本地轻量演示（Windows）

需要 Java21、Maven3.6.1+、Python3.11+、Node20+。Node22 已完成本轮构建验证。保留原有 `.env`，无需覆盖；Java 和 Python 的共享配置由启动脚本从 `.env` 读入进程环境，不会打印密钥。

首次安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".\agent-service[dev]"
```

从项目根目录启动：

```powershell
.\scripts\run-local.ps1 -JavaHome 'C:\Program Files\Java\jdk-21'
```

默认会构建 Java 模块并执行 `npm ci`，确保使用锁文件对应的前端依赖。已有验证过的构建与依赖可加 `-SkipBuild`；使用其他 Python 虚拟环境可加 `-Python '路径\python.exe'`。脚本保持运行，Ctrl+C 停止它创建的四个进程，日志保存在 `.test-tmp/local-stack/`。加 `-Check` 可在四个服务就绪后自动退出并清理本次进程。

打开 [维修工单工作台](http://localhost:5173/?view=work-orders)。端口分别为：前端5173、网关8080、Java业务8082、Agent8000。端口冲突时先处理冲突，不要终止不属于本项目的进程。

| 角色 | 用户名 | 密码 | 演示能力 |
| --- | --- | --- | --- |
| 操作员 | operator | operator123 | 接单、处理、提交验收 |
| 主管 | supervisor | supervisor123 | 新建、审批、验收、退回、取消 |
| 管理员 | admin | admin123 | 同时具有管理角色 |

默认运行 `AGENT_MODE=demo`，数据与推理结果用于可复现演示。要验证真实模型，可配置原有模型参数并显式加 `-Live`；这会使用供应商 API。两种模式都走相同的 Java 工单执行边界。

## 演示路线

1. 主管登录，手工新建 LINE-02 / DEV-L02-LASER 工单。
2. 操作员登录，领取、开始处理、填写处理结果、提交验收。
3. 主管登录，验收通过，查看按状态版本记录的处理历史。
4. 发起生产异常诊断，查看证据和方案，主管批准后进入维修工单列表。
5. 对比诊断运行 ID 与 Java 工单的 runId，确认 Java 独立读回验证成功。

## 完整 Docker 环境

保留现有 `.env`，补充或确认 `CORE_SHARED_SECRET`；`JWT_SECRET` 和 `GATEWAY_SHARED_SECRET` 仍与现有服务一致。新 Compose 会把工单后端明确设置成 Java，不依赖 Python 默认配置。

```powershell
docker compose config --quiet
docker compose up -d --build
```

浏览器打开 [完整工作台](http://localhost:3000/?view=work-orders)。Java业务核心仅在 Compose 网络中暴露8082，通过网关提供浏览器接口。完整环境使用原有 MySQL、Redis/Celery、Milvus、Neo4j、MCP 与 A2A 服务。

三个MCP服务当前仅在容器网络暴露，并对整个HTTP协议入口要求同一MCP_SERVICE_TOKEN；Compose示例提供一致的本地演示凭据。网关开启共享Redis接纳，Java共享MySQL开启执行fencing；本地四进程演示保持无Redis模式与分库兼容。语义模型、参数与复现入口见[最新优化交付](REDIS_AI_OPTIMIZATION_RESULTS.md)。

已有数据库会新增独立 `mes_*` 表，不删除 Python 表、不迁移旧工单。旧版本 Python 工单不会自动出现在新版 Java 列表。数据库版本迁移由 Flyway 管理；正式部署前应备份并验证迁移。

## 验证命令

```powershell
# Java21；业务核心测试
mvn -f mes-core/pom.xml verify

# 原有网关与新增代理测试
mvn -f mes-gateway/pom.xml test

# Python 回归
.\.venv\Scripts\python.exe -m pytest agent-service/tests -q

# 前端（在 frontend 目录）
npm test
npm run build
```

真实 HTTP 验收脚本会构建隔离数据目录，启动两个 Java JAR 与 Python 服务，在随机本机端口上验证并发、进程强制终止、消息恢复与诊断审批。脚本不调用真实模型，结束后停止所创建进程。

```powershell
mvn -f mes-core/pom.xml -DskipTests package
mvn -f mes-gateway/pom.xml -DskipTests package
.\.venv\Scripts\python.exe scripts/verify_local_stack.py --java 'C:\Program Files\Java\jdk-21\bin\java.exe'
```

MySQL 专项脚本的参数见 `python scripts/verify_mysql.py --help`。需要本机已有的 MySQL Server 程序文件；脚本初始化独立临时 datadir，使用随机端口，不连接已有数据库服务。报告和日志保存在 `.test-tmp/`。
