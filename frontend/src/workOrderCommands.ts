import type { AuthUser, WorkOrder, WorkOrderAction } from './types'

export function allowedWorkOrderActions(order: WorkOrder, user: AuthUser | null): WorkOrderAction[] {
  if (!user) return []
  const supervisor = user.roles.some(role => role === 'SUPERVISOR' || role === 'ADMIN')
  const assigned = order.assignee === user.username
  const actions: WorkOrderAction[] = []
  if (order.status === 'CREATED') actions.push('CLAIM')
  if (order.status === 'ASSIGNED' && assigned) actions.push('START')
  if (order.status === 'IN_PROGRESS' && assigned) actions.push('SUBMIT')
  if (order.status === 'PENDING_VERIFICATION' && supervisor) actions.push('VERIFY', 'REJECT')
  if (['CREATED', 'ASSIGNED'].includes(order.status) && supervisor) actions.push('CANCEL')
  return actions
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${canonical((value as Record<string, unknown>)[key])}`).join(',')}}`
  }
  return JSON.stringify(value)
}

type JournalStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
type PendingCommand = { fingerprint: string; key: string }

function newCommandKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return `wo-${Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')}`
}

/** Keep the same command identity across timeouts, rerenders and page reloads. */
export class WorkOrderCommandJournal {
  private readonly memory = new Map<string, PendingCommand>()
  constructor(private readonly storage?: JournalStorage, private readonly newKey = newCommandKey) {}

  keyFor(scope: string, body: unknown): string {
    const fingerprint = canonical(body)
    let previous = this.memory.get(scope)
    if (!previous && this.storage) {
      try { previous = JSON.parse(this.storage.getItem(`factorypilot:commands:${scope}`) ?? 'null') as PendingCommand | undefined } catch { /* An unavailable browser store does not prevent submission. */ }
    }
    if (previous?.fingerprint === fingerprint && typeof previous.key === 'string') {
      this.memory.set(scope, previous)
      return previous.key
    }
    const pending = { fingerprint, key: this.newKey() }
    this.memory.set(scope, pending)
    try { this.storage?.setItem(`factorypilot:commands:${scope}`, JSON.stringify(pending)) } catch { /* Retain in memory when storage is full. */ }
    return pending.key
  }

  complete(scope: string): void {
    // A tombstone also prevents a failed removeItem from reviving a completed key.
    this.memory.set(scope, { fingerprint: '', key: '' })
    try { this.storage?.removeItem(`factorypilot:commands:${scope}`) } catch { /* The active tab still clears its pending command. */ }
  }
}
