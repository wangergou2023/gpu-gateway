<script setup lang="ts">
import { onMounted } from 'vue'
import AppSidebar from '@/components/AppSidebar.vue'
import AppTopbar from '@/components/AppTopbar.vue'
import ModalHost from '@/components/ModalHost.vue'
import ToastHost from '@/components/ToastHost.vue'
import { bootstrap, loadError, ready } from '@/stores/gateway'

onMounted(bootstrap)
</script>

<template>
  <div v-if="loadError" class="boot">
    <div class="badge badge-bad">网关不可达</div>
    <div>{{ loadError }}</div>
    <div class="hint">确认网关已启动，或先使用 mock 数据（默认）</div>
  </div>

  <div v-else-if="!ready" class="boot">
    <div class="skeleton" style="width: 160px" />
    <div>正在连接网关…</div>
  </div>

  <div v-else class="app">
    <AppSidebar />
    <div class="main">
      <AppTopbar />
      <main class="content">
        <RouterView />
      </main>
    </div>
  </div>

  <ModalHost />
  <ToastHost />
</template>
