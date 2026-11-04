<script setup lang="ts">
import { useToasts } from '@/composables/useToast'

const items = useToasts()
</script>

<template>
  <Teleport to="body">
    <div class="toast-host">
      <div v-for="item in items" :key="item.id" class="t">{{ item.message }}</div>
    </div>
  </Teleport>
</template>
