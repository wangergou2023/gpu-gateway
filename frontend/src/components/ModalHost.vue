<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { closeModal, useModalState, type ModalAction } from '@/composables/useModal'
import { toast } from '@/composables/useToast'

const modal = useModalState()
const running = ref(false)
const runningLabel = ref<string | null>(null)

function onKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && modal.value) closeModal()
}

async function run(action: ModalAction) {
  if (running.value) return
  running.value = true
  runningLabel.value = action.label
  try {
    await action.run?.()
  } catch (error) {
    toast(`操作失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    running.value = false
    runningLabel.value = null
    closeModal()
  }
}

watch(modal, (value) => {
  document.body.style.overflow = value ? 'hidden' : ''
})

onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="modal" class="modal" @click.self="closeModal">
      <div class="modal-card" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h3>{{ modal.title }}</h3>
        </div>
        <div class="modal-body">
          <p v-if="modal.intro">{{ modal.intro }}</p>
          <dl v-if="modal.rows?.length" class="kv">
            <template v-for="row in modal.rows" :key="row[0]">
              <dt>{{ row[0] }}</dt>
              <dd>{{ row[1] }}</dd>
            </template>
          </dl>
          <pre v-if="modal.code" class="code">{{ modal.code }}</pre>
        </div>
        <div class="modal-foot">
          <button
            v-for="action in modal.actions"
            :key="action.label"
            class="btn btn-sm"
            :class="{
              'btn-primary': action.kind === 'primary',
              'btn-danger': action.kind === 'danger',
              'btn-ghost': !action.kind || action.kind === 'ghost',
            }"
            :disabled="running"
            @click="run(action)"
          >
            {{ running && runningLabel === action.label ? '处理中…' : action.label }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
