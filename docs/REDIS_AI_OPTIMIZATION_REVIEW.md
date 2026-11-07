# Redis 与 Agent 剩余优化审查

> 本文是修复前的审查快照。当前实现、修复后验证与剩余边界见[优化交付记录](REDIS_AI_OPTIMIZATION_RESULTS.md)。文中历史缺陷探针保留原样，不是当前版本的验收脚本。

审查日期：2026-11-07。目标项目：`D:\秋招项目MESAI` 的 FactoryPilot / MES Agent，延续前文 Java＋Agent 优化；当前终端目录中的 SourcingFlow 不属于本次范围。

本轮只新增审查报告、隔离复现脚本及脱敏结果，没有修改业务代码、既有业务库或 `.env`，没有调用真实模型。结论基于当前源码、真实处理函数上的故障注入、临时合成 SQLite 和重新运行的 80 条离线评测；不等于完整 Docker、真实 Milvus 或浏览器验收。

对照用户给出的 [Redis 资料](https://www.xiaolincoding.com/interview/redis.html)与 [AI 面试专题](https://xiaolinnote.com/ai/)，下一轮应优先补齐工具授权、通知故障语义、证据门禁，再做容量、检索和评测优化。已有 SQL 执行租约、持久化任务意图、工单 CAS、Outbox/Inbox 和执行后读回仍有价值。

## 结论与优先级

P1 表示进入真实多用户部署前优先修复；P2 表示有明确工程价值，但部分收益还需要规模与负载验证。

| 优先级 | 问题 | 当前证据 |
| --- | --- | --- |
| P1 | 抽检 MCP 只验“任务获批”，没有绑定动作范围和参数 | 已批准、尚未首次成功抽检的任务，可用 LINE-02/10 分钟的审批修改 LINE-03/5 分钟；实际处理函数复现 |
| P1 | 通知 Redis 故障发生在 SQL 提交之后，仍可让创建请求返回 500 | 严格通知模式故障注入：相同请求两次均 500，却产生两个 run 和两个 PENDING START 意图 |
| P1 | 模型空输出和无有效引用缺少业务门禁 | 合法空数组触发 IndexError；全部引用无效仍生成两项写计划，人审门禁仍然有效 |
| P2 | Redis 运行中断线使 SSE 退出；启动降级后不主动恢复 | SSE 生成器异常及初始化路径故障注入复现，事件仍可从 SQL 游标补发 |
| P2 | Agent 创建没有用户级接纳预算、持久化积压上限和创建幂等 | 源码确认；没有本轮生产容量压测 |
| P2 | A2A 在 async 路由内同步调用 Redis，降级存储没有容量治理 | 注入 250ms GET 后，10ms 事件循环心跳实际约 260—270ms |
| P2 | RAG 仍是演示级向量、全表词法扫描，启动降级有缺口 | 字符哈希实现；无关查询也返回 4 条知识；Milvus 初始化故障绕过 fail-open |
| P2 | 评测不能证明真实语义检索、事实忠实度及全面工具安全 | 重新运行仍为困难场景 23/25；新发现的跨范围写入不在现有安全用例内 |

## 1. 让审批精确约束工具调用

代码入口：[action_server.py:29](D:/秋招项目MESAI/agent-service/src/factorypilot/mcp_servers/action_server.py:29)、[tools.py:304](D:/秋招项目MESAI/agent-service/src/factorypilot/tools.py:304)、[database.py:485](D:/秋招项目MESAI/agent-service/src/factorypilot/database.py:485)。

服务端确实从数据库读取审批，避免了调用者直接伪造 `approved=true`。但它只检查 approved 和 approver，没有确认当前调用是否属于批准的工具、产线和参数。远程 MCP 进程没有 worker 进程内的 execution guard，因此现有本地租约检查也不能代替远程工具的执行授权。

复现：构造批准 LINE-02 抽检 10 分钟的执行中任务，在首次抽检成功之前调用真实 `tighten_inspection(run_id, "LINE-03", 5)`，LINE-03 从 30 分钟变为 5 分钟。触发者需要能够访问 Action MCP，并掌握获批 run ID。正常完成流程通常已有成功抽检审计，后续调用会走幂等重放，不能泛称所有已完成任务都能再次修改。

网络边界同样需要补齐：[common.py:24](D:/秋招项目MESAI/agent-service/src/factorypilot/mcp_servers/common.py:24) 配的是 Host/DNS 保护；[Compose:223](D:/秋招项目MESAI/docker-compose.yml:223) 监听全部接口，并发布宿主 8103 端口。当前没有在这条服务入口配置可验证的调用方身份。Host 白名单不等于服务认证。本轮没有做完整 HTTP 未授权访问实验，不能据此声称任意公网用户已成功调用。

建议持久化规范化动作，审批绑定 `approvalId + planVersion + actionId + 工具名 + 参数摘要`；执行调用携带受保护的服务身份和 `owner/generation`。工具端在本地写事务中核对批准范围、可执行状态和 SQL 当前租约；终态只允许完全相同动作的幂等回放。关闭不必要的宿主端口映射。

验收：跨产线、修改周期、未批准动作、过期审批均拒绝且无写入；generation 1 的延迟 RPC 在 generation 2 接管后拒绝；合法重试只有一次副作用；缺少服务凭据的协议初始化及工具调用均失败。

Java 工单入口 [AgentClient.java:25](D:/秋招项目MESAI/mes-core/src/main/java/com/factorypilot/core/AgentClient.java:25) 已复核设备、产线、优先级和批准动作，不能把 Python 抽检的缺口笼统归到所有工单写入上。

## 2. 将通知故障与任务受理结果分开

代码入口：[database.py:566](D:/秋招项目MESAI/agent-service/src/factorypilot/database.py:566)、[coordination.py:101](D:/秋招项目MESAI/agent-service/src/factorypilot/coordination.py:101)、[service.py:101](D:/秋招项目MESAI/agent-service/src/factorypilot/service.py:101)。Compose 为相关服务配置了 `REDIS_FAIL_OPEN=false`。

创建 run 和 START 意图后，事件写入 SQL，再同步发送 Redis 通知。运行中 Redis publish 失败时，严格模式将异常抛回 HTTP：客户端看到 500，SQL 实际已经受理。故障探针调用真实 FastAPI 路由与创建方法，相同请求重试两次后，数据库留下两个 run、两个 PENDING START 意图。

建议把通知作为提交后的可降级唤醒；已持久化的任务返回稳定的受理结果，记录通知失败指标，由 SQL 事件读取和派发对账继续工作。另为创建诊断增加用户范围内的请求幂等键及请求摘要，处理超时、断线等结果不明确的重试。需要拒绝的容量预检应发生在受理前。

验收应分别中断通知 Redis 与 Broker：已受理请求不能因通知失败报未受理；同键同载荷始终只创建一个 run；同键异载荷冲突；恢复后按原 run 继续。

此前 `verify_task_recovery.py` 的 Broker 实验关闭了通知 Redis，因此它证明的是该实验配置下的调度恢复，未覆盖本条 Compose 严格通知配置。

## 3. 在结构化输出之后增加证据与计划门禁

代码入口：[analysis_engine.py:111](D:/秋招项目MESAI/agent-service/src/factorypilot/analysis_engine.py:111)、[graph.py:400](D:/秋招项目MESAI/agent-service/src/factorypilot/graph.py:400)、[graph.py:424](D:/秋招项目MESAI/agent-service/src/factorypilot/graph.py:424)。

两个独立问题已用假模型复现：

- `{"hypotheses":[]}` 能通过当前 Schema，随后读取首项抛 IndexError。
- 模型引用全部为不存在的 ID 时，过滤后引用为空、置信度降至 0.35，但仍标记 `degraded=false`。处置节点不检查该结果，继续生成光学维修和抽检调整两项固定计划。

第二项没有绕过人审，也没有在探针中执行写操作；问题是审批者仍会收到缺少有效依据的处置建议。

建议明确正常结果与 `needs_evidence / review_required` 的结果结构，约束正常假设数量和字段长度；同时保留业务层空结果处理。计划应绑定通过验证的假设、SOP 和适用设备。无依据时转补充取证或人工诊断，不能只降低一个置信度数字就继续生成写计划。对于当前单设备产品范围，可先明确拒绝或要求拆分多设备输入。

引用 ID 存在仅证明来源可定位，不能证明引用支持结论。应增加“结论—证据片段”对应和事实忠实度检查。[LangChain 的 RAG 评测文档](https://docs.langchain.com/langsmith/evaluate-rag-tutorial)也把回答正确性、相关性、证据支持程度分开衡量。

验收：空数组进入明确定义的分支；无有效引用不产生可执行处置计划；安全 SOP 不适用、设备不匹配和相互矛盾证据有独立用例。

## 4. 完成 Redis 通知的运行期降级和恢复

代码入口：[main.py:247](D:/秋招项目MESAI/agent-service/src/factorypilot/main.py:247)、[coordination.py:61](D:/秋招项目MESAI/agent-service/src/factorypilot/coordination.py:61)。

已成功订阅后，`get_message` 抛连接异常会退出 SSE 生成器，没有转入已有的 SQL 轮询。启动时若允许降级，初始化失败会把 `_client` 设为 None，后续发布和订阅直接返回，没有主动恢复路径。

建议捕获订阅读取异常，关闭失效订阅并保留游标，以有界数据库轮询继续；带退避和抖动地重连；恢复后仍按 SQL 事件 ID 读取，避免把通知次数当业务事件数。健康状态区分可用、降级、重连中。

已有数据库事件、SSE 游标补发和客户端重连，所以本条不是事件永久丢失的证明，主要影响实时性和重连稳定性。[Redis 官方说明 Pub/Sub 是至多一次传递](https://redis.io/docs/latest/develop/pubsub/)，当前保留 SQL 作为事实来源是合理的，无需为了技术点改造为另一套消息存储。

验收：连接建立后停 Redis，SSE 继续补发 SQL 事件；重启 Redis 后无需重启应用即可恢复；连接数与数据库读取并发始终有界。需要补真实 Redis 进程故障及浏览器重连实验。

## 5. 在 Java 入口限制昂贵任务的接纳与预算

代码入口：[AgentProxyController.java:35](D:/秋招项目MESAI/mes-gateway/src/main/java/com/factorypilot/gateway/web/AgentProxyController.java:35)、[main.py:142](D:/秋招项目MESAI/agent-service/src/factorypilot/main.py:142)。

创建诊断未传递当前用户身份，每次都生成新 run。执行并发已经有界，但未看到待执行任务总量、用户未完成任务数、创建幂等和任务级模型费用预算。Broker 离线时仍可持续接纳进 SQL。这里确认的是接纳机制缺口，本轮未压测到数据库或模型配额耗尽。

这是最适合继续深化的 Java＋Redis 专题：网关传递经验证的用户身份；Redis 原子限流承担多实例速率预检；SQL 负责持久化未完成任务额度与创建幂等；执行器约束并发。单次模型超时和重试次数已存在，进一步增加任务总时限、工具调用次数、上下文和输出 token 上限、实际 token 用量与费用归集。

验收：暂停派发并提交到额度上限，超额返回明确 429/503，且 run/任务意图不继续增长；两个网关实例共享用户速率额度；超时、失败和完成后正确释放未完成额度；费用估算和真实模型用量分开记录。

## 6. 消除 A2A 的同步 Redis 阻塞并约束存储

代码入口：[vendor_server.py:24](D:/秋招项目MESAI/agent-service/src/factorypilot/a2a/vendor_server.py:24)。

async 路由调用同步 Redis get/setex；注入 GET 耗时 250ms 时，原定 10ms 的循环心跳实际约 260—270ms，确认会阻塞事件循环。客户端没有显式连接/命令超时和连接上限。Redis 任务值包含完整 history，未设置序列化大小预算；启动降级后的内存字典没有容量、TTL 或持久化保障，运行中 get/put 也没有同等降级处理。

建议使用异步 Redis 客户端，或专用有界执行器；设置超时、连接上限和排队预算。任务结果、消息条数及字节数有上限，终态按保留期清理；内存降级明确只适用于单实例演示，设置容量与过期，并向调用方标明不能跨实例保证查询一致性。不能静默切换到内存后仍承诺持久化任务查询。

## 7. 把 RAG 的演示能力提升为可验证的检索能力

代码入口：[milvus_knowledge.py:15](D:/秋招项目MESAI/agent-service/src/factorypilot/milvus_knowledge.py:15)、[milvus_knowledge.py:97](D:/秋招项目MESAI/agent-service/src/factorypilot/milvus_knowledge.py:97)、[tools.py:157](D:/秋招项目MESAI/agent-service/src/factorypilot/tools.py:157)。

当前有四个需要分开认识的事实：

1. Milvus 向量由字符、双字片段和哈希桶生成，适合免 Key 演示和基础设施测试，不能当作经过业务评估的语义 Embedding。HybridReranker 是固定分数融合，没有交叉编码模型重排。
2. 词法检索额外注入固定领域词和加分。真实临时种子库有 30 条文档；完全无关的“火星基地离子发动机燃料配方”也返回 4 条 MES 文档，分数最高 0.63。需要独立校准拒答/低相关度策略。
3. `fail_open` 的异常捕获仅在 search 内；构造 MilvusClient、初始化 collection 都在外面。故障注入确认：初始化抛 ConnectionError 时，即使 fail_open=true 仍启动失败。知识 MCP 在模块初始化时构造它，影响服务可用性。
4. 启动全量 upsert，搜索时再全表读取并做词法评分。没有显式的持续索引更新、内容哈希、删除同步和版本切换流程。正文变化后，排序向量与当前数据库正文可能处于不同版本，需要治理。目前 30 条规模不足以证明全表读取是性能瓶颈。

建议先修初始化降级和无关查询，再用独立标注集比较词法、真实语义模型、混合召回、可选重排。记录文档版本、适用设备、有效时间和内容摘要；采用可重放的索引更新任务。缓存检索结果前先定义 corpusVersion/embeddingVersion/filter/topK 等键维度，确保知识更新可失效。

## 8. 提升评测的解释力，并给 Redis 配置资源边界

本次重新运行 80 条离线评测，仍为 30 条意图、25 条检索和25 条困难/安全场景；困难场景 23/25，失败项仍是多设备拆分和空知识降级。结果见 [offline-eval.json](verification/redis-ai-review/offline-eval.json)。

[evaluate.py:286](D:/秋招项目MESAI/evals/evaluate.py:286) 测的是词法 KnowledgeTools，没有执行真实 Milvus/Embedding 链路。每条仅一个目标 ID，以是否出现在 Top-4 计命中；在单相关文档假设下可视为 Recall@4，不能推广为多相关文档的完整召回率。[evaluate.py:320](D:/秋招项目MESAI/evals/evaluate.py:320) 的 grounded 指标只验证 ID 非空且属于证据集合，没有验证结论被内容支持；部分困难场景是组件探针，不能统一称作完整端到端任务。端到端成功率分母 4 混合了两条实际流程与安全/超时场景，P95 实际只有两条 demo 流程延迟。

建议保留这些快速回归，补独立端到端集合；明确每个指标的样本、分母、模型和检索模式，区分引用存在、事实忠实度、目标完成、工具授权、降级与安全拒绝。把本轮跨范围动作、通知故障后重试、空数组、无效引用、无关检索加入回归。真实模型用独立实验记录成本和失败，不能把离线 0 token 当在线成本优势。现有安全样本得到 0 违规，不代表覆盖了新发现的攻击路径。

Redis 的 DB0/1/2 共用一个实例，分别服务通知、Broker 和结果配置；没有显式 maxmemory、淘汰策略和 Redis 容器内存预算。这里是配置边界，尚未复现 OOM 或淘汰。逻辑 DB 只是命名空间，仍共用持久化文件，[Redis 官方说明见 SELECT](https://redis.io/docs/latest/commands/select/)。建议明确预算和监控 used_memory、evicted_keys、连接数、命令延迟、积压年龄与发布错误。Broker 优先避免淘汰；未来若添加允许淘汰的业务缓存，需要与 Broker 分开确定资源和策略，不能以切换 DB 编号代替隔离。noeviction 下仍要处理内存耗尽导致的写入拒绝。

## 适合校招展示的实施顺序

1. **工具授权与故障语义**：收口 Action MCP 身份、动作参数、远程代际；修复通知失败后的受理结果；为空输出和无证据建立门禁。先交付反例、修复、回归证据。
2. **Java＋Redis 容量治理**：用户身份、共享原子限流、SQL 接纳额度、创建幂等、SSE/A2A 异步与断线恢复。用双实例和故障负载验证速率、积压、拒绝数及业务响应。
3. **Agent 效果专题**：真实语义检索、文档更新一致性、独立评测和模型成本归集。用相同样本比较各方案；多设备能力按产品范围决定，先处理输入范围歧义。

对于 Java 开发校招，前两阶段更能形成可追问的事务、并发、Redis 原子性和异常恢复案例；辅助 Agent 岗位，再深入第三阶段。当前没有需要通过引入微调、更多 Agent 或新编排框架才能解决的问题。

## 本轮复现材料

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe docs/verification/redis-ai-review/redis-probes.py
.\.venv\Scripts\python.exe docs/verification/redis-ai-review/ai_boundary_probe.py --output docs/verification/redis-ai-review/ai-boundary.json
.\.venv\Scripts\python.exe docs/verification/redis-ai-review/rag_probes.py
```

- [Redis 探针结果](verification/redis-ai-review/redis-probes.json)：启动降级、SSE 断线、严格通知模式提交后失败、A2A 事件循环阻塞。
- [Agent 边界结果](verification/redis-ai-review/ai-boundary.json)：越审批范围参数、空假设、无引用生成计划。
- [RAG 探针结果](verification/redis-ai-review/rag-probes.json)：无关查询、Milvus 启动降级缺口。

这些探针验证的是缺陷存在，不能视为修复后的回归全部通过。真实 Redis/Milvus 进程故障、MCP HTTP 认证、双实例容量及真实模型效果需要在实施后另行验收。
