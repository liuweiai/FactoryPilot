# FactoryPilot · MES 生产异常诊断与处置 Agent

产线人员可以查维修记录、分析良率下降，也可以申请创建工单。系统按问题选择数据源，给出能点开原文的根因假设。处置需要有对应的批次、告警和已审核规范。主管查看实际写入参数后批准，系统才调用 Java 工单服务，随后独立回读结果。

**本项目使用合成 MES 数据。** 常规演示使用本地规则和 BM25。外部模型、Milvus、独立 MCP 服务和 Celery 可按需启用。示例里的良率和处置阈值仅用于模拟。

[三分钟演示和验证记录](docs/FACTORYPILOT_UPGRADE.md) · [200 项回归报告](evals/report.md) · [审批界面](docs/verification/decision-v2/approval.png) · [验收后质检](docs/verification/decision-v2/quality.png) · [评测中心](docs/verification/decision-v2/evaluation.png)

![主管在诊断页核对良率变化、根因证据与待审批操作](docs/verification/decision-v2/pending.png)

无需启动服务即可[查看桌面和手机画稿](docs/verification/decision-v2/figma/README.md)。下载仓库后用浏览器打开同目录的 `index.html`，可离线演示从新建诊断到主管审批的流程。

```powershell
# 已安装 Python 依赖、Java 21、Maven 与 Node 20+，首次运行自动构建
.\scripts\run-local.ps1 -FreshDemo
```

打开 [本地控制台](http://localhost:5173/?view=console)，用演示主管登录。选择“查维修记录”，点击“只读查询”。查看结果后，点右上角“新建诊断”，选择“2 号线处置示例”并点击“启动诊断”。对比两次任务调用的数据源和审批要求。已有 Java 构建产物时可附加 `-SkipBuild`。每次 `-FreshDemo` 都新建一套隔离数据，之前的数据库会保留。

要演示维修后的效果验证，可用第二个浏览器会话登录维修员，领取、开始处理并提交验收。主管验收后从工单返回诊断页，即可[手动模拟六批质检](docs/FACTORYPILOT_UPGRADE.md#维修验收后如何验证)。即使良率达到 99%，只要出现关键缺陷，连续达标数仍会归零。

## 主要实现

- **按需取证**　明确查询只调用所需的读取工具。诊断并行查询生产质量、设备告警、维修记录和知识库。多线任务先确认范围，用户可分线发起独立只读诊断。
- **补证与复核**　LangGraph 在证据有缺口时最多追加一轮受限只读调用。程序计算连续批次良率、参数相关性与告警时间重合。模型输出需通过结构、引用、假设方向、设备型号和 SOP 校验。
- **知识检索**　支持中文 BM25 和本地 BGE 语义向量，按 RRF 融合后用标题与正文匹配重排。保留章节、版本和检索分数，支持 Markdown 分段导入、增量同步与词法降级。
- **可核对的审批**　React 通过 SSE 展示时间线和证据，审批界面列出每项参数与适用规范。LangGraph `interrupt` 暂停，审批绑定计划摘要，写工具复核权限、对象和参数。
- **分步执行和恢复**　工单与抽检分别保存回执，超时停止后续写入并回读。质量恢复依赖维修验收和后续质检事件。任务意图与业务状态同事务入库，SQL 租约和执行代际约束 Celery Worker。
- **可复现评测**　80 条基础回归、8 条边界验收与 112 项决策专项。控制台支持按组查看样本、预期、实测和失败项。另有真实 Java、MySQL、MCP、Redis 联调与故障演练记录。

![点击假设下方的证据编号，查看告警原文和来源](docs/verification/decision-v2/citation.png)

## 相关资料

- [当前版本的诊断、审批、质检、实测边界和演示](docs/FACTORYPILOT_UPGRADE.md)
- [Java 本地运行说明](docs/JAVA_AGENT_QUICKSTART.md) · [业务事务与架构](docs/JAVA_AGENT_ARCHITECTURE.md) · [Java 验证记录](docs/JAVA_AGENT_VERIFICATION.md)
- [早期优化记录](docs/OPTIMIZATION_RESULTS.md) · [Redis 和容量验证](docs/REDIS_AI_OPTIMIZATION_RESULTS.md)
- [并发与 JVM 测量](docs/OPTIMIZATION_CONCURRENCY.md) · [MySQL 执行计划与分页](docs/OPTIMIZATION_SQL.md) · [故障恢复](docs/OPTIMIZATION_RECOVERY.md)
- [校招面试材料](docs/CAMPUS_JAVA_INTERVIEW.md)

以下 Word 和早期项目手册保留当时的实现，最新工作流与评测口径以本文和当前代码为准。

- [项目梳理（Word）](docs/FactoryPilot项目梳理.docx)：36 页，从业务问题到代码实现的完整拆解，含分层架构、16 个节点的执行链路、关键技术专题、工程细节清单与已知限制。
- [面试手册（Word）](docs/FactoryPilot面试手册.docx)：58 页，103 道题覆盖 12 个模块，每题给出「一句话回答 / 展开要点 / 追问链 / 兜底话术」，附数字速记表与反问清单。
- [Word 项目说明与面试手册（旧版）](docs/FactoryPilot项目说明与面试手册.docx)：67 页正式排版版本。
- [详细项目说明](docs/PROJECT_GUIDE.md)：业务背景、技术架构、LangGraph 工作流、统计分析、MCP、RAG、安全、部署、评测、演示脚本与迭代边界。
- [面试问题与参考答案](docs/INTERVIEW_QA.md)：项目介绍模板，以及 100+ 个架构、Agent、数据分析、RAG、安全、评测和生产化追问题。

## 已实现能力

- LangGraph 并行证据收集、根因分析、风险计划、`interrupt` 审批、执行、验证和事故报告。
- LLM 前置确定性统计节点：计算最近 20 批次趋势、异常前后均值、工艺参数与缺陷率 Pearson 相关性、告警时间重合及连续三批恢复条件；统计结果作为 RCA 证据而非让模型直接猜测。
- SQLite 本地模式与 MySQL 8 生产化数据模式；所有查询参数化，Agent 没有任意 SQL 执行能力。
- 10 台设备、1000+ 告警、500 个批次、100+ 维修记录、30 份手册/SOP。
- Milvus 向量与 BM25 排名融合重排，结果包含文档、章节、版本和分数；故障时可配置降级到本地检索。
- `mes-mcp`、`knowledge-mcp`、`action-mcp` 三个真实 MCP v2 Streamable HTTP Server。
- MCP Client 超时、有限重试、结构化输出解析；所有工具调用写入审计日志。
- Spring Boot WebFlux 网关、JWT HttpOnly Cookie、RBAC；只有 `SUPERVISOR`/`ADMIN` 可审批。
- 网关向 Agent Service 注入共享密钥，生产模式禁止绕过网关直接访问业务 API。
- SQLite checkpoint 持久化；服务重启后可按同一 `thread_id` 恢复人工审批任务。
- Redis 提供 SSE 事件唤醒和 A2A 任务状态缓存；MySQL 仍是业务状态与事件的最终事实来源。
- Celery + Redis Broker 将诊断与审批恢复任务投递到独立 Worker，支持 late ack、Worker 丢失拒绝、有限重试和确定性任务 ID。
- Neo4j 保存“设备型号—部件—故障模式—症状—措施—SOP”故障路径，使用参数化只读 Cypher 为 RCA 增加多跳关系证据。
- 独立设备厂商专家 Agent 通过 A2A v0.3 Agent Card 和 JSON-RPC `message/send` 对外提供能力，内部 LangGraph 节点仍直接编排。
- React + TypeScript 操作台展示执行时间线、20 批趋势、统计证据、相关性、证据链、审批方案与报告。
- pytest、MCP 协议测试、Spring Security 集成测试、前端构建、200 项合成检查、可选真实模型和 LangSmith 在线评测入口。

## 架构与工作流

```text
React :3000
  └─ Spring Gateway :8080  JWT / RBAC / SSE proxy
       └─ FastAPI Agent :8000 ── Redis/Celery ── Agent Worker
            ├─ mes-mcp :8101 ─────────────────────┐
            ├─ knowledge-mcp :8102 ─ Milvus       │─ MySQL
            ├─ action-mcp :8103 ──────────────────┘
            ├─ Neo4j 故障知识图谱
            └─ A2A 厂商专家 Agent :8200
```

```mermaid
flowchart TD
    U[发起任务] --> T{核对产线、设备和意图}
    T -->|范围冲突或不明确| N[提示补充或分线只读查询]
    T -->|指定数据源查询| Q[按需读取] --> RO[只读报告]
    T -->|诊断或申请方案| F[并行取证]
    F --> M[生产和质量]
    F --> A[设备告警]
    F --> H[维修记录]
    F --> K[知识库]
    M --> S[汇总证据并计算批次窗口]
    A --> S
    H --> S
    K --> S
    S --> B[按缺口补查规范或告警，最多一轮]
    B --> G[可选 Neo4j 与 A2A 证据]
    G --> RCA[生成结构化根因假设]
    RCA --> C{复核引用、主因、统计和 SOP}
    C -->|只读| RO
    C -->|不满足| N
    C -->|符合处置条件| P[生成计划并持久化暂停]
    P --> I{主管核对参数及计划摘要}
    I -->|拒绝| X[终止且不写入]
    I -->|批准| O[创建维修单并记录回执]
    O -->|成功| J[修改抽检周期并记录回执]
    O -->|异常| V[回读工单、抽检和审计]
    J --> V
    V -->|未确认| L[保留回执并提示人工核查]
    V -->|写入已确认| W[等待维修验收及后续质检事件]
    W --> Y{连续三批良率达到 97% 且无关键缺陷}
    Y -->|是| Z[提示人工复核，保留抽检设置]
    Y -->|否| W
```

## 推荐启动：完整 Docker 环境

要求 Docker Desktop 已启动。首次拉取 MySQL、Milvus、MinIO 等镜像会花一些时间。

```powershell
Copy-Item .env.example .env
docker compose up -d --build
docker compose ps
```

打开 <http://localhost:3000>，使用演示账号登录：

| 用户名 | 密码 | 角色 |
| --- | --- | --- |
| `operator` | `operator123` | 发起诊断、查询、领取工单和提交维修结果 |
| `supervisor` | `supervisor123` | 发起诊断、批准或拒绝计划、验收维修工单 |
| `admin` | `admin123` | 管理员演示角色 |

常用地址：

- React：<http://localhost:3000>
- Gateway：<http://localhost:8080/actuator/health>
- Agent 健康检查：<http://localhost:8001/health>
- Swagger：<http://localhost:8001/docs>（生产模式下业务 API 仍需要网关密钥）
- MCP：`http://localhost:8101/mcp`、`8102/mcp`、`8103/mcp`
- Milvus：`localhost:19531`（避免占用本机已有的 `19530`）
- MySQL：`localhost:3307`（避免占用本机已有的 `3306`）
- Redis：`localhost:6380`（容器内 Broker 使用 `redis:6379`）
- Neo4j Browser：<http://localhost:7475>，Bolt：`localhost:7688`
- A2A Agent Card：<http://localhost:8200/.well-known/agent-card.json>

查看日志或停止服务：

```powershell
docker compose logs -f agent-service mes-gateway knowledge-mcp
docker compose stop
```

`stop` 不会删除 MySQL、Milvus 或 checkpoint 数据。只有明确需要清空演示数据时才使用 `docker compose down -v`。

## 轻量本地开发模式

本地模式使用H2工单库、SQLite诊断库、进程内安全工具和词法检索，不依赖MySQL/Milvus/MCP Server。需要Python3.11+、Node20+和Java21。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".\agent-service[dev]"
.\scripts\run-local.ps1 -JavaHome 'C:\Program Files\Java\jdk-21'
```

脚本启动前端、网关、Java工单服务和Agent四个进程。打开 <http://localhost:5173/?view=console>；Ctrl+C停止本次进程。使用独立的 `data/local-agent.db`、`data/local-checkpoints.db` 和 `data/mes-core.mv.db`。更多参数见[运行说明](docs/JAVA_AGENT_QUICKSTART.md)。

## 配置生产化组件

关键环境变量见 [.env.example](.env.example)：

| 配置 | 可选值/示例 | 用途 |
| --- | --- | --- |
| `DATA_BACKEND` | `sqlite` / `mysql` | 业务与审计数据 |
| `DATABASE_URL` | `mysql://...` | MySQL 连接 |
| `REDIS_ENABLED` | `true` | 事件唤醒和A2A状态缓存，执行归属使用SQL租约 |
| `TASK_QUEUE_BACKEND` | `local` / `celery` | 本地后台任务或 Celery Worker |
| `CELERY_BROKER_URL` | `redis://redis:6379/1` | 分布式任务 Broker |
| `KNOWLEDGE_BACKEND` | `lexical` / `milvus` | 知识检索后端 |
| `MILVUS_URI` | `http://milvus:19530` | Milvus 地址 |
| `NEO4J_ENABLED` | `true` | 启用故障知识图谱证据 |
| `NEO4J_URI` | `bolt://neo4j:7687` | 容器内 Neo4j 地址 |
| `TOOL_TRANSPORT` | `inprocess` / `mcp` | 编排器工具传输 |
| `A2A_ENABLED` | `true` | 启用独立厂商专家 Agent |
| `VENDOR_A2A_TOKEN` | 随机长字符串 | A2A Bearer 认证 |
| `REQUIRE_GATEWAY_AUTH` | `true` | 禁止直连业务 API |
| `GATEWAY_SHARED_SECRET` | 随机长字符串 | 网关和 Agent 间认证 |
| `JWT_SECRET` | 至少 32 字节 | JWT 签名密钥 |
| `LANGSMITH_TRACING` | `true` | 开启链路追踪 |
| `LANGSMITH_WORKSPACE_ID` | 工作区 UUID | 多工作区 Key 的目标工作区 |
| `LANGSMITH_ENDPOINT` | US/EU/AWS API 地址 | LangSmith 区域端点 |

Docker Compose 默认使用 `mysql + redis/celery + milvus + neo4j + mcp + a2a + gateway auth` 完整组合。部署前必须替换 `.env` 中的共享密钥、JWT 密钥、Neo4j 密码和 A2A Token。

## API 与权限

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/auth/login` | 公开 | 登录并写入 HttpOnly Cookie |
| `GET` | `/api/auth/me` | 已登录 | 当前身份与角色 |
| `POST` | `/api/runs` | 已登录 | 创建诊断任务 |
| `GET` | `/api/runs/{id}` | 已登录 | 状态、证据、审批与报告 |
| `GET` | `/api/runs/{id}/events` | 已登录 | SSE 执行时间线 |
| `POST` | `/api/runs/{id}/approval` | 主管/管理员 | 批准必须提交当前版本的 `plan_hash`，拒绝可不传。审批后恢复 checkpoint |
| `POST` | `/api/work-orders/{id}/demo-inspections` | 主管/管理员 | 默认关闭。仅隔离演示支持，给已验收的 Agent 工单录入下一批模拟读数 |

审批人由网关根据 JWT 身份写入，客户端提交的 `approver` 不会被信任。`action-mcp` 还会再次读取服务端审批记录，并校验设备、产线、枚举、参数范围和单次执行上限。

## 测试与评测

```powershell
.\.venv\Scripts\python.exe -m pytest agent-service\tests -q
.\.venv\Scripts\python.exe evals\evaluate.py
cd frontend
npm test
npm run build
cd ..\mes-gateway
mvn test
cd ..\mes-core
mvn verify
```

[离线回归报告](evals/report.md)包含 200 项独立检查。专项中的 20 项运行本地 LangGraph，其他专项为函数级断言。25 条单标签检索题使用 Hit@4，引用 ID 校验只检查能否定位来源。另有[本地 BGE 与 BM25 对照实验](docs/verification/decision-v2/retrieval.json)，独立计算多标签 Recall@4、MRR@4 和无关问题拒答情况。

```powershell
# 在项目根目录执行。默认使用隔离数据库和本地规则
.\.venv\Scripts\python.exe evals\profile_benchmark.py --output .test-tmp\profiles-offline.json
# 可选，需要本地模型目录
.\.venv\Scripts\python.exe evals\retrieval_benchmark.py --model-path <本地模型目录> --output .test-tmp\retrieval.json
```

`profile_benchmark.py` 按 10 个场景分别核对读取工具、待审批动作和实际调用。只有指定 `--live` 才发送合成样本至配置的外部模型，可能产生费用。指定 `--with-milvus` 会向配置的 Milvus 写入独立测试集合，集合名记录在输出中。脚本单独统计工具选择模型与根因模型的调用，未知成本保留为空。此前的 [在线模型记录](evals/profile_report.json) 和 [LangSmith 记录](evals/langsmith_report.json) 仅供追溯。

LangSmith 在线数据集与回归实验：

```powershell
$env:LANGSMITH_API_KEY = "你的 Key"
$env:LANGSMITH_PROJECT = "factorypilot"
# 多工作区账号按控制台 Settings > General 补充：
# $env:LANGSMITH_WORKSPACE_ID = "你的 Workspace ID"
.\.venv\Scripts\python.exe evals\langsmith_eval.py
```

脚本会把 55 条无副作用的意图/检索样本同步到 `factorypilot-regression-v1`，并运行意图准确率、`Recall@4` 和引用完整性评测；需要隔离数据库和故障注入的 25 条安全场景由本地 `evals/evaluate.py` 运行。没有 Key 时仍可使用完整离线评测。

## 可选真实 LLM

默认 `AGENT_MODE=demo`，无需模型 Key 也能演示完整闭环。需要真实模型时：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".\agent-service[llm]"
$env:AGENT_MODE = "llm"
$env:OPENAI_API_KEY = "..."
$env:OPENAI_BASE_URL = "https://api.deepseek.com"
$env:OPENAI_MODEL = "deepseek-v4-flash"
```

Docker 模式在根目录 `.env` 中使用相同变量，然后重建 Agent：

```powershell
docker compose up -d --build --force-recreate agent-service
```

`OPENAI_*` 是 OpenAI 兼容协议配置名，可用于 DeepSeek；Key 只保存在 `.env`，不要提交到 Git。

默认 `LLM_FAIL_OPEN=true`。当模型服务超时或网络不可达时，RCA 节点会降级到确定性证据规则，并在时间线与假设元数据中标记 `degraded=true`，降级结果仅供人工参考，不进入处置审批。Docker 需要代理时可在 `.env` 配置 `HTTP_PROXY/HTTPS_PROXY`，并保留模板中的内部服务 `NO_PROXY` 列表。

OpenAI 官方模型示例：

```powershell
$env:OPENAI_BASE_URL = "https://api.openai.com/v1"
$env:OPENAI_MODEL = "gpt-4.1-mini"
```

结构化 RCA 输出只能引用已收集的 evidence id。建议开启 LangSmith tracing 后对模型、Prompt 和检索版本分别建立回归实验。

## 安全边界

1. MES MCP 只暴露固定只读方法，服务端持有参数化 SQL。
2. LangGraph 在所有写副作用之前持久化暂停。
3. 网关 RBAC 和 action MCP 审批复核形成双层授权。
4. 当前方案只允许创建对应设备的 P1 模拟维修单，并将指定产线的抽检周期设为 10 分钟。质检达标后仍需人工复核。
5. 工具调用记录 actor、参数、结果、耗时；事件使用幂等键防止恢复时重复写入。
6. MCP 网络调用有超时、有限重试和最大工作流循环限制；Milvus 可按配置安全降级。
7. A2A Client 先发现并校验 Agent Card，只接受同主机 HTTP(S) JSON-RPC endpoint；调用结果和耗时进入统一审计。
8. Worker 写入受 SQL 租约、心跳及执行代际约束，Redis 通知失效时可从持久事件恢复。

## 参考

- [LangGraph Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- [LangGraph Persistence](https://docs.langchain.com/oss/python/langgraph/persistence)
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [Milvus 文档](https://milvus.io/docs/)
- [LangSmith Evaluation](https://docs.langchain.com/langsmith/evaluation-quickstart)
- [Spring Security Reactive JWT](https://docs.spring.io/spring-security/reference/reactive/oauth2/resource-server/jwt.html)
