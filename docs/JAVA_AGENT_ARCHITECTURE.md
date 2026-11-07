# FactoryPilot：Java 生产异常工单与 Agent 协同系统

项目面向校招开发岗位，目标是用可运行的业务链路展示 Java 后端设计与 Agent 集成能力。业务数据为合成数据，模型默认使用确定性演示模式。本文记录新 Java 业务核心；旧 Word 手册描述的是改造前版本。

## 业务边界与服务职责

用户可以手工创建维修工单，也可以先发起异常诊断，经过主管审批，由 Agent 申请创建工单。工单创建后，由操作员接单、开始处理、提交验收，主管验收或退回。人工工单路径不依赖模型和 Agent 在线。

```mermaid
flowchart LR
  UI[React 工单与诊断工作台] --> GW[Java WebFlux 网关]
  GW --> CORE[Java 21 工单业务核心]
  GW --> AGENT[Python Agent 运行时]
  AGENT --> MCP[受控 Action MCP]
  MCP --> CORE
  CORE --> DB[(MySQL / 本地 H2)]
  CORE -->|Outbox 至少一次投递| INBOX[Agent Inbox 与时间线]
```

| 模块 | 职责 | 数据所有权 |
| --- | --- | --- |
| mes-gateway | 登录、Cookie/JWT、路由白名单、SSE 代理 | 演示账号；不直接修改工单 |
| mes-core | 工单、状态机、并发控制、请求幂等、工单审计、Outbox | `mes_*` 业务表；Flyway 管理 |
| agent-service | 检索、统计、根因分析、建议、审批断点、模型评测 | 诊断运行、证据、checkpoint、事件 Inbox |
| action-mcp | 参数白名单和服务端审批复核，调用 Java 工单接口 | Java 模式下不再写 Python 工单表 |

Java 模式的配置为 `WORK_ORDER_BACKEND=java`。旧本地兼容模式仍可使用 `local`。Java 失败时不会切回 Python 写工单，避免形成两个事实来源。旧数据不会自动迁移到 Java 工单列表；迁移需明确映射状态与审计来源，不能简单复制表。

当前改造将**维修工单**的事实来源迁入 Java。原有设备/批次合成数据和抽检周期调整仍由 Python MES 模拟器负责，项目没有声称已经迁移完整 MES。

## 工单状态机

| 操作 | 前置状态 | 结果状态 | 权限 |
| --- | --- | --- | --- |
| CREATE | 无 | CREATED | 主管/管理员，或通过审批复核的 Agent |
| CLAIM | CREATED | ASSIGNED | 已登录用户，接单人为当前身份 |
| START | ASSIGNED | IN_PROGRESS | 当前接单人 |
| SUBMIT | IN_PROGRESS | PENDING_VERIFICATION | 当前接单人 |
| VERIFY | PENDING_VERIFICATION | CLOSED | 主管/管理员 |
| REJECT | PENDING_VERIFICATION | IN_PROGRESS | 主管/管理员 |
| CANCEL | CREATED / ASSIGNED | CANCELLED | 主管/管理员 |

客户端提交操作和看到的 `version`，不能直接提交目标状态或任意接单人。更新使用 `WHERE id=? AND version=? AND status=?` 条件，只允许一个竞争者成功。影响行数为 0 时返回409，由前端刷新后让用户重新确认。

## 事务与请求幂等

创建和状态流转均要求 `Idempotency-Key`。作用域包含操作、身份，流转还包含工单 ID。请求内容计算指纹，相同键但不同内容返回409。

一个数据库事务包含：幂等键占位、业务更新、状态审计、Outbox 插入、原始响应快照落库。任一步失败都会回滚；成功重放返回原始快照，即使工单后来已进入新状态，也不改变原请求的结果。

这解决“提交已成功但响应丢失”的重试问题。前端按用户保留未确认命令的键与内容，发生网络故障时沿用同一键；业务冲突则刷新并重新确认。新业务意图必须使用新键。

Agent 创建使用稳定的运行/设备标识，并受数据库唯一约束保护。内部接口还会通过 Agent 服务读取持久化审批，不接受模型提供的 `approved=true` 作为授权依据。

## Outbox、Inbox 与恢复

Java 将业务事件与工单变化一起提交，再由定时投递器向 Python 发送。发送期间不持有工单事务，也不依赖进程内队列保留任务。

- 投递器使用数据库条件更新领取任务，记录随机 lease owner 与过期时间，适用于多实例竞争。
- 确认和失败回写均检查 owner，旧执行者无法覆盖新租约的状态。
- 网络失败按退避时间重试；超过上限转 DEAD，主管可通过接口重新投递。
- Python Inbox 以 eventId 去重，并在同一事务内写入诊断时间线。重复事件返回成功；同 ID 不同内容返回409。
- 同一工单按版本顺序投递，前序事件未确认时后续版本等待；DEAD 事件需处理或重放后才能继续。
- 已发送但尚未确认时进程退出，事件可能重复投递。因此语义是**至少一次投递＋消费幂等**，并非跨系统全局 exactly-once。

不同工单的事件没有全局顺序。事件携带工单版本，当前时间线用作事实记录，不把事件当作工单状态更新命令；Java 查询仍是当前工单状态的权威来源。

## 接口与错误语义

| 方法 | 网关路径 | 说明 |
| --- | --- | --- |
| GET / POST | `/api/work-orders` | 分页查询 / 人工创建 |
| GET | `/api/work-orders/cursor` | 深读取使用游标，返回items/nextCursor/hasMore |
| GET | `/api/work-orders/{id}` | 工单详情 |
| GET | `/api/work-orders/{id}/history` | 按版本排列的分页审计，返回items/total/page/size |
| POST | `/api/work-orders/{id}/transitions` | 提交操作、version、comment |
| GET | `/api/outbox` | 主管查询投递状态 |
| POST | `/api/outbox/{id}/retry` | 重新投递 DEAD 事件 |

401 表示身份失效，403 表示权限不足，409 表示状态/版本/幂等冲突，503 表示依赖暂不可用。503 或连接中断后保留原幂等键重试。内部接口不由浏览器网关代理。

Java 业务核心独立验证 JWT 签名、issuer 和 roles。网关只转发已验证的用户令牌，不向浏览器暴露内部共享密钥。内部工单接口使用独立共享密钥，生产部署应使用私有网络、TLS、独立服务身份和密钥轮换。

## 部署与当前边界

新核心使用 Java21、Spring Boot、JDBC、Flyway 和关系型数据库。WebFlux网关保留Java8兼容源码和Spring Boot2.7基线，两个Java容器统一使用Java21运行；认证计算在有界专用线程执行，主业务不运行在网关的事件线程中。依赖版本升级和漏洞扫描是正式部署前的独立工作。

Docker Compose 使用同一 MySQL 实例和数据库的独立 `mes_*` 表，保留旧数据兼容；这不是数据库权限级隔离。Flyway 以 baseline version0 接入已有非空数据库，V1 仍会执行。实际企业环境应拆分 schema/账号和备份恢复策略。

Celery诊断调度继续保留。运行创建或审批CAS与任务意图同事务落库，由独立发布器重试发送并对账恢复；执行采用可续期SQL租约和generation，忙租约不再假成功。事件、审计、本地工具及checkpoint写入会复核执行归属。已验证Broker中断与实际worker强杀恢复，详细边界见[故障恢复记录](OPTIMIZATION_RECOVERY.md)。语义是至少一次派发与业务幂等，不是跨所有外部工具的全局exactly-once。

后续已加入用户创建身份、Redis跨网关共享限流、SQL接纳额度与创建幂等；远程MCP及共享MySQL Java资源在事务内复核执行代际与批准参数。证据不足进入needs_evidence，不生成写计划。具体部署配置与实测见[Redis/Agent最新交付](REDIS_AI_OPTIMIZATION_RESULTS.md)。

演示账号、单工厂共享视图、合成设备 ID、SQLite checkpoint、多主机 Agent checkpoint 存储、保留期与幂等表清理、生产容量压测和真实工厂验收仍有后续建设空间。该版本是可验证的工程作品，不是已经通过企业生产验收的完整 MES 产品。
