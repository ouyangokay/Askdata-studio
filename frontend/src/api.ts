import type { AuthUser, LoginResponse, QueryResult, SavedMemory, SchemaField, SchemaTable, WorkspaceConfig } from "./types"

import { createRequestClient } from './dashboard/request'
import type { RequestOptions } from './dashboard/request'
import type { DashboardOptions, DashboardOverview, DashboardRegion } from './dashboard/types'
export { ApiError } from './dashboard/request'
const TOKEN_KEY = "askdata_access_token"
const QUERY_TIMEOUT_MS = 200_000
function token() { return sessionStorage.getItem(TOKEN_KEY) }
const client = createRequestClient({ base: import.meta.env.VITE_API_BASE ?? '', token, onUnauthorized: () => { sessionStorage.removeItem(TOKEN_KEY); window.dispatchEvent(new Event('askdata:unauthorized')) } })
export const request = client.request
let loginGeneration = 0
function clearSession() { loginGeneration++; client.invalidate(); sessionStorage.removeItem(TOKEN_KEY) }

export const api = {
  hasSession: () => Boolean(token()),
  login: async (username: string, password: string) => {
    const generation = ++loginGeneration
    client.invalidate()
    const result = await request<LoginResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    })
    if (generation !== loginGeneration) throw new DOMException("登录已取消", "AbortError")
    client.invalidate()
    sessionStorage.setItem(TOKEN_KEY, result.access_token)
    return result.user
  },
  me: () => request<AuthUser>("/api/auth/me"),
  logout: async () => {
    const generation = ++loginGeneration
    client.invalidate()
    try {
      if (token()) await request<{ logged_out: boolean }>("/api/auth/logout", { method: "POST" })
    } finally {
      if (generation === loginGeneration) clearSession()
    }
  },
  clearSession,
  dashboardOptions: (options?: RequestOptions) => request<DashboardOptions>("/api/dashboard/options", options),
  dashboardOverview: (month: string, options?: RequestOptions) => request<DashboardOverview>(`/api/dashboard/overview?month=${encodeURIComponent(month)}`, options),
  dashboardRegion: (region: string, month: string, options?: RequestOptions) => request<DashboardRegion>(`/api/dashboard/regions/${encodeURIComponent(region)}?month=${encodeURIComponent(month)}`, options),
  conversations: () => request<{ id: string; title: string; updatedAt: string }[]>("/api/conversations"),
  conversation: (id: string) => request<{ id: string; title: string; updatedAt: string; turns: { query: string; result: QueryResult; clarification_resumable?: boolean }[]; workspace: WorkspaceConfig }>(`/api/conversations/${encodeURIComponent(id)}`),
  saveWorkspace: (id: string, workspace: WorkspaceConfig) => request<{ saved: boolean }>(`/api/conversations/${encodeURIComponent(id)}/workspace`, { method: "PUT", body: JSON.stringify(workspace) }),
  deleteConversation: (id: string) => request<{ deleted: boolean }>(`/api/conversations/${encodeURIComponent(id)}`, { method: "DELETE" }),
  schema: () => request<SchemaTable[]>("/api/schema"),
  query: (query: string, workspace: WorkspaceConfig, sessionId: string) =>
    request<QueryResult>("/api/query", {
      method: "POST",
      timeoutMs: QUERY_TIMEOUT_MS,
      body: JSON.stringify({ query, session_id: sessionId, workspace }),
    }),
  analysisConfirmation: (taskId: string, confirmationId: string, planVersion: number, decision: 'confirm'|'cancel') =>
    request<QueryResult>(`/api/tasks/${encodeURIComponent(taskId)}/analysis-confirmation`, { method: 'POST', timeoutMs: QUERY_TIMEOUT_MS, body: JSON.stringify({confirmation_id: confirmationId, plan_version: planVersion, decision}) }),
  retryAnalysisItem: (taskId: string, itemId: string, planVersion: number, resultVersion: number) =>
    request<QueryResult>(`/api/tasks/${encodeURIComponent(taskId)}/analysis-items/${encodeURIComponent(itemId)}/retry`, { method: 'POST', timeoutMs: QUERY_TIMEOUT_MS, body: JSON.stringify({plan_version: planVersion, result_version: resultVersion}) }),
  clarify: (taskId: string, optionId: string) =>
    request<QueryResult>(`/api/tasks/${taskId}/clarify`, {
      method: "POST",
      timeoutMs: QUERY_TIMEOUT_MS,
      body: JSON.stringify({ option_id: optionId }),
    }),
  save: (taskId: string) =>
    request<{ saved: boolean }>("/api/memories", {
      method: "POST",
      body: JSON.stringify({ task_id: taskId }),
    }),
  memories: () => request<SavedMemory[]>("/api/memories"),
  saveField: (tableId: string, field: SchemaField) =>
    request<{ saved: boolean }>("/api/memories/fields", {
      method: "POST",
      body: JSON.stringify({
        table_id: tableId,
        name: field.name,
        label: field.label,
        field_type: field.type,
      }),
    }),
  deleteMemory: (memoryId: string) =>
    request<{ deleted: boolean }>(`/api/memories/${encodeURIComponent(memoryId)}`, {
      method: "DELETE",
    }),
}
