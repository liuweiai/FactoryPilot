import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Input,
  List,
  message,
  Modal,
  Progress,
  Row,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd'
import {
  ApiOutlined,
  AuditOutlined,
  CheckCircleFilled,
  DatabaseOutlined,
  FileSearchOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  WarningFilled,
  UserOutlined,
  ToolOutlined,
  LockOutlined,
  ArrowRightOutlined,
} from '@ant-design/icons'

import { api } from './api'
import { WorkspaceNavigation, Brand, STATUS, initialPage } from './Workspace'
import type { WorkspaceView } from './Workspace'
import { DiagnosisComposer, DEFAULT_QUERY, LINES } from './DiagnosisComposer'
import { WorkflowPanel } from './WorkflowPanel'
import { TaskCenter } from './TaskCenter'
import { AuditLogCenter } from './AuditLogCenter'
import { buildYieldSeries } from './yieldSeries'
import { ActionParameters, Citations, DiagnosisOutcome } from './DiagnosisDetails'
import { WorkOrderCenter } from './WorkOrderCenter'
import { cursorFromEvents, subscribeRunEvents } from './runEvents'
import { WorkOrderCommandJournal } from './workOrderCommands'
import type {
  DiagnosisRequest,
  AuthUser,
  Evidence,
  RunDetail,
  RunSummary,
} from './types'

const EvaluationCenter = lazy(() => import('./EvaluationCenter'))
const YieldChart = lazy(() => import('./YieldChart'))
const { Text, Title, Paragraph } = Typography
const { TextArea } = Input

const AUTH_ENABLED = (import.meta.env.VITE_AUTH_ENABLED ?? 'true') === 'true'

function diagnosisJournal(): WorkOrderCommandJournal {
  try { return new WorkOrderCommandJournal(window.sessionStorage) }
  catch { return new WorkOrderCommandJournal() }
}

function App() {
  const [activeView, setActiveView] = useState<WorkspaceView>(initialPage)
  const [composing, setComposing] = useState(false)
  const [auditRunId, setAuditRunId] = useState(() => {
    const id = new URLSearchParams(window.location.search).get('run')
    return activeView === 'audit' && id && /^[a-f0-9]{32}$/.test(id) ? id : undefined
  })
  const [loadError, setLoadError] = useState<{ id: string; reason: string }>()
  const [searchRequest, setSearchRequest] = useState(0)
  const [historyError, setHistoryError] = useState(false)
  const [query, setQuery] = useState(DEFAULT_QUERY)
  const [lineId, setLineId] = useState('LINE-02')
  const [mode, setMode] = useState<DiagnosisRequest['mode']>('auto')
  const [parent, setParent] = useState<string>()
  const [splitLine, setSplitLine] = useState<string>()
  const [run, setRun] = useState<RunDetail | null>(null)
  const [recentRuns, setHistory] = useState<RunSummary[]>([])
  const history = recentRuns.map(item => item.id === run?.id && item.updated_at <= run.updated_at ? run : item)
  const [creating, setCreating] = useState(false)
  const [loading, setLoading] = useState(false)
  const [linkedOrder, setLinkedOrder] = useState<string>()
  const [review, setReview] = useState<RunDetail | null>(null)
  const [deciding, setDeciding] = useState(false)
  const [approver, setApprover] = useState('生产主管-刘工')
  const [comment, setComment] = useState('')
  const [user, setUser] = useState<AuthUser | null>(null)
  const [loginOpen, setLoginOpen] = useState(false)
  const [loginUsername, setLoginUsername] = useState('supervisor')
  const [loginPassword, setLoginPassword] = useState('supervisor123')
  const [loggingIn, setLoggingIn] = useState(false)
  const eventSource = useRef<{ close: () => void } | null>(null)
  const selectedRun = useRef<string | null>(null)
  const initialRun = useRef(new URLSearchParams(window.location.search).get('run'))
  const diagnosisCommands = useRef(diagnosisJournal())

  useEffect(() => {
    const address = new URL(window.location.href)
    address.searchParams.set('view', activeView)
    const id = activeView === 'audit' ? auditRunId
      : activeView === 'console' && !composing ? loadError?.id ?? run?.id ?? initialRun.current : undefined
    if (id && /^[a-f0-9]{32}$/.test(id)) address.searchParams.set('run', id)
    else address.searchParams.delete('run')
    window.history.replaceState(null, '', address)
  }, [activeView, run?.id, composing, auditRunId, loadError?.id])

  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await api.listRuns())
      setHistoryError(false)
    } catch {
      setHistoryError(true)
    }
  }, [])

  const refreshRun = useCallback(async (id: string) => {
    const detail = await api.getRun(id)
    if (selectedRun.current === id) setRun(detail)
    return detail
  }, [])

  const connectEvents = useCallback(
    (id: string, initialCursor = 0) => {
      eventSource.current?.close()
      eventSource.current = subscribeRunEvents(id, {
        url: (after) => api.eventUrl(id, after),
        initialCursor,
        refresh: () => refreshRun(id),
        onDone: () => { void refreshHistory() },
      })
    },
    [refreshHistory, refreshRun],
  )

  useEffect(() => {
    if (AUTH_ENABLED) {
      api.me()
        .then((identity) => {
          setUser(identity)
          refreshHistory()
        })
        .catch(() => setLoginOpen(true))
    } else {
      refreshHistory()
    }
    return () => eventSource.current?.close()
  }, [refreshHistory])

  const login = async () => {
    if (loggingIn || !loginUsername.trim() || !loginPassword) return
    setLoggingIn(true)
    try {
      const identity = await api.login(loginUsername, loginPassword)
      setUser(identity)
      setLoginOpen(false)
      await refreshHistory()
      setLoginPassword('')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '登录失败')
    } finally {
      setLoggingIn(false)
    }
  }

  const logout = async () => {
    eventSource.current?.close()
    selectedRun.current = null
    initialRun.current = null
    await api.logout().catch(() => undefined)
    setUser(null)
    setAuditRunId(undefined)
    setSearchRequest(0)
    setLoadError(undefined)
    setLinkedOrder(undefined)
    setLoading(false)
    setRun(null)
    setHistory([])
    setReview(null)
    setParent(undefined)
    setSplitLine(undefined)
    setQuery(DEFAULT_QUERY)
    setLineId('LINE-02')
    setMode('auto')
    setActiveView('console')
    setComposing(false)
    setLoginUsername('supervisor')
    setLoginPassword('supervisor123')
    setLoginOpen(true)
  }

  const startDiagnosis = async () => {
    if (creating || loading || query.trim().length < 5) return
    setCreating(true)
    setLoading(false)
    try {
      const scope = `diagnosis-create:${user?.username ?? 'local-demo'}`
      const payload: DiagnosisRequest = { query: query.trim(), line_id: lineId, mode, ...(parent ? { follow_up_to: parent } : {}) }
      const key = diagnosisCommands.current.keyFor(scope, payload)
      const created = await api.createRun(payload, key)
      setParent(undefined)
      setSplitLine(undefined)
      setRun(null)
      setComposing(false)
      window.scrollTo(0, 0)
      diagnosisCommands.current.complete(scope)
      eventSource.current?.close()
      selectedRun.current = created.id
      try {
        const detail = await refreshRun(created.id)
        if (selectedRun.current === created.id) connectEvents(created.id, cursorFromEvents(detail.events))
      } catch {
        if (selectedRun.current === created.id) setLoadError({id: created.id, reason: '任务已受理，暂时无法读取详情。可重试加载，无需重复提交。'})
      }
      refreshHistory()
    } catch (error) {
      message.error(error instanceof Error ? error.message : '任务创建失败')
    } finally {
      setCreating(false)
    }
  }

  const openRun = useCallback(async (id: string) => {
    eventSource.current?.close()
    selectedRun.current = id
    setLoadError(undefined)
    setComposing(false)
    setParent(undefined)
    setSplitLine(undefined)
    window.scrollTo(0, 0)
    setReview(null)
    setActiveView('console')
    setLinkedOrder(undefined)
    setLoading(true)
    try {
      const detail = await refreshRun(id)
      if (selectedRun.current === id && !['completed', 'rejected', 'failed', 'needs_evidence'].includes(detail.status)) {
        connectEvents(id, cursorFromEvents(detail.events))
      }
    } catch (error) {
      if (selectedRun.current === id) {
        setRun(null)
        setLoadError({id, reason: error instanceof Error ? error.message : '暂时无法读取任务详情。'})
      }
    } finally {
      if (selectedRun.current === id) setLoading(false)
    }
  }, [refreshRun, connectEvents])

  useEffect(() => {
    if (AUTH_ENABLED && !user) return
    const id = initialRun.current
    initialRun.current = null
    if (id && /^[a-f0-9]{32}$/.test(id) && activeView === 'console' && !selectedRun.current) {
      void openRun(id)
    }
  }, [user, activeView, openRun])

  const followUp = (child?: { line_id: string; query: string }) => {
    if (!run) return
    const lines = run.state.evidence_assessment?.detected_lines ?? []
    const corrected = lines.length === 1 && LINES.includes(lines[0]) ? lines[0] : run.line_id
    setLineId(child?.line_id ?? corrected)
    setMode(child ? 'read_only' : run.status === 'needs_evidence' ? run.state.mode ?? 'auto' : 'read_only')
    setParent(run.id)
    setSplitLine(child?.line_id)
    setQuery(child?.query ?? (run.status === 'needs_evidence' ? run.query : ''))
    setComposing(true)
    window.scrollTo(0, 0)
    window.requestAnimationFrame(() => document.getElementById('diagnosis-input')?.focus({preventScroll:true}))
  }

  const navigate = (page: WorkspaceView, scope?: string) => {
    setAuditRunId(page === 'audit' ? scope : undefined)
    setActiveView(page)
    window.scrollTo(0, 0)
  }

  const startNew = () => {
    if (creating || loading) return
    setLoadError(undefined)
    if (loadError || (run && (!composing || parent))) {
      setQuery(DEFAULT_QUERY)
      setLineId('LINE-02')
      setMode('auto')
      setSplitLine(undefined)
      setParent(undefined)
    }
    navigate('console')
    setComposing(true)
    window.requestAnimationFrame(() => {
      const field = document.getElementById('diagnosis-input') as HTMLTextAreaElement | null
      field?.focus({preventScroll:true})
      if (field?.value === DEFAULT_QUERY) field.select()
    })
  }

  const searchTasks = () => {
    navigate('tasks')
    setSearchRequest(request => request + 1)
  }

  const decide = async (approved: boolean) => {
    if (!review || deciding || review.id !== selectedRun.current) return
    setDeciding(true)
    try {
      const reason = comment.trim() || (approved ? '已核对模拟处置参数，同意执行。' : '拒绝执行，需进一步核查。')
      await api.approve(review.id, approved, user?.username ?? approver, reason, review.state.plan_hash)
      setReview(null)
      message.success(approved ? '审批已提交，开始执行受控工具' : '已拒绝，写操作不会执行')
      await refreshHistory()
      if (selectedRun.current === review.id) {
        const detail = await refreshRun(review.id).catch(() => undefined)
        if (selectedRun.current === review.id) connectEvents(review.id, cursorFromEvents(detail?.events ?? []))
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '审批失败')
      const latest = await refreshRun(review.id).catch(() => undefined)
      if (latest && (latest.status !== 'awaiting_approval' || latest.state.plan_hash !== review.state.plan_hash)) setReview(null)
    } finally {
      setDeciding(false)
    }
  }

  const evidence = run?.state.evidence ?? []
  const hypotheses = run?.state.hypotheses ?? []
  const topCause = hypotheses[0]
  const productionAnalysis = run?.state.production_analysis
  const canApprove = !AUTH_ENABLED || Boolean(user?.roles.some((role) => ['SUPERVISOR', 'ADMIN'].includes(role)))

  const chart = useMemo(
    () => buildYieldSeries(run?.state.quality ?? [], productionAnalysis?.recovery_validation),
    [run?.state.quality, productionAnalysis?.recovery_validation],
  )
  const chartOption = useMemo(() => {
    const { labels, history, inspections, threshold } = chart
    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 44, right: 14, top: 14, bottom: 28 },
      tooltip: { trigger: 'axis', renderMode: 'richText', valueFormatter: (value: number) => value == null ? '—' : `${value}%` },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: '#a8b7cb', fontSize: 12, hideOverlap: true, interval: Math.max(0, Math.floor(labels.length / 7)) },
        axisLine: { lineStyle: { color: '#22344b' } },
      },
      yAxis: {
        type: 'value',
        min: chart.min,
        max: 100,
        axisLabel: { color: '#a8b7cb', formatter: '{value}%' },
        splitLine: { lineStyle: { color: '#26364d' } },
      },
      series: [
        {
          data: history,
          name: '诊断批次',
          type: 'line',
          smooth: false,
          symbol: 'circle', symbolSize: 6,
          lineStyle: { color: '#3b82f6', width: 2 },
          itemStyle: { color: '#78aaff', borderColor: '#172238', borderWidth: 1 },
          areaStyle: {
            color: {
              type: 'linear',
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: 'rgba(59,130,246,.18)' },
                { offset: 1, color: 'rgba(59,130,246,0)' },
              ],
            },
          },
          markLine: {
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: '#ffb84d', type: 'dashed' },
            data: [{ yAxis: threshold }],
          },
        },
        ...(chart.inspectionCount ? [{
          name: '验收后质检', type: 'line', data: inspections, connectNulls: false, showAllSymbol: true,
          lineStyle: { color: '#55d8bc', width: 2 }, itemStyle: { color: '#55d8bc' },
        }] : []),
      ],
    }
  }, [chart])

  return (
    <div className="app-shell">
      {AUTH_ENABLED && !user && !loginOpen && <div className="session-check"><Spin /><span>正在检查登录状态</span></div>}
      {(!AUTH_ENABLED || user) && <>
      <WorkspaceNavigation active={activeView} history={history} selectedId={composing ? undefined : run?.id}
        busy={creating || deciding || loading} user={user} onOpen={openRun} onNavigate={navigate} onNew={startNew}
        onSearch={searchTasks} onLogout={logout} historyError={historyError} />
      <main className="app-content" id="workspace">
        {activeView === 'console' && <Spin spinning={loading || (creating && !run)}>
          {loadError ? (
            <Alert type="error" showIcon message={'无法打开任务 ' + loadError.id.slice(0, 8).toUpperCase()}
              description={loadError.reason} className="load-error"
              action={<Button onClick={() => openRun(loadError.id)}>重新加载</Button>} />
          ) : (!run || composing) ? (
            <DiagnosisComposer lineId={lineId} mode={mode} parent={parent} locked={Boolean(splitLine)}
              busy={creating || loading} query={query} setQuery={setQuery} setLineId={setLineId} setMode={setMode}
              onUnlink={() => { setParent(undefined); setSplitLine(undefined) }}
              onCancel={run ? () => { setComposing(false); setParent(undefined); setSplitLine(undefined) } : undefined}
              onSubmit={startDiagnosis} />
          ) : (
              <div className="run-view" key={run.id}>
                  <section className="incident-card">
                    <div className="incident-header">
                      <div className="incident-topline">
                        <span className={'run-status ' + run.status} role="status">{STATUS[run.status].text}</span>
                        <span className="run-id">RUN {run.id.slice(0, 8).toUpperCase()}</span>
                        <time>{new Date(run.created_at).toLocaleString('zh-CN', {hour12:false})}</time>
                      </div>
                      <Title level={3} ellipsis={run.query.length > 75 ? {rows: 3, expandable: true, symbol: '展开问题'} : false}>{run.query}</Title>
                      <div className="incident-meta">
                        <span><DatabaseOutlined />{run.line_id}</span>
                        {run.state.device_id && <span>{run.state.device_id}</span>}
                        {run.severity && !['lookup','clarify'].includes(run.state.read_plan?.intent ?? '') &&
                          <span className={run.severity === 'critical' ? 'critical' : ''}><WarningFilled />{run.severity === 'critical' ? '严重' : '一般'}</span>}
                        {evidence.length > 0 && <a href="#run-evidence" onClick={e => {
                          e.preventDefault()
                          document.getElementById('run-evidence')?.focus({preventScroll:true})
                          document.getElementById('run-evidence')?.scrollIntoView({block:'start'})
                        }}><FileSearchOutlined />{evidence.length} 条证据</a>}
                      </div>
                    </div>
                    {run.state.follow_up_to && <Button type="link" size="small" onClick={() => openRun(run.state.follow_up_to!)}>查看上一次任务 {run.state.follow_up_to.slice(0, 8).toUpperCase()}</Button>}
                    <DiagnosisOutcome run={run} onFollowUp={followUp} onRefresh={() => openRun(run.id)}
                      refreshRun={refreshRun}
                      allowDemoInspection={import.meta.env.DEV && import.meta.env.VITE_DEMO_INSPECTIONS === 'true' && Boolean(user) && canApprove}
                      onOpenOrder={user ? id => { setLinkedOrder(id); navigate('work-orders') } : undefined} />
                    {run.status === 'awaiting_approval' && (
                      <Alert
                        className="approval-alert"
                        type="warning"
                        showIcon
                        icon={<SafetyCertificateOutlined />}
                        message={`等待主管审批 · ${run.state.action_plan?.length ?? 0} 项操作`}
                        description={run.state.action_plan?.map(item => item.title).join('、') || '写操作已暂停，审批后才能执行。'}
                        action={canApprove
                          ? <Button type="primary" onClick={() => { setComment(''); setReview(run) }}>进入审批 <ArrowRightOutlined /></Button>
                          : <Button disabled>需要主管权限</Button>}
                      />
                    )}
                  </section>
                  <div className="analysis-grid">
                    <div className="analysis-primary-stack">
                      {topCause && (
                        <section className="cause-card">
                          <div className="cause-top">
                            <h3><RobotOutlined />首要根因假设</h3>
                            <span className="confidence">置信度 <strong>{Math.round(topCause.confidence * 100)}%</strong></span>
                          </div>
                          <Title level={4}>{topCause.cause}</Title>
                          <Paragraph>{topCause.reasoning}</Paragraph>
                          <Citations key={run.id} ids={topCause.evidence_ids} sources={evidence} />
                        </section>
                      )}
                        {run.state.read_plan?.intent === 'lookup' && evidence.length > 0 && <EvidencePanel key={run.id} evidence={evidence} />}
                        {(run.state.quality?.length ?? 0) > 0 && <Card className="surface chart-card" bordered={false}
                          title="批次良率趋势" extra={chart.inspectionCount ? <span>按 MES 批次统计</span> : (
                            <div className="yield-legend">
                              <span>诊断批次 {chart.historyCount}</span>
                              <span className="threshold-key">复核阈值 {chart.threshold}%</span>
                            </div>
                          )}>
                          {productionAnalysis && <div className="yield-values">
                            <div><span>稳定期均值</span><strong>{productionAnalysis.baseline.average_yield == null ? '—' : productionAnalysis.baseline.average_yield.toFixed(2) + '%'}</strong></div>
                            <div><span>异常期均值</span><strong>{productionAnalysis.anomaly.average_yield == null ? '—' : productionAnalysis.anomaly.average_yield.toFixed(2) + '%'}</strong></div>
                            <div><span>良率变化</span><strong className={Number(productionAnalysis.yield_change_pp) < 0 ? 'critical' : ''}>{productionAnalysis.yield_change_pp == null ? '—' : productionAnalysis.yield_change_pp.toFixed(2) + ' pp'}</strong></div>
                          </div>}
                          {chart.inspectionCount > 0 && <div className="yield-legend">
                            <span>诊断批次 {chart.historyCount}</span>
                            <span>验收后质检 {chart.inspectionCount}</span>
                            <span>◆ 关键缺陷</span><span>● 良率偏低</span>
                            <span className="threshold-key">复核阈值 {chart.threshold}%</span>
                          </div>}
                          <Suspense fallback={<Spin tip="正在加载良率图表" />}><YieldChart option={chartOption}
                            description={`批次良率折线图，共 ${chart.historyCount} 批诊断数据，验收后质检 ${chart.inspectionCount} 批，复核阈值 ${chart.threshold}%`} /></Suspense>
                        </Card>}

                        {productionAnalysis && (
                          <Card className="surface analytics-card" bordered={false} title="工艺参数与告警分析">
                            <p className="analytics-note">稳定期 {productionAnalysis.baseline.count} 批，异常期 {productionAnalysis.anomaly.count} 批。
                              异常窗口前后 {productionAnalysis.alarm_overlap.window_hours} 小时内
                              {productionAnalysis.alarm_overlap.overlap ? '有 ' + productionAnalysis.alarm_overlap.matched_alarm_count + ' 条同期告警。' : '未发现同期告警。'}
                            </p>
                            <div className="correlation-grid">
                              {Object.values(productionAnalysis.correlations).map((item) => (
                                <div className="correlation-item" key={item.label}>
                                  <Text type="secondary">{item.label}</Text>
                                  <Space>
                                    <Text strong>r = {item.coefficient ?? 'N/A'}</Text>
                                    <Tag color={item.coefficient != null && Math.abs(item.coefficient) >= 0.7 ? 'green' : 'blue'}>{item.interpretation}</Tag>
                                  </Space>
                                </div>
                              ))}
                            </div>
                            <Alert
                              className="analytics-alert"
                              type={productionAnalysis.evidence_quality.sufficient ? 'success' : 'warning'}
                              showIcon
                              message={productionAnalysis.evidence_quality.sufficient ? '连续批次可比较，相关性仅供排查参考' : '未形成可比较的连续批次窗口'}
                              description={productionAnalysis.evidence_quality.limitations.join('；') || `方法：${productionAnalysis.method}。LLM 只能引用这些计算结果，不能自行修改统计结论。`}
                            />
                            {run.state.verification?.write_state_verified && productionAnalysis.recovery_validation.accepted_at &&
                              <p className="recovery-summary">验收后连续达标 {productionAnalysis.recovery_validation.current_consecutive_batches ?? 0} 批，复核条件为连续 3 批良率达到 97% 且无关键缺陷。</p>}
                          </Card>
                        )}

                    </div>
                    <WorkflowPanel run={run} onAudit={() => navigate('audit', run.id)} />
                  </div>

                  {hypotheses.length > 1 && (
                    <Card className="surface" bordered={false} title={<span><AuditOutlined /> 其他根因假设</span>}>
                      <Row gutter={[16, 16]}>
                        {hypotheses.slice(1).map((item, index) => (
                          <Col xs={24} md={12} key={run.id + index}>
                            <div className="hypothesis-card">
                              <div className="hypothesis-rank">0{index + 2}</div>
                              <Title level={5}>{item.cause}</Title>
                              <Progress percent={Math.round(item.confidence * 100)} showInfo={false} strokeColor={index === 0 ? '#31d6a7' : '#44a4ff'} trailColor="#1b2c42" />
                              <Text type="secondary">置信度 {Math.round(item.confidence * 100)}%</Text>
                              <Paragraph>{item.reasoning}</Paragraph>
                              <Citations ids={item.evidence_ids} sources={evidence} />
                            </div>
                          </Col>
                        ))}
                      </Row>
                    </Card>
                  )}

                  {run.state.read_plan?.intent !== 'lookup' && evidence.length > 0 && <EvidencePanel key={run.id} evidence={evidence} />}

                  {run.report && (
                    <Card className="surface report-card" bordered={false} title={<span>{run.report.outcome === 'failed' || run.report.outcome === 'needs_evidence' ? <WarningFilled /> : <CheckCircleFilled />} 任务报告 {run.report.report_id}</span>}>
                      <Descriptions column={{ xs: 1, md: 3 }}>
                        <Descriptions.Item label="结论" span={3}>{run.report.conclusion}</Descriptions.Item>
                        <Descriptions.Item label="状态"><Tag color={STATUS[run.status].color}>{STATUS[run.status].text}</Tag></Descriptions.Item>
                        <Descriptions.Item label="证据数">{run.report.evidence_count ?? evidence.length}</Descriptions.Item>
                        <Descriptions.Item label="审批人">{run.approval?.approver ?? '--'}</Descriptions.Item>
                      </Descriptions>
                      <Divider />
                      <Alert type="info" showIcon message={run.report.data_notice} />
                    </Card>
                  )}
              </div>
          )}
        </Spin>}
        {activeView === 'tasks' && <TaskCenter searchRequest={searchRequest} historyError={historyError} history={history} onOpen={openRun} onRefresh={refreshHistory} />}
        {activeView === 'work-orders' && <WorkOrderCenter user={user} onOpenRun={openRun} initialId={linkedOrder} onInitialOpen={() => setLinkedOrder(undefined)} />}
        {activeView === 'evaluation' && <Suspense fallback={<Spin tip="正在加载评测中心" />}><EvaluationCenter /></Suspense>}
        {activeView === 'audit' && <AuditLogCenter key={auditRunId ?? 'all'} runId={auditRunId}
          onClearScope={() => navigate('audit')} onOpen={openRun} />}
      </main>
      </>}

      <Modal
        title={<span><SafetyCertificateOutlined /> 高风险操作人工审批</span>}
        className="review-modal console-modal"
        centered
        visible={!!review}
        maskClosable={!deciding}
        closable={!deciding}
        keyboard={!deciding}
        onCancel={() => setReview(null)}
        width={756}
        footer={[
          <Button key="reject" disabled={deciding} onClick={() => decide(false)}>拒绝并安全终止</Button>,
          <Button key="approve" type="primary" danger loading={deciding} disabled={!review?.state.plan_hash || review?.status !== 'awaiting_approval'} onClick={() => decide(true)}>批准模拟执行</Button>,
        ]}
      >
        <Alert type="warning" showIcon message={review?.state.plan_hash ? '请逐项核对模拟 MES 写入范围及参数' : '旧任务缺少计划摘要，请拒绝并重新发起诊断。'}
          description={<>{review?.line_id} · {review?.state.device_id} · 计划摘要 {review?.state.plan_hash?.slice(0, 16) ?? '不可用'}</>} />
        {review?.state.evidence_assessment?.policy_ids?.length && <div className="approval-policies">
          <strong>适用规范</strong>
          <Citations key={review.id} ids={review.state.evidence_assessment.policy_ids.map(id => 'DOC-' + id)} sources={review.state.evidence ?? []} />
        </div>}
        <List
          className="action-list"
          dataSource={review?.state.action_plan ?? []}
          renderItem={(item) => (
            <List.Item>
              <List.Item.Meta
                avatar={<ApiOutlined className="action-icon" />}
                title={<Space>{item.title}<Tag color={item.risk === 'high' ? 'red' : 'orange'}>{{ high: '高风险', medium: '中风险', low: '低风险' }[item.risk]}</Tag></Space>}
                description={<><Text code>{item.tool}</Text><ActionParameters item={item} /></>}
              />
            </List.Item>
          )}
        />
        <label htmlFor="approval-actor" className="field-label">审批人</label>
        <Input id="approval-actor" value={user?.username ?? approver} disabled={AUTH_ENABLED} onChange={(event) => setApprover(event.target.value)} />
        <label htmlFor="approval-comment" className="field-label">审批意见（选填）</label>
        <TextArea id="approval-comment" maxLength={500} placeholder="留空时按通过或拒绝自动记录对应意见" value={comment} onChange={(event) => setComment(event.target.value)} rows={3} />
      </Modal>
      <Modal
        className="login-modal console-modal"
        wrapClassName="login-wrap"
        centered
        width={432}
        title={<Brand />}
        visible={loginOpen}
        closable={!AUTH_ENABLED}
        maskClosable={false}
        footer={<Button type="primary" block size="large" loading={loggingIn} onClick={login} disabled={!loginUsername.trim() || !loginPassword}>进入工作台 <ArrowRightOutlined /></Button>}
      >
        <h2>登录生产工作台</h2>
        <p>选择演示身份，使用合成数据体验诊断与处置。</p>
        <div className="login-roles" role="group" aria-label="选择演示身份">
          {['supervisor','operator'].map((name,i) => <button type="button" key={name}
            aria-pressed={loginUsername === name} disabled={loggingIn}
            onClick={() => { setLoginUsername(name); setLoginPassword(name + '123') }}>
            {i === 0 ? <SafetyCertificateOutlined /> : <ToolOutlined />}{i === 0 ? '生产主管' : '维修员'}
          </button>)}
        </div>
        <label htmlFor="login-name" className="field-label">用户名</label>
        <Input id="login-name" autoComplete="username" prefix={<UserOutlined />} value={loginUsername} onChange={(event) => setLoginUsername(event.target.value)} />
        <label htmlFor="login-password" className="field-label">密码</label>
        <Input.Password id="login-password" autoComplete="current-password" prefix={<LockOutlined />} value={loginPassword} onChange={(event) => setLoginPassword(event.target.value)} onPressEnter={login} />
        <p className="access-hint">{loginUsername === 'operator' ? '维修员可以领单和提交验收，不能审批写操作。' : '高风险操作须由主管或管理员审批。'}</p>
      </Modal>
    </div>
  )
}

function EvidencePanel({ evidence }: { evidence: Evidence[] }) {
  const [filter, setFilter] = useState<Evidence['source_type'] | 'all'>('all')
  const categories = [...new Set(evidence.map(item => item.source_type))]
  const selected = filter === 'all' || !categories.includes(filter) ? 'all' : filter
  const filtered = selected === 'all' ? evidence : evidence.filter(item => item.source_type === selected)
  const sourceLabel: Record<Evidence['source_type'], { text: string; color: string }> = {
    mes: { text: 'MES', color: 'blue' },
    alarm: { text: '告警', color: 'volcano' },
    quality: { text: '质量', color: 'cyan' },
    maintenance: { text: '维修', color: 'purple' },
    knowledge: { text: 'SOP / 手册', color: 'green' },
    analytics: { text: '统计分析', color: 'gold' },
    graph: { text: '故障图谱', color: 'geekblue' },
    a2a: { text: '厂商 A2A', color: 'magenta' },
  }
  return (
    <section className="evidence-panel" tabIndex={-1} id="run-evidence">
      <div className="section-heading"><h3><FileSearchOutlined />证据与段落引用</h3><span>{filtered.length} 条</span></div>
      {categories.length > 1 && <div className="evidence-filter" role="group" aria-label="按证据来源筛选">
        <button type="button" data-source="all" aria-pressed={selected === 'all'} onClick={() => setFilter('all')}>全部</button>
        {categories.map(type => <button type="button" data-source={type} key={type} aria-pressed={selected === type}
          onClick={() => setFilter(type)}>{sourceLabel[type].text}
          <span>{evidence.filter(item => item.source_type === type).length}</span></button>)}
      </div>}
      <List
        dataSource={filtered}
        rowKey="id"
        key={selected}
        pagination={filtered.length > 8 ? { pageSize: 8, showSizeChanger:false } : false}
        renderItem={(item) => (
          <List.Item>
            <div className="evidence-card" data-source={item.source_type}>
              <div className="evidence-head">
                <Space><Tag color={sourceLabel[item.source_type].color}>{sourceLabel[item.source_type].text}</Tag><Text strong>{item.title}</Text></Space>
                <Text className="score" title="引用编号">{item.id}</Text>
              </div>
              <Paragraph ellipsis={{ rows: 3, expandable: true, symbol: '展开' }}>{item.excerpt}</Paragraph>
              <Text className="source-ref">{item.source_ref}</Text>
            </div>
          </List.Item>
        )}
      />
    </section>
  )
}

export default App
