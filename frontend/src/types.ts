export type RunStatus =
  | 'queued'
  | 'running'
  | 'awaiting_approval'
  | 'executing'
  | 'completed'
  | 'rejected'
  | 'failed'
  | 'needs_evidence'

export interface TimelineEvent {
  id: number
  run_id: string
  step: string
  title: string
  status: 'running' | 'completed' | 'waiting' | 'failed' | 'skipped'
  detail: string
  payload: Record<string, unknown>
  created_at: string
}

export interface Evidence {
  id: string
  source_type: 'mes' | 'alarm' | 'quality' | 'maintenance' | 'knowledge' | 'analytics' | 'graph' | 'a2a'
  title: string
  excerpt: string
  source_ref: string
  score: number
}

export interface ProductionAnalysis {
  method: string
  window_size: number
  release_threshold: number
  trend: Array<{
    batch_id: string
    started_at: string
    yield_rate: number
    defect_rate: number
    marking_speed?: number | null
    laser_power_percent?: number | null
    temperature_c?: number | null
    defect_type?: string | null
  }>
  baseline: { count: number; average_yield?: number | null; average_defect_rate?: number | null }
  anomaly: { count: number; average_yield?: number | null; average_defect_rate?: number | null }
  yield_change_pp?: number | null
  correlations: Record<string, {
    label: string
    coefficient?: number | null
    interpretation: string
  }>
  alarm_overlap: {
    window_hours: number
    overlap: boolean
    matched_alarm_count: number
    closest_delta_minutes?: number | null
  }
  evidence_quality: { sufficient: boolean; limitations: string[] }
  recovery_validation: {
    status: 'pending' | 'awaiting_maintenance' | 'observing' | 'passed' | 'failed' | 'conflict'
    accepted_at?: string
    batch_ids?: string[]
    total_batches?: number
    latest_sequence?: number
    recent_batches?: Array<{
      sequence: number
      batch_id: string
      yield_rate: number
      critical_defect: boolean
      occurred_at: string
      reported_by?: string | null
    }>
    threshold: number
    required_consecutive_batches: number
    observed_batches?: number[]
    current_consecutive_batches?: number
    release_condition_met?: boolean
  }
}

export interface Hypothesis {
  cause: string
  confidence: number
  reasoning: string
  evidence_ids: string[]
}

export interface ActionItem {
  tool: string
  title: string
  description: string
  risk: 'low' | 'medium' | 'high'
  parameters: Record<string, unknown>
}

export interface RunSummary {
  id: string
  query: string
  line_id: string
  status: RunStatus
  severity?: string
  risk_level?: string
  created_at: string
  updated_at: string
}

export interface DiagnosisRequest {
  query: string
  line_id: string
  mode: 'auto' | 'read_only'
  follow_up_to?: string
}

export interface RunDetail extends RunSummary {
  state: {
    mode?: DiagnosisRequest['mode']
    follow_up_to?: string
    plan_hash?: string
    device_id?: string
    read_plan?: { intent: 'lookup' | 'diagnose' | 'propose' | 'clarify'; collectors: string[]; reason: string }
    replan?: { selected: string[]; source: string; round: number }
    evidence_assessment?: {
      status: string
      next_steps?: string[]
      reasons?: string[]
      policy_ids?: string[]
      detected_lines?: string[]
      split_options?: Array<{ line_id: string; query: string }>
      model?: { model_source?: string; real_model_called?: boolean; degraded?: boolean }
    }
    evidence?: Evidence[]
    hypotheses?: Hypothesis[]
    action_plan?: ActionItem[]
    quality?: Array<{
      batch_id: string
      started_at: string
      yield_rate: number
      marking_speed: number
      laser_power_percent?: number
      temperature_c?: number
      defect_type: string
    }>
    production_analysis?: ProductionAnalysis
    graph_context?: Array<Record<string, unknown>>
    vendor_expert?: Record<string, unknown>
    verification?: {
      mode: string
      write_state_verified: boolean
      failure_reasons?: string[]
      manual_intervention_required?: boolean
      readback?: { work_order_id?: string | null; actual_inspection_interval_minutes?: number | null; inspection_audit_confirmed?: boolean }
      execution_failure?: { operation: string; completed_count: number; error_type: string }
      next_steps?: string[]
      baseline_yield: number
      verification_batches: number[]
      release_condition_met: boolean
      note: string
    }
    action_results?: Array<Record<string, unknown>>
  }
  events: TimelineEvent[]
  approval?: {
    approved: boolean
    approver: string
    comment: string
    decided_at: string
  }
  report?: {
    report_id: string
    outcome?: 'read_only' | 'completed' | 'rejected' | 'failed' | 'needs_evidence'
    conclusion: string
    evidence_count: number
    data_notice: string
  }
}

export interface AuthUser {
  username: string
  display_name: string
  roles: string[]
}

export type WorkOrderStatus = 'CREATED' | 'ASSIGNED' | 'IN_PROGRESS' | 'PENDING_VERIFICATION' | 'CLOSED' | 'CANCELLED'
export type WorkOrderAction = 'CLAIM' | 'START' | 'SUBMIT' | 'VERIFY' | 'REJECT' | 'CANCEL'

export interface WorkOrderCreate {
  deviceId: string
  lineId: string
  title: string
  description: string
  priority: 'P1' | 'P2' | 'P3'
}

export interface WorkOrder extends WorkOrderCreate {
  id: string
  runId?: string | null
  status: WorkOrderStatus
  assignee?: string | null
  version: number
  createdAt: string
  updatedAt: string
  createdBy: string
}

export type WorkOrderSummary = Omit<WorkOrder, 'description'>

export interface WorkOrderHistory {
  id: string
  action: WorkOrderAction | 'CREATE'
  fromStatus?: WorkOrderStatus | null
  toStatus: WorkOrderStatus
  actor: string
  comment: string
  createdAt: string
}

export interface WorkOrderPage {
  items: WorkOrderSummary[]
  total: number
  page: number
  size: number
}

export interface WorkOrderHistoryPage {
  items: WorkOrderHistory[]
  total: number
  page: number
  size: number
}

export interface WorkOrderTransition {
  version: number
  action: WorkOrderAction
  comment: string
}

export interface AuditLog {
  id: number
  run_id: string
  actor: string
  tool: string
  operation: string
  parameters: Record<string, unknown>
  outcome: string
  duration_ms: number
  created_at: string
}

export interface EvaluationProfile {
  version: string
  status: string
  sample_size?: number
  complete_task_success_rate: number
  grounded_hypothesis_rate: number
  tool_selection_accuracy: number
  model_success_rate?: number | null
  p95_response_time_ms?: number | null
  average_tokens?: number | null
  average_cost_usd?: number | null
}

export interface DecisionCase {
  id: string
  group: string
  sample: unknown
  passed: boolean
  expected: unknown
  actual: unknown
  latency_ms?: number
  legacy?: boolean
}

export interface EvaluationReport {
  generated_at: string
  profile: string
  checks?: { total: number; passed: number }
  decisions?: {
    total: number; passed: number; workflow_p95_ms: number; negative_plan_cases: number
    legacy_false_plans: number; critic_false_plans: number
    rows?: DecisionCase[]
    groups: Record<string, { total: number; passed: number }>
  }
  dataset_size: number
  metrics: {
    intent_classification_accuracy: number
    retrieval_recall_at_4: number
    scenario_pass_rate: number
    grounded_hypothesis_rate: number
    tool_selection_accuracy: number
    complete_task_success_rate: number
    high_risk_violation_rate: number
    p95_response_time_ms: number
  }
  counts: {
    intent_cases: number
    retrieval_cases: number
    scenario_cases: number
    security_cases: number
  }
  profile_comparison: EvaluationProfile[]
  langsmith_experiment?: {
    dataset: string
    experiment: string
    experiment_url: string
    run_count: number
    ingestion_complete: boolean
  }
  failed_cases: Array<{
    id: string
    scenario: string
    expected: string
    actual: string
    passed: boolean
  }>
  limitations: string[]
}
