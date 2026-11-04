import { ref } from 'vue'
import { api } from '@/api'
import type { AppConfig, GatewayState } from '@/types'

export const config = ref<AppConfig | null>(null)
export const state = ref<GatewayState | null>(null)
export const now = ref(Date.now())
export const ready = ref(false)
export const loadError = ref<string | null>(null)

let timer: number | undefined

export async function bootstrap(): Promise<void> {
  try {
    const [cfg, snapshot] = await Promise.all([api.getConfig(), api.getState()])
    config.value = cfg
    state.value = snapshot
    ready.value = true
    if (!timer) {
      timer = window.setInterval(poll, 1000)
    }
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error)
  }
}

async function poll(): Promise<void> {
  now.value = Date.now()
  try {
    state.value = await api.getState()
  } catch {
    /* 网关暂时不可达时保留上一帧，顶栏仍可显示 */
  }
}

export function stopPolling(): void {
  if (timer) {
    clearInterval(timer)
    timer = undefined
  }
}

export async function refreshState(): Promise<void> {
  state.value = await api.getState()
  now.value = Date.now()
}

export async function saveConfig(next: AppConfig): Promise<void> {
  config.value = await api.saveConfig(next)
}

export function serviceConfig(id: string) {
  return config.value?.services.find((s) => s.id === id) ?? null
}

export function serviceRuntime(id: string) {
  return state.value?.services.find((s) => s.id === id) ?? null
}

export function serviceName(id: string | null): string {
  if (!id) return '空闲'
  return serviceConfig(id)?.name ?? id
}
