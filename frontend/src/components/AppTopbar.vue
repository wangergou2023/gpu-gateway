<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import Icon from './Icon.vue'
import { usingMock } from '@/api'
import { now, refreshState } from '@/stores/gateway'
import { toast } from '@/composables/useToast'
import { fmtClock } from '@/utils/format'

const route = useRoute()
const title = computed(() => (route.meta.title as string) ?? '总览')
const sub = computed(() => (route.meta.sub as string) ?? '')
const clock = computed(() => fmtClock(now.value))

async function refresh() {
  await refreshState()
  toast('已刷新状态')
}
</script>

<template>
  <header class="topbar">
    <div>
      <h1>{{ title }}</h1>
      <div class="sub">{{ sub }}</div>
    </div>
    <div class="topbar-right">
      <span class="live"><i class="dot dot-ok pulse"></i>实时</span>
      <span v-if="usingMock" class="badge badge-muted" title="当前使用内置模拟数据">演示数据</span>
      <span class="clock">{{ clock }}</span>
      <button class="btn btn-icon btn-ghost" title="刷新" @click="refresh">
        <Icon name="refresh" :size="15" />
      </button>
    </div>
  </header>
</template>
