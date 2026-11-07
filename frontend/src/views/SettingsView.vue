<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { config, saveConfig as persistConfig, state } from '@/stores/gateway'
import { toast } from '@/composables/useToast'
import { validateGlobal } from '@/utils/validate'
import { fmtGB } from '@/utils/format'
import { deepClone } from '@/utils/clone'
import SaveBar from '@/components/SaveBar.vue'
import type { AppConfig, GpuConfig, LeasePolicyConfig, UiConfig } from '@/types'

type Draft = { ui: UiConfig; gpu: GpuConfig; lease: LeasePolicyConfig }

const draft = ref<Draft | null>(null)
const saving = ref(false)
const showToken = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

watch(
  config,
  (cfg) => {
    if (!cfg) return
    draft.value = {
      ui: deepClone(cfg.ui),
      gpu: deepClone(cfg.gpu),
      lease: deepClone(cfg.lease),
    }
  },
  { immediate: true },
)

const gpus = computed(() => state.value?.gpus ?? [])

/** 空数组 = 自动使用全部显卡 */
const selectedDevices = computed<number[]>(() => {
  const chosen = draft.value?.gpu.devices ?? []
  return chosen.length ? chosen : gpus.value.map((gpu) => gpu.index)
})

function toggleDevice(index: number) {
  if (!draft.value) return
  const all = gpus.value.map((gpu) => gpu.index)
  const current = selectedDevices.value
  const next = current.includes(index)
    ? current.filter((item) => item !== index)
    : [...current, index].sort((a, b) => a - b)
  if (!next.length) {
    toast('至少要留一张显卡参与互斥')
    return
  }
  // 全选等价于「自动」：存空数组，换机器时不用再改配置
  draft.value.gpu.devices = next.length === all.length ? [] : next
}

function useAllDevices() {
  if (draft.value) draft.value.gpu.devices = []
}

const dirty = computed(() => {
  if (!draft.value || !config.value) return false
  return (
    JSON.stringify(draft.value) !==
    JSON.stringify({ ui: config.value.ui, gpu: config.value.gpu, lease: config.value.lease })
  )
})

const errors = computed<Record<string, string>>(() => {
  if (!draft.value || !config.value) return {}
  return validateGlobal({
    uiPort: draft.value.ui.port,
    servicePorts: config.value.services.map((s) => s.listen.port),
    freeBelowMiB: draft.value.gpu.freeBelowMiB,
    pollMs: draft.value.gpu.pollMs,
    idleReleaseSec: draft.value.lease.idleReleaseSec,
    maxWaitSec: draft.value.lease.maxWaitSec,
  })
})
const errorCount = computed(() => Object.keys(errors.value).length)
const dirtyText = computed(() =>
  errorCount.value ? `有未保存的修改 · ${errorCount.value} 处需要修正` : '有未保存的修改',
)

async function save() {
  if (!draft.value || !config.value) return
  if (errorCount.value) {
    toast('请先修正表单中的错误')
    return
  }
  saving.value = true
  try {
    const next = deepClone(config.value)
    next.ui = deepClone(draft.value.ui)
    next.gpu = deepClone(draft.value.gpu)
    next.lease = deepClone(draft.value.lease)
    await persistConfig(next)
    toast('设置已保存 · 界面监听地址变更需重启网关')
  } catch (error) {
    toast(`保存失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    saving.value = false
  }
}

function discard() {
  if (!config.value) return
  draft.value = {
    ui: deepClone(config.value.ui),
    gpu: deepClone(config.value.gpu),
    lease: deepClone(config.value.lease),
  }
  toast('已放弃修改')
}

function exportConfig() {
  if (!config.value) return
  const blob = new Blob([JSON.stringify(config.value, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'gpu-gateway-config.json'
  link.click()
  URL.revokeObjectURL(url)
  toast('配置已导出')
}

function pickFile() {
  fileInput.value?.click()
}

async function onFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || !config.value) return
  try {
    const parsed = JSON.parse(await file.text()) as unknown
    const candidate = parsed as { services?: unknown[]; ui?: unknown; gpu?: unknown; lease?: unknown }
    if (!candidate?.services?.length || !candidate.ui || !candidate.gpu || !candidate.lease) {
      throw new Error('配置结构不完整')
    }
    await persistConfig(candidate as AppConfig)
    toast('配置已导入并应用')
  } catch (error) {
    toast(`导入失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    input.value = ''
  }
}
</script>

<template>
  <div v-if="draft && config" class="grid">
    <!-- GPU 与显存 -->
    <article class="card col-12">
      <div class="card-head">
        <h3>GPU 与显存</h3>
        <span class="hint">
          {{
            draft.gpu.devices.length
              ? `${draft.gpu.devices.length} 张卡一起参与互斥`
              : '自动 · 全部显卡参与互斥'
          }}
        </span>
      </div>
      <div class="grid-2">
        <div class="field">
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 12px">
            <span class="label">参与互斥的显卡</span>
            <button
              class="btn btn-sm"
              type="button"
              :disabled="!draft.gpu.devices.length"
              @click="useAllDevices"
            >
              自动 · 全部
            </button>
          </div>
          <div class="radio-cards" style="grid-template-columns: 1fr 1fr">
            <label
              v-for="gpu in gpus"
              :key="gpu.index"
              class="rc"
              :class="{ active: selectedDevices.includes(gpu.index) }"
            >
              <input
                type="checkbox"
                :checked="selectedDevices.includes(gpu.index)"
                @change="toggleDevice(gpu.index)"
              />
              <div class="rc-title">GPU {{ gpu.index }} · {{ gpu.name }}</div>
              <div class="rc-desc">{{ fmtGB(gpu.totalMiB) }} · cuda:{{ gpu.index }}</div>
            </label>
          </div>
        </div>
        <div class="field">
          <span class="label">释放判定</span>
          <div class="grid-2" style="gap: 12px">
            <label class="field">
              <span class="hint">占用低于 (MB)</span>
              <input
                v-model.number="draft.gpu.freeBelowMiB"
                type="number"
                class="input mono"
                :class="{ invalid: errors.freeBelowMiB }"
              />
            </label>
            <label class="field">
              <span class="hint">采样间隔 (ms)</span>
              <input
                v-model.number="draft.gpu.pollMs"
                type="number"
                class="input mono"
                :class="{ invalid: errors.pollMs }"
              />
            </label>
          </div>
          <span v-if="errors.freeBelowMiB || errors.pollMs" class="err">
            {{ errors.freeBelowMiB || errors.pollMs }}
          </span>
          <span class="hint" style="margin-top: 6px">
            每张卡都低于阈值才算释放完成。除服务外还有桌面/远程桌面等固定占用，实测可能到 1 GB 左右，建议不低于 2048 MB。
          </span>
        </div>
      </div>
    </article>

    <!-- 租约调度 -->
    <article class="card col-6">
      <div class="card-head"><h3>租约调度</h3></div>
      <div class="grid-2" style="gap: 14px">
        <label class="field">
          <span class="label">空闲释放 (秒)</span>
          <input
            v-model.number="draft.lease.idleReleaseSec"
            type="number"
            class="input mono"
            :class="{ invalid: errors.idleReleaseSec }"
          />
          <span v-if="errors.idleReleaseSec" class="err">{{ errors.idleReleaseSec }}</span>
        </label>
        <label class="field">
          <span class="label">最大等待 (秒)</span>
          <input
            v-model.number="draft.lease.maxWaitSec"
            type="number"
            class="input mono"
            :class="{ invalid: errors.maxWaitSec }"
          />
          <span v-if="errors.maxWaitSec" class="err">{{ errors.maxWaitSec }}</span>
        </label>
        <label class="field">
          <span class="label">队列策略</span>
          <select v-model="draft.lease.policy">
            <option value="fifo">FIFO · 先到先得</option>
            <option value="priority">交互优先</option>
          </select>
        </label>
        <label class="field">
          <span class="label">释放失败时</span>
          <select v-model="draft.lease.onReleaseFailure">
            <option value="abort">中止切换并报错</option>
            <option value="proceed">继续转发（不推荐）</option>
          </select>
        </label>
        <label class="field" style="grid-column: span 2">
          <span class="label">饥饿保护 (秒)</span>
          <input v-model.number="draft.lease.starvationSec" type="number" class="input mono" />
          <span class="hint">排队超过该时长后，下一个空闲间隙强制让出</span>
        </label>
      </div>
    </article>

    <!-- 管理界面 -->
    <article class="card col-6">
      <div class="card-head"><h3>管理界面</h3></div>
      <div class="grid-2" style="gap: 14px">
        <label class="field">
          <span class="label">监听地址</span>
          <select v-model="draft.ui.host">
            <option value="127.0.0.1">127.0.0.1</option>
            <option value="0.0.0.0">0.0.0.0（需 Token）</option>
          </select>
        </label>
        <label class="field">
          <span class="label">端口</span>
          <input
            v-model.number="draft.ui.port"
            type="number"
            class="input mono"
            :class="{ invalid: errors.uiPort }"
          />
          <span v-if="errors.uiPort" class="err">{{ errors.uiPort }}</span>
        </label>
        <label class="field" style="grid-column: span 2">
          <span class="label">访问 Token</span>
          <div class="with-btn">
            <input
              v-model="draft.ui.authToken"
              class="input mono"
              :type="showToken ? 'text' : 'password'"
              placeholder="留空表示不鉴权"
            />
            <button class="btn btn-sm" type="button" @click="showToken = !showToken">
              {{ showToken ? '隐藏' : '显示' }}
            </button>
          </div>
          <span class="hint">UI 可执行 Shell 释放指令，暴露到局域网时必须设置；监听地址变更需重启网关</span>
        </label>
      </div>
    </article>

    <!-- 配置文件 -->
    <article class="card col-12">
      <div class="card-head">
        <h3>配置文件</h3>
        <span class="hint mono">~/.config/gpu-gateway/config.json</span>
      </div>
      <div style="display: flex; gap: 8px; flex-wrap: wrap">
        <button class="btn btn-sm" type="button" @click="exportConfig">导出配置</button>
        <button class="btn btn-sm" type="button" @click="pickFile">导入配置</button>
        <button class="btn btn-sm btn-danger" type="button" @click="discard">重新加载</button>
        <input ref="fileInput" type="file" accept=".json,application/json" hidden @change="onFile" />
      </div>
      <span class="hint" style="margin-top: 8px">
        导入会整体替换当前配置并立即生效；建议先导出备份。
      </span>
    </article>
  </div>

  <SaveBar :visible="dirty" :text="dirtyText" :saving="saving" :blocked="errorCount > 0" @save="save" @discard="discard" />
</template>
