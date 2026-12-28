import type { PlanStep, ServiceConfig } from '@/types'

export interface PlanOptions {
  freeBelowMiB: number
  onFailure?: 'abort' | 'proceed'
}

/**
 * 把释放配置翻译成人类可读的执行步骤。
 * 同一份逻辑用于「执行计划」预览、试运行弹窗和 mock 的 previewRelease。
 */
export function buildPlan(service: ServiceConfig, opts: PlanOptions): PlanStep[] {
  const steps: PlanStep[] = []

  if (service.release.onBusy === 'wait') {
    const subject =
      service.adapter === 'comfyui' || (service.adapter === 'generic' && service.busy.mode === 'http')
        ? '运行或排队中的任务'
        : '在途生成请求'
    steps.push({
      text: `若仍有${subject}，等待其结束（最长 ${service.release.busyTimeoutSec}s，超时放弃切换）`,
    })
  } else if (service.adapter === 'comfyui') {
    steps.push({ text: '中断当前任务', code: 'POST /interrupt' })
    steps.push({ text: '清空排队任务', code: 'POST /queue {"clear":true}' })
  } else {
    steps.push({ text: '断开正在生成的请求' })
  }

  if (service.release.mode === 'builtin') {
    if (service.adapter === 'ollama') {
      steps.push({ text: '读取已加载模型', code: 'GET /api/ps' })
      steps.push({ text: '逐个卸载，keep_alive 置 0', code: 'POST /api/generate {"keep_alive":0}' })
    } else if (service.adapter === 'comfyui') {
      steps.push({ text: '确认队列没有运行中任务', code: 'GET /queue' })
      steps.push({
        text: '卸载模型并释放显存',
        code: 'POST /free {"unload_models":true,"free_memory":true}',
      })
    } else if (service.adapter === 'strata') {
      steps.push({ text: '读取 Strata 运行状态', code: 'GET /v1/status' })
      steps.push({ text: '卸载模型并释放显存', code: 'POST /unload' })
    } else {
      steps.push({ text: '调用内置释放流程' })
    }
  } else if (service.release.mode === 'http') {
    const http = service.release.http
    steps.push({
      text: '调用自定义释放接口',
      code: http ? `${http.method} ${http.path}` : '未配置',
    })
  } else {
    steps.push({ text: '执行本地命令', code: service.release.shell?.command || '未配置' })
    if (service.wake?.command) {
      steps.push({ text: '切换回来时执行唤醒命令', code: service.wake.command })
    }
  }

  if (service.release.verify === 'vram') {
    steps.push({ text: `轮询 nvidia-smi，各卡占用 ≤ ${opts.freeBelowMiB} MB` })
  }

  steps.push({
    text: `超时 ${service.release.timeoutSec}s · 重试 ${service.release.retries} 次 · 失败${
      opts.onFailure === 'proceed' ? '继续' : '中止'
    }切换`,
  })

  return steps
}

/** 试运行弹窗里展示的多行文本 */
export function planToText(service: ServiceConfig, opts: PlanOptions): string {
  return buildPlan(service, opts)
    .map((s, i) => {
      const head = `${i + 1}  ${s.text}`
      return s.code ? `${head}\n   ${s.code}` : head
    })
    .join('\n\n')
}
