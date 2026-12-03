/** 登录会话状态：路由守卫、页头与登录页共用一份，避免每页各拉一次。
 *
 * 与 http.ts 的分工：这里只保存状态与读取接口；401 跳转在 http.ts 统一处理，
 * 登录/退出成功后由调用方 setUser / clearUser 更新，路由守卫不再重复请求。
 */
import { ref } from 'vue'
import { api } from './http'

export interface SessionUser {
  id: string
  username: string
  name: string
  avatar?: string
  role: 'viewer' | 'analyst' | 'admin'
  role_label?: string
  enabled?: boolean
  last_login_at?: string
}

const ROLE_RANK: Record<string, number> = { viewer: 1, analyst: 2, admin: 3 }

export const session = {
  enabled: ref(true),            // 后端是否开启登录（MINGJIAN_AUTH）
  user: ref<SessionUser | null>(null),
  loaded: false,
}

export function roleAtLeast(role: string | undefined, need: string): boolean {
  return (ROLE_RANK[role || ''] || 0) >= (ROLE_RANK[need] || 99)
}

export function setUser(user: SessionUser | null): void {
  session.user.value = user
  session.loaded = true
}

export function clearUser(): void {
  session.user.value = null
  session.loaded = true
}

/** 拉一次会话状态；已加载过就直接复用，登录/退出后由 setUser 覆盖。 */
export async function loadSession(): Promise<void> {
  if (session.loaded) return
  try {
    const d = await api.get<{ enabled: boolean; user: SessionUser | null }>('/api/auth/me')
    session.enabled.value = d.enabled !== false
    session.user.value = d.user || null
  } catch {
    // 接口不可用时按“鉴权开启且未登录”处理，登录失败会给出具体原因
    session.enabled.value = true
    session.user.value = null
  } finally {
    session.loaded = true
  }
}