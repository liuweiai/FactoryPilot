# FactoryPilot · MES 生产异常诊断与处置 Agent

[![持续集成](https://github.com/liuweiai/FactoryPilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/liuweiai/FactoryPilot/actions/workflows/ci.yml)
[三分钟演示](docs/FACTORYPILOT_UPGRADE.md#三分钟演示) · [快速启动](#轻量本地开发模式) · [架构与源码](#架构与源码) · [评测结果](#评测结果)

**当产线良率从 98% 降到 91%，该先查什么，谁能批准处置，维修后如何确认恢复？**

FactoryPilot 是面向制造执行系统（MES）的 AI 全栈应用。LangGraph Agent 关联批次、告警、维修记录和作业规范（SOP），生成带引用的根因假设。主管在 React 工作台核对参数并批准后，系统才调用 Java 工单服务，随后跟踪维修与质检结果。

![诊断工作台展示良率变化、根因假设、证据引用和待审批操作](docs/verification/decision-v2/pending.png)

> 项目使用合成 MES 数据。默认本地演示采用确定性规则和 BM25，无需模型密钥。可选接入大模型、向量检索和独立 MCP 服务。

## 一次异常如何处理

以 **2 号线激光打码设备** 为例。下面的读数、告警和恢复阈值均来自演示场景。

| 阶段 | 工作台展示什么 | 系统如何判断 |
| --- | --- | --- |
| 分析异常 | 稳定期良率 98.12%，异常期 91.44%，下降 **6.68 个百分点** | 程序按连续批次划分窗口，计算良率变化并比对同期告警。 |
| 核对证据 | 点击 `STAT-WINDOW-1` 和 `ALARM-1001` 查看[统计依据与告警原文](docs/verification/decision-v2/citation.png) | 光路能量衰减与良率下降时间重合。保护镜片污染是待现场确认的假设。 |
| 审批处置 | 主管核对 P1 维修工单、目标设备及 10 分钟抽检周期 | 批准后分步执行并独立回读。若写入超时，停止后续写入并核查已有回执。 |
| 验证效果 | 工单验收后，继续观察[后续质检趋势](docs/verification/decision-v2/recovery-chart.png) | 连续 3 批良率 ≥ 97% 且无关键缺陷才提示人工复核。系统不会自动放行。 |

| 主管核对写入参数 | 维修验收后跟踪质量 |
| --- | --- |
| [![审批范围、工单与抽检参数](docs/verification/decision-v2/approval.png)](docs/verification/decision-v2/approval.png) | [![维修验收后的逐批质检记录](docs/verification/decision-v2/quality.png)](docs/verification/decision-v2/quality.png) |

## Agent 应用开发

- **[LangGraph 编排](agent-service/src/factorypilot/graph.py)**　查询只读取指定数据源。诊断可并行调取四类证据，缺少告警或规范时最多追加一轮[受限补查](agent-service/src/factorypilot/planner.py)。
- **[RAG 检索](agent-service/src/factorypilot/retrieval.py)**　支持 BGE 与中文 BM25 双路召回、RRF 融合和重排。保留章节与版本，可配置 [Milvus 故障降级](agent-service/src/factorypilot/milvus_knowledge.py)。
- **[结构化推理](agent-service/src/factorypilot/analysis_engine.py)**　程序先计算[批次趋势、参数相关性和告警时间重合](agent-service/src/factorypilot/production_analytics.py)。启用大模型后，用 Pydantic 约束假设、置信度和证据编号。
- **[提案复核](agent-service/src/factorypilot/critic.py)**　逐项校验引用来源、告警时间和 SOP 适用范围。在 12 个构造反例中，错误进入审批的方案从 11 个降至 0 个。
- **[人工审批与工具授权](agent-service/src/factorypilot/execution_authorization.py)**　用 `interrupt` 和 checkpoint 暂停、恢复流程。审批绑定 `plan_hash`，[MCP 写工具](agent-service/src/factorypilot/mcp_servers/action_server.py)再核对权限、设备和参数。

## AI 全栈开发

- **[实时诊断工作台](frontend/src/runEvents.ts)**　React + TypeScript 通过 SSE 接收进度，刷新任务详情成功后再保存事件游标。断线重连时可补收遗漏事件。
- **[可视化与交互](frontend/src/Workspace.tsx)**　ECharts 展示[批次良率趋势](frontend/src/YieldChart.tsx)，支持从根因跳转到证据、按任务查看工具审计，以及[手机端审批](docs/verification/decision-v2/mobile-approval.png)。
- **[跨服务工单](mes-core/src/main/java/com/factorypilot/core/WorkOrderService.java)**　Spring Boot 工单服务通过 [Outbox](mes-core/src/main/java/com/factorypilot/core/OutboxService.java) 回传验收和质检事件。Python 按批次序号[去重并判断良率是否恢复](agent-service/src/factorypilot/recovery.py)。
- **[异步任务恢复](agent-service/src/factorypilot/durable_tasks.py)**　业务状态与任务投递意图在同一事务中保存。Celery + Redis 调度任务，SQL 租约、心跳和执行代际校验阻止失效 Worker 写入。

## 架构与源码

下图展示 Docker Compose 部署下的主要调用关系。轻量模式使用进程内工具和本地任务队列。

```mermaid
flowchart TD
    UI["React · TypeScript · ECharts"] <-->|"HTTP / SSE"| GW["Spring WebFlux 网关 · JWT / RBAC"]
    GW --> API["FastAPI · 诊断与审批接口"]
    GW --> CORE["Spring Boot · 工单与质检"]
    API --> Q["Redis / Celery"]
    Q --> FLOW["Worker · LangGraph"]
    FLOW --> READ["MES MCP · 生产、告警、维修"]
    FLOW --> KB["Knowledge MCP · SOP 检索"]
    KB --> VEC["Milvus / BM25"]
    FLOW -->|"审批通过后"| ACT["Action MCP · 参数复核"]
    ACT --> CORE
    CORE -->|"Outbox 事件"| API
    API --> DB[("MySQL · 任务、事件、审计")]
    FLOW --> DB
```

[前端控制台](frontend/src) · [网关](mes-gateway) · [Agent 服务](agent-service/src/factorypilot) · [MCP 服务](agent-service/src/factorypilot/mcp_servers) · [工单服务](mes-core) · [部署配置](docker-compose.yml)

## 评测结果

| 验证范围 | 结果 | 测试条件 |
| --- | --- | --- |
| [离线回归](evals/report.md) | **200/200 通过** | 80 项基础回归、8 项边界检查、112 项决策与恢复专项。未调用外部模型。 |
| [处置提案对照](evals/report.md#新增决策与恢复专项) | **误放行 11/12 → 0/12** | 同一组 12 个不应生成方案的构造反例，对比原规则与证据复核。仅统计待审批提案。 |
| [检索对照](docs/FACTORYPILOT_UPGRADE.md#检索实验) | **Recall@4 均为 1.00** | 30 份合成文档、10 个有答案的问题。BM25 与混合重排召回率相同，BM25 的首条相关结果排名更高。 |
| [Java 与 Agent 联调](docs/verification/decision-v2/java-acceptance.json) | **15/15 通过** | 使用 H2 和 SQLite 验证并发领单、审批、写入回读及质检事件投递。 |
| [任务故障恢复](docs/verification/decision-v2/task-recovery.json) | **5/5 通过** | 模拟 Broker 中断、Worker 强停和租约过期，恢复后仅创建 1 张工单。 |

200 项检查包含函数断言与工作流测试，不能据此推算线上诊断准确率或工厂提效比例。[逐项结果](evals/report.json) · [评测中心截图](docs/verification/decision-v2/evaluation.png) · [更多验证记录](docs/FACTORYPILOT_UPGRADE.md#验证记录与边界)

## 轻量本地开发模式

**只看交互**　下载仓库，用浏览器打开 [离线演示目录](docs/verification/decision-v2/figma/README.md)下的 `index.html`。可切换桌面和手机视图，审批页仅预览参数。

**运行完整业务流程**　在 Windows PowerShell 中准备 Python 3.11+、JDK 21、Maven、Node.js 20+ 和 npm。从仓库根目录执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".\agent-service[dev]"
.\scripts\run-local.ps1 -FreshDemo
```

脚本构建并启动控制台、网关、Agent 和 Java 工单服务。每次 `-FreshDemo` 都会单独创建 SQLite 和 H2 数据库。按 Ctrl+C 停止服务。[启动参数与端口](docs/JAVA_AGENT_QUICKSTART.md)

1. 打开[本地控制台](http://localhost:5173/?view=console)，用演示主管 `supervisor` / `supervisor123` 登录。
2. 选“查维修记录”并点“只读查询”。查看执行流程，确认只调用了维修查询工具。
3. 点“新建诊断”，选“2 号线处置示例”并点“启动诊断”。核对证据后进入审批，批准模拟执行。
4. 在独立浏览器会话中用维修员 `operator` / `operator123` 领单并提交验收。主管验收后可[模拟六批质检](docs/FACTORYPILOT_UPGRADE.md#维修验收后如何验证)。

<details>
<summary><strong>Docker Compose 部署与可选模型</strong></summary>

在仓库根目录复制配置模板，保留已有的 `.env`。首次启动前请替换模板中的密码、共享密钥与令牌。演示账号和示例配置只用于隔离环境。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# 编辑 .env 后启动
docker compose up -d --build
docker compose ps
```

打开 [Docker 控制台](http://localhost:3000)。可检查[网关健康状态](http://localhost:8080/actuator/health)和 [Agent 接口文档](http://localhost:8001/docs)。用 `docker compose stop` 停止服务并保留数据。

| 组件 | 配置与行为 |
| --- | --- |
| 数据与调度 | Compose 使用 MySQL、Redis 和 Celery。SQL 持久化业务状态，Redis 提供消息传递和事件通知。 |
| 工具与上下文 | 三个 MCP 服务分别负责业务查询、规范检索和写入。Compose 还启用 Neo4j 故障图谱和通过 A2A 调用的厂商专家 Agent。 |
| 向量检索 | 默认 `hash_demo` 仅演示向量流程。使用本地 BGE 时，配置 `INSTALL_SEMANTIC=true`、`EMBEDDING_BACKEND=sentence_transformers` 和 `EMBEDDING_MODEL_DIR`，重建 `knowledge-mcp`。 |
| 模型推理 | 设置 `AGENT_MODE=llm`、`OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL` 后重建 `agent-service` 和 `agent-worker`。外部模型调用可能产生费用。 |

本地脚本接入模型时先安装 `agent-service[llm]`，再用 `-Live` 启动。模型超时且 `LLM_FAIL_OPEN=true` 时，规则降级结果仅供人工参考，不进入审批。模拟质检录入仅在本地 `-FreshDemo` 且未启用 `-Live` 时开放。

[环境变量模板](.env.example) · [知识导入与检索实验](docs/FACTORYPILOT_UPGRADE.md#检索实验) · [MySQL 与 MCP 联调记录](docs/verification/decision-v2/mysql-mcp.json)

</details>

<details>
<summary><strong>API 与权限</strong></summary>

| 路由 | 用途 | 权限与约束 |
| --- | --- | --- |
| `POST /api/auth/login` | 登录并设置 HttpOnly Cookie | 公开 |
| `POST /api/runs` | 创建任务 | 登录后，支持 `Idempotency-Key` |
| `GET /api/runs/{id}` | 查询证据、状态和报告 | 已登录 |
| `GET /api/runs/{id}/events` | SSE 进度订阅 | 支持 `Last-Event-ID` 续传 |
| `POST /api/runs/{id}/approval` | 批准或拒绝 | 主管或管理员，批准时必须提交当前 `plan_hash` |
| `GET /api/audit-logs` | 查看工具调用记录 | 主管或管理员 |
| `POST /api/work-orders/{id}/demo-inspections` | 录入模拟质检 | 主管或管理员，仅限演示开关启用且工单已验收 |

[网关授权](mes-gateway/src/main/java/com/factorypilot/gateway/config/SecurityConfig.java) · [前端请求封装](frontend/src/api.ts) · [Agent API](agent-service/src/factorypilot/main.py)

</details>

<details>
<summary><strong>复现测试与故障演练</strong></summary>

在仓库根目录执行。浏览器验收需要 Node.js 22+ 和 Chrome 或 Edge，请先停止正在运行的本地服务。

```powershell
$py = '.\.venv\Scripts\python.exe'
$tmp = '.test-tmp\pytest-' + [guid]::NewGuid().ToString('N')
& $py -m pytest agent-service\tests -q --basetemp=$tmp
& $py evals\evaluate.py
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run build
mvn -B -f mes-gateway/pom.xml test
mvn -B -f mes-core/pom.xml verify
.\scripts\run-local.ps1 -CheckUI
```

[持续集成](.github/workflows/ci.yml) · [浏览器验收脚本](scripts/verify_console.mjs) · [故障注入](scripts/verify_task_recovery.py) · [Redis 与 SSE 验证](docs/verification/decision-v2/redis-runtime.json) · [专项复现命令](docs/FACTORYPILOT_UPGRADE.md#复现命令)

</details>
