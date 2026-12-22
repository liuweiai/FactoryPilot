# FactoryPilot 演示与验证指南

**业务问题**　产线良率下降后，工程师需要比对批次、告警、维修记录和作业规范。FactoryPilot 把取证、假设、人工审批和后续验证放在同一个任务里。主管可以在写入前逐项核对，工程师可以从维修单回到最初的诊断证据。

全部生产数据、文档和阈值均为**模拟业务场景**。本次使用了本地服务和本地 BGE 模型，未向外部大模型发送请求。没有工厂上线或节省工时的数据。

## 三分钟演示

在仓库根目录执行。首次安装见 [README](../README.md#轻量本地开发模式)，已有 Java 构建产物时使用以下命令。

```powershell
.\scripts\run-local.ps1 -FreshDemo -SkipBuild
```

进入 [异常控制台](http://localhost:5173/?view=console)，用演示主管账号登录。网关的本地来源配置使用 `localhost`。每次 `-FreshDemo` 都会在 `.test-tmp/demo-<随机编号>` 创建新的 H2、SQLite 和 checkpoint 文件。这样最近 24 小时的示例告警仍处于查询时间内，同时原数据库保持不变。普通启动可继续使用 `data/` 中的历史任务。按 Ctrl+C 关闭本次启动的服务。

| 时间 | 现场操作 | 建议讲解 |
| --- | --- | --- |
| 0:00–0:25 | 选“查维修记录”，点“只读查询” | 时间线只调用维修记录查询。按任务创建时间确定上个 UTC 自然月，先按设备和月份筛选，再显示当月总数与最近 10 条。 |
| 0:25–0:55 | 点“新建诊断”，选“2 号线处置示例”并“启动诊断”。打开 `STAT-WINDOW-1` 和 `ALARM-1001` | 问题写的是约 98% 降至 91%，计算使用批次数据，稳定期 98.12%、异常期 91.44%，下降 6.68 个百分点。时间重合的告警支持现场排查，镜片污染仍需确认。 |
| 0:55–1:30 | 点“进入审批”，查看适用规范、P1 维修单和 10 分钟抽检参数。刷新后重新进入审批 | 流程已在写入前暂停。批准提交当前计划摘要，换了动作参数就必须重新核对。拒绝会终止任务。 |
| 1:30–2:00 | 批准模拟执行，点“查看关联工单”，再点“查看异常诊断与证据” | 展示相同的工单号、回读参数与审计。此时只能确认写入完成，生产质量还在等待维修验收和后续质检。 |
| 2:00–2:30 | 点“新建诊断”，输入“2号线和3号线两台激光设备同时发生良率下降”，再点“启动诊断” | 父任务不调用业务工具。确认后可分线创建只读子任务，各自取证，不能复用另一条线的审批。 |
| 2:30–3:00 | 进入“评测中心”，展开“查看样本、预期与实际结果”，切换“证据复核”和“工作流” | 对比否定根因、错误版本或缺少告警时的行为。再看工单成功但抽检超时的用例，解释为什么要单独保存回执。 |

![审批时核对工单、抽检参数和三份规范](verification/decision-v2/approval.png)

[手机端审批](verification/decision-v2/mobile-approval.png) · [诊断引用详情](verification/decision-v2/citation.png) · [Java 工单与关联诊断](verification/decision-v2/work-order.png)

## 从问题到处置的关键判断

1. **识别请求。** [范围与意图](../agent-service/src/factorypilot/intent.py)会核对产线编号、设备编号和只读要求。明确查询走相应的一个或多个读取工具。单独使用“只分析原因”不会进入审批。自动分诊模式下，仅描述异常也可能发起处置评估，界面可选择“仅查询与分析”作为硬限制。
2. **并行取证。** [LangGraph](../agent-service/src/factorypilot/graph.py)按需采集批次、告警、历史维修和规范。程序按时间排序，比较末尾连续异常段和紧邻它的稳定段。示例策略要求至少 8 个不同的可比批次，稳定段至少 3 批，异常段至少 2 批。上升趋势不能反向拼出一次下降。
3. **最多一轮补查。** [补查决策](../agent-service/src/factorypilot/planner.py)仅在允许提案且存在可比窗口时运行。缺规范可补检最多 8 段，缺同期告警可扩大至 7 天、50 条。模型可以选择服务端提供的只读工具或放弃，不能换设备、传参或增加写操作。无模型时使用确定性规则。初次取证分流由规则决定。
4. **生成并复核假设。** [模型适配器](../agent-service/src/factorypilot/analysis_engine.py)记录进入上下文的证据和调用信息。[复核规则](../agent-service/src/factorypilot/critic.py)要求当前设备型号为 LM-5000，良率降幅超过 3 个百分点，匹配同期 OPT-207 光路能量衰减超过 10% 的告警。首要假设还须给出对应的告警和统计窗口引用，置信度至少 0.5，且命中三份已审核规范。虚构引用、否定结论或模型异常降级都不能通过审批前复核。
5. **审批与执行。** 网关从登录身份取得审批人。批准请求必须携带 `plan_hash`，缺失返回 422，与数据库里的计划不一致返回 409。审批决定及恢复任务一并持久化。每个写工具复核审批与参数。两次写操作分开记录回执，遇到超时会停止后续写入，独立读取工单、抽检设置和本次审批的审计记录，结果不确定时提示人工核查。
6. **等待业务反馈。** [质检状态计算](../agent-service/src/factorypilot/recovery.py)只读取匹配该任务、工单、产线和设备的事件。工单验收关闭后，再观察按业务序号连续的质检批次。连续 3 批良率达到 97% 且无关键缺陷时提示人工复核。重复投递不重复计数，缺号重新计数，数据冲突时暂停判断。系统不会自动放行或恢复抽检周期。

### 维修验收后如何验证

准备两个独立会话。主管使用普通窗口，维修员使用隐私窗口。两者都打开 [本地控制台](http://localhost:5173/?view=console)。以下步骤使用 `-FreshDemo`，没有连接真实产线或质检设备。

1. **主管**用 `supervisor / supervisor123` 登录，运行 2 号线处置示例，核对后批准。记下关联工单号。此时只确认工单和 10 分钟抽检设置已写入。
2. **维修员**用 `operator / operator123` 登录，在“维修工单”找到同一张工单。依次点“领取工单”“开始处理”“提交验收”，每次填写演示说明并确认提交。
3. **主管**重新打开关联工单，点“验收通过”，填写依据并确认。点“查看异常诊断与证据”返回。若验收事件仍在传递，页面会自动复查，超时可点“刷新质检”。
4. **主管**在“验收后质检”按下表逐批点选。每次等待回执后再录入下一批。刷新浏览器后，读数、录入人和连续达标数仍可查看。

| 批次 | 选择的模拟读数 | 连续达标批数 | 应看到的结果 |
| --- | --- | ---: | --- |
| 1 | 达标 98.5% | 1 | 继续观察 |
| 2 | 关键缺陷 99% | 0 | 良率高仍须清零 |
| 3 | 偏低 96% | 0 | 低于 97% |
| 4–6 | 连续三次点达标 98.5% | 1 → 2 → 3 | 可人工复核，未自动放行，抽检周期仍为 10 分钟 |

![六批模拟质检和主管录入记录](verification/decision-v2/quality.png)

[查看手机宽度下的质检界面](verification/decision-v2/quality-mobile.png) · [查看两段良率曲线和关键缺陷标记](verification/decision-v2/recovery-chart.png)

**数据流**　[演示入口](../mes-core/src/main/java/com/factorypilot/core/DemoInspectionController.java)只接收批次序号、良率、关键缺陷标记。Java 从已关闭的工单取任务、设备和产线，从登录身份取录入人。工单行锁和 Outbox 唯一版本保证同一批次只新增一次。重复提交相同数据返回原批次，跳号或修改旧读数返回 409。网关和工单服务分别校验角色。

Java 按工单顺序投递 `QUALITY_BATCH_INSPECTED`。Python 对事件去重，每次查询从持久化事件计算连续达标数，保留最近 20 批供画图，卡片展示其中最近 6 批。界面不提前增加批次数，原审批快照保持不变。事件只影响人工复核提示。[跨服务验收脚本](../scripts/verify_local_stack.py)还覆盖连续达标后再出现关键缺陷的情况。

**使用边界**　普通启动、`-Live` 和默认部署不提供模拟录入按钮。服务端开关默认关闭，仅支持测试内存库与指定隔离目录的 H2 文件，启用生产执行代际校验时拒绝录入。实际质检采集器尚未接入。

### 按月查询维修记录

“查上月维修记录”和“本月维修记录”按任务创建时的 UTC 月份确定时间范围，避免跨月排队后窗口漂移。底层使用参数化查询，在过滤设备和起止时间后用窗口函数计数，最多返回 10 条证据。没有符合条件的记录时返回 0 条。未指定月份时仍只查询最近记录，同时要求上月和本月会提示拆分。MySQL 联调中有 13 条更新的记录，仍正确查出上月共 14 条、展示 10 条，未发起业务写操作。

## 检索实验

[逐条检索结果](verification/decision-v2/retrieval.json) · [问题与标注](../evals/retrieval_benchmark_cases.jsonl) · [检索实现](../agent-service/src/factorypilot/retrieval.py)

在 30 份合成文档上，用 10 个有答案的问题及 4 个无关问题比较，取前 4 个结果。BGE 使用本地 `bge-small-zh-v1.5`，向量维度 512，余弦相似度门槛 0.35。下表只评估检索，未测试 Milvus 服务性能和回答准确性。

| 方法 | 正例命中 | 平均 Recall@4 | MRR@4 | 无关问题返回空 |
| --- | ---: | ---: | ---: | ---: |
| 原关键词计数 | 8/10 | 0.80 | 0.800 | 4/4 |
| 中文 BM25 | 10/10 | 1.00 | 1.000 | 4/4 |
| BGE | 9/10 | 0.90 | 0.900 | 4/4 |
| BM25 与 BGE 的 RRF 融合 | 9/10 | 0.90 | 0.900 | 4/4 |
| 融合后按标题与正文覆盖度重排 | 10/10 | 1.00 | 0.925 | 4/4 |

**如何取舍**　这个小样本里，BM25 的首条相关结果排名最好。默认演示沿用 BM25。向量检索适合继续用陌生措辞和更多标注文档验证，当前样本不足以证明混合检索更优。重排是可解释的词项匹配，未使用交叉编码器。演示哈希向量的单独结果保存在 JSON 中。

`knowledge_import` 预览 UTF-8 Markdown 按标题分段后的编号。增加 `--apply` 才会写入配置的数据库，替换已有文档需提供 `--expected-version` 和新版本号。导入的 `KB-` 片段仅供参考，无法替代经过审核的处置规范。

```powershell
.\.venv\Scripts\python.exe -m factorypilot.knowledge_import .\README.md --document DEMO --version v1
```

## 验证记录与边界

![离线样本分组和规则对照结果](verification/decision-v2/evaluation.png)

| 检查 | 本次结果 | 方法与证据 |
| --- | ---: | --- |
| Python 测试 | 179 通过 | [决策、审批、故障和恢复用例](../agent-service/tests/test_decision_flow.py)及原有测试，包含模型替身测试 |
| 前端测试 | 20 通过 | [测试目录](../frontend/tests)覆盖 SSE、幂等、操作权限、质检图表和工作台筛选，另通过 TypeScript 和 Vite 构建 |
| 离线合成检查 | 200/200 | [报告](../evals/report.md)和[逐条结果](../evals/report.json)。80 基础、8 边界、112 专项，专项含 20 次本地 LangGraph 运行和 92 个函数断言 |
| 独立流程采样 | 10/10 | [场景及读写工具清单](verification/decision-v2/profile-offline.json)，含只读、批准、拒绝和补证，无外部模型调用 |
| Java 自动化测试 | 工单 32，网关 23 | [六路并发提交同一批次](../mes-core/src/test/java/com/factorypilot/core/DemoInspectionTest.java)和[角色校验](../mes-gateway/src/test/java/com/factorypilot/gateway/SecurityIntegrationTest.java)等均通过 |
| Java 网关、H2 与 SQLite | 15/15 | [记录](verification/decision-v2/java-acceptance.json)，覆盖重启、并发领单、审批摘要、写入回读、质检事件投递与计数重置 |
| MySQL 8 与 MCP | 8/8 | [记录](verification/decision-v2/mysql-mcp.json)，真实 MySQL、三个 MCP HTTP 服务、Java 工单、执行代际拦截与月度只读查询 |
| Celery 与 Redis 恢复 | 5/5 | [记录](verification/decision-v2/task-recovery.json)，断开 Broker、强停 Worker、过期租约恢复，最终写入 1 张工单 |
| 双网关与限流 | 6/6 | [记录](verification/decision-v2/redis-admission.json)，含容量、幂等、Redis 中断与恢复 |
| Redis 通知、SSE 与 A2A | 6/6 | [记录](verification/decision-v2/redis-runtime.json)，进程停启、SQL 事件补发与降级 |
| 登录浏览器验收 | 通过 | [脚本](../scripts/verify_console.mjs)覆盖登录、审批与驳回、刷新恢复、关联工单往返、双账号验收和六批质检、拆分只读任务、评测明细、快捷键、按任务查审计及 320–1600 像素布局。可查看[各端界面与离线演示](verification/decision-v2/figma/README.md)。 |

不同套件有重叠，不能把数量相加当成独立事故样本。12 个不应生成光学处置方案的构造反例中，按关键词和置信度模拟的简化规则误提案 11 次，证据复核后为 0 次。该对照只评估是否生成待审批方案，不执行写入。引用 ID 能定位原文，事实忠实度仍未独立评审。当前只支持 LM-5000 光学维修与加严抽检这一类受控计划，跨设备联合因果推理未实现。

### 复现命令

在根目录执行，按需选择。`-CheckUI` 需要 Node 22+ 和本机 Chrome 或 Edge，会自动创建隔离数据，检查完成后关闭本次服务。服务使用 5173、8000、8080 和 8082 端口，与手动演示分开运行。

```powershell
$py = '.\.venv\Scripts\python.exe'
$tmp = '.test-tmp\pytest-' + [guid]::NewGuid().ToString('N')
& $py -m pytest agent-service\tests -q --basetemp=$tmp
& $py evals\evaluate.py
& $py evals\profile_benchmark.py --output .test-tmp\profiles-offline.json
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run build
.\scripts\run-local.ps1 -CheckUI -SkipBuild
```

以下命令使用本机已有的 Java 21、Redis 和 MySQL 二进制文件，脚本会创建独立实例。在其他机器上请按 `--help` 指定工具路径。BGE 实验另需 `agent-service[semantic]` 和本地模型权重。

```powershell
& $py scripts\verify_local_stack.py --java 'C:\Program Files\Java\jdk-21\bin\java.exe'
& $py scripts\verify_task_recovery.py
& $py scripts\verify_redis_runtime.py
& $py scripts\verify_redis_ai.py
$evidence = Join-Path $env:TEMP ('fp-mcp-' + [guid]::NewGuid().ToString('N'))
& $py scripts\verify_mysql_admission_fence.py --output $evidence
& $py evals\retrieval_benchmark.py --model-path .test-tmp\models\bge-small-zh-v1.5 --output .test-tmp\retrieval.json
```

## 项目摘要

**FactoryPilot｜MES 生产异常诊断与处置 Agent**　Python、FastAPI、LangGraph、MCP、React、TypeScript、Spring Boot、MySQL

- **诊断与检索**　LangGraph 按需并行采集四类证据，支持 BGE 与 BM25 混合检索。系统结合批次统计、同期告警与 SOP 复核根因假设，证据不足时限制写入。
- **审批与执行**　React 工作台通过 SSE 展示诊断进度和证据。主管核对计划后，MCP 工具复核权限与参数，系统回读 Java 工单与抽检配置，并跟踪维修验收后的质检结果。
- **恢复与评测**　Celery、Redis 和 SQL 租约支持任务故障恢复。200 项离线合成检查全部通过。在其中 12 个反例中，简化规则误提案 11 次，增加证据复核后为 0 次。
