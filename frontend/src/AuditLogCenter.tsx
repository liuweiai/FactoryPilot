import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Grid, Table, Tag, Typography } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { api } from './api'
import { CompactRecords, RecordFilters } from './RecordTools'
import { auditResult, filterRecords } from './workspaceRecords'
import type { AuditLog } from './types'

const options = {all: '全部结果', success: '成功或通过', failure: '失败或阻断', rejected: '人工拒绝', other: '其他结果'}
const pageSize = 12
const shortRun = (id: string) => 'RUN ' + id.slice(0, 8).toUpperCase()
const time = (date: string) => new Date(date).toLocaleString('zh-CN', {hour12: false})
const duration = (ms?: number) => ms == null ? '—' : ms + ' ms'

function ResultTag({ outcome }: {outcome: string}) {
  const result = auditResult(outcome)
  return <Tag color={result.color} title={outcome}>{result.label}</Tag>
}

function AuditParameters({ row }: {row: AuditLog}) {
  return <details className="audit-parameters">
    <summary>查看参数与原始结果</summary>
    <div>任务编号 {row.run_id}</div>
    <div>调用结果 {row.outcome}</div>
    <pre>{JSON.stringify(row.parameters, null, 2)}</pre>
  </details>
}

type AuditProps = {
  runId?: string
  onClearScope: () => void
  onOpen: (id: string) => void
}

export function AuditLogCenter({ runId, onClearScope, onOpen }: AuditProps) {
  const [logs, setLogs] = useState<AuditLog[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')
  const [result, setResult] = useState('all')
  const [page, setPage] = useState(1)
  const compact = Grid.useBreakpoint().md === false

  const refresh = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setLogs(await api.listAuditLogs(200, runId))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '审计记录加载失败')
    } finally {
      setLoading(false)
    }
  }, [runId])

  useEffect(() => { void refresh() }, [refresh])

  const tools = new Set(logs.map(item => item.tool)).size
  const failed = logs.filter(item => auditResult(item.outcome).kind === 'failure').length
  const average = logs.length ? Math.round(logs.reduce((sum, item) => sum + item.duration_ms, 0) / logs.length) : null
  const { matches, page: current, items } = filterRecords(logs, search,
    row => result === 'all' || auditResult(row.outcome).kind === result,
    row => [row.run_id, 'RUN ' + row.run_id, row.actor, row.tool, row.operation, row.outcome, auditResult(row.outcome).label],
    page, pageSize)
  const empty = logs.length ? '没有匹配的记录，请调整筛选条件。' : '当前范围暂无审计记录。'

  return <section className="page-view audit-view">
    <div className="page-title-row">
      <div>
        <Typography.Title level={2}>审计日志</Typography.Title>
        <Typography.Paragraph>追溯工具调用和审批结果，展开一条记录核对原始参数。</Typography.Paragraph>
      </div>
      <Button icon={<ReloadOutlined />} loading={loading} onClick={refresh}>刷新日志</Button>
    </div>
    {runId && <div className="audit-scope">
      <span>仅查看 {shortRun(runId)}</span>
      <button type="button" onClick={() => onOpen(runId)}>返回诊断</button>
      <button type="button" onClick={onClearScope}>查看全部任务日志</button>
    </div>}
    {error && <Alert type="error" showIcon message="无法更新审计记录，已有日志可能不是最新状态。" description={error} />}
    <div className="overview-strip">
      <div><span>审计事件</span><strong>{logs.length}</strong><small>{runId ? '本任务' : '全部任务'}最近 200 条</small></div>
      <div><span>涉及工具</span><strong>{tools}</strong><small>按工具名称去重</small></div>
      <div><span>失败或阻断</span><strong>{failed}</strong><small>不计入人工拒绝</small></div>
      <div><span>平均耗时</span><strong>{duration(average ?? undefined)}</strong><small>单次调用</small></div>
    </div>
    <Card className="surface data-card" bordered={false}>
      <RecordFilters id="audit-search" label="搜索日志" placeholder="搜索任务编号、执行者、工具或操作"
        selectLabel="按调用结果筛选" search={search} filter={result} options={options} count={matches.length}
        onChange={(text, value) => {setSearch(text); setResult(value); setPage(1)}} />
      {compact ? <CompactRecords label="审计记录" count={matches.length} page={current} size={pageSize}
        empty={empty} onPage={setPage} loading={loading}>
        {items.map(row => <li className="audit-record" key={row.id}>
          <div className="record-meta"><ResultTag outcome={row.outcome} />{time(row.created_at)} · {duration(row.duration_ms)}</div>
          <strong>{row.operation}</strong>
          <div className="record-meta">{row.tool} · {row.actor}</div>
          <button type="button" className="run-link" onClick={() => onOpen(row.run_id)}>{shortRun(row.run_id)}</button>
          <AuditParameters row={row} />
        </li>)}
      </CompactRecords> : <Table<AuditLog> className="operations-table audit-table" rowKey="id"
        loading={loading} dataSource={matches} locale={{emptyText: empty}}
        pagination={{current, onChange: setPage, pageSize, showSizeChanger: false, hideOnSinglePage: true}}
        scroll={{x: 970}}
        columns={[
          { title: '时间 / 任务', width: 194, render: (_, row) => <div className="table-primary">
            <time>{time(row.created_at)}</time>
            <button type="button" className="run-link" onClick={() => onOpen(row.run_id)}>{shortRun(row.run_id)}</button>
          </div> },
          { title: '工具 / 执行者', width: 165, render: (_, row) => <div className="table-primary">
            <strong>{row.tool}</strong><span>{row.actor}</span>
          </div> },
          { title: '操作', dataIndex: 'operation', width: 205 },
          { title: '结果', dataIndex: 'outcome', width: 134, render: (value: string) => <ResultTag outcome={value} /> },
          { title: '耗时', dataIndex: 'duration_ms', width: 90, render: duration },
          { title: '受控参数', width: 182, render: (_, row) => <AuditParameters row={row} /> },
        ]}
      />}
    </Card>
  </section>
}
