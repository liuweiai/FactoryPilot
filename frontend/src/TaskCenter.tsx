import { useEffect, useState } from 'react'
import { Alert, Button, Card, Grid, Table, Tag, Typography } from 'antd'
import { ReloadOutlined, RightOutlined } from '@ant-design/icons'
import { STATUS } from './Workspace'
import { CompactRecords, RecordFilters } from './RecordTools'
import { filterRecords } from './workspaceRecords'
import type { RunSummary } from './types'

const { Title, Paragraph } = Typography
const options = {all: '全部状态', ...Object.fromEntries(Object.entries(STATUS).map(([key, value]) => [key, value.text]))}
const pageSize = 10

function statusTag(item: RunSummary) {
  return <Tag color={STATUS[item.status].color}>{STATUS[item.status].text}</Tag>
}

function severityTag(value?: string) {
  return value ? <Tag color={value === 'critical' ? 'red' : 'orange'}>{value === 'critical' ? '严重' : '一般'}</Tag> : null
}

export function TaskCenter({
  searchRequest,
  historyError,
  history,
  onOpen,
  onRefresh,
}: {
  searchRequest: number
  historyError: boolean
  history: RunSummary[]
  onOpen: (id: string) => Promise<void>
  onRefresh: () => Promise<void>
}) {
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('all')
  const compact = Grid.useBreakpoint().md === false
  const [page, setPage] = useState(1)
  const [pendingRefresh, setPendingRefresh] = useState(false)
  useEffect(() => {
    if (searchRequest) document.getElementById('task-search')?.focus({preventScroll:true})
  }, [searchRequest])
  const { matches, page: current, items } = filterRecords(history, search,
    item => status === 'all' || item.status === status,
    item => [item.id, 'RUN ' + item.id, item.query, item.line_id, STATUS[item.status].text], page, pageSize)
  const empty = history.length ? '没有匹配的任务，请调整搜索或筛选条件。' : '还没有任务，点击新建诊断开始。'
  const completed = history.filter((item) => item.status === 'completed').length
  const pending = history.filter((item) => item.status === 'awaiting_approval').length
  const failed = history.filter((item) => item.status === 'failed').length

  return (
    <section className="page-view task-view">
      <div className="page-title-row">
        <div>
          <Title level={2}>异常任务</Title>
          <Paragraph>按产线、任务编号或问题描述查找诊断记录，打开详情查看证据和处理结果。</Paragraph>
        </div>
        <Button icon={<ReloadOutlined />} loading={pendingRefresh} onClick={async () => {
          setPendingRefresh(true)
          try { await onRefresh() } finally { setPendingRefresh(false) }
        }}>刷新任务</Button>
      </div>

      <div className="overview-strip">
        <div><span>近期任务</span><strong>{history.length}</strong><small>至多 100 条</small></div>
        <div className="success"><span>已完成</span><strong>{completed}</strong><small>已生成报告</small></div>
        <div className="warning"><span>等待审批</span><strong>{pending}</strong><small>写操作仍被暂停</small></div>
        <div className="danger"><span>执行失败</span><strong>{failed}</strong><small>需要人工复核</small></div>
      </div>

      {historyError && <Alert type="warning" showIcon message="暂时无法更新任务，请刷新重试。已有记录可能不是最新状态。" />}
      <Card className="surface data-card" bordered={false}>
        <RecordFilters id="task-search" label="搜索任务" placeholder="搜索描述、产线或任务编号"
          selectLabel="按任务状态筛选" search={search} filter={status} options={options} count={matches.length}
          onChange={(text, value) => { setSearch(text); setStatus(value); setPage(1) }} />
        {compact ? <CompactRecords label="任务列表" page={current} size={pageSize} count={matches.length}
          onPage={setPage} empty={empty}>
          {items.map(item => <li key={item.id}>
            <button className="record-link" type="button" onClick={() => onOpen(item.id)}>
              <span className="record-meta">{statusTag(item)}{item.line_id}{severityTag(item.severity)}</span>
              <strong>{item.query}</strong>
              <span className="record-meta">RUN {item.id.slice(0,8).toUpperCase()} · {new Date(item.created_at).toLocaleString('zh-CN')}</span>
              <RightOutlined />
            </button>
          </li>)}
        </CompactRecords> : <Table<RunSummary>
          className="operations-table"
          rowKey="id"
          dataSource={matches}
          locale={{ emptyText: empty }}
          scroll={{ x: 960 }}
          pagination={{ current, onChange: setPage, pageSize, hideOnSinglePage: true, showSizeChanger: false }}
          columns={[
            {
              title: '任务',
              dataIndex: 'query',
              width: 330,
              render: (value: string, item) => (
                <div className="table-primary">
                  <button type="button" className="task-title" onClick={() => onOpen(item.id)}>{value}</button>
                  <span>RUN {item.id.slice(0, 8).toUpperCase()}</span>
                </div>
              ),
            },
            { title: '产线', dataIndex: 'line_id', width: 110 },
            {
              title: '状态',
              dataIndex: 'status',
              width: 136,
              render: (_, item) => statusTag(item),
            },
            {
              title: '严重度',
              dataIndex: 'severity',
              width: 110,
              render: (value?: string) => severityTag(value) ?? '—',
            },
            {
              title: '创建时间',
              dataIndex: 'created_at',
              width: 180,
              render: (value: string) => new Date(value).toLocaleString('zh-CN'),
            },
            {
              title: '操作',
              key: 'action',
              fixed: 'right',
              width: 110,
              render: (_, item) => <Button type="link" onClick={() => onOpen(item.id)}>查看详情</Button>,
            },
          ]}
        />}
      </Card>
    </section>
  )
}
