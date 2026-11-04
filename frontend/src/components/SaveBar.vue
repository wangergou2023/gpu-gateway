<script setup lang="ts">
withDefaults(
  defineProps<{
    visible: boolean
    text?: string
    saving?: boolean
    blocked?: boolean
  }>(),
  { text: '有未保存的修改', saving: false, blocked: false },
)

defineEmits<{ save: []; discard: [] }>()
</script>

<template>
  <div class="dirty-bar" :class="{ show: visible }">
    <span class="txt">{{ text }}</span>
    <span class="spacer" />
    <button class="btn btn-sm btn-ghost" :disabled="saving" @click="$emit('discard')">放弃</button>
    <button
      class="btn btn-sm btn-primary"
      :disabled="saving || blocked"
      :title="blocked ? '请先修正表单中的错误' : undefined"
      @click="$emit('save')"
    >
      {{ saving ? '保存中…' : '保存并应用' }}
    </button>
  </div>
</template>
