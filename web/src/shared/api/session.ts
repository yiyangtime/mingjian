/** 登录会话状态：路由守卫、页头与登录页共用一份，避免每页各拉一次。
 *
 * 与 http.ts 的分工：这里只保存状态与读取接口；401 跳转在 http.ts 统一处理，
 * 登录/退出成功后由调用方 setUser / clearUser 更新，路由守卫不再重复请求。
 */
import { ref } from 'vue'
import { api } from './http'

export interface ScopeSet {
  tasks: string[]
  sources: string[]
}

export interface SessionUser {
  id: string
  username: string
  name: string
  avatar?: string
  role: 'viewer' | 'analyst' | 'admin'
  role_label?: string
  scopes?: ScopeSet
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

/** 任务级授权：未登录 / 关闭鉴权 / 旧版接口无 scopes 时一律放行。 */
export function taskAllowed(task: string): boolean {
  const user = session.user.value
  if (!session.enabled.value || !user) return true
  return !user.scopes || user.scopes.tasks.includes(task)
}

/** 导航顺序：登录后落到第一个有权限的任务页。 */
export const TASK_ROUTES: { path: string; task: string }[] = [
  { path: '/', task: 'company' },
  { path: '/policy-radar', task: 'policy' },
  { path: '/competitor-tracking', task: 'competitor' },
  { path: '/metric-insight', task: 'metrics' },
  { path: '/research-assistant', task: 'research' },
  { path: '/governance', task: 'governance' },
]

export function firstAllowedPath(): string {
  return TASK_ROUTES.find((r) => taskAllowed(r.task))?.path || '/login'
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