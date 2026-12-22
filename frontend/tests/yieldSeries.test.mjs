import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/yieldSeries.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } }).outputText
const { buildYieldSeries } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`)

const historic = [
  { batch_id: 'BATCH-2', yield_rate: 91 },
  { batch_id: 'BATCH-1', yield_rate: 98 },
]
const batch = (sequence, rate, defect = false) => ({
  sequence, batch_id: 'SIM-'+sequence, yield_rate: rate, critical_defect: defect,
})

test('show the actual number of recorded historic batches without mutating their order', () => {
  const chart = buildYieldSeries(historic)
  assert.equal(chart.historyCount, 2)
  assert.equal(chart.inspectionCount, 0)
  assert.deepEqual(chart.history, [98,91])
  assert.deepEqual(chart.labels, ['B1','B2'])
  assert.equal(historic[0].yield_rate, 91)
})

test('post-repair readings are separate from diagnosis, and a critical defect overrides a high yield', () => {
  const chart = buildYieldSeries(historic, { threshold: 97, accepted_at: '2026-12-02', recent_batches: [
    batch(1,97),batch(2,99,true),batch(3,96),batch(4,0),
  ] })
  assert.equal(chart.inspectionCount, 4)
  assert.deepEqual(chart.history, [98,91,null,null,null,null])
  assert.deepEqual(chart.inspections.slice(0,2), [null,null])
  assert.deepEqual(chart.inspections.slice(2).map(item => item.value), [97,99,96,0])
  assert.deepEqual(chart.inspections.slice(2).map(item => item.name), ['达标','关键缺陷','偏低','偏低'])
  assert.notEqual(chart.inspections[3].symbol, chart.inspections[2].symbol)
  assert.equal(chart.min, 0)
})

test('no fake observations before acceptance or across a missing sequence', () => {
  const recent_batches = [batch(1,98.2),batch(6,99)]
  assert.equal(buildYieldSeries(historic, { recent_batches }).inspectionCount, 0)
  const chart = buildYieldSeries(historic, { threshold: 97, accepted_at: '2026-12-02', recent_batches })
  assert.equal(chart.inspectionCount, 2)
  assert.deepEqual(chart.labels, ['B1','B2','SIM-1','缺批','SIM-6'])
  assert.equal(chart.inspections[3],null)
  assert.equal(chart.history.length,chart.inspections.length)
})
