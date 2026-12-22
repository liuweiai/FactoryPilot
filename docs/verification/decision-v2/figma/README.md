# FactoryPilot 诊断与审批演示

下载后在浏览器中打开 [index.html](index.html)，将六份 SVG 保留在同一目录。上方可切换桌面和手机，方向键可前后切换页面。演示使用合成数据，不需要启动数据库或登录。

| 页面 | 桌面 | 手机 | 演示重点 |
| --- | --- | --- | --- |
| 新建诊断 | [画稿](01-new-diagnosis.svg) | [画稿](04-new-diagnosis-mobile.svg) | 点击“启动诊断”查看 2 号线示例。 |
| 诊断结果 | [画稿](02-diagnosis.svg) | [画稿](05-diagnosis-mobile.svg) | 先核对稳定期 98.12% 和异常期 91.44%，再看同时段告警。镜片污染仍需现场确认。 |
| 主管审批 | [画稿](03-review.svg) | [画稿](06-review-mobile.svg) | 从结果页点“进入审批”，核对工单、设备与 10 分钟抽检周期。点右上角 × 或按 Esc 返回。 |

离线版只演示以上导航。“批准模拟执行”和“拒绝并安全终止”不提交决定。要输入问题、打开证据、核对工单或模拟质检，请按[本地运行指南](../../../FACTORYPILOT_UPGRADE.md#三分钟演示)启动服务。

## 实际控制台截图

| 功能 | 桌面 | 手机 |
| --- | --- | --- |
| 新建诊断 | [输入和示例](../start-1440.png) | [模式切换](../start-390.png) |
| 诊断结果 | [完整首屏](../pending.png) · [笔记本首屏](../pending-1366.png) | [审批入口](../pending-mobile.png) |
| 证据与审批 | [引用详情](../citation.png) · [参数核对](../approval.png) | [证据](../evidence-mobile.png) · [审批](../mobile-approval.png) |
| 任务与工单 | [关联工单](../work-order.png) | [任务列表](../tasks-mobile.png) · [维修工单](../orders-mobile.png) |
| 工具审计 | [审计记录](../audit.png) | [审计记录](../audit-mobile.png) |
| 质检 | [录入](../quality.png) · [趋势](../recovery-chart.png) | [质检记录](../quality-mobile.png) |

实际控制台支持 Ctrl + K 搜索历史任务，在问题输入框按 Ctrl + Enter 提交。演示时可以从执行流程进入“本次工具审计”，查看当前诊断的工具调用。画稿与截图来自不同轮次的本地演示，任务编号和时间会变化。
