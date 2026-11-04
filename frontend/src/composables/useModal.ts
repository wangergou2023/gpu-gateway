import { ref } from 'vue'

export interface ModalAction {
  label: string
  kind?: 'primary' | 'ghost' | 'danger'
  run?: () => void | Promise<void>
}

export interface ModalSpec {
  title: string
  intro?: string
  rows?: Array<[string, string]>
  code?: string
  actions: ModalAction[]
}

const current = ref<ModalSpec | null>(null)

export function openModal(spec: ModalSpec): void {
  current.value = spec
}

export function closeModal(): void {
  current.value = null
}

export function useModalState() {
  return current
}
