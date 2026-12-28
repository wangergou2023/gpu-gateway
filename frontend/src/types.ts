export type LogLevel = 'INFO' | 'WARN' | 'ERROR'
export type ReleaseMode = 'builtin' | 'http' | 'shell'
export type VerifyMode = 'vram' | 'none'
export type ServiceState = 'holding' | 'queued' | 'idle' | 'offline'
export type AdapterKind = 'ollama' | 'comfyui' | 'strata' | 'generic'

export interface ListenConfig {
  host: string
  port: number
}

export interface HealthConfig {
  path: string
  intervalSec: number
}

export interface BusyCheck {
  path: string
  pointer: string
  expect: 'empty' | 'nonempty'
}

export interface BusyConfig {
  /** inflight: 网关在途的生成类请求；http: 轮询后端接口 */
  mode: 'inflight' | 'http'
  checks: BusyCheck[]
}

export interface HttpRelease {
  method: 'GET' | 'POST' | 'PUT' | 'DELETE'
  path: string
  headers: Record<string, string>
  body: string
}

export interface ShellRelease {
  command: string
  cwd: string
}

export interface ReleaseConfig {
  mode: ReleaseMode
  timeoutSec: number
  retries: number
  verify: VerifyMode
  /** 任务仍在运行时：等待其结束，还是中断任务直接释放 */
  onBusy: 'wait' | 'force'
  /** 等待模式下的最长等待，超时放弃本次切换（不中断任务） */
  busyTimeoutSec: number
  http?: HttpRelease
  shell?: ShellRelease
}

export interface WakeConfig {
  command: string
  cwd: string
  env: Record<string, string>
  readyPath: string
  timeoutSec: number
}

export interface ServiceLeaseConfig {
  idleReleaseSec: number | null
  priority: 'normal' | 'high'
}

export interface StrataConfig {
  /** Strata 的 API Key；留空时后端会回退读取环境变量 STRATA_API_KEY */
  apiKey: string
}

export interface ServiceConfig {
  id: string
  name: string
  enabled: boolean
  adapter: AdapterKind
  backend: string
  listen: ListenConfig
  health: HealthConfig
  busy: BusyConfig
  release: ReleaseConfig
  wake: WakeConfig
  lease: ServiceLeaseConfig
  /** 仅 adapter === 'strata' 时使用 */
  strata?: StrataConfig
}

export interface UiConfig {
  host: string
  port: number
  authToken: string
}

export interface GpuConfig {
  /** 参与互斥的显卡序号；留空表示自动使用全部显卡（换机器不用改配置） */
  devices: number[]
  freeBelowMiB: number
  pollMs: number
}

export interface LeasePolicyConfig {
  idleReleaseSec: number
  maxWaitSec: number
  policy: 'fifo' | 'priority'
  onReleaseFailure: 'abort' | 'proceed'
  starvationSec: number
}

export interface AppConfig {
  version: number
  ui: UiConfig
  gpu: GpuConfig
  lease: LeasePolicyConfig
  services: ServiceConfig[]
}

export interface Lease {
  holder: string | null
  sourceIp: string | null
  startedAt: number
  expiresAt: number
  idleReleaseSec: number
}

export interface QueueEntry {
  serviceId: string
  ip: string
  since: number
}

export interface ServiceRuntime {
  id: string
  online: boolean
  latencyMs: number
  state: ServiceState
  vramMiB: number
  /** Ollama: 在途生成请求；ComfyUI: queue_running；Strata: 在途请求 */
  runningTasks: number
  /** ComfyUI: queue_pending；Strata 暂为 0 */
  pendingTasks: number
  /** 该服务在网关等待队列里的请求数 */
  queueDepth: number
}

export interface GpuInfo {
  index: number
  name: string
  totalMiB: number
  usedMiB: number
  systemMiB: number
  byService: Record<string, number>
}

export interface LogEntry {
  id: number
  ts: number
  level: LogLevel
  service: string
  message: string
  durationMs?: number
  switch?: boolean
}

export interface SystemInfo {
  memTotalMiB: number
  memUsedMiB: number
  memAvailableMiB: number
  memFreeMiB: number
  swapTotalMiB: number
  swapUsedMiB: number
  /** 数据来源：proc-meminfo 或 psutil */
  source: string
}

export interface GatewayState {
  lease: Lease
  queue: QueueEntry[]
  services: ServiceRuntime[]
  gpus: GpuInfo[]
  /** 系统内存；后端取不到时为 null */
  system?: SystemInfo | null
  events: LogEntry[]
  switchDurations: number[]
  uptimeSec: number
  /** 后端运行的操作系统：windows 或 linux */
  platform?: 'windows' | 'linux'
}

export interface StartResult {
  ok: boolean
  already?: boolean
  latencyMs?: number
  error?: string
}

export interface TestResult {
  ok: boolean
  latencyMs: number
  version?: string
  error?: string
}

export interface ReleaseResult {
  ok: boolean
  freedMiB: number
  durationMs: number
}

export interface SwitchResult {
  ok: boolean
  durationMs: number
}

export interface PlanStep {
  text: string
  code?: string
}
