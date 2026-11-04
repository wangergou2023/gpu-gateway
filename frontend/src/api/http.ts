import type {
  AppConfig,
  GatewayState,
  LogEntry,
  PlanStep,
  ReleaseResult,
  StartResult,
  SwitchResult,
  TestResult,
} from '@/types'

/**
 * 真实后端契约（待实现）。
 * 约定：所有接口返回 JSON；错误时使用非 2xx + { error: string }。
 */
async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init.headers ?? {}) },
  })
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try {
      const body = (await res.json()) as { error?: string }
      if (body?.error) detail = body.error
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  return (await res.json()) as T
}

export const httpApi = {
  getState: () => request<GatewayState>('/api/state'),
  getConfig: () => request<AppConfig>('/api/config'),
  saveConfig: (cfg: AppConfig) =>
    request<AppConfig>('/api/config', { method: 'PUT', body: JSON.stringify(cfg) }),
  testService: (id: string) =>
    request<TestResult>(`/api/services/${id}/test`, { method: 'POST' }),
  startService: (id: string) =>
    request<StartResult>(`/api/services/${id}/start`, { method: 'POST' }),
  releaseService: (id: string) =>
    request<ReleaseResult>(`/api/services/${id}/release`, { method: 'POST' }),
  switchTo: (id: string) =>
    request<SwitchResult>('/api/lease/switch', { method: 'POST', body: JSON.stringify({ target: id }) }),
  previewRelease: (id: string) =>
    request<PlanStep[]>(`/api/services/${id}/release/preview`, { method: 'POST' }),
  getLogs: () => request<LogEntry[]>('/api/logs'),
}
