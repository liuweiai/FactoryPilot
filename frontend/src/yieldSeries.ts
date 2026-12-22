import type { ProductionAnalysis } from './types'

type ProductionSample = { batch_id: string; yield_rate: number }
type Inspection = NonNullable<ProductionAnalysis['recovery_validation']['recent_batches']>[number]

function readingLabel(batch: Inspection, threshold: number) {
  return batch.critical_defect ? '关键缺陷' : batch.yield_rate < threshold ? '偏低' : '达标'
}

export function buildYieldSeries(samples: ProductionSample[], recovery?: ProductionAnalysis['recovery_validation']) {
  const historic = [...samples].reverse()
  const recent = recovery?.accepted_at ? recovery.recent_batches ?? [] : []
  const threshold = recovery?.threshold ?? 97
  const labels = historic.map(item => item.batch_id.replace('BATCH-', 'B'))
  const history: Array<number | null> = historic.map(item => item.yield_rate)
  const inspections: Array<null | {
    value: number
    name: string
    symbol: string
    symbolSize: number
    itemStyle: { color: string }
  }> = historic.map(() => null)

  for (const [index, batch] of recent.entries()) {
    // One gap marker is enough even when two sequence numbers are very far apart.
    if (index > 0 && batch.sequence !== recent[index - 1].sequence + 1) {
      labels.push('缺批')
      history.push(null)
      inspections.push(null)
    }
    labels.push(batch.batch_id)
    history.push(null)
    const name = readingLabel(batch, threshold)
    inspections.push({
      value: batch.yield_rate, name,
      symbol: name === '关键缺陷' ? 'diamond' : 'circle',
      symbolSize: name === '关键缺陷' ? 12 : 7,
      itemStyle: { color: name === '关键缺陷' ? '#ff7185' : name === '偏低' ? '#ffbd69' : '#55d8bc' },
    })
  }
  const min = Math.max(0, Math.min(88, Math.floor(Math.min(
    ...historic.map(item => item.yield_rate), ...recent.map(item => item.yield_rate), threshold,
  )) - 2))
  return { labels, history, inspections, historyCount: historic.length, inspectionCount: recent.length, min, threshold }
}

export { readingLabel }
