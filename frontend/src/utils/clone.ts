/**
 * Vue 的 ref/reactive 会把对象包成 Proxy，structuredClone 无法克隆 Proxy。
 * 配置本身是纯 JSON，用 JSON 往返最省事，也天然丢掉响应式包装。
 */
export function deepClone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}
