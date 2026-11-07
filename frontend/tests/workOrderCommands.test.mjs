import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/workOrderCommands.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } }).outputText
const { WorkOrderCommandJournal, allowedWorkOrderActions } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`)

function harness() {
  const values = new Map()
  let next = 0
  return {
    storage: { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) },
    newKey: () => `command-${++next}`,
  }
}

test('an ambiguous response can be retried after reload with exactly the same command identity', () => {
  const { storage, newKey } = harness()
  const first = new WorkOrderCommandJournal(storage, newKey)
  const body = { version: 3, action: 'SUBMIT', comment: 'replaced the lens' }
  const key = first.keyFor('operator:transition:wo-1', body)
  const reloaded = new WorkOrderCommandJournal(storage, newKey)
  assert.equal(reloaded.keyFor('operator:transition:wo-1', { comment: body.comment, action: body.action, version: body.version }), key)
  assert.notEqual(reloaded.keyFor('operator:transition:wo-2', body), key)
  assert.notEqual(reloaded.keyFor('supervisor:transition:wo-1', body), key)
})

test('a confirmed result releases the command so an intentional later submission receives a new key', () => {
  const { storage, newKey } = harness()
  const journal = new WorkOrderCommandJournal(storage, newKey)
  const body = { title: 'inspect equipment', deviceId: 'DEV-L02-LASER' }
  const key = journal.keyFor('supervisor:create', body)
  journal.complete('supervisor:create')
  assert.notEqual(journal.keyFor('supervisor:create', body), key)
})

test('a stale state refresh creates a distinct command for the new version', () => {
  const { storage, newKey } = harness()
  const journal = new WorkOrderCommandJournal(storage, newKey)
  const key = journal.keyFor('operator:transition:wo-1', { version: 0, action: 'CLAIM', comment: 'take ownership' })
  assert.notEqual(journal.keyFor('operator:transition:wo-1', { version: 1, action: 'CLAIM', comment: 'take ownership' }), key)
})

test('storage denial still preserves keys within the active page', () => {
  const storage = { getItem() { throw Error('blocked') }, setItem() { throw Error('blocked') }, removeItem() { throw Error('blocked') } }
  let count = 0
  const journal = new WorkOrderCommandJournal(storage, () => `key-${++count}`)
  assert.equal(journal.keyFor('create', { a: 1 }), journal.keyFor('create', { a: 1 }))
  journal.complete('create')
  assert.equal(journal.keyFor('create', { a: 1 }), 'key-2')
})

test('a failed browser storage delete cannot revive a confirmed command in the active page', () => {
  const values = new Map()
  const storage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value), removeItem() { throw Error('blocked') } }
  let count = 0
  const journal = new WorkOrderCommandJournal(storage, () => `key-${++count}`)
  assert.equal(journal.keyFor('create', { a: 1 }), 'key-1')
  journal.complete('create')
  assert.equal(journal.keyFor('create', { a: 1 }), 'key-2')
})

test('an operator cannot act for another assignee or accept their own completed repair', () => {
  const operator = { username: 'operator', roles: ['OPERATOR'] }
  const supervisor = { username: 'supervisor', roles: ['SUPERVISOR'] }
  assert.deepEqual(allowedWorkOrderActions({ status: 'CREATED' }, operator), ['CLAIM'])
  assert.deepEqual(allowedWorkOrderActions({ status: 'ASSIGNED', assignee: 'someone-else' }, operator), [])
  assert.deepEqual(allowedWorkOrderActions({ status: 'IN_PROGRESS', assignee: 'operator' }, operator), ['SUBMIT'])
  assert.deepEqual(allowedWorkOrderActions({ status: 'PENDING_VERIFICATION', assignee: 'operator' }, operator), [])
  assert.deepEqual(allowedWorkOrderActions({ status: 'PENDING_VERIFICATION' }, supervisor), ['VERIFY', 'REJECT'])
  assert.deepEqual(allowedWorkOrderActions({ status: 'CLOSED', assignee: 'operator' }, supervisor), [])
  assert.deepEqual(allowedWorkOrderActions({ status: 'CREATED' }, null), [])
})
