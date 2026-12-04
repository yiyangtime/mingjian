import { createRouter, createWebHistory } from 'vue-router'
import CompanyView from '../features/company/CompanyView.vue'
import { firstAllowedPath, loadSession, roleAtLeast, session, taskAllowed } from '../shared/api/session'

// 七个工作台共用一套后端；路由与后端 SPA 回退一一对应。
// 历史模式：?run=<编号> 这类深链接原样保留在地址栏，便于汇报时直接跳转。
// meta.public 为登录页；meta.role 声明最低角色，viewer 进不去的页直接回首页。
const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: () => import('../features/auth/LoginView.vue'), meta: { title: '登录 · 明鉴', public: true } },
    { path: '/', name: 'company', component: CompanyView, meta: { title: '企业洞察 · 明鉴', task: 'company' } },
    { path: '/policy-radar', name: 'policyRadar', component: () => import('../features/policy/PolicyView.vue'), meta: { title: '政策雷达 · 明鉴', task: 'policy' } },
    { path: '/competitor-tracking', name: 'competitorTracking', component: () => import('../features/competitor/CompetitorView.vue'), meta: { title: '竞品追踪 · 明鉴', task: 'competitor' } },
    { path: '/metric-insight', name: 'metricInsight', component: () => import('../features/metrics/MetricsView.vue'), meta: { title: '指标透视 · 明鉴', task: 'metrics' } },
    { path: '/research-assistant', name: 'researchAssistant', component: () => import('../features/agent/AgentView.vue'), meta: { title: '研究助理 · 明鉴', task: 'research' } },
    { path: '/governance', name: 'governance', component: () => import('../features/system/SystemView.vue'), meta: { title: '运行治理 · 明鉴', task: 'governance' } },
    { path: '/access-center', name: 'accessCenter', component: () => import('../features/settings/SettingsView.vue'), meta: { title: '接入中心 · 明鉴', role: 'admin' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
  scrollBehavior() {
    return { top: 0 }
  },
})

router.beforeEach(async (to) => {
  if (to.meta.public) return true
  await loadSession()
  if (!session.enabled.value || session.user.value) {
    const need = String(to.meta.role || '')
    if (need && session.user.value && !roleAtLeast(session.user.value.role, need)) return firstAllowedPath()
    const task = String(to.meta.task || '')
    if (task && !taskAllowed(task)) return firstAllowedPath()
    return true
  }
  return { path: '/login', query: { next: to.fullPath } }
})

router.afterEach((to) => {
  const t = (to.meta.title as string) || '明鉴'
  document.title = t
})

export default router