export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown
  constructor(status: number, detail: unknown) {
    const message = typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map(item => typeof item === 'object' && item !== null && 'msg' in item ? String(item.msg) : JSON.stringify(item)).join('；') : '服务暂时不可用'
    super(message); this.name = 'ApiError'; this.status = status; this.detail = detail
  }
}
export type RequestOptions = RequestInit & { timeoutMs?: number }
export function createRequestClient(dependencies: { fetch?: typeof fetch; base?: string; token?: () => string | null; onUnauthorized?: () => void } = {}) {
  let epoch = 0
  const invalidate = () => { epoch++ }
  async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const identity = epoch
    const controller = new AbortController()
    const cancel = () => controller.abort(options.signal?.reason ?? new DOMException('请求已取消', 'AbortError'))
    if (options.signal?.aborted) cancel()
    else options.signal?.addEventListener('abort', cancel, { once: true })
    const timeout = setTimeout(() => controller.abort(new DOMException('请求超时，请重试', 'TimeoutError')), options.timeoutMs ?? 90_000)
    const current = () => { if (identity !== epoch) throw new DOMException('身份已变更，忽略旧请求', 'AbortError'); if (controller.signal.aborted) throw controller.signal.reason }
    try {
      current()
      const headers = new Headers(options.headers)
      if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
      const bearer = dependencies.token?.()
      if (bearer) headers.set('Authorization', `Bearer ${bearer}`)
      const response = await (dependencies.fetch ?? fetch)((dependencies.base ?? '') + path, { ...options, headers, signal: controller.signal })
      current()
      const body = await response.json().catch(() => ({}))
      current()
      if (!response.ok) {
        if (response.status === 401) { invalidate(); dependencies.onUnauthorized?.() }
        throw new ApiError(response.status, body.detail)
      }
      return body as T
    } catch (error) {
      if (error instanceof ApiError) throw error
      current()
      if (error instanceof ApiError || (error instanceof Error && ['AbortError', 'TimeoutError'].includes(error.name))) throw error
      throw new Error('无法连接后端服务，请检查网络连接')
    } finally {
      clearTimeout(timeout)
      options.signal?.removeEventListener('abort', cancel)
    }
  }
  return { request, invalidate }
}
