import { useState } from 'react'
import { Alert, Button, Space, Tag, Typography } from 'antd'
import { FileSearchOutlined, ReloadOutlined } from '@ant-design/icons'

import type { ActionItem, Evidence, RunDetail } from './types'
import { QualityObservation } from './QualityObservation'

const sourceNames: Record<string, string> = {
  mes_data: '生产质量', maintenance_data: '维修记录', alarm_data: '设备告警', knowledge_data: 'SOP 与手册',
  retrieve_policy: '适用规范', expand_alarms: '近 7 天告警',
}
const parameters: Record<string, string> = {
  device_id: '设备编号', priority: '优先级', title: '工单标题', description: '工单内容',
  line_id: '目标产线', interval_minutes: '抽检周期',
}

export function ActionParameters({ item }: { item: ActionItem }) {
  return (
    <dl className="action-parameters">
      {Object.entries(item.parameters).map(([key, value]) => (
        <div key={key}>
          <dt>{parameters[key] ?? key}</dt>
          <dd>{String(value)}{key === 'interval_minutes' && ' 分钟'}</dd>
        </div>
      ))}
    </dl>
  )
}

export function Citations({ ids, sources }: { ids: string[]; sources: Evidence[] }) {
  const [active, setActive] = useState<string | null>(null)
  const selected = sources.find(item => item.id === active)
  const [expanded, setExpanded] = useState(false)
  const visible = expanded ? ids : ids.slice(0, 4)
  return (
    <div className="citations">
      <div className="citation-actions">
        {visible.map(id => {
          const source = sources.find(item => item.id === id)
          return (
            <button type="button" key={id} disabled={!source} aria-expanded={active === id}
              title={source?.title ?? '原始证据不可用'} onClick={() => setActive(active === id ? null : id)}>
              <FileSearchOutlined />{id}
            </button>
          )
        })}
        {ids.length > 4 && <button className="more-citations" type="button" aria-expanded={expanded}
          onClick={() => { if (expanded && active && !ids.slice(0,4).includes(active)) setActive(null); setExpanded(!expanded) }}>
          {expanded ? '收起引用' : '另有 ' + (ids.length - 4) + ' 条'}
        </button>}
      </div>
      {selected && <div className="citation-excerpt" aria-live="polite">
        <strong>{selected.title}</strong>
        <p>{selected.excerpt}</p>
        <span>{selected.source_ref}</span>
      </div>}
    </div>
  )
}

export function DiagnosisOutcome({ run, onFollowUp, onRefresh, onOpenOrder, refreshRun, allowDemoInspection }: {
  run: RunDetail
  refreshRun: (id: string) => Promise<RunDetail>
  allowDemoInspection: boolean
  onFollowUp: (child?: {line_id: string; query: string}) => void
  onRefresh: () => void
  onOpenOrder?: (id: string) => void
}) {
  const { read_plan: plan, replan, evidence_assessment: assessment, verification } = run.state
  const model = assessment?.model
  const options = assessment?.split_options ?? []
  const clarification = run.status === 'needs_evidence'
  const verified = verification?.write_state_verified
  const readback = verification?.readback
  const orderId = readback?.work_order_id
  const linkedOrder = orderId && run.state.action_results?.some(item =>
    item.backend === 'java' && item.work_order_id === orderId)
  const recovery = run.state.production_analysis?.recovery_validation
  const failed = run.status === 'failed'
  const readOnly = run.report?.outcome === 'read_only'
  return <>
    {plan && <div className="read-trace">
      <Space wrap>
        <Tag color={plan.intent === 'propose' ? 'orange' : 'blue'}>
          {{ lookup: '只读查询', diagnose: '只读分析', propose: '处置评估', clarify: '等待澄清' }[plan.intent]}
        </Tag>
        {plan.collectors.length > 0 && <span>{plan.collectors.map(name => sourceNames[name]).join(' · ')}</span>}
        {replan && replan.selected.length > 0 && <span>补查了{replan.selected.map(name => sourceNames[name]).join('、')}</span>}
        {model && <span>{model.degraded ? '模型降级，供人工参考' : model.real_model_called ? model.model_source : '离线规则推理'}</span>}
      </Space>
      <Space wrap>
        {run.report && !options.length && <Button type="link" size="small" onClick={() => onFollowUp()}>{clarification ? '修改后重提' : '基于此任务追问'}</Button>}
        {linkedOrder && orderId && onOpenOrder && <Button type="link" size="small" className="open-linked-order"
          onClick={() => onOpenOrder(orderId)}>查看关联工单</Button>}
        {verified && <Button type="link" size="small" icon={<ReloadOutlined />} onClick={onRefresh}>刷新质检</Button>}
      </Space>
    </div>}
    {clarification && <Alert type="warning" showIcon className="outcome-alert"
      message={assessment?.status === 'scope_requires_split' ? '产线或设备范围不一致，未发起取证' : '证据不足，未生成写操作计划'}
      description={<>
        <ul>{(assessment?.next_steps ?? ['核对任务范围并补充证据后重新提交。']).map(step => <li key={step}>{step}</li>)}</ul>
        {options.length > 0 && <Space wrap className="split-actions">
          {options.map(option => <Button size="small" key={option.line_id} onClick={() => onFollowUp(option)}>
            选择 {option.line_id} 只读诊断
          </Button>)}
        </Space>}
      </>} />}
    {readOnly && assessment?.reasons?.includes('invalid_citations') && <Alert type="warning" showIcon className="outcome-alert"
      message="模型引用中包含未提供的证据，已过滤无效编号。请人工核查其余来源。" />}
    {readOnly && <Alert type="info" showIcon className="outcome-alert" message={run.report?.conclusion} />}
    {failed && !verification && <Alert type="error" className="outcome-alert" showIcon message="执行未完成，请查看工作流与审计记录，再决定是否重试。" />}
    {verification && <Alert showIcon className="outcome-alert"
      type={!verified || recovery?.status === 'conflict' ? 'error' : recovery?.status === 'failed' ? 'warning' : recovery?.status === 'passed' ? 'success' : 'info'}
      message={verification.note}
      description={<>
        {readback && <div>
          <strong>工单</strong> {readback.work_order_id ?? '未确认'} · <strong>当前抽检周期</strong> {readback.actual_inspection_interval_minutes != null ? readback.actual_inspection_interval_minutes + ' 分钟' : '未确认'}
          {readback.inspection_audit_confirmed === false && ' · 本任务抽检变更未确认'}
        </div>}
        {verification.execution_failure && <div>中断前收到 {verification.execution_failure.completed_count} 项回执，已停止后续写入。</div>}
        {verification.next_steps?.map(step => <div key={step}>{step}</div>)}
        {recovery?.accepted_at && <Typography.Text>验收于 {new Date(recovery.accepted_at).toLocaleString('zh-CN')} · 已记录 {recovery.total_batches} 批</Typography.Text>}
      </>} />}
    {verified && linkedOrder && orderId && onOpenOrder && recovery &&
      <QualityObservation key={run.id} runId={run.id} orderId={orderId} recovery={recovery}
        refreshRun={refreshRun} allowDemoInspection={allowDemoInspection} />}
  </>
}
