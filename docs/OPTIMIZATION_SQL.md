# MySQL 查询与兼容性优化记录

日期：2026-11-06。使用本机MySQL8.0.26程序文件建立全新datadir与随机端口，没有访问既有数据库服务。

## 数据与实验方法

`scripts/benchmark_mysql.py` 生成10万条确定性合成工单，80%为CREATED；时间戳有重复值，UUID分布固定。执行V1和V2迁移后，分析表统计信息，预热3轮，再以打乱顺序进行20轮查询。三个查询返回相同4个字段和50条记录，比较深度为40000。

原始数据、SQL和完整EXPLAIN ANALYZE见 [sql-100k.json](verification/optimization/sql-100k.json)。它比较查询策略，不等同于浏览器端接口压测。

| 查询 | P50 | 关键执行行为 |
| --- | ---: | --- |
| created_at DESC,id ASC＋OFFSET40000 | 166.251ms | 读取80000条候选记录并额外排序 |
| created_at DESC,id DESC＋OFFSET40000 | 60.081ms | 原索引反向遍历，仍读取40050条 |
| created_at DESC,id DESC＋游标范围 | 0.968ms | 索引范围扫描，本轮读取50条 |

执行计划中，旧查询明确包含Sort；同向排序可反向使用已有 `(status,created_at)` 索引及InnoDB附带的主键顺序。没有为了凑字段再建一份冗余工单联合索引。

游标锚点是预先获取的上一条时间和ID，不把“寻找锚点”的OFFSET计入游标查询，因为实际连续翻页由上一页提供锚点。因此游标适合顺序向后读取，不提供任意页号的等价随机跳转。

## API 改动

- 页号接口保留，默认最大OFFSET10000，超过时返回明确错误，引导深读取使用游标。
- 新增 `/api/work-orders/cursor?size=20&status=CREATED&cursor=...`，返回 `{items,nextCursor,hasMore}`，不做精确COUNT。
- 游标校验格式、版本、时间、ID及状态筛选绑定；同一时间戳使用ID稳定排序，避免翻页重复。
- 列表只查询摘要列，长描述通过详情读取。历史改为分页对象，前端与验证脚本同步更新。

页号列表仍提供精确total；未声称精确COUNT在大表上没有成本。需要实时总数的场景与流式读取采用不同接口语义。

## 幂等键与版本迁移

V1迁移文件保持原样。新增V2按数据库供应商分别执行，MySQL将scope/request_key列改为 `utf8mb4_0900_bin`，H2保留原本区分大小写的行为。只修改相关列，没有全局改变业务数据库排序规则。

真实MySQL检查确认 `Create-A` 和 `create-a` 可以作为两个独立不透明键；重复相同键仍重放，变更载荷仍409。V1已有业务和响应快照保留测试通过。

Outbox补充了过期租约和创建时间索引，用于其轮询与查询路径。任何后续索引调整仍应结合真实分布、执行计划及写入成本验证。

## MySQL 并发回归

[mysql-regression.json](verification/optimization/mysql-regression.json)记录Python建表、Inbox去重、审批CAS、审批与带租约事件的并发锁顺序、Java并发创建与接单、完整状态流转、大小写键及游标翻页等检查。

审批与worker事件采用一致的租约行→业务行锁顺序，避免本轮新增租约保护与FK约束组合产生锁顺序倒置。该项使用真实MySQL并发连接验证。

## 复测

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_mysql.py --rows 100000 --iterations 20
.\.venv\Scripts\python.exe scripts/verify_mysql.py
```

Windows旧版MySQL在非ASCII路径上有兼容性差异时，可使用 `--output` 指定全新的ASCII证据目录。数据目录与报告保留用于复核，脚本只停止本次创建的进程。

此次结果只适用于给定数据分布、预热状态和单机条件；没有承诺生产环境一定获得相同比例的收益，也未测试MySQL8.4镜像。
