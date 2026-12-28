import type {
  AppConfig,
  GatewayState,
  GpuInfo,
  Lease,
  LogEntry,
  LogLevel,
  PlanStep,
  ReleaseResult,
  StartResult,
  ServiceRuntime,
  SwitchResult,
  TestResult,
} from '@/types'
import { buildPlan } from '@/utils/plan'

/* ------------------------------------------------------------------
   Mock 适配器：没有后端时也能完整走通 UI。
   数据存在内存里，页面刷新后回到初始场景（Ollama 占用、ComfyUI 排队）。
   ------------------------------------------------------------------ */

const now = () => Date.now()
const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

const DEFAULT_CONFIG: AppConfig = {
  version: 1,
  ui: { host: '127.0.0.1', port: 9000, authToken: '' },
  gpu: { devices: [], freeBelowMiB: 1024, pollMs: 300 },
  lease: {
    idleReleaseSec: 120,
    maxWaitSec: 90,
    policy: 'fifo',
    onReleaseFailure: 'abort',
    starvationSec: 120,
  },
  services: [
    {
      id: 'ollama',
      name: 'Ollama',
      enabled: true,
      adapter: 'ollama',
      backend: 'http://127.0.0.1:21434',
      listen: { host: '0.0.0.0', port: 11434 },
      health: { path: '/api/version', intervalSec: 5 },
      busy: { mode: 'inflight', checks: [] },
      release: {
        mode: 'builtin',
        timeoutSec: 30,
        retries: 2,
        verify: 'vram',
        onBusy: 'wait',
        busyTimeoutSec: 600,
      },
      wake: { command: '', cwd: '', env: {}, readyPath: '/api/version', timeoutSec: 90 },
      lease: { idleReleaseSec: null, priority: 'normal' },
    },
    {
      id: 'comfyui',
      name: 'ComfyUI',
      enabled: true,
      adapter: 'comfyui',
      backend: 'http://127.0.0.1:18188',
      listen: { host: '0.0.0.0', port: 8188 },
      health: { path: '/system_stats', intervalSec: 5 },
      busy: {
        mode: 'http',
        checks: [
          { path: '/queue', pointer: '/queue_running', expect: 'empty' },
          { path: '/queue', pointer: '/queue_pending', expect: 'empty' },
        ],
      },
      release: {
        mode: 'builtin',
        timeoutSec: 30,
        retries: 2,
        verify: 'vram',
        onBusy: 'wait',
        busyTimeoutSec: 600,
      },
      wake: { command: '', cwd: '', env: {}, readyPath: '/system_stats', timeoutSec: 90 },
      lease: { idleReleaseSec: null, priority: 'normal' },
    },
    {
      id: 'strata',
      name: 'Strata',
      enabled: true,
      adapter: 'strata',
      backend: 'http://127.0.0.1:18500',
      listen: { host: '0.0.0.0', port: 8080 },
      health: { path: '/health', intervalSec: 5 },
      busy: { mode: 'inflight', checks: [] },
      release: {
        mode: 'builtin',
        timeoutSec: 30,
        retries: 2,
        verify: 'vram',
        onBusy: 'wait',
        busyTimeoutSec: 600,
      },
      wake: { command: '', cwd: '', env: {}, readyPath: '/health', timeoutSec: 300 },
      lease: { idleReleaseSec: null, priority: 'normal' },
      strata: { apiKey: '' },
    },
  ],
}

let cfg: AppConfig = structuredClone(DEFAULT_CONFIG)

const bootedAt = now() - (2 * 3600 + 14 * 60) * 1000

let holder: string | null = 'ollama'
let leaseStartedAt = now() - 192_000
let lastActivityAt = now() - 33_000
let sourceIp: string | null = '192.168.1.23'
let queue: Array<{ serviceId: string; ip: string; since: number }> = [
  { serviceId: 'comfyui', ip: '192.168.1.45', since: now() - 48_000 },
]

let switchDurations = [4.0, 4.1, 3.6, 5.2, 4.4, 3.9, 2.8, 4.7, 6.1, 3.5, 4.2, 7.8]

let seq = 1000
const events: LogEntry[] = seedEvents()

const GPU_DEFS = [
  { index: 0, name: 'RTX 4060 Ti', totalMiB: 16380, systemMiB: 143 },
  { index: 1, name: 'RTX 3060', totalMiB: 12288, systemMiB: 127 },
]

const GPU_LOAD: Record<string, Record<number, number>> = {
  ollama: { 0: 10445, 1: 7168 },
  comfyui: { 0: 9216, 1: 6144 },
  strata: { 0: 11800, 1: 9200 },
}

function nameOf(id: string | null): string {
  if (!id) return '空闲'
  return cfg.services.find((s) => s.id === id)?.name ?? id
}

function idleSeconds(): number {
  if (!holder) return cfg.lease.idleReleaseSec
  const override = cfg.services.find((s) => s.id === holder)?.lease.idleReleaseSec
  return override ?? cfg.lease.idleReleaseSec
}

function log(
  level: LogLevel,
  service: string,
  message: string,
  extra: { durationMs?: number; switch?: boolean } = {},
) {
  events.unshift({
    id: ++seq,
    ts: now(),
    level,
    service,
    message,
    durationMs: extra.durationMs,
    switch: extra.switch,
  })
  if (events.length > 200) events.length = 200
}

function seedEvents(): LogEntry[] {
  const t = now()
  const rows: Array<[number, LogLevel, string, string, number?, boolean?]> = [
    [3, 'INFO', 'gateway', '切换完成 ComfyUI → Ollama · 释放 1.2s · 归还 2.8s', 4000, true],
    [3, 'INFO', 'ollama', '租约授予 · 来源 192.168.1.23 · 空闲释放 120s'],
    [4, 'INFO', 'gpu', 'GPU0 11.8G → 0.1G，GPU1 9.4G → 0.1G，低于阈值', 2800],
    [5, 'INFO', 'comfyui', 'POST /free 200 · {"unload_models":true,"free_memory":true}', 1200],
    [6, 'WARN', 'comfyui', '队列仍有 1 个待处理任务，等待 1.2s 后释放', 1200],
    [7, 'INFO', 'gateway', '收到切换请求 ComfyUI → Ollama · 触发者 192.168.1.23'],
    [36, 'INFO', 'gateway', 'Ollama 请求挂起（持有人 ComfyUI，排队位置 1）', 43000],
    [120, 'WARN', 'comfyui', '释放后显存仍有 4.2G，重试 1/2', 8600],
    [180, 'INFO', 'gateway', '切换完成 Ollama → ComfyUI', 4100, true],
    [300, 'ERROR', 'ollama', '健康检查失败 ECONNREFUSED · 重试 2/3 后恢复', 6000],
    [420, 'INFO', 'gateway', '切换完成 ComfyUI → Ollama · 释放 1.0s · 归还 3.7s', 4700, true],
    [600, 'INFO', 'gpu', '采样 nvidia-smi · GPU0 102 MB / GPU1 96 MB'],
    [720, 'INFO', 'gateway', '切换完成 Ollama → ComfyUI · 释放 1.4s · 归还 2.1s', 3500, true],
    [8064, 'INFO', 'gateway', '启动完成 · 监听 0.0.0.0:11434、0.0.0.0:8188 · 接管既有租约'],
  ]
  return rows.map(([ago, level, service, message, durationMs, sw], i) => ({
    id: ++seq,
    ts: t - ago * 1000,
    level,
    service,
    message,
    durationMs,
    switch: sw,
  }))
}

function totalUsed(): number {
  return buildGpus().reduce((acc, gpu) => acc + gpu.usedMiB, 0)
}

function buildGpus(): GpuInfo[] {
  const load = holder ? GPU_LOAD[holder] ?? {} : {}
  return GPU_DEFS.map((def) => {
    const byService: Record<string, number> = {}
    const mib = load[def.index] ?? 0
    if (mib > 0 && holder) byService[holder] = mib
    const usedMiB = def.systemMiB + Object.values(byService).reduce((a, b) => a + b, 0)
    return { ...def, usedMiB, byService }
  })
}

function promote(reason: string) {
  if (!queue.length) return
  const next = queue.shift()!
  const from = holder
  holder = next.serviceId
  sourceIp = next.ip
  leaseStartedAt = now()
  lastActivityAt = now()
  const durationMs = 3600 + Math.round(Math.random() * 1200)
  switchDurations = [...switchDurations.slice(-11), durationMs / 1000]
  log('INFO', 'gateway', `切换完成 ${nameOf(from)} → ${nameOf(holder)} · ${reason}`, {
    durationMs,
    switch: true,
  })
}

function tick() {
  const t = now()
  if (holder && t >= lastActivityAt + idleSeconds() * 1000) {
    const reclaimed = nameOf(holder)
    holder = null
    sourceIp = null
    log('INFO', 'gateway', `空闲 ${idleSeconds()}s，释放 ${reclaimed} 的租约`)
    promote('空闲回收')
  } else if (!holder && queue.length) {
    promote('队列调度')
  }
}

function buildState(): GatewayState {
  tick()
  const gpus = buildGpus()
  const services: ServiceRuntime[] = cfg.services.map((s) => {
    const depth = queue.filter((q) => q.serviceId === s.id).length
    const isHolder = holder === s.id
    return {
      id: s.id,
      online: true,
      latencyMs: s.adapter === 'ollama' ? 12 : 8,
      state: isHolder ? 'holding' : depth ? 'queued' : 'idle',
      vramMiB: gpus.reduce((acc, g) => acc + (g.byService[s.id] ?? 0), 0),
      runningTasks: isHolder ? (s.adapter === 'ollama' ? 2 : 1) : 0,
      pendingTasks: 0,
      queueDepth: depth,
    }
  })

  const lease: Lease = {
    holder,
    sourceIp,
    startedAt: leaseStartedAt,
    expiresAt: lastActivityAt + idleSeconds() * 1000,
    idleReleaseSec: idleSeconds(),
  }

  return {
    lease,
    queue: queue.map((q) => ({ ...q })),
    services,
    gpus,
    events: events.map((e) => ({ ...e })),
    switchDurations: [...switchDurations],
    uptimeSec: Math.round((now() - bootedAt) / 1000),
  }
}

export const mockApi = {
  async getState(): Promise<GatewayState> {
    return buildState()
  },

  async getConfig(): Promise<AppConfig> {
    return structuredClone(cfg)
  },

  async saveConfig(next: AppConfig): Promise<AppConfig> {
    await delay(220)
    cfg = structuredClone(next)
    log('INFO', 'gateway', '配置已保存并应用 · 监听端口已重绑')
    return structuredClone(cfg)
  },

  async startService(id: string): Promise<StartResult> {
    await delay(500)
    const service = cfg.services.find((s) => s.id === id)
    if (!service) return { ok: false, error: '服务不存在' }
    if (!(service.wake?.command ?? '').trim()) return { ok: false, error: '未配置启动命令' }
    return { ok: true, already: true, latencyMs: 1 }
  },

  async testService(id: string): Promise<TestResult> {
    await delay(650)
    const service = cfg.services.find((s) => s.id === id)
    if (!service) return { ok: false, latencyMs: 0, error: '服务不存在' }
    if (service.adapter === 'strata') {
      return { ok: true, latencyMs: 8, version: '0.1.94 · qwen4-35b-a3b' }
    }
    return { ok: true, latencyMs: service.adapter === 'ollama' ? 12 : 8, version: '0.12.0' }
  },

  async releaseService(id: string): Promise<ReleaseResult> {
    const service = cfg.services.find((s) => s.id === id)
    if (service?.release.onBusy === 'wait' && holder === id) {
      await delay(1200)
      log('INFO', id, '仍有任务在跑，等待其结束后再释放')
    }
    await delay(900)
    const before = totalUsed()
    if (holder === id) {
      holder = null
      sourceIp = null
    }
    const after = totalUsed()
    const method =
      id === 'comfyui' ? 'POST /free' : id === 'strata' ? 'POST /unload' : 'keep_alive=0'
    log('INFO', id, `释放完成 · ${method} · 显存已归还`, {
      durationMs: 900,
    })
    promote('释放后调度')
    return { ok: true, freedMiB: Math.max(0, before - after), durationMs: 900 }
  },

  async switchTo(id: string): Promise<SwitchResult> {
    await delay(450)
    if (holder === id) return { ok: true, durationMs: 0 }
    queue = queue.filter((q) => q.serviceId !== id)
    const from = holder
    holder = id
    leaseStartedAt = now()
    lastActivityAt = now()
    sourceIp = '192.168.1.10'
    const durationMs = 4000
    switchDurations = [...switchDurations.slice(-11), durationMs / 1000]
    log('INFO', 'gateway', `切换完成 ${nameOf(from)} → ${nameOf(id)} · 管理员强制切换`, {
      durationMs,
      switch: true,
    })
    return { ok: true, durationMs }
  },

  async previewRelease(id: string): Promise<PlanStep[]> {
    const service = cfg.services.find((s) => s.id === id)
    if (!service) return []
    return buildPlan(service, {
      freeBelowMiB: cfg.gpu.freeBelowMiB,
      onFailure: cfg.lease.onReleaseFailure,
    })
  },

  async getLogs(): Promise<LogEntry[]> {
    return events.map((e) => ({ ...e }))
  },
}
