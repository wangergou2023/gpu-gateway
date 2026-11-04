import { mockApi } from './mock'
import { httpApi } from './http'

/**
 * 默认走 mock。接入后端时：
 *   VITE_API_MODE=http npm run dev
 * 或构建时：VITE_API_MODE=http npm run build
 */
const mode = import.meta.env.VITE_API_MODE as string | undefined

export const usingMock = mode !== 'http'
export const api = usingMock ? mockApi : httpApi
