<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { api } from '@/api'
import { config, refreshState, saveConfig as persistConfig, state } from '@/stores/gateway'
import { openModal } from '@/composables/useModal'
import { toast } from '@/composables/useToast'
import { deepClone } from '@/utils/clone'
import { fmtGB } from '@/utils/format'
import { buildPlan, planToText } from '@/utils/plan'
import { validateService } from '@/utils/validate'
import Icon from '@/components/Icon.vue'
import SaveBar from '@/components/SaveBar.vue'
import type { ServiceConfig } from '@/types'

const services = computed(() => config.value?.services ?? [])
const activeId = ref('')
const drafts = reactive<Record<string, ServiceConfig>>({})
const saving = ref(false)
const testing = ref(false)
const starting = ref(false)
const startOpen = ref(true)
const showStrataKey = ref(false)

watch(
  services,
  (list) => {
    if (!list.length) return
    if (!activeId.value || !list.some((s) => s.id === activeId.value)) activeId.value = list[0].id
    for (const service of list) {
      if (!drafts[service.id]) {
        const copy = deepClone(service)
        if (!copy.wake) {
          copy.wake = { command: '', cwd: '', env: {}, readyPath: copy.health.path, timeoutSec: 90 }
        } else {
          copy.wake.cwd ??= ''
          copy.wake.env ??= {}
        }
        if (copy.adapter === 'strata') {
          copy.strata ??= { apiKey: '' }
          copy.strata.apiKey ??= ''
        }
        drafts[service.id] = copy
      }
    }
  },
  { immediate: true },
)

const saved = computed(() => services.value.find((s) => s.id === activeId.value) ?? null)
const draft = computed<ServiceConfig | null>(() => drafts[activeId.value] ?? null)

const dirty = computed(() => {
  if (!draft.value || !saved.value) return false
  return JSON.stringify(draft.value) !== JSON.stringify(saved.value)
})

const errors = computed<Record<string, string>>(() => {
  if (!draft.value || !config.value) return {}
  const other = config.value.services.find((s) => s.id !== activeId.value)
  return validateService(draft.value, {
    uiPort: config.value.ui.port,
    otherPort: other?.listen.port ?? null,
  })
})
const errorCount = computed(() => Object.keys(errors.value).length)
const dirtyText = computed(() =>
  errorCount.value ? `有未保存的修改 · ${errorCount.value} 处需要修正` : '有未保存的修改',
)

const plan = computed(() => {
  if (!draft.value || !config.value) return []
  return buildPlan(draft.value, {
    freeBelowMiB: config.value.gpu.freeBelowMiB,
    onFailure: config.value.lease.onReleaseFailure,
  })
})

const modeLabel = computed(
  () =>
    ({ builtin: '内置适配器', http: '自定义 HTTP', shell: 'Shell 命令' })[
      draft.value?.release.mode ?? 'builtin'
    ],
)

const publicUrl = computed(() =>
  draft.value ? `http://${location.hostname}:${draft.value.listen.port}` : '',
)

const strataKey = computed({
  get: () => draft.value?.strata?.apiKey ?? '',
  set: (value: string) => {
    if (!draft.value) return
    draft.value.strata ??= { apiKey: '' }
    draft.value.strata.apiKey = value
  },
})

const headerBadge = computed(() => {
  const rt = state.value?.services.find((s) => s.id === activeId.value)
  if (!rt?.online) return { cls: 'badge-bad', dot: 'dot-bad', text: '离线' }
  if (rt.state === 'holding') return { cls: 'badge-ok', dot: 'dot-ok', text: '占用中' }
  if (rt.state === 'queued') return { cls: 'badge-warn', dot: 'dot-warn', text: '排队中' }
  return { cls: 'badge-muted', dot: 'dot-muted', text: '空闲' }
})

const tabDot = (id: string) => {
  const rt = state.value?.services.find((s) => s.id === id)
  if (!rt?.online) return 'dot-bad'
  if (rt.state === 'holding') return 'dot-ok'
  if (rt.state === 'queued') return 'dot-warn'
  return 'dot-muted'
}

const activeOnline = computed(
  () => state.value?.services.find((s) => s.id === activeId.value)?.online ?? false,
)

watch(
  () => [activeId.value, activeOnline.value],
  () => {
    startOpen.value = !activeOnline.value || !(drafts[activeId.value]?.wake.command ?? '').trim()
  },
  { immediate: true },
)

const envText = computed({
  get: () =>
    Object.entries(draft.value?.wake.env ?? {})
      .map(([key, value]) => `${key}=${value}`)
      .join('\n'),
  set: (text: string) => {
    if (!draft.value) return
    const env: Record<string, string> = {}
    for (const line of text.split('\n')) {
      const trimmed = line.trim()
      if (!trimmed || trimmed.startsWith('#')) continue
      const index = trimmed.indexOf('=')
      if (index > 0) env[trimmed.slice(0, index).trim()] = trimmed.slice(index + 1).trim()
    }
    draft.value.wake.env = env
  },
})

const startExample = computed(() => {
  const isWindows = state.value?.platform === 'windows'
  if (draft.value?.adapter === 'comfyui') {
    if (isWindows) {
      return {
        command: 'powershell -NoProfile -Command "Start-Process python -ArgumentList \'main.py\',\'--listen\',\'0.0.0.0\' -WindowStyle Hidden"',
        cwd: 'C:\\ComfyUI',
        readyPath: '/system_stats',
        timeoutSec: 120,
      }
    }
    return {
      command: './run.sh --host 0.0.0.0',
      cwd: '/home/yourname/ComfyUI',
      readyPath: '/system_stats',
      timeoutSec: 120,
    }
  }
  if (draft.value?.adapter === 'strata') {
    if (isWindows) {
      return {
        command:
          '"%LOCALAPPDATA%\\Programs\\Strata\\control\\bin\\strata.cmd" runtime start --profile app-1',
        cwd: '',
        readyPath: '/health',
        timeoutSec: 300,
      }
    }
    return {
      command: 'strata runtime start --profile app-1',
      cwd: '',
      readyPath: '/health',
      timeoutSec: 300,
    }
  }
  if (isWindows) {
    return {
      command: 'powershell -NoProfile -Command "Start-Process \'ollama\' -ArgumentList \'serve\' -WindowStyle Hidden"',
      cwd: '',
      readyPath: '/api/version',
      timeoutSec: 90,
    }
  }
  return {
    command: 'sudo -n systemctl start ollama',
    cwd: '',
    readyPath: '/api/version',
    timeoutSec: 90,
  }
})

const effectiveIdle = computed(
  () => draft.value?.lease.idleReleaseSec ?? config.value?.lease.idleReleaseSec ?? 120,
)

watch(
  () => draft.value?.release.mode,
  (mode) => {
    const current = draft.value
    if (!current || !mode) return
    if (mode === 'http' && !current.release.http) {
      current.release.http = { method: 'POST', path: '/free', headers: {}, body: '' }
    }
    if (mode === 'shell' && !current.release.shell) {
      current.release.shell = { command: '', cwd: '' }
    }
  },
)

function addCheck() {
  draft.value?.busy.checks.push({ path: '/queue', pointer: '/queue_pending', expect: 'empty' })
}

function removeCheck(index: number) {
  if (!draft.value || draft.value.busy.checks.length <= 1) return
  draft.value.busy.checks.splice(index, 1)
}

function onIdleOverride(event: Event) {
  if (!draft.value) return
  const raw = (event.target as HTMLInputElement).value.trim()
  draft.value.lease.idleReleaseSec = raw === '' ? null : Number(raw)
}

const planOptions = () => ({
  freeBelowMiB: config.value?.gpu.freeBelowMiB ?? 1024,
  onFailure: config.value?.lease.onReleaseFailure,
})

async function test() {
  if (!draft.value) return
  testing.value = true
  const name = draft.value.name
  try {
    const result = await api.testService(draft.value.id)
    toast(
      result.ok
        ? `连接成功 · ${name} · ${result.latencyMs} ms${result.version ? ` · ${result.version}` : ''}`
        : `连接失败 · ${name}：${result.error ?? '未知错误'}`,
    )
  } catch (error) {
    toast(`连接失败 · ${name}：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    testing.value = false
  }
}

function applyStartExample() {
  if (!draft.value) return
  const example = startExample.value
  draft.value.wake.command = example.command
  draft.value.wake.cwd = example.cwd
  draft.value.wake.readyPath = example.readyPath
  draft.value.wake.timeoutSec = example.timeoutSec
  toast('已填入示例，按需修改后保存')
}

async function startNow() {
  if (!draft.value) return
  const name = draft.value.name
  starting.value = true
  try {
    const result = await api.startService(draft.value.id)
    if (result.ok) {
      toast(result.already ? `${name} 已在线` : `${name} 启动成功 · ${result.latencyMs ?? 0} ms`)
      await refreshState()
    } else {
      toast(`启动失败：${result.error ?? '未知错误'}`)
    }
  } catch (error) {
    toast(`启动失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    starting.value = false
  }
}

function preview() {
  if (!draft.value) return
  const service = draft.value
  openModal({
    title: `试运行 · ${service.name}`,
    intro: '仅展示切换时会执行的步骤，不会发送任何请求。',
    code: planToText(service, planOptions()),
    actions: [{ label: '关闭', kind: 'primary' }],
  })
}

function release() {
  if (!draft.value) return
  const service = draft.value
  openModal({
    title: `立即释放 · ${service.name}`,
    intro:
      service.release.onBusy === 'wait'
        ? `将执行 ${service.name} 的释放流程；若仍有任务在跑，会等待其结束（最长 ${service.release.busyTimeoutSec} 秒）后再释放。`
        : `将执行 ${service.name} 的释放流程，并中断正在运行的任务。`,
    code: planToText(service, planOptions()),
    actions: [
      { label: '取消', kind: 'ghost' },
      {
        label: '确认释放',
        kind: 'danger',
        run: async () => {
          const result = await api.releaseService(service.id)
          await refreshState()
          toast(`已释放 ${service.name} · ${fmtGB(result.freedMiB)} · ${(result.durationMs / 1000).toFixed(1)}s`)
        },
      },
    ],
  })
}

async function save() {
  if (!draft.value || !config.value) return
  if (errorCount.value) {
    toast('请先修正表单中的错误')
    return
  }
  saving.value = true
  try {
    const next = deepClone(config.value)
    const index = next.services.findIndex((s) => s.id === activeId.value)
    next.services[index] = deepClone(draft.value)
    await persistConfig(next)
    const fresh = config.value?.services.find((s) => s.id === activeId.value)
    if (fresh) drafts[activeId.value] = deepClone(fresh)
    toast('已保存并应用 · 监听端口已重绑')
  } catch (error) {
    toast(`保存失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    saving.value = false
  }
}

function discard() {
  if (!saved.value) return
  drafts[activeId.value] = deepClone(saved.value)
  toast('已放弃修改')
}
</script>

<template>
  <div class="page-head">
    <div class="seg-tabs">
      <button
        v-for="service in services"
        :key="service.id"
        type="button"
        :class="{ active: service.id === activeId }"
        @click="activeId = service.id"
      >
        <i class="dot" :class="tabDot(service.id)"></i>{{ service.name }}
      </button>
    </div>
    <div style="display: flex; align-items: center; gap: 12px">
      <span class="badge" :class="headerBadge.cls">
        <i class="dot" :class="headerBadge.dot"></i>{{ headerBadge.text }}
      </span>
      <span class="hint">同一套 schema，每个服务一份配置</span>
    </div>
  </div>

  <div v-if="draft && config" class="grid">
    <!-- 基本信息 -->
    <article class="card col-12">
      <div class="card-head">
        <h3>基本信息</h3>
      </div>
      <div class="grid-3">
        <label class="field">
          <span class="label">显示名称</span>
          <input v-model="draft.name" class="input" :class="{ invalid: errors.name }" />
          <span v-if="errors.name" class="err">{{ errors.name }}</span>
        </label>
        <div class="field">
          <span class="label">启用</span>
          <div class="switch-row">
            <button
              type="button"
              class="switch"
              :class="{ on: draft.enabled }"
              role="switch"
              :aria-checked="draft.enabled"
              @click="draft.enabled = !draft.enabled"
            />
            <span class="hint">启用后网关才会监听并转发</span>
          </div>
        </div>
        <div class="field">
          <span class="label">适配器</span>
          <div class="readonly">
            <span class="badge badge-accent">内置 · {{ draft.adapter }}</span>
            <span class="hint">提供健康检查与释放的默认实现</span>
          </div>
        </div>
      </div>
    </article>

    <!-- 访问地址 -->
    <article class="card col-12">
      <div class="card-head">
        <h3>访问地址</h3>
        <span class="hint">别人访问转发地址，互斥由网关执行</span>
      </div>
      <div class="grid-2">
        <div class="field">
          <span class="label">后端真实地址</span>
          <div class="with-btn">
            <input
              v-model="draft.backend"
              class="input mono"
              :class="{ invalid: errors.backend }"
              placeholder="http://127.0.0.1:21434"
            />
            <button class="btn btn-sm" type="button" :disabled="testing" @click="test">
              {{ testing ? '测试中…' : '测试连接' }}
            </button>
          </div>
          <span v-if="errors.backend" class="err">{{ errors.backend }}</span>
          <span class="hint">{{ draft.name }} 实际监听的地址，建议只绑 127.0.0.1</span>
        </div>
        <div class="field">
          <span class="label">转发监听</span>
          <div class="input-row">
            <select v-model="draft.listen.host" class="input host">
              <option>0.0.0.0</option>
              <option>127.0.0.1</option>
            </select>
            <span class="colon">:</span>
            <input
              v-model.number="draft.listen.port"
              type="number"
              class="input mono port"
              :class="{ invalid: errors.port }"
            />
          </div>
          <span v-if="errors.port" class="err">{{ errors.port }}</span>
          <span class="hint">局域网用户访问这个地址；0.0.0.0 表示对外开放</span>
        </div>
      </div>

      <div class="inline-hint">
        <Icon name="clock" :size="14" />
        当前对外地址 <code>{{ publicUrl }}</code>
      </div>
      <div v-if="draft.adapter === 'strata'" class="field" style="margin-top: 12px">
        <span class="label">Strata API Key</span>
        <div class="with-btn">
          <input
            v-model="strataKey"
            class="input mono"
            :type="showStrataKey ? 'text' : 'password'"
            placeholder="留空则读取环境变量 STRATA_API_KEY；未启用 API Key 时留空"
          />
          <button class="btn btn-sm" type="button" @click="showStrataKey = !showStrataKey">
            {{ showStrataKey ? '隐藏' : '显示' }}
          </button>
        </div>
        <span class="hint">
          仅网关调用 <code>/v1/status</code> 与 <code>/unload</code> 时使用（来自 Strata profile/run config 的
          <code>api_key</code>，或 <code>strata launch --show-key</code>）；客户端请求仍原样透传自己的
          Authorization / x-api-key
        </span>
      </div>
      <div class="warn-strip">
        <Icon name="alert" :size="14" />
        修改监听地址或端口会立即重绑，该端口上的在途连接将断开。
      </div>
    </article>

    <!-- 启动配置 -->
    <details
      class="fold col-12"
      :open="startOpen"
      @toggle="startOpen = ($event.target as HTMLDetailsElement).open"
    >
      <summary>
        启动配置
        <span class="badge badge-muted">可选</span>
        <span class="hint">服务离线时使用；也可以在总览页点“启动”</span>
        <Icon class="chev" name="chevron" :size="14" />
      </summary>
      <div class="fold-body">
        <div class="grid-2">
          <label class="field">
            <span class="label">启动命令</span>
            <input v-model="draft.wake.command" class="input mono" :placeholder="startExample.command" />
            <span class="hint">
              命令必须自己后台运行并立刻返回；Windows 用 Start-Process -WindowStyle Hidden；Linux 用 systemctl start 或 nohup … &
            </span>
          </label>
          <label class="field">
            <span class="label">工作目录</span>
            <input
              v-model="draft.wake.cwd"
              class="input mono"
              :placeholder="startExample.cwd || '可留空'"
            />
            <span class="hint">ComfyUI 的 run.sh 依赖自身目录，必须填</span>
          </label>
        </div>
        <div class="grid-2" style="margin-top: 12px">
          <label class="field">
            <span class="label">就绪探测路径</span>
            <input v-model="draft.wake.readyPath" class="input mono" :placeholder="startExample.readyPath" />
          </label>
          <label class="field">
            <span class="label">等待 (秒)</span>
            <input v-model.number="draft.wake.timeoutSec" type="number" class="input mono" />
          </label>
        </div>
        <label class="field" style="margin-top: 12px">
          <span class="label">环境变量（每行 KEY=VALUE，可选）</span>
          <textarea
            v-model="envText"
            class="input mono textarea"
            rows="3"
            placeholder="OLLAMA_HOST=127.0.0.1:21434"
          ></textarea>
        </label>
        <div style="display: flex; gap: 8px; align-items: center; margin-top: 12px; flex-wrap: wrap">
          <button
            class="btn btn-sm btn-primary"
            type="button"
            :disabled="!draft.wake.command.trim() || starting"
            @click="startNow"
          >
            {{ starting ? '启动中…' : '立即启动' }}
          </button>
          <button class="btn btn-sm" type="button" @click="applyStartExample">填入示例</button>
          <span class="hint">Windows 请确认运行账号有相应权限；Linux 若需要 sudo，请先配免密 sudoers</span>
        </div>
      </div>
    </details>

    <!-- 健康检查 -->
    <article class="card col-6">
      <div class="card-head"><h3>健康检查</h3></div>
      <div class="grid-2" style="gap: 12px">
        <label class="field">
          <span class="label">请求路径</span>
          <input v-model="draft.health.path" class="input mono" :class="{ invalid: errors.healthPath }" />
          <span v-if="errors.healthPath" class="err">{{ errors.healthPath }}</span>
        </label>
        <label class="field">
          <span class="label">间隔 (秒)</span>
          <input
            v-model.number="draft.health.intervalSec"
            type="number"
            class="input mono"
            :class="{ invalid: errors.healthInterval }"
          />
          <span v-if="errors.healthInterval" class="err">{{ errors.healthInterval }}</span>
        </label>
      </div>
      <span class="hint" style="margin-top: 8px">连续 3 次失败标记为离线；离线时请求直接返回 502</span>
    </article>

    <!-- 忙碌判定 -->
    <article class="card col-6">
      <div class="card-head">
        <h3>忙碌判定</h3>
        <span class="hint">只在释放 / 切换时决定要不要等</span>
      </div>

      <label class="field" style="margin-bottom: 12px">
        <span class="label">判定方式</span>
        <select v-model="draft.busy.mode">
          <option value="inflight">网关在途请求（推荐 Ollama）</option>
          <option value="http">轮询后端接口</option>
        </select>
      </label>

      <template v-if="draft.busy.mode === 'inflight'">
        <div class="inline-hint">
          <Icon name="clock" :size="14" />
          以网关正在转发的生成类请求为准；模型已加载但空闲时不算忙，可直接卸载。
        </div>
      </template>

      <template v-else>
        <div v-for="(check, index) in draft.busy.checks" :key="index" class="check-row">
          <input v-model="check.path" class="input mono" placeholder="/queue" />
          <input v-model="check.pointer" class="input mono" placeholder="/queue_running" />
          <select v-model="check.expect" class="input">
            <option value="empty">为空</option>
            <option value="nonempty">非空</option>
          </select>
          <button
            type="button"
            class="btn btn-icon btn-ghost"
            :disabled="draft.busy.checks.length <= 1"
            title="删除条件"
            @click="removeCheck(index)"
          >
            <Icon name="x" :size="13" />
          </button>
        </div>

        <button class="btn btn-sm" type="button" style="margin-top: 8px" @click="addCheck">
          + 添加条件
        </button>
      </template>

      <span v-if="errors.busy" class="err">{{ errors.busy }}</span>

      <span class="hint" style="display: block; margin-top: 12px; max-width: 64ch">
        显存是否被占是另一件事，由适配器自动判断：Ollama 看
        <code>/api/ps</code>，ComfyUI 看 <code>/queue</code>，Strata 看
        <code>/v1/status</code> 并结合网关在途请求。持有显存但没在跑，可以直接卸载。
      </span>
    </article>

    <!-- 释放显存 -->
    <article class="card col-12">
      <div class="card-head">
        <h3>释放显存</h3>
        <span class="hint">切换前执行，执行完必须等显存回到阈值以下</span>
      </div>

      <div class="radio-cards">
        <label class="rc" :class="{ active: draft.release.mode === 'builtin' }">
          <input v-model="draft.release.mode" type="radio" value="builtin" />
          <div class="rc-title">内置适配器</div>
          <div class="rc-desc">按服务类型自动卸载模型，无需配置</div>
        </label>
        <label class="rc" :class="{ active: draft.release.mode === 'http' }">
          <input v-model="draft.release.mode" type="radio" value="http" />
          <div class="rc-title">自定义 HTTP</div>
          <div class="rc-desc">调用指定接口，适合非标准服务</div>
        </label>
        <label class="rc" :class="{ active: draft.release.mode === 'shell' }">
          <input v-model="draft.release.mode" type="radio" value="shell" />
          <div class="rc-title">Shell 命令</div>
          <div class="rc-desc">执行本地命令，如 systemctl stop</div>
        </label>
      </div>

      <div v-if="draft.release.mode === 'http' && draft.release.http" class="grid-3" style="margin-top: 16px">
        <label class="field">
          <span class="label">方法</span>
          <select v-model="draft.release.http.method">
            <option>POST</option>
            <option>GET</option>
            <option>PUT</option>
            <option>DELETE</option>
          </select>
        </label>
        <label class="field">
          <span class="label">路径</span>
          <input
            v-model="draft.release.http.path"
            class="input mono"
            :class="{ invalid: errors.httpPath }"
          />
          <span v-if="errors.httpPath" class="err">{{ errors.httpPath }}</span>
        </label>
        <label class="field">
          <span class="label">请求体 (JSON)</span>
          <input
            v-model="draft.release.http.body"
            class="input mono"
            :class="{ invalid: errors.httpBody }"
            placeholder='{"unload_models":true}'
          />
          <span v-if="errors.httpBody" class="err">{{ errors.httpBody }}</span>
        </label>
      </div>

      <div v-if="draft.release.mode === 'shell' && draft.release.shell" class="grid-2" style="margin-top: 16px">
        <label class="field">
          <span class="label">命令</span>
          <input
            v-model="draft.release.shell.command"
            class="input mono"
            :class="{ invalid: errors.shellCommand }"
            placeholder="Windows: taskkill /F /IM ollama.exe ; Linux: sudo systemctl stop comfyui"
          />
          <span v-if="errors.shellCommand" class="err">{{ errors.shellCommand }}</span>
        </label>
        <label class="field">
          <span class="label">工作目录（可选）</span>
          <input v-model="draft.release.shell.cwd" class="input mono" placeholder="C:\ComfyUI (Windows) 或 /home/yourname/ComfyUI (Linux)" />
        </label>
      </div>

      <div class="field" style="margin-top: 16px">
        <span class="label">任务占用时</span>
        <div class="radio-cards" style="grid-template-columns: 1fr 1fr; margin-top: 2px">
          <label class="rc" :class="{ active: draft.release.onBusy === 'wait' }">
            <input v-model="draft.release.onBusy" type="radio" value="wait" />
            <div class="rc-title">等待任务结束 <span class="badge badge-accent">推荐</span></div>
            <div class="rc-desc">不打断正在运行的任务，队列空闲后再释放；超时则放弃本次切换</div>
          </label>
          <label class="rc" :class="{ active: draft.release.onBusy === 'force' }">
            <input v-model="draft.release.onBusy" type="radio" value="force" />
            <div class="rc-title">直接释放</div>
            <div class="rc-desc">中断运行中的任务并清空排队，然后立即卸载模型</div>
          </label>
        </div>
      </div>

      <div v-if="draft.release.onBusy === 'wait'" class="field" style="margin-top: 12px">
        <span class="label">最长等待 (秒)</span>
        <input
          v-model.number="draft.release.busyTimeoutSec"
          type="number"
          class="input mono"
          style="max-width: 240px"
          :class="{ invalid: errors.busyTimeoutSec }"
        />
        <span v-if="errors.busyTimeoutSec" class="err">{{ errors.busyTimeoutSec }}</span>
        <span class="hint">超过该时长仍未空闲就放弃切换，不会中断任务</span>
      </div>

      <div v-else class="warn-strip">
        <Icon name="alert" :size="14" />
        直接释放会中断正在运行的任务{{
          draft.adapter === 'comfyui' ? '，并清空排队队列' : ''
        }}，未完成的结果会丢失。
      </div>

      <div class="grid-3" style="margin-top: 16px">
        <label class="field">
          <span class="label">超时 (秒)</span>
          <input
            v-model.number="draft.release.timeoutSec"
            type="number"
            class="input mono"
            :class="{ invalid: errors.releaseTimeout }"
          />
          <span v-if="errors.releaseTimeout" class="err">{{ errors.releaseTimeout }}</span>
        </label>
        <label class="field">
          <span class="label">重试次数</span>
          <input v-model.number="draft.release.retries" type="number" class="input mono" />
        </label>
        <label class="field">
          <span class="label">释放后校验</span>
          <select v-model="draft.release.verify">
            <option value="vram">轮询 nvidia-smi</option>
            <option value="none">不校验</option>
          </select>
        </label>
      </div>

      <div class="plan">
        <div class="plan-title">执行计划 · {{ modeLabel }}</div>
        <div v-for="(step, index) in plan" :key="index" class="plan-step">
          <span class="n">{{ index + 1 }}</span>
          <span>{{ step.text }} <code v-if="step.code">{{ step.code }}</code></span>
        </div>
      </div>

      <div class="plan-actions">
        <button class="btn btn-sm" type="button" @click="preview">试运行</button>
        <button class="btn btn-sm btn-danger" type="button" @click="release">立即释放</button>
      </div>
    </article>



    <!-- 租约 -->
    <article class="card col-12">
      <div class="card-head"><h3>租约</h3></div>
      <div class="grid-3">
        <label class="field">
          <span class="label">空闲释放覆盖 (秒)</span>
          <input
            class="input mono"
            type="number"
            :value="draft.lease.idleReleaseSec ?? ''"
            :placeholder="`留空使用全局 ${config.lease.idleReleaseSec}`"
            @input="onIdleOverride"
          />
        </label>
        <div class="field">
          <span class="label">当前有效值</span>
          <div class="readonly">
            <span class="mono">{{ effectiveIdle }}s</span>
            <span class="hint">{{ draft.lease.idleReleaseSec === null ? '全局' : '仅此服务' }}</span>
          </div>
        </div>
        <label class="field">
          <span class="label">优先级</span>
          <select v-model="draft.lease.priority">
            <option value="normal">普通</option>
            <option value="high">高</option>
          </select>
        </label>
      </div>
    </article>
  </div>

  <SaveBar :visible="dirty" :text="dirtyText" :saving="saving" :blocked="errorCount > 0" @save="save" @discard="discard" />
</template>

<style scoped>
.check-row {
  display: grid;
  grid-template-columns: 1fr 1fr 92px 33px;
  gap: 8px;
  margin-bottom: 8px;
  align-items: center;
}
@media (max-width: 900px) {
  .check-row {
    grid-template-columns: 1fr;
  }
}
</style>
