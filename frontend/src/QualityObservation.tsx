import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import { readingLabel } from './yieldSeries'
import type { ProductionAnalysis, RunDetail } from './types'

const readings = [
  { id: 'pass', label: '达标', yieldRate: 98.5, criticalDefect: false },
  { id: 'low', label: '偏低', yieldRate: 96, criticalDefect: false },
  { id: 'defect', label: '关键缺陷', yieldRate: 99, criticalDefect: true },
]

type Props = {
  runId: string
  orderId: string
  recovery: ProductionAnalysis['recovery_validation']
  refreshRun: (id: string) => Promise<RunDetail>
  allowDemoInspection: boolean
}

export function QualityObservation({ runId, orderId, recovery, refreshRun, allowDemoInspection }: Props) {
  const accepted = Boolean(recovery.accepted_at)
  const latest = recovery.latest_sequence ?? 0
  const streak = recovery.current_consecutive_batches ?? 0
  const batches = recovery.recent_batches?.slice(-6) ?? []
  const [waitFor, setWaitFor] = useState<number | 'acceptance' | null>(null)
  const [notice, setNotice] = useState('')
  const [posting, setPosting] = useState(false)
  const lock = useRef(false)

  // A terminal diagnosis no longer has a live SSE subscription. Only poll if
  // Java has already accepted the work and its outbox event is still in transit.
  useEffect(() => {
    if (accepted) return
    let active = true
    api.getWorkOrder(orderId).then(order => {
      if (active && order.status === 'CLOSED' && order.runId === runId) setWaitFor('acceptance')
    }).catch(() => { /* Manual refresh remains available when Java is offline. */ })
    return () => { active = false }
  }, [accepted, orderId, runId])

  useEffect(() => {
    if (waitFor === null) return
    if (waitFor === 'acceptance' ? accepted : latest >= waitFor) {
      setWaitFor(null)
      setNotice('')
      return
    }
    let active = true
    let timer: number
    const deadline = Date.now() + 10000
    const check = async () => {
      try {
        const data = (await refreshRun(runId)).state.production_analysis?.recovery_validation
        if (waitFor === 'acceptance' ? data?.accepted_at : (data?.latest_sequence ?? 0) >= waitFor) return
      } catch { /* Allow a transient read failure while the receipt is pending. */ }
      if (!active) return
      if (Date.now() >= deadline) {
        setWaitFor(null)
        setNotice('暂未收到事件，请稍后点击“刷新质检”核对。')
        return
      }
      timer = window.setTimeout(check, 600)
    }
    timer = window.setTimeout(check, 300)
    return () => { active = false; window.clearTimeout(timer) }
  }, [waitFor, accepted, latest, refreshRun, runId])

  const submit = async ({ yieldRate, criticalDefect }: typeof readings[number]) => {
    if (lock.current || waitFor !== null || !accepted || !allowDemoInspection) return
    lock.current = true
    setPosting(true)
    setNotice('')
    try {
      const receipt = await api.submitDemoInspection(orderId, { sequence: latest + 1, yieldRate, criticalDefect })
      setWaitFor(receipt.sequence)
    } catch (error) {
      setNotice(error instanceof ApiError && error.status === 409
        ? '该批次已变更，请刷新质检并核对读数。'
        : '未确认录入结果，请先刷新质检，再核对是否需要重试。')
    } finally {
      lock.current = false
      setPosting(false)
    }
  }

  const status = waitFor === 'acceptance' ? '工单已关闭，正在同步验收结果…'
    : waitFor !== null ? '已提交，正在等待质检回执…' : posting ? '正在提交…' : notice
  if (!accepted) return status ? <p role="status" className="quality-sync">{status}</p> : null
  return <section className="quality-observation" aria-label="验收后质检" data-sequence={latest} data-streak={streak}>
    <header>
      <strong>验收后质检</strong>
      <span>连续达标 <b>{streak}</b> 批 · 复核要求为连续 {recovery.required_consecutive_batches} 批良率 ≥ {recovery.threshold}% 且无关键缺陷</span>
    </header>
    {batches.length > 0 && <ol className="batch-history" aria-label="最近质检批次">
      {batches.map(batch => {
        const label = readingLabel(batch, recovery.threshold)
        return <li key={batch.sequence} data-pass={label === '达标'}>
          <span title={new Date(batch.occurred_at).toLocaleString('zh-CN')}>{batch.batch_id}</span>
          <strong>{batch.yield_rate}%</strong>
          <span>{label}</span>
          {batch.reported_by && <small>{batch.reported_by}</small>}
        </li>
      })}
    </ol>}
    {allowDemoInspection && recovery.status !== 'conflict' && <div className="demo-inspections">
      <span>模拟录入第 {latest + 1} 批</span>
      {readings.map(item => <button type="button" key={item.id} data-reading={item.id}
        disabled={posting || waitFor !== null} onClick={() => void submit(item)}>
        {item.label} {item.yieldRate}%
      </button>)}
      <span role="status">{status}</span>
    </div>}
  </section>
}
