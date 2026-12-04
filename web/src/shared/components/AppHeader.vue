<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import AvatarDialog from './AvatarDialog.vue'
import NavIcon from './NavIcon.vue'
import type { NavIconName } from './navIcons'
import { api } from '../api'
import { clearUser, roleAtLeast, session, setUser, taskAllowed } from '../api/session'
import type { SessionUser } from '../api/session'
import { toast } from '../composables/toast'
import { fileToAvatar } from '../lib/avatar'

defineProps<{
  badge?: string
  state?: string
  task?: string
}>()

const route = useRoute()

// 导航只有一份定义：改名改这里，所有页面自动一致；task 对应任务级授权
const items: { to: string; label: string; icon: NavIconName; task?: string; admin?: boolean }[] = [
  { to: '/', label: '企业洞察', icon: 'company', task: 'company' },
  { to: '/policy-radar', label: '政策雷达', icon: 'policy', task: 'policy' },
  { to: '/competitor-tracking', label: '竞品追踪', icon: 'competitor', task: 'competitor' },
  { to: '/metric-insight', label: '指标透视', icon: 'metrics', task: 'metrics' },
  { to: '/research-assistant', label: '研究助理', icon: 'agent', task: 'research' },
  { to: '/governance', label: '运行治理', icon: 'monitor', task: 'governance' },
  { to: '/access-center', label: '接入中心', icon: 'settings', admin: true },
]

const navItems = computed(() => items.filter((it) => {
  if (it.admin && session.user.value && !roleAtLeast(session.user.value.role, 'admin')) return false
  if (it.task && !taskAllowed(it.task)) return false
  return true
}))

const path = computed(() => route.path)
const user = computed(() => session.user.value)
const initial = computed(() => (user.value?.name || user.value?.username || '?').slice(0, 1).toUpperCase())
const menu = ref<HTMLDetailsElement | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const avatarBusy = ref(false)
const avatarOpen = ref(false)
function isOn(to: string): boolean {
  return to === '/' ? path.value === '/' : path.value.startsWith(to)
}

async function signOut(): Promise<void> {
  try {
    await api.post('/api/auth/logout')
  } catch {
    /* 会话可能已过期，也照样回登录页 */
  }
  clearUser()
  window.location.assign('/login')
}

function pickAvatar(): void {
  fileInput.value?.click()
}

function closeMenu(): void {
  if (menu.value) menu.value.open = false
}

function onDocClick(e: MouseEvent): void {
  if (menu.value?.open && !menu.value.contains(e.target as Node)) closeMenu()
}

function onDocKey(e: KeyboardEvent): void {
  if (e.key !== 'Escape' || !menu.value?.open) return
  closeMenu()
  menu.value.querySelector('summary')?.focus()
}

function openAiAvatar(): void {
  closeMenu()
  avatarOpen.value = true
}

async function onAvatar(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''                     // 允许再次选择同一张图
  if (!file) return
  avatarBusy.value = true
  try {
    const avatar = await fileToAvatar(file)
    const d = await api.post<{ user: SessionUser }>('/api/auth/avatar', { avatar })
    setUser(d.user)
    closeMenu()
    toast('头像已更新')
  } catch (err) {
    toast('头像更新失败：' + (err as Error).message)
  } finally {
    avatarBusy.value = false
  }
}

/* 服务状态：只做一个轻量心跳，断开时给出明确提示，而不是让页面静默失败 */
const health = ref<{ ok: boolean; version?: string; llm?: boolean } | null>(null)
let pingTimer: number | undefined

async function ping(): Promise<void> {
  try {
    health.value = await api.get<{ ok: boolean; version?: string; llm?: boolean }>('/api/governance/health')
  } catch {
    health.value = { ok: false }
  }
}

onMounted(() => {
  ping()
  pingTimer = window.setInterval(ping, 60000)
  document.addEventListener('click', onDocClick)
  document.addEventListener('keydown', onDocKey)
})
onBeforeUnmount(() => {
  if (pingTimer) window.clearInterval(pingTimer)
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('keydown', onDocKey)
})
</script>

<template>
  <header class="app-header">
    <div class="hwrap">
      <div class="hside">
        <div class="logo">鉴</div>
        <div class="brand">
          明鉴 <span class="en">MingJian</span>
        </div>
      </div>
      <nav class="nav">
        <RouterLink
          v-for="it in navItems" :key="it.to" :to="it.to"
          :class="{ on: isOn(it.to) }"
        >
          <NavIcon :name="it.icon" />
          <span class="nav-label">{{ it.label }}</span>
        </RouterLink>
      </nav>
      <div class="hstate">
        <span
          class="svc" :class="{ off: health && !health.ok, wait: !health }"
        ><i></i>{{ health ? (health.ok ? '服务正常' : '服务断开') : '连接中' }}</span>
        <span v-if="badge" class="badge gray" :title="badge">{{ badge }}</span>
        <span v-if="state" class="badge" :title="state">{{ state }}</span>
        <span v-if="task" class="task-id">{{ task }}</span>
        <details v-if="user" ref="menu" class="user">
          <summary :title="`${user.name}（${user.username}）`">
            <span class="uavatar" aria-hidden="true">
              <img v-if="user.avatar" :src="user.avatar" alt="">
              <span v-else>{{ initial }}</span>
            </span>
            <span class="uname">{{ user.name }}</span>
            <span class="urole">{{ user.role_label || user.role }}</span>
          </summary>
          <div class="umenu">
            <div class="uid">{{ user.username }}</div>
            <button type="button" @click.prevent="openAiAvatar">AI 生成头像</button>
            <button type="button" :disabled="avatarBusy" @click.prevent="pickAvatar">
              {{ avatarBusy ? '处理中…' : '更换头像' }}
            </button>
            <input
              ref="fileInput" class="ufile" type="file"
              accept="image/png,image/jpeg,image/webp" @change="onAvatar"
            >
            <button type="button" class="danger" @click.prevent="signOut">退出登录</button>
          </div>
        </details>
      </div>
    </div>
  </header>
  <AvatarDialog v-model:open="avatarOpen" @saved="closeMenu" />
</template>

<style scoped>
.app-header {
  position: sticky; top: 0; z-index: 20;
  background: rgba(255, 255, 255, .88);
  backdrop-filter: saturate(180%) blur(14px);
  border-bottom: 1px solid rgba(229, 233, 240, .9);
  box-shadow: 0 1px 2px rgba(20, 29, 45, .03);
}
.hwrap {
  width: 100%; min-height: 64px; padding: 8px clamp(18px, 2.2vw, 32px);
  display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center; gap: 18px;
}
.hside { display: flex; align-items: center; gap: 11px; min-width: 0; }
.hstate {
  /* 必须占满右列：justify-self:end 会让宽度按内容撑开，长模型名会向左溢出压住导航 */
  justify-self: stretch; width: 100%;
  display: flex; align-items: center; gap: 8px;
  min-width: 0; flex-wrap: nowrap; justify-content: flex-end;
}
.logo {
  width: 34px; height: 34px; border-radius: 10px;
  background: linear-gradient(145deg, #3A7DE4, var(--accent) 58%, #1655B4);
  color: #fff; display: grid; place-items: center; font-weight: 700; font-size: 16px;
  box-shadow: 0 3px 8px rgba(31, 102, 208, .24), inset 0 1px 0 rgba(255, 255, 255, .28);
}
.brand { font-weight: 600; letter-spacing: .02em; font-size: 15px; white-space: nowrap; }
.brand .en {
  font-weight: 500; color: var(--mute); font-size: 10.5px; margin-left: 6px;
  letter-spacing: .08em; text-transform: uppercase;
}
.badge {
  font-size: 11.5px; font-weight: 500; padding: 4px 10px; border-radius: 999px;
  background: var(--accent-soft); color: var(--accent); white-space: nowrap;
  border: 1px solid var(--accent-line);
  flex: 0 1 auto; min-width: 0; max-width: 360px; overflow: hidden; text-overflow: ellipsis;
}
.badge.gray { background: #F4F6FA; color: var(--sub); border-color: var(--line); }
/* 状态徽章不参与收缩：空间不足时只让模型名徽章省略，避免「运行中」被压成「…」 */
.badge:not(.gray) { flex: 0 0 auto; }
.svc {
  display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px; font-weight: 500;
  color: var(--ok); white-space: nowrap; padding: 4px 10px; border-radius: 999px;
  background: #fff; border: 1px solid var(--line); flex: 0 0 auto;
}
.svc i { width: 6px; height: 6px; border-radius: 50%; background: var(--ok); display: block; }
.svc.off { color: var(--err); }
.svc.off i { background: var(--err); }
.svc.wait { color: var(--mute); }
.svc.wait i { background: var(--mute); }
.task-id {
  font-family: var(--mono); font-size: 11.5px; color: var(--mute);
  max-width: 260px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  flex: 0 1 auto;
}
/* 登录用户：点开下拉才是退出，不把退出做成一次误点 */
.user { position: relative; flex: 0 0 auto; }
.user summary {
  list-style: none; cursor: pointer; user-select: none;
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 10px; border-radius: 999px; border: 1px solid var(--line);
  background: #fff; font-size: 11.5px; color: var(--sub);
}
.user summary::-webkit-details-marker { display: none; }
.user summary::after { content: "▾"; font-size: 9px; color: var(--mute); }
.user[open] summary { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }
.uavatar {
  width: 24px; height: 24px; border-radius: 50%; overflow: hidden;
  display: inline-grid; place-items: center; flex: 0 0 auto;
  background: var(--accent-soft); color: var(--accent);
  font-size: 11.5px; font-weight: 600;
}
.uavatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
.uname {
  max-width: 120px; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; font-weight: 500;
}
.urole {
  font-size: 10.5px; color: var(--mute); padding-left: 6px;
  border-left: 1px solid var(--line); white-space: nowrap;
}
.umenu {
  position: absolute; right: 0; top: calc(100% + 8px); z-index: 40;
  min-width: 176px; background: #fff; border: 1px solid var(--line);
  border-radius: var(--radius); box-shadow: var(--shadow-pop);
  padding: 6px; display: flex; flex-direction: column; gap: 2px;
  animation: umenu-in .12s var(--ease-out);
}
@keyframes umenu-in {
  from { opacity: 0; transform: translateY(-4px); }
  to { opacity: 1; transform: none; }
}
.uid {
  font-size: 11.5px; color: var(--mute); padding: 7px 10px 8px; margin-bottom: 2px;
  font-family: var(--mono); border-bottom: 1px solid var(--line);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.ufile { display: none; }
.umenu button {
  border: none; background: transparent; text-align: left; cursor: pointer;
  padding: 8px 10px; border-radius: var(--radius-xs); font-size: 13px; color: var(--sub);
}
.umenu button:hover:not(:disabled) { background: var(--accent-soft); color: var(--accent); }
.umenu button.danger:hover:not(:disabled) { background: var(--err-soft); color: var(--err); }
.umenu button:disabled { color: var(--mute); cursor: default; }
.nav {
  display: flex; gap: 2px; justify-self: center; max-width: 100%;
  padding: 4px; border-radius: var(--radius);
  background: #F2F4F7;
  border: 1px solid var(--line);
  box-shadow: inset 0 1px 2px rgba(16, 24, 40, .04);
  overflow-x: auto; scrollbar-width: none;
}
.nav::-webkit-scrollbar { display: none; }
.nav a {
  position: relative;
  display: inline-flex; align-items: center; gap: 6px;
  font-size: 13px; font-weight: 500; color: var(--sub); text-decoration: none;
  padding: 7px 12px; border: 1px solid transparent; border-radius: var(--radius-sm);
  background: transparent; white-space: nowrap;
  transition: background .16s, border-color .16s, box-shadow .16s, color .16s;
}
.nav a :deep(.nav-icon) { opacity: .7; transition: opacity .16s; }
.nav a:hover { color: var(--ink); background: rgba(255, 255, 255, .8); border-color: rgba(255, 255, 255, .9); }
.nav a:hover :deep(.nav-icon), .nav a.on :deep(.nav-icon) { opacity: 1; }
.nav a.on {
  color: var(--accent); font-weight: 600; background: #fff; border-color: var(--accent-line);
  box-shadow: 0 1px 2px rgba(16, 24, 40, .05), 0 6px 14px -10px rgba(31, 102, 208, .45);
}
.nav a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
@media (max-width: 1440px) {
  .hwrap { gap: 12px; }
  .nav a { padding: 7px 9px; }
  .badge { max-width: 220px; }
}

@media (max-width: 1180px) {
  .hwrap { grid-template-columns: minmax(0, 1fr) auto; row-gap: 6px; }
  .hside { grid-column: 1; }
  .hstate { grid-column: 2; }
  .nav {
    grid-column: 1 / -1; justify-self: stretch; justify-content: flex-start;
    border-radius: 10px;
  }
  .nav a { padding: 6px 11px; font-size: 12.5px; }
  .task-id { display: none; }
  .svc { display: none; }
}
@media (max-width: 640px) {
  .brand .en { display: none; }
  .badge { display: none; }
  .urole { display: none; }
  .nav { padding: 3px; }
  .nav a { padding: 6px 9px; }
}
</style>