import { Button, Input } from 'antd'
import {
  ApartmentOutlined, ArrowRightOutlined, CheckCircleOutlined, DatabaseOutlined,
  ExperimentOutlined, FileSearchOutlined, HistoryOutlined, NodeIndexOutlined,
  RightOutlined, SafetyCertificateOutlined, SendOutlined, ToolOutlined,
} from '@ant-design/icons'
import type { DiagnosisRequest } from './types'

export const DEFAULT_QUERY = '2号产线激光打码设备良率从 98% 降到 91%，帮我分析原因并给出处置方案。'
export const LINES = Array.from({ length: 10 }, (_, index) => 'LINE-' + String(index + 1).padStart(2, '0'))

type ComposerProps = {
  lineId: string
  mode: DiagnosisRequest['mode']
  parent?: string
  locked: boolean
  busy: boolean
  query: string
  setQuery: (query: string) => void
  setMode: (mode: DiagnosisRequest['mode']) => void
  setLineId: (line: string) => void
  onUnlink: () => void
  onCancel?: () => void
  onSubmit: () => void
}

const steps = [
  { title: '确认范围', desc: '识别目标产线与设备', icon: ApartmentOutlined },
  { title: '调取证据', desc: '按需查询生产、告警与维修记录', icon: DatabaseOutlined },
  { title: '复核假设', desc: '比对批次趋势与适用 SOP', icon: ExperimentOutlined },
  { title: '人工审批', desc: '主管核对参数后才能写入', icon: SafetyCertificateOutlined },
]

export function DiagnosisComposer({ lineId, mode, parent, locked, busy, query, setQuery, setMode,
  setLineId, onUnlink, onCancel, onSubmit }: ComposerProps) {
  const readOnly = mode === 'read_only'
  const length = query.trim().length
  const fill = (example: string, line?: string) => {
    if (line) setLineId(line)
    setMode(line ? 'auto' : 'read_only')
    setQuery(example)
    document.getElementById('diagnosis-input')?.focus()
  }
  return <section className="composer-view">
    <div className="composer-heading">
      <h1>{parent ? '补充信息与追问' : '生产异常诊断'}</h1>
      <p>描述现场问题，结合生产数据、设备告警、维修记录和 SOP 排查原因。</p>
      {onCancel && <button type="button" disabled={busy} onClick={onCancel}>返回当前任务 <RightOutlined /></button>}
    </div>
    <div className="command-panel">
      <div className="diagnosis-controls">
        <label><ApartmentOutlined />目标产线
          <select aria-label="目标产线" value={lineId} disabled={busy || locked}
            onChange={event => {
              setLineId(event.target.value)
              if (query === DEFAULT_QUERY) setQuery(DEFAULT_QUERY.slice(4))
            }}>
            {LINES.map((line, index) => <option key={line} value={line}>{index + 1} 号线 · {line}</option>)}
          </select>
        </label>
        <label><NodeIndexOutlined />任务模式
          <select aria-label="任务模式" value={mode} disabled={busy || locked}
            onChange={event => setMode(event.target.value as DiagnosisRequest['mode'])}>
            <option value="auto">自动分诊</option>
            <option value="read_only">仅查询与分析</option>
          </select>
        </label>
      </div>
      {parent && <div className="linked-query">关联任务 {parent.slice(0, 8).toUpperCase()} · 重新取证，不沿用审批
        <button type="button" onClick={onUnlink} disabled={busy}>取消关联</button></div>}
      <div className="query-box">
        <Input.TextArea id="diagnosis-input" aria-label="问题或异常描述" value={query}
          aria-describedby="query-guidance" aria-keyshortcuts="Control+Enter Meta+Enter"
          maxLength={500} disabled={busy} autoSize={{ minRows: 3, maxRows: 8 }}
          placeholder="输入至少 5 个字，例如查询上个月的维修记录"
          onChange={event => setQuery(event.target.value)}
          onKeyDown={event => {
            if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.nativeEvent.isComposing && !event.repeat) {
              event.preventDefault()
              if (length >= 5 && !busy) onSubmit()
            }
          }} />
        <div className="query-bottom">
          <span className="query-context" id="query-guidance">{length > 0 && length < 5 ? '请至少输入 5 个字' : length + ' / 500'}</span>
          <span className="start-key">Ctrl + Enter</span>
          <Button type="primary" className="start-diagnosis" loading={busy} disabled={length < 5}
            onClick={onSubmit}>{readOnly ? '只读查询' : '启动诊断'}<SendOutlined /></Button>
        </div>
      </div>
      <div className="composer-note"><SafetyCertificateOutlined /><span>{readOnly
        ? '只读模式仅查询记录或分析原因，不会创建工单或更改抽检设置。'
        : '当前为模拟环境。创建工单或变更抽检设置前，需要主管审批。'}</span></div>
    </div>
    {!parent && <section className="query-samples">
      <h2>常用示例</h2>
      <div className="query-quick">
        <button type="button" disabled={busy} onClick={() => fill('查询上个月的维修记录')}>
          <HistoryOutlined /><span>查维修记录</span><ArrowRightOutlined />
        </button>
        <button type="button" disabled={busy} onClick={() => fill('激光打码良率下降，只分析原因')}>
          <FileSearchOutlined /><span>只分析原因</span><ArrowRightOutlined />
        </button>
        <button type="button" disabled={busy} onClick={() => fill(DEFAULT_QUERY, 'LINE-02')}>
          <ToolOutlined /><span>2 号线处置示例</span><ArrowRightOutlined />
        </button>
      </div>
    </section>}
    <div className="process-guide">
      <h2>{readOnly ? '只读查询流程' : '异常处置流程'}</h2>
      <ol>{steps.map(({title,desc,icon: Icon}, index) => {
        const last = index === steps.length - 1
        return <li key={title}>
          <div className="process-rail">{last && readOnly ? <CheckCircleOutlined /> : <Icon />}</div>
          <strong>{last && readOnly ? '输出只读报告' : title}</strong>
          <span>{last && readOnly ? '保留来源，支持继续追问' : desc}</span>
        </li>
      })}</ol>
    </div>
  </section>
}
