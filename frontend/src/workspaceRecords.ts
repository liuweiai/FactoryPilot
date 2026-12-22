import type { RunDetail, TimelineEvent } from './types'

export type AuditKind = 'success' | 'failure' | 'rejected' | 'other'

export function auditResult(outcome: string): {kind: AuditKind; label: string; color: string} {
  if (outcome === 'rejected') return {kind: 'rejected', label: '人工拒绝', color: 'gold'}
  if (outcome === 'approved') return {kind: 'success', label: '审批通过', color: 'green'}
  const success = /^success(?::(\d+))?$/.exec(outcome)
  if (success) return {kind: 'success', label: success[1] ? '成功 · ' + success[1] + ' 条' : '成功', color: 'green'}
  if (/fail|error|denied|blocked/i.test(outcome)) {
    return {kind: 'failure', label: /denied|blocked/i.test(outcome) ? '已阻断' : '执行失败', color: 'red'}
  }
  return {kind: 'other', label: outcome, color: 'default'}
}

// Client-side filters apply only to the recent records returned by the API.
export function filterRecords<T>(
  records: T[], search: string, accepts: (row: T) => boolean, fields: (row: T) => string[],
  requestedPage: number, size: number,
) {
  const term = search.trim().toLowerCase()
  const matches = records.filter(row => accepts(row) && (!term || fields(row).some(value => value.toLowerCase().includes(term))))
  const page = Math.max(1, Math.min(requestedPage, Math.ceil(matches.length / size)))
  return { matches, page, items: matches.slice((page - 1) * size, page * size) }
}

const groups = [
  ['接收与分诊', 'request', 'queue', 'triage'],
  ['数据取证', 'mes_data', 'alarm_data', 'knowledge_data', 'maintenance_data', 'after_collect'],
  ['统计与补查', 'statistical_analysis', 'replan', 'supplement', 'updated_statistics', 'graph_knowledge', 'vendor_expert'],
  ['根因与证据复核', 'rca', 'critic'],
  ['处置方案', 'plan'],
  ['人工审批', 'approval', 'approval_queue', 'approval_decision', 'reject'],
  ['执行与回读', 'execute', 'maintenance_receipt', 'inspection_receipt', 'verify', 'verification_failed'],
  ['诊断报告', 'needs_evidence', 'report'],
  ['工单跟踪', 'work_order'],
  ['验收后质检', 'quality_batch'],
]

export function summarizeStages(events: TimelineEvent[]) {
  const rows = groups.map(([title, ...steps]) => {
    const matches = events.filter(e => steps.includes(e.step))
    if (!matches.length) return null
    const current = Array.from(new Map(matches.map(e => [e.step, e])).values())
    const meaningful = current.filter(e => e.status !== 'skipped').sort((a, b) => a.id - b.id)
    const latest = meaningful[meaningful.length - 1] ?? matches[matches.length - 1]
    const item = current.find(e => e.status === 'failed') ??
      (latest.step === 'approval_decision' || latest.step === 'reject' ? latest : current.find(e => e.status === 'running')) ??
      latest
    return { ...item, title, detail: item.status === 'skipped' ? '本次未使用' : item.detail }
  }).filter((row): row is TimelineEvent => row !== null)
  const unknown = events.filter(event => !groups.some(([, ...steps]) => steps.includes(event.step)))
  return [...rows, ...unknown].sort((a,b) => a.id - b.id)
}

export function stageDescription(event: TimelineEvent, run: RunDetail) {
  const { step, status, detail } = event
  const { action_plan, hypotheses, device_id, production_analysis: stats } = run.state
  if (step === 'approval' && status === 'waiting') return '写入前等待主管确认'
  if (status !== 'completed') return detail
  if (step === 'triage' && device_id) return run.line_id + ' · ' + device_id
  if ((step === 'statistical_analysis' || step === 'updated_statistics') &&
    stats?.baseline.average_yield != null && stats.anomaly.average_yield != null) {
    return '批次良率 ' + stats.baseline.average_yield.toFixed(2) + '% → ' + stats.anomaly.average_yield.toFixed(2) + '%'
  }
  if (step === 'rca' && hypotheses?.length) {
    return hypotheses.length + ' 条根因假设 · 首要置信度 ' + Math.round(hypotheses[0].confidence * 100) + '%'
  }
  if (step === 'plan' && action_plan?.length) {
    const risk = action_plan.some(item => item.risk === 'high') ? '高风险'
      : action_plan.some(item => item.risk === 'medium') ? '中风险' : '低风险'
    return action_plan.length + ' 项操作 · ' + risk + ' · 需主管审批'
  }
  if (step === 'quality_batch' && stats?.recovery_validation.total_batches != null) {
    return '已记录 ' + stats.recovery_validation.total_batches + ' 批质检'
  }
  return detail
}
