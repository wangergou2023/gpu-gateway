<script setup lang="ts">
import { computed, ref } from 'vue'
import { config, state } from '@/stores/gateway'
import { fmtClock } from '@/utils/format'
import Icon from '@/components/Icon.vue'
import type { LogLevel } from '@/types'

const level = ref<'ALL' | LogLevel>('ALL')
const service = ref('ALL')
const query = ref('')

const services = computed(() => config.value?.services ?? [])
const events = computed(() => state.value?.events ?? [])

const filtered = computed(() =>
  events.value.filter((event) => {
    if (level.value !== 'ALL' && event.level !== level.value) return false
    if (service.value !== 'ALL' && event.service !== service.value) return false
    if (query.value && !event.message.toLowerCase().includes(query.value.toLowerCase())) return false
    return true
  }),
)

const durations = computed(() => (state.value?.switchDurations ?? []).slice(-12))
const maxDuration = computed(() => Math.max(1, ...durations.value))
const average = computed(() =>
  durations.value.length
    ? durations.value.reduce((sum, value) => sum + value, 0) / durations.value.length
    : 0,
)
const retries = computed(() => events.value.filter((event) => event.message.includes('重试')).length)

const levels = [
  { key: 'ALL' as const, label: '全部' },
  { key: 'INFO' as const, label: 'INFO' },
  { key: 'WARN' as const, label: 'WARN' },
  { key: 'ERROR' as const, label: 'ERROR' },
]

function lvlClass(value: LogLevel) {
  if (value === 'WARN') return 'lvl-warn'
  if (value === 'ERROR') return 'lvl-err'
  return 'lvl-info'
}

function barHeight(value: number) {
  return Math.max(4, Math.round((value / maxDuration.value) * 100)) + '%'
}

function duration(ms?: number) {
  if (!ms) return '—'
  return ms < 10000 ? (ms / 1000).toFixed(1) + 's' : Math.round(ms / 1000) + 's'
}
</script>

<template>
  <div class="grid" style="margin-bottom: 16px">
    <article class="card col-8">
      <div class="card-head">
        <h3>最近切换耗时</h3>
        <span class="hint">最近 {{ durations.length }} 次，单位秒</span>
      </div>
      <div class="spark">
        <i v-for="(value, index) in durations" :key="index" :style="{ height: barHeight(value) }"></i>
      </div>
      <div v-if="!durations.length" class="hint">还没有切换记录</div>
    </article>

    <article class="card col-4">
      <div class="stat-row">
        <div class="mini-stat">
          <b>{{ durations.length }}</b><span>今日切换</span>
        </div>
        <div class="mini-stat">
          <b>{{ average.toFixed(1) }}s</b><span>平均耗时</span>
        </div>
        <div class="mini-stat">
          <b>{{ retries }}</b><span>释放重试</span>
        </div>
      </div>
    </article>
  </div>

  <article class="card">
    <div class="card-head" style="margin-bottom: 10px">
      <h3>事件流</h3>
      <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap">
        <div class="chips">
          <button
            v-for="item in levels"
            :key="item.key"
            class="chip"
            :class="{ active: level === item.key }"
            type="button"
            @click="level = item.key"
          >
            {{ item.label }}
          </button>
        </div>
        <select v-model="service" class="input" style="width: 120px">
          <option value="ALL">全部服务</option>
          <option v-for="item in services" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select>
        <div class="search">
          <Icon name="search" :size="14" />
          <input v-model="query" class="input" placeholder="搜索消息或来源" />
        </div>
      </div>
    </div>

    <div v-for="event in filtered" :key="event.id" class="log-row">
      <span class="log-time">{{ fmtClock(event.ts) }}</span>
      <span class="lvl" :class="lvlClass(event.level)">{{ event.level }}</span>
      <span class="log-svc">{{ event.service }}</span>
      <span class="log-msg" :title="event.message">{{ event.message }}</span>
      <span class="log-dur">{{ duration(event.durationMs) }}</span>
    </div>

    <div v-if="!filtered.length" class="log-empty">没有匹配的事件</div>
  </article>
</template>
