import type { AuditLog, AuthUser, DiagnosisRequest, EvaluationReport, RunDetail, RunSummary, WorkOrder, WorkOrderCreate, WorkOrderHistoryPage, WorkOrderPage, WorkOrderStatus, WorkOrderTransition } from './types'

const API_BASE = import.meta.env.VITE_API_BASE ?? ''

export class ApiError extends Error {
  constructor(public readonly status: number, message: string, public readonly code?: string) {
    super(message)
    this.name = 'ApiError'
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }))
    const detail = typeof body.detail === 'string' ? body.detail : undefined
    throw new ApiError(response.status, body.message ?? detail ?? (response.status === 422 ? '请检查输入格式和长度' : '请求失败'), body.code)
  }
  return response.json() as Promise<T>
}

export const api = {
  listWorkOrders: (page = 0, size = 20, status?: WorkOrderStatus) => {
    const params = new URLSearchParams({ page: String(page), size: String(size) })
    if (status) params.set('status', status)
    return request<WorkOrderPage>(`/api/work-orders?${params}`)
  },
  getWorkOrder: (id: string) => request<WorkOrder>(`/api/work-orders/${encodeURIComponent(id)}`),
  workOrderHistory: (id: string, page = 0, size = 20) => request<WorkOrderHistoryPage>(`/api/work-orders/${encodeURIComponent(id)}/history?page=${page}&size=${size}`),
  createWorkOrder: (body: WorkOrderCreate, key: string) => request<WorkOrder>('/api/work-orders', {
    method: 'POST', headers: { 'Idempotency-Key': key }, body: JSON.stringify(body),
  }),
  transitionWorkOrder: (id: string, body: WorkOrderTransition, key: string) => request<WorkOrder>(`/api/work-orders/${encodeURIComponent(id)}/transitions`, {
    method: 'POST', headers: { 'Idempotency-Key': key }, body: JSON.stringify(body),
  }),
  submitDemoInspection: (id: string, body: { sequence: number; yieldRate: number; criticalDefect: boolean }) =>
    request<{ sequence: number; batchId: string; duplicate: boolean }>(`/api/work-orders/${encodeURIComponent(id)}/demo-inspections`, {
      method: 'POST', body: JSON.stringify(body),
    }),
  login: (username: string, password: string) =>
    request<AuthUser>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  me: () => request<AuthUser>('/api/auth/me'),
  logout: () => request<{ status: string }>('/api/auth/logout', { method: 'POST' }),
  listRuns: () => request<RunSummary[]>('/api/runs?limit=100'),
  listAuditLogs: (limit = 100, runId?: string) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (runId) params.set('run_id', runId)
    return request<AuditLog[]>(`/api/audit-logs?${params.toString()}`)
  },
  evaluationReport: async () => {
    const response = await fetch('/evaluation-report.json', { cache: 'no-store' })
    if (!response.ok) throw new Error('评测报告加载失败')
    return response.json() as Promise<EvaluationReport>
  },
  getRun: (id: string) => request<RunDetail>(`/api/runs/${id}`),
  createRun: (payload: DiagnosisRequest, key?: string) =>
    request<RunSummary>('/api/runs', {
      method: 'POST',
      headers: key ? { 'Idempotency-Key': key } : undefined,
      body: JSON.stringify(payload),
    }),
  approve: (id: string, approved: boolean, approver: string, comment: string, planHash?: string) =>
    request<RunSummary>(`/api/runs/${id}/approval`, {
      method: 'POST',
      body: JSON.stringify({ approved, approver, comment, plan_hash: planHash }),
    }),
  eventUrl: (id: string, after = 0) => `${API_BASE}/api/runs/${id}/events?after=${after}`,
}
