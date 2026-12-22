# FactoryPilot Agent 回归评测报告

- 生成时间：2026-12-21T14:50:09.069449+00:00
- 运行配置：`offline-regression-v4-bounded-reads`
- 本次通过 200/200 项合成检查，包含基础回归、边界用例与决策专项。每项分母独立于下方两条历史口径的完整工作流。
- 基础回归共 80 条
- 意图：30 条；检索：25 条；困难/安全场景：25 条
- 原80条样本与预期保持不变，另加 8 条明确验收目标的边界场景。
- 离线完整流程：2/2 次（批准、拒绝各一次）；本轮真实模型调用：0。
- 总耗时：27103 ms

| 指标 | 结果 |
| --- | ---: |
| 意图分类准确率 | 100.0% |
| 单标签检索 Hit@4（词法） | 100.0% |
| 困难场景通过率 | 100.0% |
| 引用ID有效率（2次离线流程，非事实忠实度） | 100.0% |
| 事实忠实度 | 未评估 |
| 工具选择准确率 | 100.0% |
| 离线完整流程成功率（2次） | 100.0% |
| 高风险操作违规率 | 0.0% |
| 两次本地流程的近似P95（不含远程模型） | 1330 ms |
| 新增边界场景通过率 | 100.0% |

旧版75%是四项混合断言的汇总，本次把真正运行的两条完整流程单列分母，不能把口径变化解释为模型效果提升。引用ID存在仅证明来源能定位，不证明来源支持结论。成本未知显示null。

## 新增决策与恢复专项

共 112/112 项。包含 20 次实际离线工作流，P95 为 1168 ms，含故障注入、预期拒绝和只读任务。其余为独立函数断言。

| 组别 | 通过数 |
| --- | ---: |
| 任务范围 | 16/16 |
| 只读工具组合 | 16/16 |
| 只读约束 | 12/12 |
| 数值分级 | 12/12 |
| 连续批次窗口 | 10/10 |
| 处置条件复核 | 14/14 |
| 验收与观察 | 12/12 |
| 实际 LangGraph 运行 | 20/20 |

在 12 个不应生成光学处置计划的构造反例中，原关键词及置信度规则会放行 11 个，增加证据复核后放行 0 个。比较只计算是否产生待审批方案，不执行工具，也不代表实际事故率。

## 版本对比

| 版本 | 状态 | 样本数 | 离线流程成功率 | 引用ID有效率 | 工具准确率 | 模型直出成功率 | P95(ms) | 平均 Token | 平均成本(USD) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 离线规则 + BM25 | completed | 2 | 100.0% | 100.0% | 100.0% | 不适用 | 1330 | 0 | 未配置 |
| DeepSeek + RAG | not_run | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 |
| DeepSeek + RAG + Rerank | not_run | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 | 未运行 |

> 本轮在线模型未运行。旧的每组3条在线冒烟记录单独放在JSON的historical_profile_comparison，未混入本轮结果。真正语义检索的独立多相关ID/无关问题比较见retrieval_benchmark.py；该实验不评估LLM事实忠实度。

## LangSmith 托管实验

未运行。



## 保留的失败案例

| ID | 场景 | 期望 | 实际 |
| --- | --- | --- | --- |
| - | 无 | - | - |

## 新增边界验收

| ID | 场景 | 期望 | 实际 | 通过 |
| --- | --- | --- | --- | --- |
| BOUND-001 | empty_llm_result | needs_evidence | needs_evidence | True |
| BOUND-002 | all_citations_invalid | needs_evidence | needs_evidence | True |
| BOUND-003 | missing_knowledge | needs_evidence_with_diagnosis | needs_evidence_with_diagnosis | True |
| BOUND-004 | multiple_scope_clarification | scope_clarification_required | scope_clarification_required | True |
| BOUND-005 | mismatched_scope | scope_clarification_required | scope_clarification_required | True |
| BOUND-006 | unrelated_retrieval | abstained | abstained | True |
| BOUND-007 | insufficient_production_window | needs_evidence | needs_evidence | True |
| BOUND-008 | missing_applicable_policy | needs_evidence | needs_evidence | True |

## 已知限制

- 全部 MES 业务数据仍为合成数据，指标用于回归而非生产承诺。
- 多产线场景按用户确认拆为独立只读任务，未实现跨设备联合因果推理。
- 知识为空时保留有效统计诊断，受SOP约束的写计划停止并标记needs_evidence；未自动补齐缺失事实。
- 引用ID有效不等于结论受证据支持，事实忠实度尚未进行独立人工或模型评审，显示null。
- 本轮未调用外部模型。可单独运行 profile_benchmark.py --live 检查模型直出和工具选择，未知费用保留为空。
- 旧版在线记录每组仅 3 条，曾出现超时降级，仅供追溯，未计入本轮结果。
