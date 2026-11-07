# Redis 与 Agent 优化交付

完成日期：2026-11-07。项目：FactoryPilot / MES Agent（`D:\秋招项目MESAI`）。

本轮落实了[审查报告](REDIS_AI_OPTIMIZATION_REVIEW.md)中的工具授权、通知故障、证据门禁、接纳容量和知识检索优化。业务源码与运行配置已修改；既有 `.env`、业务库和历史审查证据没有覆盖。验证使用独立合成数据和自建临时进程，未调用用户的远程模型 Key。

## 最终行为

| 方向 | 已实现行为 |
| --- | --- |
| MCP 身份 | HTTP 初始化、列工具、调用都经过 Bearer 认证；缺少有效服务凭据不能启动受保护 HTTP 服务。stdio 保留本地父进程信任边界。Compose 的三个 MCP 端口仅在容器网络中暴露。 |
| 精确审批 | 新审批与规范计划摘要绑定；工具、设备/产线、优先级、工单正文、抽检周期必须与获批参数一致。只有 executing 阶段能产生新副作用，终态仅可读取匹配的既有回执。 |
| 远程执行归属 | owner/generation 随 MCP 调用传递，资源端持 SQL 租约行锁校验与写入。Python 抽检在同一事务中完成；共享 MySQL 配置下，Java 工单也在业务事务内验证租约和批准计划。旧代即使有回执也不能冒充当前执行者。 |
| 请求幂等 | 网关传递已认证用户身份和请求键；前端保留未确认创建命令。SQL 同事务持久化用户范围的幂等请求、run 和 START 意图；同键同载荷复用 run，异载荷409。键大小写敏感。 |
| 容量接纳 | Java＋Redis Lua 执行跨网关共享的固定窗口限流；SQL 串行化短接纳事务，校验全局及单用户未完成任务数。拒绝前不创建 run；终态释放额度，无额外计数器修复依赖。 |
| 通知故障 | SQL 提交后通知 Redis 失败不改变受理结果；幂等重放不再追加重复受理事件。API 受理事件不借用并发 worker 的执行租约；worker 输出仍受 fencing 保护。 |
| Redis 运行治理 | SSE 订阅断线后继续 SQL 游标轮询并重订阅；启动降级也可恢复。A2A 改用异步 Redis，补超时、连接上限、TTL、大小及内存降级容量，明确标记 memory_degraded。 |
| 证据门禁 | 空假设、全部引用失效、无适用 SOP、诊断范围不明确进入 needs_evidence；保留可用诊断与补证建议，不生成无依据写计划。前端使用警示状态，并停止终态 SSE。 |
| RAG | 删除无关查询的领域词强塞；支持真实本地语义 Embedding。Milvus 首次连接也能降级并重连；按模型指纹隔离集合，按来源摘要增量更新和删除，复用有限陈旧时间内的文档快照。 |
| 评测与预算 | 约束模型输出 token 与拼接上下文字符，记录实际 usage；未知费用和事实忠实度为 null。分开记录离线流程、引用 ID、检索和边界测试，历史在线结果不混作本轮测量。 |

Java Redis 客户端限制未决命令128条，断线时拒绝新命令，并设置连接/命令及应用超时；网关限流错误为429，依赖不可用为503。接纳指标通过管理员保护的 Actuator metrics 提供。默认本地四进程演示关闭共享 Redis 限流且不要求 Redis 健康；Compose 开启它。

## 事务与部署边界

新 SQL 接纳表为增量创建，旧 run 保留；没有创建者身份的旧 run 仍计入全局额度。接纳锁只覆盖 SQL 校验与落库，不覆盖模型和网络调用。默认全局200个、单用户10个未完成任务；Redis 默认每用户60秒30次创建预检。这是接纳策略，不能当作实测吞吐量。

审批在持久化规范计划后开放；批准摘要在审批事务中生成。恢复只信任持久决定，保留 plan_hash/版本；审批与 interrupt 提交交错时可以补齐暂停后再次应用已存决定。只有取得最终报告才执行终结判断，不能仅凭 snapshot.next 为空推断任务已完成。

`CORE_ENFORCE_EXECUTION_FENCE=true` 需要 Java 与 Agent 共用同一 MySQL schema。Compose 已开启并经原生 MySQL 验证。H2＋SQLite 本地演示保持 false，有审批复核和幂等，但不宣称两个数据库之间具有原子 fencing。

旧暂停任务若缺少新版证据评估或完整参数，批准入口明确拒绝并提示新建诊断；旧 checkpoint 若已到执行节点，也会安全转 needs_evidence。不会自动补写旧审批范围。历史无摘要审批的工具兼容校验仍按已持久化的明确参数执行，审计以 legacy_parameters 标注。

Redis 仍承担通知与 Broker，业务事实、任务意图和执行所有权由 SQL 管理。Compose 增加512MiB容器预算、256MiB Redis maxmemory、noeviction、明确 AOF everysec；逻辑 DB 分隔不等于资源隔离。内存耗尽时仍须处理写入拒绝，不能当作不会故障的承诺。

## 验证结果

| 验证 | 结果 |
| --- | --- |
| Python 模块测试 | 113通过 |
| Java 工单核心 | 27通过 |
| Java 网关 | 22通过 |
| 前端 | 12通过，生产构建成功 |
| 模块测试合计 | **174通过** |
| 双网关＋真实 Redis＋Python | 6项通过：共享原子限流、拒绝无新增记录、SQL额度、幂等冲突、伪造用户头覆盖、停启恢复及读取可用 |
| 真实 Redis＋连续 SSE＋A2A | 6项通过：启动故障、运行强杀、同一 SSE 连接的 SQL 补发与订阅恢复、明确存储降级及 TTL |
| 原生 MySQL＋Java fencing＋真实 MCP | 7项通过：并发接纳/配额、旧代拒绝、合法幂等、参数篡改、协议认证、LangGraph人审至Java创建与独立读回 |
| 原有 HTTP 全链路 | 11项通过：工单并发、最大描述、分页、重启、Outbox/Inbox、Agent审批和Java读回 |
| 原有 MySQL 回归 | 11项通过：迁移、CAS、锁顺序、键语义、分页、生命周期及Agent/checkpoint |
| 原有 Celery 故障恢复 | 5项通过：Broker中断、真实worker强杀、执行代际恢复、审批持久化及单一工单 |
| 评测 | 原80条与新增8条边界分开记录，见下文 |

本机使用 MySQL 8.0.26、Windows 原生 Redis 3.2.100、JDK21；Compose 目标 Redis7.4未在完整Docker组合中启动。原生 Redis 实验验证的是当前命令路径与故障恢复，不是 Redis7.4容量或持久化配置的验收。CI 已增加 Linux Redis 双网关与 SSE 故障作业，但未声称托管CI已经运行通过。

整理后的 JSON 见 [verification/redis-ai-optimization](verification/redis-ai-optimization/)。审查期的“缺陷已复现”探针保留在另一目录，不能当作修复后验收脚本。

## RAG 实测与指标解释

已下载公开 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 的本地 Safetensors 权重，用 CPU 执行真实512维语义向量。本次比较使用同一份30文档知识库、14条独立合成问题、Top-4、相同融合参数与配置阈值，没有调用远程LLM，也没有运行Milvus服务器。

| 检索方案 | 有答案问题命中 | 宏平均Recall@4 | MRR@4 | 无关问题拒答 |
| --- | --- | --- | --- | --- |
| 词法 | 8/10 | 0.80 | 0.80 | 4/4 |
| 哈希演示混合 | 8/10 | 0.80 | 0.70 | 4/4 |
| 本地语义混合 | 10/10 | 1.00 | 1.00 | 4/4 |

这是小规模人工合成检索实验，不是生产检索准确率、LLM回答正确率或Milvus性能证据。默认阈值0.35仍需真实业务集校准，不能把本次结果推广为所有输入都能正确拒答。

旧80条评测仍保留：意图30/30、词法检索23/25、困难/安全场景24/25。去掉强制领域加分后，词法23/25暴露两个原有问题的覆盖不足，未改样本预期凑100%。多设备的原期望是真正拆分诊断，当前只会安全要求澄清，因此仍保留该失败。新增边界8/8、批准/拒绝两条离线流程2/2。

新版“完整流程成功率”的分母是实际运行的两条流程；旧75%来自混合四例聚合，另存 legacy_mixed_success_rate，不能描述为模型成功率从75%提升至100%。引用ID有效率只检查来源存在，事实忠实度未评估。详见 [Agent/RAG运行说明](AGENT_RAG_OPERATIONS.md)。

## 运行与复现

本地演示仍可使用：

```powershell
.\scripts\run-local.ps1
```

新故障与容量验收使用临时数据、随机端口，结束后仅关闭本次创建的进程：

```powershell
.\.venv\Scripts\python.exe scripts/verify_redis_ai.py
.\.venv\Scripts\python.exe scripts/verify_redis_runtime.py
.\.venv\Scripts\python.exe scripts/verify_mysql_admission_fence.py --output D:/fp-verification/mysql-fence-unique
```

MySQL需要已安装本地服务二进制；旧Windows MySQL推荐新的ASCII输出目录。脚本不连接用户原有MySQL实例。模块测试入口与原README一致；Windows若系统临时目录不可用，可给pytest指定项目 `.test-tmp` 内唯一 basetemp。

语义模型已经下载到本机忽略目录 `.test-tmp/models/bge-small-zh-v1.5`，权重不提交到仓库。运行项目语义模式需安装可选semantic依赖，并配置本地模型目录；比较入口为 `evals/retrieval_benchmark.py --model-path <目录> --output <JSON>`。

Compose使用语义模式时，设置 `INSTALL_SEMANTIC=true`、`EMBEDDING_BACKEND=sentence_transformers` 和宿主 `EMBEDDING_MODEL_DIR` 后重建knowledge-mcp；模型以只读方式挂载到容器 `/models/embedding`。默认仍为明确标注的hash_demo，不自动下载模型。所有HTTP MCP客户端与服务端必须使用同一 `MCP_SERVICE_TOKEN`，至少32个可见ASCII字符；示例凭据仅用于本地演示。

## 当前能力边界

- 多设备联合诊断尚未实现；当前会要求拆分或澄清，不自动处理多个设备。
- 本轮没有调用真实生成模型，事实忠实度与供应商费用未知；预算约束不等于真实效果或成本优化已验收。
- Milvus连接失败/重连/版本同步经过隔离客户端测试，语义效果经过真实本地模型测试；完整Milvus服务、Docker组合、浏览器操作和生产容量未验收。
- SQLite checkpoint仍适合单机/共享卷演示；未升级为多主机生产checkpoint存储。真实账号组织、工厂数据权限、外部系统验收及保留期治理仍需按实际部署建设。

对校招展示，现已可以串起两个具体案例：双网关限流＋SQL额度＋请求幂等；审批参数绑定＋远程执行代际＋资源事务fencing。每个案例都有反例、修复与验证材料，简历描述仍应按自己能够解释和独立修改的部分填写。
