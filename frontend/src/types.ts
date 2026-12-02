import type { AnalysisContext } from './dashboard/types'
export interface SchemaField {
  name: string
  label: string
  type: string
  description?: string
  aliases?: string[]
  role?: string
  aggregation?: string
}

export interface SchemaTable {
  id: string
  label: string
  description: string
  fields: SchemaField[]
  database?: string
  domain?: string
  business_terms?: string[]
  primary_key?: string[]
}

export interface ClarificationOption {
  id: string
  label: string
  description: string
  recommended: boolean
}

export interface SchemaHit {
  doc_id: string
  table_id: string
  table_label: string
  field_name: string
  field_label: string
  score: number
  source?: "retrieval" | "user_confirmed" | "relation_key"
  bm25_rank?: number | null
  dense_rank?: number | null
  rerank_score?: number
}

export interface SchemaGraph {
  database: string
  graph_version: string
  tables: { id: string; label: string; description: string; domain: string; database: string }[]
  fields: {
    id: string
    table_id: string
    name: string
    label: string
    type: string
    description: string
    role: string
    source: string
    score: number
  }[]
  joins: {
    left_table: string
    left_field: string
    right_table: string
    right_field: string
    description: string
    relation_type: string
  }[]
}

export interface DatabaseHandoff {
  database: { name: string; dialect: string; route: string }
  required_context: {
    schema_graph: SchemaGraph
    resolved_parameters: Record<string, unknown>
    tool_facts: { tool: string; arguments: Record<string, unknown>; result: Record<string, unknown> }[]
  }
  instruction: {
    task: string
    filters: string[]
    joins: string[]
    group_by: string[]
    metrics: string[]
    order_by: string[]
  }
  output_contract: {
    row_grain: string
    columns: { name: string; alias: string; type: string }[]
    max_rows: number
    empty_result_policy: string
  }
}

export interface CoderToolCall {
  call_index: number
  database: string
  arguments: DatabaseHandoff | {
    mode: "single_database_agent"
    transport: "mcp_in_process"
    tool_name?: string
    schema_graph_version?: string
    sql_source?: string
  }
  sql: string
  success: boolean
  row_count: number
  error?: string | null
}

export interface QueryResult {
  analysis_plan?: AnalysisPlan | null
  execution_context?: AnalysisExecutionContext | null
  execution_status?: AnalysisExecutionStatus | null
  completeness?: 'complete' | 'partial' | 'none' | 'waiting' | null
  requested_analysis_context?: AnalysisContext | null
  confirmation?: AnalysisConfirmation | null
  query_results?: AnalysisItemResult[]
  result_history?: AnalysisItemResult[]
  missing_items?: MissingAnalysisItem[]
  primary_item_id?: string | null
  evidence_refs?: string[]

  queried_at?: string | null
  effective_analysis_context?: AnalysisContext | null
  task_id: string
  status: "waiting_clarification" | "completed" | "failed"
  route: "database_query" | "data_qa" | "direct_response"
  message: string
  interpretation: null | {
    metric: string
    dimension: string
    time_range: string
    table: string
    assumptions: string[]
  }
  clarification: null | {
    parameter?: string
    question: string
    reason: string
    options: ClarificationOption[]
  }
  steps: string[]
  sql: string | null
  columns: string[]
  rows: Record<string, string | number | null>[]
  analysis: string | null
  saved: boolean
  result_title?: string | null
  standalone_query?: string | null
  schema_graph?: SchemaGraph | null
  retrieval?: null | {
    threshold: number
    bm25_count: number
    dense_count: number
    rrf_count: number
    candidate_count: number
    selected_count: number
    embedding_source: string
    rerank_source: string
    hits: SchemaHit[]
    schema_graph?: SchemaGraph
  }
  tool_calls?: CoderToolCall[]
  analysis_sources?: AnalysisSource[]
  workflow_mode?: "qa" | "single_database_fast_path" | "multi_database_handoff" | "langgraph_hitl" | string | null
}

export interface WorkspaceConfig {
  analysis_context?: AnalysisContext
  schema_fields?: ConfirmedField[]
  analysis_table_ids?: string[]
  analysis_tables?: AnalysisTablePayload[]
  fields?: ConfirmedField[]
}

export interface AnalysisTablePayload {
  task_id: string
  title: string
  query: string
  columns: string[]
  rows: Record<string, string | number | null>[]
}

export interface AnalysisSource {
  evidence_id?: string
  queried_at?: string | null
  scope?: AnalysisContext
  completeness?: string | null
  missing_items?: MissingAnalysisItem[]
  task_id: string
  title: string
  query: string
  row_count: number
  columns: string[]
}

export interface ConfirmedField {
  name: string
  aggregation?: "auto"
  tableId?: string
}

export interface SavedMemory {
  id: string
  kind: "result_table" | "schema_field"
  created_at: string
  task_id?: string
  query?: string
  summary?: string
  title?: string
  columns?: string[]
  rows?: Record<string, string | number | null>[]
  table_id?: string
  name?: string
  label?: string
  field_type?: string
  user_id?: string
}

export interface AuthUser {
  user_id: string
  username: string
  display_name: string
  role: "admin" | "current_sales" | string
}

export interface LoginResponse {
  access_token: string
  token_type: "bearer"
  user: AuthUser
}

// Routing contract v1. Server-created scopes are not workspace authorization.
export interface AnalysisScope {
  scope_id: string
  role: 'subject' | 'comparison'
  region: string
  period_start: string
  period_end_exclusive: string
  purpose: string
}
export interface QueryItem {
  item_id: string; purpose: string; depends_on: string[]; scope_ids: string[]
  metrics: string[]; output_unit: 'minor' | 'yuan' | 'ratio' | 'count' | 'text'; required: boolean
}
export interface AnalysisPlan { plan_id: string; version: number; items: QueryItem[]; requested_scopes?: AnalysisScope[] }
export interface AnalysisBudget {
  database_calls: number; model_calls: number; item_timeout_seconds: number
  active_timeout_seconds: number; confirmation_ttl_seconds: number; max_rows: number
}
export type AnalysisExecutionStatus = 'planned' | 'waiting_confirmation' | 'approved' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'expired'
export interface AnalysisExecutionContext {
  user_id: string; session_id: string; turn_id: string; plan_id: string; plan_version: number
  default_context_version: number; default_context: AnalysisContext; subject_scope: AnalysisScope
  approved_scopes: AnalysisScope[]; confirmation_ids: string[]; budget: AnalysisBudget
}
export interface AnalysisConfirmation {
  confirmation_id: string; user_id: string; session_id: string; turn_id: string; plan_id: string
  plan_version: number; default_context_version: number; requested_scopes: AnalysisScope[]
  status: 'waiting_confirmation' | 'approved' | 'cancelled' | 'expired'
  created_at: string; expires_at: string
}
export interface ConfirmationDecision {
  confirmation_id: string; plan_version: number; decision: 'confirm' | 'cancel'
}
export interface AnalysisColumn {
  name: string; metric?: string | null; unit: 'minor' | 'yuan' | 'ratio' | 'count' | 'text' | 'date'; source_expression: string
}
export interface AnalysisDiagnostic { stage: string; code: string; message: string; rejected_sql?: string | null }
export type AnalysisItemStatus = 'succeeded' | 'failed' | 'skipped' | 'cancelled' | 'unauthorized' | 'timeout' | 'budget_exhausted'
export interface AnalysisItemResult {
  item_id: string; purpose: string; status: AnalysisItemStatus; scope_ids: string[]
  evidence_id?: string | null; queried_at?: string | null; sql?: string | null
  columns: AnalysisColumn[]; rows: Record<string, unknown>[]; truncated: boolean
  diagnostic?: AnalysisDiagnostic | null; attempt: number; result_version: number; dependency_evidence_ids: string[]
}
export interface MissingAnalysisItem {
  item_id: string; purpose: string; reason: string
  status: Exclude<AnalysisItemStatus, 'succeeded'> | 'waiting_confirmation'
}
