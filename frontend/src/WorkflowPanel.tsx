import { useState } from 'react'
import { CheckCircleFilled, ClockCircleOutlined, CloseCircleFilled, DownOutlined,
  LoadingOutlined, MinusCircleOutlined, NodeIndexOutlined, UpOutlined } from '@ant-design/icons'
import type { RunDetail } from './types'
import { stageDescription, summarizeStages } from './workspaceRecords'

const icons = {
  failed: CloseCircleFilled, waiting: ClockCircleOutlined, skipped: MinusCircleOutlined,
  completed: CheckCircleFilled, running: LoadingOutlined,
}
const time = (stamp: string) => new Date(stamp).toLocaleTimeString('zh-CN', {hour12:false})

export function WorkflowPanel({ run, onAudit }: {run: RunDetail; onAudit: () => void}) {
  const [expanded, setExpanded] = useState(false)
  const rows = expanded ? run.events : summarizeStages(run.events)
  return <aside className="workflow-panel" aria-label="Agent 执行流程">
    <div className="workflow-head">
      <h3><NodeIndexOutlined />执行流程</h3>
      <span>{run.events.length} 条记录</span>
    </div>
    <ol className={expanded ? 'workflow-log' : 'workflow-summary'} id="workflow-events" tabIndex={0}
      aria-label={expanded ? '全部执行记录' : '阶段摘要'}>
      {rows.map(item => {
        const Icon = icons[item.status] ?? ClockCircleOutlined
        return <li key={item.id} className={'flow-step ' + item.status}>
          <Icon aria-label={({failed:'失败', waiting:'等待', skipped:'跳过', completed:'完成', running:'进行中'})[item.status]} />
          <div>
            <div className="flow-title"><strong>{item.title}</strong>
              <time dateTime={item.created_at}>{time(item.created_at)}</time></div>
            <p title={expanded ? undefined : item.detail}>{expanded ? item.detail : stageDescription(item, run)}</p>
          </div>
        </li>
      })}
      {rows.length === 0 && <li className="waiting-event">等待首条执行记录…</li>}
    </ol>
    <div className="timeline-actions">
      <button type="button" className="timeline-toggle" aria-controls="workflow-events" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        {expanded ? <>返回阶段摘要 <UpOutlined /></> : <>查看全部记录 <DownOutlined /></>}
      </button>
      <button type="button" className="audit-run" onClick={onAudit}>本次工具审计</button>
    </div>
  </aside>
}
