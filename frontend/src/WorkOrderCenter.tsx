import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Card, Descriptions, Drawer, Empty, Form, Grid, Input, message, Modal, Pagination, Select, Space, Spin, Table, Tag, Timeline, Typography } from 'antd'
import { CheckCircleOutlined, FileTextOutlined, PlusOutlined, ReloadOutlined, RightOutlined } from '@ant-design/icons'
import { CompactRecords } from './RecordTools'
import { api, ApiError } from './api'
import type { AuthUser, WorkOrder, WorkOrderAction, WorkOrderCreate, WorkOrderHistoryPage, WorkOrderPage, WorkOrderStatus, WorkOrderSummary } from './types'
import { allowedWorkOrderActions, WorkOrderCommandJournal } from './workOrderCommands'

const { Title, Paragraph, Text } = Typography
const STATUS: Record<WorkOrderStatus, { label: string; color: string }> = {
  CREATED: { label: '待接单', color: 'blue' },
  ASSIGNED: { label: '已接单', color: 'cyan' },
  IN_PROGRESS: { label: '处理中', color: 'processing' },
  PENDING_VERIFICATION: { label: '待验收', color: 'orange' },
  CLOSED: { label: '已关闭', color: 'success' },
  CANCELLED: { label: '已取消', color: 'default' },
}
const ACTION: Record<WorkOrderAction | 'CREATE', string> = {
  CREATE: '创建工单', CLAIM: '领取工单', START: '开始处理', SUBMIT: '提交验收', VERIFY: '验收通过', REJECT: '退回处理', CANCEL: '取消工单',
}
const ACTION_HINT: Record<WorkOrderAction, string> = {
  CLAIM: '领取后由你负责此工单，开始维修前请确认设备和异常信息。',
  START: '确认开始处理，并记录本次处理安排。',
  SUBMIT: '请填写实际维修措施和处理结果，提交后等待主管验收。',
  VERIFY: '确认处理结果符合要求后关闭工单，并填写验收依据。',
  REJECT: '请说明验收未通过的原因，工单将交回原处理人继续处理。',
  CANCEL: '请填写取消原因，取消后的工单不能继续处理。',
}
const EMPTY_PAGE: WorkOrderPage = { items: [], total: 0, page: 0, size: 20 }
const INITIAL_CREATE: WorkOrderCreate = { lineId: 'LINE-02', deviceId: 'DEV-L02-LASER', priority: 'P2', title: '', description: '' }
const time = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const errorText = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'

function browserJournal() {
  try { return new WorkOrderCommandJournal(window.sessionStorage) } catch { return new WorkOrderCommandJournal() }
}

export function WorkOrderCenter({ user, onOpenRun, initialId, onInitialOpen }: {
  user: AuthUser | null
  onOpenRun: (id: string) => Promise<void>
  initialId?: string
  onInitialOpen: () => void
}) {
  const compact = Grid.useBreakpoint().md === false
  const [page, setPage] = useState(0)
  const [size, setSize] = useState(20)
  const [status, setStatus] = useState<WorkOrderStatus | undefined>()
  const [data, setData] = useState<WorkOrderPage>(EMPTY_PAGE)
  const [loading, setLoading] = useState(false)
  const [listError, setListError] = useState('')
  const [selected, setSelected] = useState<WorkOrder | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [history, setHistory] = useState<WorkOrderHistoryPage>({ items: [], total: 0, page: 0, size: 20 })
  const [historyLoading, setHistoryLoading] = useState(false)
  const [historyError, setHistoryError] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState('')
  const [createUncertain, setCreateUncertain] = useState(false)
  const [action, setAction] = useState<WorkOrderAction | null>(null)
  const [transitioning, setTransitioning] = useState(false)
  const [transitionError, setTransitionError] = useState('')
  const [transitionUncertain, setTransitionUncertain] = useState(false)
  const [conflictNotice, setConflictNotice] = useState('')
  const [createForm] = Form.useForm<WorkOrderCreate>()
  const [transitionForm] = Form.useForm<{ comment: string }>()
  const journal = useRef<WorkOrderCommandJournal>()
  if (!journal.current) journal.current = browserJournal()
  const listRequest = useRef(0)
  const selectedId = useRef<string | null>(null)
  const historyRequest = useRef(0)
  const submitting = useRef(false)
  const canManage = Boolean(user?.roles.some(role => ['SUPERVISOR', 'ADMIN'].includes(role)))

  const refresh = useCallback(async () => {
    const current = ++listRequest.current
    if (!user) { setData(EMPTY_PAGE); return }
    setLoading(true)
    setListError('')
    try {
      const result = await api.listWorkOrders(page, size, status)
      if (current === listRequest.current) {
        setData(result)
        if (page > 0 && result.items.length === 0 && result.total > 0) setPage(Math.max(0, Math.ceil(result.total / size) - 1))
      }
    } catch (error) {
      if (current === listRequest.current) setListError(errorText(error))
    } finally {
      if (current === listRequest.current) setLoading(false)
    }
  }, [page, size, status, user])

  useEffect(() => { void refresh(); return () => { listRequest.current++ } }, [refresh])
  useEffect(() => () => { selectedId.current = null }, [])
  useEffect(() => {
    selectedId.current = null
    setSelected(null)
    setDetailOpen(false)
    setCreateOpen(false)
    setAction(null)
  }, [user?.username])

  const loadHistory = async (id: string, historyPage = 0) => {
    const request = ++historyRequest.current
    setHistoryLoading(true)
    setHistoryError('')
    try {
      const result = await api.workOrderHistory(id, historyPage)
      if (selectedId.current === id && request === historyRequest.current) setHistory(result)
    } catch (error) {
      if (selectedId.current === id && request === historyRequest.current) setHistoryError(errorText(error))
    } finally {
      if (selectedId.current === id && request === historyRequest.current) setHistoryLoading(false)
    }
  }

  const loadDetail = async (id: string) => {
    selectedId.current = id
    setDetailLoading(true)
    setDetailError('')
    try {
      const order = await api.getWorkOrder(id)
      if (selectedId.current === id) setSelected(order)
    } catch (error) {
      if (selectedId.current === id) setDetailError(errorText(error))
    } finally {
      if (selectedId.current === id) setDetailLoading(false)
    }
  }

  const openDetail = (order: Pick<WorkOrderSummary, 'id'>) => {
    setSelected(null)
    setHistory({ items: [], total: 0, page: 0, size: 20 })
    setConflictNotice('')
    setDetailOpen(true)
    void loadDetail(order.id)
    void loadHistory(order.id)
  }

  useEffect(() => {
    if (!user || !initialId) return
    openDetail({ id: initialId })
    onInitialOpen()
  }, [initialId, user, onInitialOpen])

  const submitCreate = async () => {
    if (submitting.current || !user) return
    let values: WorkOrderCreate
    try { values = await createForm.validateFields() } catch { return }
    if (submitting.current) return
    const body: WorkOrderCreate = { lineId: values.lineId.trim(), deviceId: values.deviceId.trim(), priority: values.priority, title: values.title.trim(), description: values.description.trim() }
    const scope = `${user.username}:create`
    const key = journal.current!.keyFor(scope, body)
    submitting.current = true
    setCreating(true)
    setCreateError('')
    try {
      const created = await api.createWorkOrder(body, key)
      journal.current!.complete(scope)
      setCreateOpen(false)
      setCreateUncertain(false)
      createForm.resetFields()
      message.success('工单已创建，可领取并开始处理')
      void refresh()
      openDetail(created)
    } catch (error) {
      const uncertain = !(error instanceof ApiError) || error.status >= 500
      setCreateUncertain(uncertain)
      setCreateError(uncertain ? '暂未确认创建结果。请保留当前内容并重试，系统会核对本次请求，避免重复创建。' : errorText(error))
    } finally {
      submitting.current = false
      setCreating(false)
    }
  }

  const beginAction = (next: WorkOrderAction) => {
    setAction(next)
    setTransitionError('')
    setTransitionUncertain(false)
    transitionForm.setFieldsValue({ comment: '' })
  }

  const submitTransition = async () => {
    if (submitting.current || !selected || !action || !user) return
    let values: { comment: string }
    try { values = await transitionForm.validateFields() } catch { return }
    if (submitting.current) return
    const body = { version: selected.version, action, comment: values.comment.trim() }
    const scope = `${user.username}:transition:${selected.id}`
    const key = journal.current!.keyFor(scope, body)
    submitting.current = true
    setTransitioning(true)
    setTransitionError('')
    try {
      const updated = await api.transitionWorkOrder(selected.id, body, key)
      journal.current!.complete(scope)
      setSelected(updated)
      setAction(null)
      setTransitionUncertain(false)
      setConflictNotice('')
      message.success(`${ACTION[action]}成功`)
      void loadDetail(updated.id)
      void loadHistory(updated.id)
      void refresh()
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        journal.current!.complete(scope)
        setAction(null)
        setTransitionUncertain(false)
        setConflictNotice('工单已发生变化，本次操作未提交。已重新读取最新状态，请核对后再操作。')
        await loadDetail(selected.id)
        void loadHistory(selected.id)
        void refresh()
      } else {
        const uncertain = !(error instanceof ApiError) || error.status >= 500
        setTransitionUncertain(uncertain)
        setTransitionError(uncertain ? '暂未确认操作结果。请使用当前内容重试，系统会核对本次操作。' : errorText(error))
      }
    } finally {
      submitting.current = false
      setTransitioning(false)
    }
  }

  const emptyMessage = status ? '该状态下暂无工单' : '暂无维修工单，主管可新建工单，也可从异常诊断生成'
  const actions = selected ? allowedWorkOrderActions(selected, user) : []

  return <section className="page-view workorder-view">
    <div className="page-title-row">
      <div>
        <Title level={2}>维修工单</Title>
        <Paragraph>承接异常诊断与现场报修，跟踪领取、维修、验收全过程。</Paragraph>
      </div>
      <Space wrap>
        <Button icon={<ReloadOutlined />} onClick={() => void refresh()} loading={loading}>刷新</Button>
        {canManage && <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>新建工单</Button>}
      </Space>
    </div>

    <div className="workorder-intro">
      <div><FileTextOutlined /><span>工单总数<strong>{data.total}</strong></span></div>
      <div><CheckCircleOutlined /><span>当前筛选<strong>{status ? STATUS[status].label : '全部状态'}</strong></span></div>
      <div className="workorder-flow"><span>待接单</span><i>→</i><span>维修处理</span><i>→</i><span>主管验收</span><i>→</i><span>关闭</span></div>
    </div>

    {listError && <Alert type="error" showIcon message="工单加载失败" description={listError} action={<Button size="small" onClick={() => void refresh()}>重试</Button>} />}
    {!user && <Alert type="info" showIcon message="登录后查看和处理维修工单" />}

    <Card className="surface data-card" bordered={false}
      title="工单列表"
      extra={<Select<WorkOrderStatus | undefined> aria-label="按工单状态筛选" className="workorder-filter" value={status} placeholder="全部状态" allowClear style={{ width: 140 }}
        onChange={value => { setStatus(value); setPage(0) }} options={Object.entries(STATUS).map(([value, item]) => ({ value, label: item.label }))} />}>
      {compact ? <CompactRecords label="工单列表" page={page + 1} size={size} count={data.total}
        onPage={next => setPage(next - 1)} empty={emptyMessage} loading={loading}>
        {data.items.map(order => <li key={order.id}>
          <button type="button" onClick={() => openDetail(order)} className="record-link">
            <span className="record-meta">
              <Tag color={STATUS[order.status]?.color}>{STATUS[order.status]?.label ?? order.status}</Tag>
              <Tag color={order.priority === 'P1' ? 'red' : 'blue'}>{order.priority}</Tag>
              {order.assignee || '待领取'}
            </span>
            <strong>{order.title}</strong>
            <span className="record-meta">{order.lineId} · {order.deviceId}</span>
            <span className="record-meta">{time(order.updatedAt)} 更新</span>
            <span className="record-meta">{order.id}</span>
            <RightOutlined />
          </button>
        </li>)}
      </CompactRecords> : <Table<WorkOrderSummary> className="operations-table" rowKey="id" loading={loading} dataSource={data.items} scroll={{ x: 1060 }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyMessage} /> }}
        pagination={{ current: page + 1, pageSize: size, total: data.total, showSizeChanger: true, pageSizeOptions: ['10', '20', '50'], showTotal: total => `共 ${total} 条`, onChange: (current, nextSize) => { setPage(nextSize !== size ? 0 : current - 1); setSize(nextSize) } }}
        columns={[
          { title: '工单', dataIndex: 'title', width: 310, render: (value: string, order) => <div className="table-primary"><strong>{value}</strong><span>{order.id}</span></div> },
          { title: '设备 / 产线', width: 180, render: (_, order) => <div className="table-primary"><strong>{order.deviceId}</strong><span>{order.lineId}</span></div> },
          { title: '优先级', dataIndex: 'priority', width: 85, render: value => <Tag color={value === 'P1' ? 'red' : value === 'P2' ? 'orange' : 'blue'}>{value}</Tag> },
          { title: '状态', dataIndex: 'status', width: 120, render: (value: WorkOrderStatus) => <Tag color={STATUS[value]?.color}>{STATUS[value]?.label ?? value}</Tag> },
          { title: '处理人', dataIndex: 'assignee', width: 110, render: value => value || '待领取' },
          { title: '更新时间', dataIndex: 'updatedAt', width: 170, render: time },
          { title: '操作', width: 90, fixed: 'right', render: (_, order) => <Button type="link" size="small" onClick={() => openDetail(order)}>查看详情</Button> },
        ]} />}
    </Card>

    <Drawer className="workorder-drawer" title="工单详情" width="min(760px, 100vw)" visible={detailOpen} onClose={() => { if (!transitioning && !transitionUncertain) { setDetailOpen(false); selectedId.current = null } }}>
      <Spin spinning={detailLoading}>
        {detailError && <Alert className="workorder-notice" type="error" showIcon message="详情加载失败" description={detailError} action={<Button size="small" onClick={() => selectedId.current && void loadDetail(selectedId.current)}>重试</Button>} />}
        {conflictNotice && <Alert className="workorder-notice" type="warning" showIcon message={conflictNotice} />}
        {selected && <>
          <div className="workorder-detail-heading">
            <Space><Tag color={STATUS[selected.status]?.color}>{STATUS[selected.status]?.label ?? selected.status}</Tag><Tag color={selected.priority === 'P1' ? 'red' : 'orange'}>{selected.priority}</Tag></Space>
            <Title level={3}>{selected.title}</Title>
            <Text className="workorder-id">{selected.id}</Text>
          </div>
          <Descriptions className="workorder-description" column={{ xs: 1, sm: 2 }}>
            <Descriptions.Item label="设备">{selected.deviceId}</Descriptions.Item>
            <Descriptions.Item label="产线">{selected.lineId}</Descriptions.Item>
            <Descriptions.Item label="创建人">{selected.createdBy}</Descriptions.Item>
            <Descriptions.Item label="处理人">{selected.assignee || '待领取'}</Descriptions.Item>
            <Descriptions.Item label="创建时间">{time(selected.createdAt)}</Descriptions.Item>
            <Descriptions.Item label="更新时间">{time(selected.updatedAt)}</Descriptions.Item>
            <Descriptions.Item label="问题描述" span={2}><span className="workorder-long-copy">{selected.description}</span></Descriptions.Item>
            {selected.runId && <Descriptions.Item label="关联诊断" span={2}><Button type="link" size="small" onClick={() => { setDetailOpen(false); void onOpenRun(selected.runId!) }}>查看异常诊断与证据</Button></Descriptions.Item>}
          </Descriptions>
          <div className="workorder-actions">
            {actions.length ? <Space wrap>{actions.map(next => <Button key={next} disabled={detailLoading || Boolean(detailError)} danger={next === 'CANCEL' || next === 'REJECT'} type={['CLAIM', 'START', 'SUBMIT', 'VERIFY'].includes(next) ? 'primary' : 'default'} onClick={() => beginAction(next)}>{ACTION[next]}</Button>)}</Space>
              : <Text type="secondary">{['CLOSED', 'CANCELLED'].includes(selected.status) ? '此工单已结束，处理记录已保留。' : selected.status === 'PENDING_VERIFICATION' ? '等待主管验收。' : `由 ${selected.assignee || '指定处理人'} 继续处理。`}</Text>}
          </div>
          <div className="workorder-history"><Title level={5}>处理记录</Title>
            {historyError && <Alert className="workorder-notice" type="error" showIcon message="处理记录加载失败" description={historyError} action={<Button size="small" onClick={() => void loadHistory(selected.id, history.page)}>重试</Button>} />}
            <Spin spinning={historyLoading}>
            {history.items.length ? <Timeline>{history.items.map(event => <Timeline.Item key={event.id} color={event.toStatus === 'CLOSED' ? 'green' : 'blue'}>
              <div className="workorder-history-title"><strong>{ACTION[event.action] ?? event.action}</strong><span>{event.actor}</span></div>
              <p>{event.comment || `${event.fromStatus ? STATUS[event.fromStatus]?.label + ' → ' : ''}${STATUS[event.toStatus]?.label ?? event.toStatus}`}</p>
              <small>{time(event.createdAt)}</small>
            </Timeline.Item>)}</Timeline> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={historyLoading ? '正在加载处理记录' : '暂无处理记录'} />}
            </Spin>
            {history.total > history.size && <Pagination size="small" current={history.page + 1} pageSize={history.size} total={history.total} showSizeChanger={false} disabled={historyLoading} showTotal={total => `共 ${total} 条记录`} onChange={value => void loadHistory(selected.id, value - 1)} />}
          </div>
        </>}
      </Spin>
    </Drawer>

    <Modal className="workorder-modal" title="新建维修工单" visible={createOpen} width={620} okText={createUncertain ? '重试并核对结果' : '创建工单'} cancelText="稍后继续" confirmLoading={creating} maskClosable={!creating && !createUncertain}
      onCancel={() => { if (!creating) setCreateOpen(false) }} onOk={() => void submitCreate()}>
      {createError && <Alert className="workorder-notice" type={createUncertain ? 'warning' : 'error'} showIcon message={createError} />}
      <Form form={createForm} layout="vertical" initialValues={INITIAL_CREATE} disabled={creating || createUncertain} requiredMark="optional">
        <div className="workorder-form-row">
          <Form.Item label="产线" name="lineId" rules={[{ required: true, message: '请选择产线' }]}><Select onChange={(value: string) => createForm.setFieldsValue({ deviceId: `DEV-L${value.slice(-2)}-LASER` })}
            options={Array.from({ length: 10 }, (_, index) => { const id = `LINE-${String(index + 1).padStart(2, '0')}`; return { value: id, label: id } })} /></Form.Item>
          <Form.Item label="优先级" name="priority" rules={[{ required: true }]}><Select options={[{ value: 'P1', label: 'P1 · 紧急' }, { value: 'P2', label: 'P2 · 高' }, { value: 'P3', label: 'P3 · 普通' }]} /></Form.Item>
        </div>
        <Form.Item label="设备编号" name="deviceId" rules={[{ required: true, pattern: /^DEV-L\d{2}-LASER$/, message: '请输入有效设备编号，例如 DEV-L02-LASER' }]}><Input readOnly /></Form.Item>
        <Form.Item label="工单标题" name="title" rules={[{ required: true, whitespace: true, min: 4, max: 80, message: '请填写 4 至 80 字的工单标题' }]}><Input maxLength={80} placeholder="例如：2号产线激光打码模糊排查" /></Form.Item>
        <Form.Item label="问题描述" name="description" rules={[{ required: true, whitespace: true, min: 10, max: 500, message: '请填写 10 至 500 字的问题描述' }]}><Input.TextArea rows={4} maxLength={500} showCount placeholder="描述异常现象、发生时间、影响范围及现场情况" /></Form.Item>
      </Form>
    </Modal>

    <Modal className="workorder-modal" title={action ? ACTION[action] : '处理工单'} visible={Boolean(action)} okText={transitionUncertain ? '重试并核对结果' : '确认提交'} cancelText="返回" confirmLoading={transitioning} maskClosable={!transitioning && !transitionUncertain} closable={!transitioning && !transitionUncertain}
      cancelButtonProps={{ disabled: transitioning || transitionUncertain }} onCancel={() => { if (!transitioning && !transitionUncertain) setAction(null) }} onOk={() => void submitTransition()}>
      {action && <Paragraph>{ACTION_HINT[action]}</Paragraph>}
      {transitionError && <Alert className="workorder-notice" type={transitionUncertain ? 'warning' : 'error'} showIcon message={transitionError} />}
      <Form form={transitionForm} layout="vertical" disabled={transitioning || transitionUncertain}>
        <Form.Item label="处理说明" name="comment" rules={[{ required: true, whitespace: true, min: 3, max: 500, message: '请填写 3 至 500 字的处理说明' }]}><Input.TextArea rows={4} maxLength={500} showCount placeholder="填写处理措施、验收依据或原因" /></Form.Item>
      </Form>
    </Modal>
  </section>
}
