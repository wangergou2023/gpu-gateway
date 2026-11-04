import type { ServiceConfig } from '@/types'

export interface ValidationContext {
  uiPort: number
  otherPort: number | null
}

/**
 * 返回字段级错误；空对象代表通过。
 * 这里只做前端能做的检查，端口占用之类的最终以后端为准。
 */
export function validateService(service: ServiceConfig, ctx: ValidationContext): Record<string, string> {
  const errors: Record<string, string> = {}

  if (!service.name.trim()) errors.name = '名称不能为空'

  try {
    const url = new URL(service.backend)
    if (!/^https?:$/.test(url.protocol)) errors.backend = '只支持 http / https'
    if (!url.hostname) errors.backend = '缺少主机名'
  } catch {
    errors.backend = '地址格式不正确，例如 http://127.0.0.1:21434'
  }

  const port = service.listen.port
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    errors.port = '端口需在 1–65535 之间'
  } else if (port === ctx.uiPort) {
    errors.port = '与管理界面端口冲突'
  } else if (ctx.otherPort !== null && port === ctx.otherPort) {
    errors.port = '与另一个服务的转发端口冲突'
  }

  if (!service.health.path.startsWith('/')) errors.healthPath = '路径需以 / 开头'
  if (service.health.intervalSec < 1) errors.healthInterval = '间隔至少 1 秒'

  if (service.busy.mode === 'http') {
    if (!service.busy.checks.length) errors.busy = '至少保留一条检查条件'
    else if (service.busy.checks.some((c) => !c.path.startsWith('/'))) errors.busy = '判定路径需以 / 开头'
  }

  if (service.release.mode === 'http') {
    if (!service.release.http?.path.startsWith('/')) errors.httpPath = '路径需以 / 开头'
    const body = service.release.http?.body?.trim()
    if (body) {
      try {
        JSON.parse(body)
      } catch {
        errors.httpBody = '不是合法 JSON'
      }
    }
  }

  if (service.release.mode === 'shell' && !service.release.shell?.command.trim()) {
    errors.shellCommand = '命令不能为空'
  }

  if (service.release.timeoutSec < 1) errors.releaseTimeout = '超时至少 1 秒'

  if (service.release.onBusy === 'wait' && service.release.busyTimeoutSec < 1) {
    errors.busyTimeoutSec = '等待上限至少 1 秒'
  }

  return errors
}

export function validateGlobal(input: {
  uiPort: number
  servicePorts: number[]
  freeBelowMiB: number
  pollMs: number
  idleReleaseSec: number
  maxWaitSec: number
}): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!Number.isInteger(input.uiPort) || input.uiPort < 1 || input.uiPort > 65535) {
    errors.uiPort = '端口需在 1–65535 之间'
  } else if (input.servicePorts.includes(input.uiPort)) {
    errors.uiPort = '与服务的转发端口冲突'
  }
  if (input.freeBelowMiB < 0) errors.freeBelowMiB = '不能为负数'
  if (input.pollMs < 50) errors.pollMs = '至少 50ms'
  if (input.idleReleaseSec < 5) errors.idleReleaseSec = '至少 5 秒'
  if (input.maxWaitSec < 1) errors.maxWaitSec = '至少 1 秒'
  return errors
}
