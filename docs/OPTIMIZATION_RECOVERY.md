# 任务交接与故障恢复记录

日期：2026-11-06。使用独立Redis、AgentAPI及真实Celery worker，全部业务数据为合成数据。

## 修复的两个故障窗口

旧流程先提交诊断/审批状态，再发送Broker消息。进程在两步之间退出，任务可能没有可恢复的派发记录。旧worker抢不到租约时还会正常返回，使重投消息在没有执行的情况下被视为已处理。

新版将诊断创建或审批决定与任务意图写入同一事务。API返回202表示持久化接受，不表示Broker已经收到消息。调度器在请求路径之外发布、退避和对账，不依赖请求生命周期维持重试。

## 持久化状态与执行租约

新增 `agent_tasks` 保存START/RESUME意图、发布状态、发布/执行租约、错误类别和业务失败次数。`agent_execution_leases` 以run为范围保存owner、到期时间和递增generation。

发布器使用短租约领取待发送记录；发送失败保留重试，发送后长时间没有执行也可被重新检查。执行使用SQL租约与心跳，Redis用于通知和Broker，不再用原30分钟Redis锁决定执行归属。

忙租约是可重试状态，不消耗正常业务失败预算，也不正常返回假成功。过期worker的本地业务写入、事件和审计需通过同一事务内的租约检查；SQLite使用写事务，MySQL锁定租约行。本地工具修改与审计同事务，审计失败会回滚修改。

START/RESUME阶段及审批已提交的情况单独判断，旧START消息不能覆盖已进入恢复阶段的运行。Celery结果后端不承担业务事实，任务忽略结果，避免Broker故障时结果订阅重试阻塞发布器；前端查询SQL中的任务状态。

checkpoint写入同样携带不可变owner/generation，在持有业务租约行锁期间提交本地checkpoint，避免旧worker通过延迟checkpoint覆盖新执行者的结果。此保护仍基于本项目的单机SQLite保存器，不代表已经实现跨多个checkpoint后端的分布式事务。

## 真实故障实验

脚本 `scripts/verify_task_recovery.py` 自动启动全新Redis实例和Agent，临时worker包装器在取得实际SQL执行租约后暂停，用于可控强杀。生产代码没有测试暂停开关。

验证项目：

1. Broker未启动时API仍返回202，并保存待发布任务。
2. 真正的Celery worker取得租约后被强制结束。
3. 启动正常worker，等待租约到期与持久化恢复，运行进入待审批，generation增加，业务失败次数不增加。
4. 再停止Broker并批准，审批决定与RESUME意图仍持久化。
5. 恢复Broker后工作流完成，仅创建一个维修工单。

原始结果见 [task-recovery.json](verification/optimization/task-recovery.json)。工单由本地模拟器执行，用于隔离验证调度恢复；Java工单执行与独立读回另由完整HTTP验收覆盖。

2026-11-07最终复测时，Broker未启动的创建请求约52ms返回202；发布尝试和后续恢复由独立调度器完成。该值是单次本地故障实验观察，不是延迟SLA。

## 资源与其他回归

SSE改为使用有界读取执行器、增量分页和轻量状态查询；连接、读取并发与等待均有限制，不再在异步循环中直接读取全量历史和同步数据库。MySQL增加进程内有界连接池，并验证关闭期间创建/健康检查连接的竞态。

回归包括：发布失败后重试、旧发布者确认隔离、执行接管、忙租约重试、早到审批与START重叠、旧worker写入被拒绝、本地工具事务回滚、SSE补发以及关闭竞态。

## 当前边界

语义是至少一次派发与幂等执行，不是全系统exactly-once。本记录后的增强已让远程MCP接收owner/generation并在资源事务内验证；共享MySQL模式的Java工单也可同事务fence，H2/SQLite分库演示保留兼容边界。最新真实MCP/MySQL与审批恢复验证见[后续交付](REDIS_AI_OPTIMIZATION_RESULTS.md)。

本轮真实强杀覆盖所述暂停位置，未穷举每个LangGraph checkpoint写入时刻、多主机网络分区或完整Docker集群。SQLite checkpoint保留为本地/单机演示配置；生产多实例需要专门规划checkpoint存储及其一致性。

```powershell
.\.venv\Scripts\python.exe scripts/verify_task_recovery.py `
  --redis-server 'D:\develop\Redis\Redis\redis-server.exe'
```

脚本使用随机端口和独立数据目录，不连接已有Redis，不读取真实模型数据；结束后关闭它创建的API、worker和Redis。
