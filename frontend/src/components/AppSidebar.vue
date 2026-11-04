<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import Icon from './Icon.vue'
import { config, state } from '@/stores/gateway'
import { fmtUptime } from '@/utils/format'

const route = useRoute()

const items = [
  { to: '/', icon: 'dashboard' as const, label: '总览' },
  { to: '/services', icon: 'server' as const, label: '服务配置' },
  { to: '/settings', icon: 'sliders' as const, label: '全局设置' },
  { to: '/logs', icon: 'logs' as const, label: '事件日志' },
]

const ports = computed(() => {
  if (!config.value) return '—'
  return config.value.services.map((s) => s.listen.port).join(' · ')
})
const uptime = computed(() => (state.value ? fmtUptime(state.value.uptimeSec) : '—'))
const uiAddress = computed(() => (config.value ? `${config.value.ui.host}:${config.value.ui.port}` : '—'))
</script>

<template>
  <aside class="sidebar">
    <div class="brand">
      <div class="logo">
        <svg viewBox="0 0 24 24">
          <rect x="6.5" y="6.5" width="11" height="11" rx="2.2" />
          <path
            d="M9.5 2.8v3.7M14.5 2.8v3.7M9.5 17.5v3.7M14.5 17.5v3.7M2.8 9.5h3.7M2.8 14.5h3.7M17.5 9.5h3.7M17.5 14.5h3.7"
          />
        </svg>
      </div>
      <div class="brand-text">
        <div class="brand-name">GPU Gateway</div>
        <div class="brand-sub">独占调度 · 本地</div>
      </div>
    </div>

    <div>
      <div class="nav-label">管理</div>
      <nav class="nav" style="margin-top: 7px">
        <RouterLink
          v-for="item in items"
          :key="item.to"
          :to="item.to"
          class="nav-item"
          :class="{ active: route.path === item.to }"
        >
          <Icon :name="item.icon" />
          <span>{{ item.label }}</span>
        </RouterLink>
      </nav>
    </div>

    <div class="side-foot">
      <div class="side-card">
        <div class="side-line">
          <span class="online"><i class="dot dot-ok pulse"></i>网关运行中</span>
        </div>
        <div class="side-line"><span>已运行</span><span class="side-val">{{ uptime }}</span></div>
        <div class="side-line"><span>监听</span><span class="side-val">{{ ports }}</span></div>
      </div>
      <div class="side-line" style="padding: 0 4px">
        <span>v0.1.0</span><span class="side-val">{{ uiAddress }}</span>
      </div>
    </div>
  </aside>
</template>
