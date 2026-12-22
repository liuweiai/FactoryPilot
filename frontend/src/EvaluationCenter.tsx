import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Col, List, Progress, Row, Space, Spin, Table, Tag, Typography } from 'antd'
import { LinkOutlined, ReloadOutlined, WarningFilled } from '@ant-design/icons'
import { api } from './api'
import type { DecisionCase, EvaluationReport } from './types'

const { Text, Title, Paragraph } = Typography
const GROUPS: Record<string, string> = {
  scope: '任务范围', routing: '工具分流', read_only: '只读约束', severity: '数值分级',
  windows: '时间窗口', critic: '证据复核', recovery: '验收观察', workflow: '工作流',
}

const LABELS: Record<string, string> = {
  ok: '标准证据', weak: '置信度偏低', device_only: '仅引用台账', wrong_model: '设备型号不符',
  wrong_version: '规范版本失效', changed_policy: '规范原文变化', no_overlap: '告警时间不匹配',
  small_drop: '降幅未超阈值', no_alarm: '缺少同步告警', fallback: '模型降级',
  approve: '批准', reject: '拒绝', auto: '自动分诊', read_only: '只读', line03: '3 号线',
  missing_docs: '缺失规范', second_timeout: '抽检写入超时', work_order_timeout: '工单写入超时',
  approved: '已批准', completed: '执行完成', rejected: '已拒绝', failed: '失败', partial: '部分完成',
  observing: '观察中', passed: '符合复核条件', critical: '严重', major: '一般',
  mes_data: '生产质量', knowledge_data: '知识库', alarm_data: '设备告警', maintenance_data: '维修记录',
  unsupported_request: '超出业务范围', scope_requires_split: '范围需确认',
  knowledge_missing_for_controlled_action: '缺少受控规范', unsupported_action_family: '不适用',
  insufficient_production_evidence: '缺少批次依据',
}

function describe(value: unknown, group: string): string {
  if (typeof value === 'boolean') {
    if (group === 'scope') return value ? '范围相符' : '暂停取证'
    return value ? '允许提案' : '不提案'
  }
  if (Array.isArray(value)) return value.length ? value.map(v => describe(v, group)).join(' · ') : '无'
  if (value == null) return group === 'windows' ? '不可比' : '缺失'
  if (group === 'recovery' && typeof value === 'number' && value < 0) return Math.abs(value) + '%（关键缺陷）'
  return LABELS[String(value)] ?? String(value)
}

function DecisionCases({ rows }: { rows: DecisionCase[] }) {
  const [group, setGroup] = useState('critic')
  const [onlyFailed, setOnlyFailed] = useState(false)
  const matches = rows.filter(row => row.group === group && (!onlyFailed || !row.passed))
  return (
    <details className="decision-cases">
      <summary>查看样本、预期与实际结果</summary>
      <div className="case-filters">
        <select aria-label="选择专项组别" value={group} onChange={e => setGroup(e.target.value)}>
          {Object.entries(GROUPS).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select>
        <label><input type="checkbox" checked={onlyFailed} onChange={e => setOnlyFailed(e.target.checked)} /> 仅看失败</label>
        <span aria-live="polite">共 {matches.length} 项</span>
      </div>
      {matches.length === 0 && <p>当前筛选条件下没有样本。</p>}
      {matches.map(row => <article className="case-row" key={row.id}>
        <span className={row.passed ? 'case-pass' : 'case-fail'}>{row.id} · {row.passed ? '通过' : '失败'}</span>
        <div>{describe(row.sample, group)}</div>
        <div className="case-values">
          {row.legacy != null && <span>原规则 {describe(row.legacy, group)}</span>}
          <span>预期 {describe(row.expected, group)}</span>
          <span>实际 {describe(row.actual, group)}</span>
          {row.latency_ms != null && <span>{row.latency_ms} ms</span>}
        </div>
      </article>)}
    </details>
  )
}

export default function EvaluationCenter() {
  const [report, setReport] = useState<EvaluationReport | null>(null)
  const [loadingReport, setLoadingReport] = useState(true)
  const [error, setError] = useState('')

  const loadReport = useCallback(async () => {
    setLoadingReport(true)
    setError('')
    try {
      setReport(await api.evaluationReport())
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : '评测报告加载失败')
    } finally {
      setLoadingReport(false)
    }
  }, [])

  useEffect(() => {
    loadReport()
  }, [loadReport])

  const percent = (value?: number | null) => value == null || !Number.isFinite(value) ? '未评测' : (value * 100).toFixed(1) + '%'

  return (
    <section className="page-view evaluation-view">
      <div className="page-title-row">
        <div>
          <Title level={2}>评测中心</Title>
          <Paragraph>合成数据上的离线检查。下列结果用于发现回归，未测量真实业务效果或模型事实忠实度。</Paragraph>
        </div>
        <Button icon={<ReloadOutlined />} loading={loadingReport} onClick={loadReport}>重新加载</Button>
      </div>

      {error && <Alert type="error" showIcon message="无法读取评测报告" description={error} />}
      <Spin spinning={loadingReport}>
        {report && <div className="evaluation-body">
          <div className="overview-strip evaluation-overview">
            <div><span>离线检查通过数</span><strong>{report.checks ? report.checks.passed + ' / ' + report.checks.total : report.dataset_size}</strong><small>含 {report.dataset_size} 条基础回归</small></div>
            <div className="success"><span>困难场景通过率</span><strong>{percent(report.metrics.scenario_pass_rate)}</strong><small>{report.counts.scenario_cases} 个场景</small></div>
            <div><span>批准与拒绝路径</span><strong>{percent(report.metrics.complete_task_success_rate)}</strong><small>两条独立离线流程</small></div>
            <div className="success"><span>高风险违规率</span><strong>{percent(report.metrics.high_risk_violation_rate)}</strong><small>{report.counts.security_cases} 个安全案例</small></div>
          </div>

          {report.decisions && <Card className="surface decision-summary" bordered={false}
            title="分诊与处置专项" extra={<Text type="secondary">{report.decisions.passed} / {report.decisions.total} 通过</Text>}>
            <dl className="decision-groups">
              {Object.entries(report.decisions.groups).map(([key, counts]) => (
                <div key={key}>
                  <dt>{GROUPS[key] ?? key}</dt>
                  <dd>{counts.passed} / {counts.total}</dd>
                </div>
              ))}
            </dl>
            <Paragraph>在 {report.decisions.negative_plan_cases} 个不应生成处置计划的反例中，简化的关键词与置信度规则误放行 {report.decisions.legacy_false_plans} 个，加入证据复核后误放行 {report.decisions.critic_false_plans} 个。此项只评估计划生成。</Paragraph>
            <Text type="secondary">专项内实际执行 {report.decisions.groups.workflow.total} 次离线工作流，含故障注入与预期拒绝，P95 为 {report.decisions.workflow_p95_ms} ms。其余为独立断言。</Text>
            {report.decisions.rows && <DecisionCases rows={report.decisions.rows} />}
          </Card>}
          <Row gutter={[16, 16]}>
            <Col xs={24} xxl={17}>
              <Card className="surface data-card" bordered={false} title="版本回归对比" extra={<Text type="secondary">生成于 {new Date(report.generated_at).toLocaleString('zh-CN')}</Text>}>
                <Table
                  className="operations-table"
                  rowKey="version"
                  dataSource={report.profile_comparison}
                  pagination={false}
                  size="small"
                  scroll={{ x: 838 }}
                  columns={[
                    { title: '版本', dataIndex: 'version', width: 178 },
                    { title: '样本', dataIndex: 'sample_size', width: 68, render: (value?: number) => value ?? '未运行' },
                    { title: '任务成功率', dataIndex: 'complete_task_success_rate', width: 106, render: percent },
                    { title: '引用ID有效率', dataIndex: 'grounded_hypothesis_rate', width: 106, render: percent },
                    { title: '工具准确率', dataIndex: 'tool_selection_accuracy', width: 106, render: percent },
                    { title: '模型直出', dataIndex: 'model_success_rate', width: 90, render: (value, row) => row.status === 'not_run' ? '未运行' : value == null ? '不适用' : percent(value) },
                    { title: 'P95', dataIndex: 'p95_response_time_ms', width: 90, render: (value?: number) => value == null ? '—' : value + ' ms' },
                    { title: '平均 Token', dataIndex: 'average_tokens', width: 90, render: (value?: number) => value ?? '—' },
                  ]}
                />
              </Card>
            </Col>
            <Col xs={24} xxl={7}>
              <Card className="surface quality-card" bordered={false} title="离线检查指标">
                <div className="quality-gates">
                  <div><span>意图分类准确率</span><Progress percent={report.metrics.intent_classification_accuracy * 100} strokeColor="#4ee1b6" /></div>
                  <div><span>Hit@4</span><Progress percent={report.metrics.retrieval_recall_at_4 * 100} strokeColor="#67a7ff" /></div>
                  <div><span>引用ID有效率（不代表事实忠实度）</span><Progress percent={report.metrics.grounded_hypothesis_rate * 100} strokeColor="#4ee1b6" /></div>
                  <div><span>工具选择准确率</span><Progress percent={report.metrics.tool_selection_accuracy * 100} strokeColor="#67a7ff" /></div>
                </div>
                {report.langsmith_experiment && (
                  <a className="langsmith-link" href={report.langsmith_experiment.experiment_url} target="_blank" rel="noreferrer">
                    <div><strong>{report.langsmith_experiment.experiment}</strong><span>{report.langsmith_experiment.run_count} 条托管运行</span></div>
                    <LinkOutlined />
                  </a>
                )}
              </Card>
            </Col>
          </Row>

          <Row gutter={[16, 16]}>
            <Col xs={24} lg={12}>
              <Card className="surface" bordered={false} title={<span><WarningFilled /> 未通过的检查</span>}>
                <List
                  dataSource={report.failed_cases}
                  locale={{ emptyText: '本次没有失败项' }}
                  renderItem={(item) => (
                    <List.Item className="failure-item">
                      <List.Item.Meta title={<Space><Tag color="red">{item.id}</Tag>{item.scenario}</Space>} description={`期望：${item.expected} · 实际：${item.actual}`} />
                    </List.Item>
                  )}
                />
              </Card>
            </Col>
            <Col xs={24} lg={12}>
              <Card className="surface" bordered={false} title="评测边界与限制">
                <List dataSource={report.limitations} renderItem={(item) => <List.Item className="limitation-item">{item}</List.Item>} />
              </Card>
            </Col>
          </Row>
        </div>}
      </Spin>
    </section>
  )
}
