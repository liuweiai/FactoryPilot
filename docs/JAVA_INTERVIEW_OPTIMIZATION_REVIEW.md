# Java 面试知识与项目优化审查

> 审查后的优化已落实，最新实现和验证见[优化交付记录](OPTIMIZATION_RESULTS.md)。本文保留问题发现时的代码与复现背景。

审查日期：2026-11-06。目标：面向校招 Java / 全栈开发岗位，将知识点落实为可解释、可复现的工程问题。

本轮检查的是 `D:/秋招项目MESAI` 的当前实现。业务代码未修改；新增此报告，复现脚本与临时数据存放在 Git 已忽略的 `.test-tmp/optimization-review/`。没有访问已有 MySQL 服务，没有调用真实模型。

## 结论与范围

项目已有数据库 CAS、工单状态机、事务内审计与 Outbox、持久化幂等响应、Java 工单读回验证，这些设计值得保留。下一轮投入应集中于：接口边界、事件线程隔离、Agent 任务可靠交接、MySQL 查询验证及性能观测。

上一轮 75 项模块测试和完整工单验收证明了已覆盖行为。本轮增加了大响应、非法登录输入和租约忙条件；发现了原测试没有覆盖的问题。不能把工单事件 Outbox 的恢复能力扩大为整个 Agent 调度链路的可靠性承诺。

## 六份资料与代码的对应关系

| 学习资料 | 当前已有实践 | 值得继续深入的工作 |
| --- | --- | --- |
| [Java 基础](https://www.xiaolincoding.com/interview/java.html) | 状态和动作 enum、record DTO、泛型分页、异常分类的基础实现 | 登录输入校验、错误语义；将设备/产线标识校验收口，减少字符串下标耦合 |
| [集合](https://www.xiaolincoding.com/interview/collections.html) | 构造后只读的用户 HashMap，角色列表已有防御性复制 | 明确不可修改与深度不可变的区别；对外 DTO 中的 List 可按边界做快照；不为展示而替换成 ConcurrentHashMap |
| [JUC](https://www.xiaolincoding.com/interview/juc.html) | 数据库版本条件更新、租约持有人确认、并发争抢测试 | 认证有界执行器、Outbox 有界并行、背压和拒绝、忙租约与失败重试语义 |
| [JVM](https://www.xiaolincoding.com/interview/jvm.html) | Java21 业务服务、容器堆比例参数 | 资源预算、GC/JFR 基线、线程与堆外内存、分配热点，以及优化前后对比 |
| [Spring](https://www.xiaolincoding.com/interview/spring.html) | 构造器注入、Spring Security、Bean Validation、TransactionTemplate | WebFlux 执行线程、统一错误与追踪、远程调用预算；保持事务边界与重放处理正确 |
| [MySQL](https://www.xiaolincoding.com/interview/mysql.html) | 唯一约束、CAS、事务、真实并发验证、Flyway | 执行计划、排序方向、深分页、排序规则、锁等待和数据保留策略 |

## 先修复的具体问题

### P1：合法列表响应被网关误报为不可用（真实 HTTP 已复现）

位置：`mes-gateway/.../web/WorkOrderProxyController.java:86-89`；`mes-core/.../WorkOrderService.java:76-85`。

网关使用 `bodyToMono(String.class)` 聚合整个响应，未配置 codec 缓冲预算。核心接口允许每页最多100条、每条描述最多2000字符。Spring WebClient 的默认缓冲上限为256KB，超过时会抛出 `DataBufferLimitException`，当前兜底逻辑把它变成 `503 CORE_UNAVAILABLE`。依据：[Spring WebClient 内存限制](https://docs.spring.io/spring-framework/reference/web/webflux-webclient/client-builder.html#webflux-client-builder-maxinmemorysize)。

复现使用与当前源码比对一致的既有构建产物、独立 H2 内存库、50条通过 API 创建的合成工单，每条描述2000个中文字符：

- 直连核心：HTTP200，响应316241字节。
- 经网关访问相同列表：HTTP503，错误码 CORE_UNAVAILABLE。
- 同时核心健康检查仍为 UP。

前端当前建单限制为500字符，低于后端上限；本次验证的是后端已允许的合法输入，并非声称默认页面的每次查询都会失败。

建议：列表返回摘要 DTO，将长描述留给详情；历史接口分页；明确每个接口的响应预算，并按预算设置有上限的代理缓冲或设计流式代理。代理应区分网络故障、超时、响应超限和程序错误，不要全部归为503。单纯取消内存限制会把故障转移成内存风险。

验收：正常列表、最大合法列表、长历史、超限响应均有明确结果；实际大响应经过网关验证，不能仅在 MockMvc 中测试核心接口。

### P1：BCrypt 同步计算占用 WebFlux 请求线程（代码确认）

位置：`mes-gateway/.../web/AuthController.java:33`、`.../security/DemoIdentityService.java:26`。

`Mono.justOrEmpty(identities.authenticate(...))` 的实参会先计算，因此 BCrypt 在创建 Mono 之前就已运行。返回 Mono 不会自动把认证计算移出请求线程。并发登录可能占用 Netty 事件线程，拖慢工单查询和 SSE。

建议：通过 `Mono.fromCallable` 延迟认证，使用有并发与排队上限的专用认证执行器，设置限流和明确拒绝行为。BCrypt 是 CPU 密集计算，线程数应结合 CPU 预算测量；不要把有界线程池的 CallerRunsPolicy 直接用在此入口，否则满载时又会回到事件线程执行。Reactor 的包装及调度原则见[官方 FAQ](https://projectreactor.io/docs/core/release/reference/faq.html#faq.wrap-blocking)。

验收：并发登录与工单查询/SSE混合负载，记录线程名、队列长度、拒绝数和查询P95/P99。当前未测量实际延迟增幅，不写虚构提速比例。

### P1：审批提交与任务入队之间存在恢复缺口（代码确认）

位置：`agent-service/src/factorypilot/service.py:153-156`、`main.py:186-193`、`task_queue.py:102-115`。

审批决定和状态已经通过 CAS 原子提交；随后才调用 Broker。两步之间进程退出或发消息失败，可能留下 executing/running 状态，却没有待执行消息。再次审批又会被状态检查拒绝。创建诊断也存在类似交接窗口。

建议：在状态提交的同一事务中写入任务派发记录，由发布器重试派发；任务执行维护明确的业务状态、执行租约和终态，并设置异常任务对账恢复。Celery task_id 固定本身既不提供持久化交接，也不代表执行去重。

验收：在“数据库提交后、消息发送前”强制退出，以及关闭 Broker 后审批，再恢复服务，任务应继续执行，并保持 Java 工单幂等。

### P1：忙租约被当成正常任务完成（实际任务函数路径已复现）

位置：`service.py:105-107,158-165`、`task_queue.py:51-81`、`config.py:27`。

`_claim` 失败时 start/resume 直接正常返回，Celery任务函数随后返回当前运行状态。若旧 Worker 崩溃，Redis 租约仍在，重投任务就可能在没有执行的情况下正常结束。默认租期1800秒，而现有三次短退避也不足以覆盖该等待窗口。

本轮以模拟的“租约忙”条件调用了当前真实 start/resume 任务函数：两者均返回 running，未调用工作流，也未触发 retry。这是控制流复现；未声称已经启动真实 Broker 并完成 Worker 崩溃故障实验。

建议：显式区分已完成、正在被执行、可重试失败和永久失败。忙租约返回可重试结果，或交由持久化调度器/对账器在租约到期后恢复；不能用一次正常返回来代表任务完成。

验收：执行中强杀 Worker，验证重投、忙租约、租约到期、恢复及终态；不能只测“有锁时不重复执行”。

### P2：非法登录输入返回500（真实 HTTP 已复现）

位置：`mes-gateway/.../web/AuthController.java:32,79-85`。

请求 `{"username":"supervisor"}` 缺少密码，未经过 DTO 校验就将 null 传入 BCrypt，真实接口返回500。

建议：登录 DTO 明确非空和长度约束，参数不合法返回400，错误凭证返回401；补缺失、null、空串和超长字段用例。不要用统一捕获所有异常来掩盖输入边界。

## 最有校招价值的性能与工程优化

### 1. Outbox 有界并发：适合落实 JUC

`mes-core/.../OutboxService.java:46-47` 每批最多20条，随后串行进行远程投递。`AgentClient.java:22` 读超时为5秒；多个独立工单的慢调用会让一轮投递等待很久。约100秒是20次各接近5秒的估算，不是压测结果，也不是包含所有连接开销后的严格上界。

引入独立有界执行器，允许不同工单并行，同一工单保留版本顺序；领取租约应与真实执行容量协调，避免先批量领取再在队列中等到租约过期。禁止无界队列、无上限 future 和随意使用公共线程池。补待投递最老年龄、并发数、执行耗时、拒绝、重试和死信指标。

### 2. MySQL 列表查询：适合落实索引、排序与分页

`WorkOrderService.java:79-80` 的排序是 `created_at DESC,id ASC`；V1迁移中的 `(created_at,id)` 为默认同向升序。简单反向扫描会同时反转两列，不能直接提供这一混合方向顺序。MySQL 对索引方向与 ORDER BY 的要求见[官方说明](https://dev.mysql.com/doc/refman/8.0/en/order-by-optimization.html)。

建议统一排序与游标的方向，或评估匹配的混合方向索引；结合 InnoDB 二级索引隐含主键的行为，避免添加冗余索引。用 `EXPLAIN ANALYZE` 和实际数据分布确认，不直接断言当前一定有性能瓶颈。

分页允许 page100000、size100，对应千万行 OFFSET；每次查询还执行精确 COUNT。大数据量场景可增加 `(created_at,id)` 游标分页，浅分页及随机页跳转按产品需要保留，COUNT按需求降低频率。不要为了覆盖索引把 description 等大字段加入索引。

建议验证10万/100万条合成数据的首页、深页、状态过滤和时间相同的数据，比较扫描行数、排序、执行时间、P95及写入开销。

### 3. MySQL 幂等键排序规则：需要补数据库差异用例

V1迁移的 `mes_idempotency.scope/request_key` 使用普通 VARCHAR，Compose设置 `utf8mb4_0900_ai_ci`，请求键正则却允许大小写。由配置和 SQL 可推断 `Create-A` 与 `create-a` 可能按相同唯一键处理；H2默认比较行为不同，现有测试不能证明跨库一致。

本轮未启动真实 MySQL 重测这一新场景，属于需要补充验证的代码发现。建议对不透明请求键明确使用区分大小写的二进制比较语义，或明确约定并实施规范化；只改相关列，不全局改库的业务排序规则。

### 4. SSE 与连接池：避免 Java 优化后瓶颈转移

`agent-service/.../main.py:222,230` 在异步生成器里直接访问同步仓储；`get_run` 又会读取全部历史。MySQL适配器每次仓储调用新建连接。连接数和历史长度增大后，事件循环阻塞、建连和对象分配开销会增加。

改为增量、限量读取事件与轻量状态查询，使用有上限的线程隔离/异步数据库访问及连接池。Agent普通JSON代理应有连接/响应预算，SSE则单独定义空闲检测和订阅上限，不能共用一个会截断正常长连接的短总超时。

### 5. JVM 与可观测性：先建立证据

`mes-core/Dockerfile:14` 仅配置堆比例，Compose没有对应明确资源预算。当前没有证据证明内存泄漏，也没有依据直接换GC。

固定CPU和内存条件，记录QPS、错误率、P95/P99、GC暂停、分配速率、堆/非堆/RSS、线程、连接池等待和消息积压。使用GC日志、JFR和线程栈，把慢请求与 BCrypt、SQL、序列化和等待联系起来。[JDK21 jcmd官方说明](https://docs.oracle.com/en/java/javase/21/docs/specs/man/jcmd.html)可用于核对诊断命令。生产镜像是JRE；诊断工具需要在具有对应JDK工具的测试环境或诊断镜像中准备。

目标是产出“固定负载→定位热点→修改一项→同条件复测”的记录。不能用6/12路正确性测试声称获得了容量结论。

### 6. Java/Spring 可维护性与增长治理

- 给错误分类、日志和请求追踪建立一致规则。`ApiErrors.java:18-19` 当前将所有数据访问异常描述为临时不可用，缺少定位根因的日志；应区分可重试故障、约束冲突和程序错误。
- `WorkOrderService` 同时包含SQL、状态机、幂等编排与审计，可按职责抽取仓储和状态策略，格式化长SQL并保留清晰的事务边界；不必一次引入复杂DDD或大量模式。
- 工单历史、幂等响应、Inbox与Outbox均会增长。分页历史，规划已投递事件归档；幂等保留窗口要写入API语义，不能直接删除所有旧键后仍声称永久幂等。
- UUID字符串主键的局部性与索引宽度可在大表验证后评估，当前不必为了面试硬加雪花ID服务。

## 不建议为了知识点做的改动

- 不把所有HashMap替换为ConcurrentHashMap。当前用户映射在构造完成后只读，没有并发写入证据。
- 不在数据库CAS之外再套一把JVM锁或Redis锁来“保证抢单”；额外锁不能代替数据库约束，反而增加失效路径。
- 不把当前TransactionTemplate机械改成@Transactional。当前编程式事务明确包含业务、审计、Outbox和幂等响应，且在事务回滚后处理唯一键重放。Spring正式支持这种事务方式，参见[官方编程式事务说明](https://docs.spring.io/spring-framework/reference/data-access/transaction/programmatic.html)。
- 不为展示AOP把业务成功审计移到事务外。通用耗时日志可以独立处理，业务审计仍需与业务提交一致。
- 不为覆盖八股而引入Redis缓存、分库分表、十几个微服务或更换GC。先证明它们解决了实际问题。

## 推荐实施顺序与验收产物

1. 接口与正确性：大响应、登录输入、认证线程隔离、忙租约与任务派发恢复。产物是边界回归、混合负载测试和故障测试。
2. 查询与吞吐：摘要DTO/历史分页、真实MySQL执行计划、Outbox有界并发。产物是SQL前后对比、并发上限、队列拒绝与顺序恢复记录。
3. 性能与面试证据：固定资源压测、JFR/GC分析、指标和数据保留。产物是一份能解释因果及限制的优化记录，数字只引用实测结果。

本轮复现证据：`.test-tmp/optimization-review/gateway-buffer-limit.json` 与 `lease-busy-task-success.json`。这些结果不包含真实模型评测或生产容量结论。
