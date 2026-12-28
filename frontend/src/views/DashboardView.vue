<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, usingMock } from '@/api'
import { config, now, refreshState, state } from '@/stores/gateway'
import { openModal } from '@/composables/useModal'
import { toast } from '@/composables/useToast'
import { fmtClock, fmtDur, fmtGB } from '@/utils/format'
import { planToText } from '@/utils/plan'
import Icon from '@/components/Icon.vue'
import type { ServiceConfig } from '@/types'

const lease = computed(() => state.value?.lease ?? null)
const holderId = computed(() => lease.value?.holder ?? null)
const holderCfg = computed(() => config.value?.services.find((s) => s.id === holderId.value) ?? null)
const services = computed(() => config.value?.services ?? [])
const queue = computed(() => state.value?.queue ?? [])
const gpus = computed(() => state.value?.gpus ?? [])
const events = computed(() => (state.value?.events ?? []).filter((e) => e.switch).slice(0, 4))
const otherServices = computed(() => services.value.filter((s) => s.id !== holderId.value))
const maxWait = computed(() => config.value?.lease.maxWaitSec ?? 90)
const starting = ref<string | null>(null)
const holderRt = computed(() => (holderId.value ? runtime(holderId.value) : null))
const systemTotal = computed(() => gpus.value.reduce((sum, gpu) => sum + gpu.systemMiB, 0))
const freeTotal = computed(() =>
  gpus.value.reduce((sum, gpu) => sum + Math.max(0, gpu.totalMiB - gpu.usedMiB), 0),
)

/** 系统内存：显存之外唯一会跟 GPU 抢同一台机器资源的东西 */
const systemMem = computed(() => state.value?.system ?? null)
const memPct = computed(() => {
  const mem = systemMem.value
  if (!mem || !mem.memTotalMiB) return 0
  return Math.min(100, Math.max(0, (mem.memUsedMiB / mem.memTotalMiB) * 100))
})
const swapText = computed(() => {
  const mem = systemMem.value
  if (!mem || !mem.swapTotalMiB) return ''
  return `Swap ${fmtGB(mem.swapUsedMiB)} / ${fmtGB(mem.swapTotalMiB)}`
})

const remaining = computed(() => {
  if (!lease.value?.holder) return 0
  return Math.max(0, Math.round((lease.value.expiresAt - now.value) / 1000))
})
const idleSec = computed(() => lease.value?.idleReleaseSec ?? config.value?.lease.idleReleaseSec ?? 120)
const ringPct = computed(() =>
  idleSec.value > 0 ? Math.min(100, Math.round((remaining.value / idleSec.value) * 100)) : 0,
)
const heldFor = computed(() => {
  if (!lease.value?.holder) return 0
  return Math.max(0, Math.round((now.value - lease.value.startedAt) / 1000))
})

function runtime(id: string) {
  return state.value?.services.find((s) => s.id === id) ?? null
}

function stateBadge(id: string) {
  const rt = runtime(id)
  if (!rt?.online) return { cls: 'badge-bad', dot: 'dot-bad', text: '离线' }
  if (rt.state === 'holding') return { cls: 'badge-ok', dot: 'dot-ok', text: '占用中' }
  if (rt.state === 'queued') return { cls: 'badge-warn', dot: 'dot-warn', text: '排队中' }
  return { cls: 'badge-muted', dot: 'dot-muted', text: '空闲' }
}

function tone(service: ServiceConfig) {
  if (service.adapter === 'comfyui') return 'violet'
  if (service.adapter === 'strata') return 'amber'
  return 'blue'
}

function segClass(id: string) {
  const index = services.value.findIndex((s) => s.id === id)
  return `seg-${Math.min(Math.max(index, 0), 2)}`
}

function legendClass(id: string) {
  const index = services.value.findIndex((s) => s.id === id)
  return `lg-${Math.min(Math.max(index, 0), 2)}`
}

function serviceName(id: string) {
  return services.value.find((s) => s.id === id)?.name ?? id
}

function gpuSegs(gpu: { byService: Record<string, number>; totalMiB: number }) {
  return Object.entries(gpu.byService).map(([id, mib]) => ({
    id,
    mib,
    pct: (mib / gpu.totalMiB) * 100,
  }))
}

function waitSec(since: number) {
  return Math.max(0, Math.round((now.value - since) / 1000))
}

function queuePct(since: number) {
  return Math.min(100, (waitSec(since) / maxWait.value) * 100)
}

function activityLabel(service: ServiceConfig | null) {
  return service?.adapter === 'comfyui' ? '运行中任务' : '活动请求'
}

function activityHint(service: ServiceConfig) {
  return service.adapter === 'comfyui' ? '运行中 / 排队' : '活动请求'
}

function activityValue(service: ServiceConfig) {
  const rt = runtime(service.id)
  if (service.adapter === 'comfyui') return `${rt?.runningTasks ?? 0} / ${rt?.pendingTasks ?? 0}`
  return String(rt?.runningTasks ?? 0)
}

function publicUrl(service: ServiceConfig) {
  return `http://${location.hostname}:${service.listen.port}`
}

async function startService(service: ServiceConfig) {
  if (starting.value) return
  starting.value = service.id
  try {
    const result = await api.startService(service.id)
    if (result.ok) {
      toast(result.already ? `${service.name} 已在线` : `${service.name} 启动成功 · ${result.latencyMs ?? 0} ms`)
      await refreshState()
    } else {
      toast(`启动失败：${result.error ?? '未知错误'}`)
    }
  } catch (error) {
    toast(`启动失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    starting.value = null
  }
}

function openService(service: ServiceConfig) {
  if (usingMock) {
    toast(`演示模式 · 实际会打开 ${publicUrl(service)}`)
    return
  }
  window.open(publicUrl(service), '_blank', 'noopener')
}

function doRelease(id: string) {
  const service = services.value.find((s) => s.id === id)
  if (!service || !config.value) return
  openModal({
    title: `立即释放 · ${service.name}`,
    intro:
      service.release.onBusy === 'wait'
        ? `将执行以下流程；若仍有任务在跑，会等待其结束（最长 ${service.release.busyTimeoutSec} 秒）后再释放。`
        : '将执行以下流程，并中断正在运行的任务。',
    code: planToText(service, {
      freeBelowMiB: config.value.gpu.freeBelowMiB,
      onFailure: config.value.lease.onReleaseFailure,
    }),
    actions: [
      { label: '取消', kind: 'ghost' },
      {
        label: '确认释放',
        kind: 'danger',
        run: async () => {
          const result = await api.releaseService(id)
          await refreshState()
          toast(`已释放 ${service.name} · ${fmtGB(result.freedMiB)} · ${(result.durationMs / 1000).toFixed(1)}s`)
        },
      },
    ],
  })
}

function doSwitch(id: string) {
  const target = services.value.find((s) => s.id === id)
  if (!target) return
  const current = holderCfg.value
  openModal({
    title: `强制切换到 ${target.name}`,
    intro: current
      ? current.release.onBusy === 'wait'
        ? `${current.name} 正在占用 GPU，会先等待它的任务结束（最长 ${current.release.busyTimeoutSec} 秒）再切换。`
        : `${current.name} 正在占用 GPU，切换会中断它正在运行的任务。`
      : '当前 GPU 空闲，切换会立即生效。',
    rows: [
      ['当前持有', current?.name ?? '空闲'],
      [activityLabel(current), String(holderRt.value?.runningTasks ?? 0)],
      ['等待队列', `${queue.value.length} 个`],
    ],
    actions: [
      { label: '取消', kind: 'ghost' },
      {
        label: '确认切换',
        kind: 'primary',
        run: async () => {
          const result = await api.switchTo(id)
          await refreshState()
          toast(`已切换到 ${target.name} · ${(result.durationMs / 1000).toFixed(1)}s`)
        },
      },
    ],
  })
}
</script>

<template>
  <div v-if="state && config" class="grid">
    <!-- 当前占用 -->
    <article class="card col-8 hero" :class="{ 'is-idle': !holderCfg }">
      <template v-if="holderCfg">
        <div class="hero-top">
          <div>
            <div class="eyebrow">当前占用</div>
            <div class="hero-name">
              <span class="glyph" :class="`glyph-${tone(holderCfg)}`">{{ holderCfg.name.slice(0, 1) }}</span>
              {{ holderCfg.name }}
              <span class="badge badge-ok"><i class="dot dot-ok pulse"></i>占用中</span>
            </div>
            <div class="hero-meta">
              <span>来源 <b class="mono">{{ lease?.sourceIp ?? '—' }}</b></span>
              <span class="sep">·</span>
              <span>{{ activityLabel(holderCfg) }} <b>{{ holderRt?.runningTasks ?? 0 }}</b></span>
              <span class="sep">·</span>
              <span>已持续 <b class="mono">{{ fmtDur(heldFor) }}</b></span>
            </div>
          </div>
          <div class="ring" :style="{ '--p': ringPct }">
            <div class="ring-in">
              <b>{{ remaining }}</b>
              <span>秒后释放</span>
            </div>
          </div>
        </div>
        <div class="hero-foot">
          <div class="hint">
            空闲 {{ idleSec }} 秒后自动释放 · 队列中 {{ queue.length }} 个请求等待切换
          </div>
          <div class="hero-actions">
            <button class="btn btn-ghost btn-sm" @click="doRelease(holderCfg.id)">立即释放</button>
            <button
              v-for="service in otherServices"
              :key="service.id"
              class="btn btn-ghost btn-sm"
              @click="doSwitch(service.id)"
            >
              切换到 {{ service.name }}
            </button>
          </div>
        </div>
      </template>

      <template v-else>
        <div class="hero-top">
          <div>
            <div class="eyebrow">当前占用</div>
            <div class="hero-name">GPU 空闲 <span class="badge badge-muted">待调度</span></div>
            <div class="hero-meta">
              <span>没有服务持有租约</span>
              <span class="sep">·</span>
              <span>队列 <b>{{ queue.length }}</b></span>
            </div>
          </div>
          <div class="hero-empty-ring">空闲</div>
        </div>
        <div class="hero-foot">
          <div class="hint">下一个请求会立即获得租约，不需要等待</div>
          <div class="hero-actions">
            <button
              v-for="service in services"
              :key="service.id"
              class="btn btn-ghost btn-sm"
              @click="doSwitch(service.id)"
            >
              切换到 {{ service.name }}
            </button>
          </div>
        </div>
      </template>
    </article>

    <!-- 等待队列 -->
    <article class="card col-4">
      <div class="card-head">
        <h3>等待队列</h3>
        <span class="badge" :class="queue.length ? 'badge-warn' : 'badge-muted'">{{ queue.length }} 个</span>
      </div>

      <div v-for="(entry, index) in queue" :key="entry.serviceId" class="queue-item">
        <div class="qi-top">
          <i class="dot dot-warn"></i>
          {{ serviceName(entry.serviceId) }}
          <span class="qi-ip mono">{{ entry.ip }}</span>
        </div>
        <div class="qi-meta">已等待 {{ waitSec(entry.since) }}s · 排队位置 {{ index + 1 }}</div>
        <div class="qi-bar"><i :style="{ width: queuePct(entry.since) + '%' }"></i></div>
        <div class="qi-foot">超过 {{ maxWait }}s 将返回 503</div>
      </div>

      <div v-if="!queue.length" class="queue-empty">队列为空时，请求会立即获得租约</div>
    </article>

    <!-- 服务卡片 -->
    <article
      v-for="service in services"
      :key="service.id"
      class="card"
      :class="services.length >= 3 ? 'col-4' : 'col-6'"
    >
      <div class="svc-head">
        <div class="svc-id">
          <span class="glyph" :class="`glyph-${tone(service)}`">{{ service.name.slice(0, 1) }}</span>
          <div>
            <div class="svc-name">{{ service.name }}</div>
            <div class="svc-kind">内置适配器 · {{ service.adapter }}</div>
          </div>
        </div>
        <span class="badge" :class="stateBadge(service.id).cls">
          <i class="dot" :class="stateBadge(service.id).dot"></i>{{ stateBadge(service.id).text }}
        </span>
      </div>

      <div class="route">
        <div class="route-row">
          <span class="k">转发</span><code>{{ service.listen.host }}:{{ service.listen.port }}</code>
          <span class="route-arrow">局域网</span>
        </div>
        <div class="route-row">
          <span class="k">后端</span><code>{{ service.backend.replace(/^https?:\/\//, '') }}</code>
          <span class="route-arrow">仅本机</span>
        </div>
      </div>

      <div class="svc-stats">
        <div>
          <b>{{ fmtGB(runtime(service.id)?.vramMiB ?? 0) }}</b><span>显存占用</span>
        </div>
        <div>
          <b>{{ activityValue(service) }}</b><span>{{ activityHint(service) }}</span>
        </div>
        <div>
          <b>{{ runtime(service.id)?.latencyMs ?? 0 }} ms</b><span>健康检查</span>
        </div>
      </div>

      <div class="svc-foot">
        <span class="online" :class="{ off: !runtime(service.id)?.online }">
          <i class="dot" :class="runtime(service.id)?.online ? 'dot-ok' : 'dot-bad'"></i>
          {{ runtime(service.id)?.online ? '在线' : '离线' }}
        </span>
        <button
          v-if="!runtime(service.id)?.online"
          class="btn btn-sm btn-primary"
          :disabled="starting === service.id"
          @click="startService(service)"
        >
          {{ starting === service.id ? '启动中…' : '启动' }}
        </button>
        <button v-else class="btn btn-ghost btn-sm" @click="openService(service)">
          打开 <Icon name="external" :size="12" />
        </button>
      </div>
    </article>

    <!-- GPU -->
    <article class="card col-7">
      <div class="card-head">
        <h3>GPU 显存</h3>
        <span class="hint">每 {{ config.gpu.pollMs }}ms 采样 · 阈值 {{ config.gpu.freeBelowMiB }} MB</span>
      </div>

      <div v-for="gpu in gpus" :key="gpu.index" class="gpu">
        <div class="gpu-top">
          <span class="gpu-name"><b>GPU {{ gpu.index }}</b> · {{ gpu.name }}</span>
          <span class="gpu-val">
            <b>{{ (gpu.usedMiB / 1024).toFixed(1) }}</b> / {{ (gpu.totalMiB / 1024).toFixed(1) }} GB
          </span>
        </div>
        <div class="bar">
          <i
            v-for="seg in gpuSegs(gpu)"
            :key="seg.id"
            class="seg"
            :class="segClass(seg.id)"
            :style="{ width: seg.pct + '%' }"
          ></i>
          <i class="seg seg-sys" :style="{ width: (gpu.systemMiB / gpu.totalMiB) * 100 + '%' }"></i>
        </div>
      </div>

      <div v-if="systemMem" class="gpu">
        <div class="gpu-top">
          <span class="gpu-name">
            <b>内存</b> · 系统 RAM
            <span v-if="swapText" class="mem-swap">{{ swapText }}</span>
          </span>
          <span class="gpu-val">
            <b>{{ (systemMem.memUsedMiB / 1024).toFixed(1) }}</b> /
            {{ (systemMem.memTotalMiB / 1024).toFixed(1) }} GB
          </span>
        </div>
        <div class="bar">
          <i class="seg seg-mem" :style="{ width: memPct + '%' }"></i>
        </div>
        <div class="hint" style="margin-top: 6px; font-size: 12px">
          可用 {{ fmtGB(systemMem.memAvailableMiB) }} · 已用 {{ Math.round(memPct) }}%
        </div>
      </div>

      <div class="legend">
        <span v-for="service in services" :key="service.id">
          <i :class="legendClass(service.id)"></i>{{ service.name }}
          {{ fmtGB(runtime(service.id)?.vramMiB ?? 0) }}
        </span>
        <span><i class="lg-sys"></i>系统/桌面 {{ fmtGB(systemTotal) }}</span>
        <span><i class="lg-free"></i>空闲 {{ fmtGB(freeTotal) }}</span>
      </div>
    </article>

    <!-- 最近切换 -->
    <article class="card col-5">
      <div class="card-head">
        <h3>最近切换</h3>
        <RouterLink class="link" to="/logs">全部日志</RouterLink>
      </div>
      <ul class="tl">
        <li v-for="event in events" :key="event.id">
          <span class="tl-dot" :class="event.level === 'ERROR' ? 'bad' : event.level === 'WARN' ? 'warn' : ''"></span>
          <div>
            <div class="tl-title">{{ event.message }}</div>
            <div v-if="event.durationMs" class="tl-meta">
              总计 <b>{{ (event.durationMs / 1000).toFixed(1) }}s</b>
            </div>
          </div>
          <time>{{ fmtClock(event.ts) }}</time>
        </li>
      </ul>
      <div v-if="!events.length" class="hint" style="padding: 12px 0">暂无切换记录</div>
    </article>
  </div>
</template>
