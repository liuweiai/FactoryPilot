import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../src/workspaceRecords.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } }).outputText
const { auditResult, filterRecords, summarizeStages, stageDescription } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`)

test('a human rejection and a tool failure have separate labels and filters', () => {
  assert.equal(auditResult('approved').kind, 'success')
  assert.equal(auditResult('rejected').kind, 'rejected')
  assert.notEqual(auditResult('rejected').color, 'green')
  assert.equal(auditResult('success:0').label, '成功 · 0 条')
  assert.equal(auditResult('failed:TimeoutError').kind, 'failure')
  assert.equal(auditResult('blocked').kind, 'failure')
  assert.equal(auditResult('uncertain').kind, 'other')
  assert.equal(auditResult('uncertain').label, 'uncertain')
})

test('filtering accepts pasted run labels, matches mixed case, resets invalid pages and intersects filters', () => {
  const match = {id:'ab343cef', status:'done', line:'LINE-02'}
  const rows = [match, {id:'ea97', status:'pending', line:'LINE-02'}]
  const fields = row => [row.id, row.line, 'RUN ' + row.id]
  const done = row => row.status === 'done'
  assert.deepEqual(filterRecords(rows, ' RUN AB34 ', done, fields, 2, 1).items, [match])
  assert.deepEqual(filterRecords(rows, 'line-02', done, fields, 1, 10).matches, [match])
  assert.equal(filterRecords(rows, 'no match', done, fields, 4, 10).page, 1)
  const recent = filterRecords(rows, '', () => true, fields, 9, 1)
  assert.equal(recent.page, 2)
  assert.equal(recent.matches.length, 2)
  assert.deepEqual(recent.items, [rows[1]])
})

test('stage summaries retain failures, prefer completed retries and keep unrecognized events', () => {
  const events = [
    {id:1, step:'triage', status:'completed'},
    {id:2, step:'mes_data', status:'failed'},
    {id:3, step:'after_collect', status:'completed'},
    {id:4, step:'unexpected', status:'waiting'},
  ]
  assert.deepEqual(summarizeStages(events).map(e=>e.id), [1, 2, 4])
  const retried = [...events, {id:5, step:'mes_data', status:'completed'}]
  assert.deepEqual(summarizeStages(retried).map(e=>e.id), [1, 4, 5])
  assert.equal(events[1].status, 'failed')
})

test('an old approval wait cannot override its subsequent decision', () => {
  const events = [
    {id:10, step:'approval', status:'waiting'},
    {id:11, step:'approval_decision', status:'completed', detail:'已通过'},
  ]
  assert.equal(summarizeStages(events)[0].detail,'已通过')
})

test('short descriptions are data-driven and never cover a failed step with a normal result', () => {
  const run = { line_id: 'LINE-02', state: {
    device_id:'DEV-L02-LASER', hypotheses: [{confidence: .907}], action_plan: [{risk:'medium'}, {risk:'high'}],
    production_analysis: {baseline:{average_yield:98.12}, anomaly:{average_yield:91.44}, yield_change_pp:-6.68},
  }}
  const describe = step => stageDescription({step, status:'completed', detail:'raw'},run)
  assert.match(describe('triage'), /LINE-02/)
  assert.match(describe('statistical_analysis'), /98.12% → 91.44%/)
  assert.match(describe('rca'), /91%/)
  assert.match(describe('plan'), /2 项操作.*高风险/)
  assert.equal(stageDescription({step:'plan', status:'failed', detail:'参数不匹配'},run), '参数不匹配')
  assert.equal(stageDescription({step:'quality_batch', status:'failed', detail:'数据冲突'},run), '数据冲突')
  assert.equal(describe('unknown'), 'raw')
})
