<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import AppModal from '../../../shared/components/AppModal.vue'
import { api } from '../../../shared/api'
import { session } from '../../../shared/api/session'
import { toast } from '../../../shared/composables/toast'
import { confirmAsk } from '../../../shared/composables/confirm'

interface User {
  id: string
  username: string
  name: string
  avatar: string
  role: string
  role_label: string
  scopes?: { tasks: string[]; sources: string[] }
  enabled: boolean
  last_login_at: string
}
interface Role {
  value: string
  label: string
}
interface ScopeOption {
  value: string
  label: string
}

const users = ref<User[]>([])
const roles = ref<Role[]>([])
const tasks = ref<ScopeOption[]>([])
const sources = ref<ScopeOption[]>([])
const loading = ref(true)
const busy = ref('')
const open = ref(false)
const editing = ref<User | null>(null)
const form = reactive({
  username: '', name: '', role: 'analyst', password: '', enabled: true,
  tasks: [] as string[], sources: [] as string[],
})

const me = computed(() => session.user.value)
const isSelf = computed(() => !!editing.value && editing.value.id === me.value?.id)

async function load(): Promise<void> {
  loading.value = true
  try {
    const d = await api.get<{
      users: User[]; roles: Role[]; tasks?: ScopeOption[]; sources?: ScopeOption[]
    }>('/api/users')
    users.value = d.users || []
    roles.value = d.roles || []
    tasks.value = d.tasks || []
    sources.value = d.sources || []
  } catch (e) {
    toast('读取用户失败：' + (e as Error).message)
  } finally {
    loading.value = false
  }
}

function allTasks(): string[] {
  return tasks.value.map((t) => t.value)
}

function allSources(): string[] {
  return sources.value.map((s) => s.value)
}

function scopeText(u: User): string {
  if (u.role === 'admin') return '全部'
  const t = u.scopes?.tasks?.length ?? tasks.value.length
  const s = u.scopes?.sources?.length ?? sources.value.length
  if (t === tasks.value.length && s === sources.value.length) return '全部'
  return `${t} 任务 · ${s} 源`
}

function toggleScope(kind: 'tasks' | 'sources', value: string): void {
  const arr = kind === 'tasks' ? form.tasks : form.sources
  const i = arr.indexOf(value)
  if (i >= 0) arr.splice(i, 1)
  else arr.push(value)
}

function addUser(): void {
  editing.value = null
  Object.assign(form, {
    username: '', name: '', role: 'analyst', password: '', enabled: true,
    tasks: allTasks(), sources: allSources(),
  })
  open.value = true
}

function editUser(u: User): void {
  editing.value = u
  Object.assign(form, {
    username: u.username, name: u.name, role: u.role, password: '', enabled: u.enabled,
    tasks: u.scopes?.tasks ? [...u.scopes.tasks] : allTasks(),
    sources: u.scopes?.sources ? [...u.scopes.sources] : allSources(),
  })
  open.value = true
}

async function save(): Promise<void> {
  if (!editing.value && !form.username.trim()) {
    toast('请填写用户名')
    return
  }
  if (!editing.value && form.password.length < 6) {
    toast('新用户口令至少 6 位')
    return
  }
  if (form.password && form.password.length < 6) {
    toast('口令至少 6 位')
    return
  }
  if (form.role !== 'admin' && !form.tasks.length) {
    toast('至少保留一项任务权限')
    return
  }
  busy.value = 'save'
  try {
    await api.post('/api/users', {
      action: 'save',
      id: editing.value?.id || undefined,
      username: form.username.trim(),
      name: form.name.trim(),
      role: form.role,
      password: form.password || undefined,
      enabled: form.enabled,
      scopes: form.role === 'admin'
        ? undefined
        : { tasks: [...form.tasks], sources: [...form.sources] },
    })
    open.value = false
    toast(editing.value ? `已保存：${form.username}` : `已新增：${form.username}`)
    await load()
  } catch (e) {
    toast('保存失败：' + (e as Error).message)
  } finally {
    busy.value = ''
  }
}

async function toggle(u: User): Promise<void> {
  busy.value = 'toggle:' + u.id
  try {
    await api.post('/api/users', { action: 'toggle', id: u.id, enabled: !u.enabled })
    toast(`${u.username} 已${u.enabled ? '停用' : '启用'}`)
    await load()
  } catch (e) {
    toast('操作失败：' + (e as Error).message)
  } finally {
    busy.value = ''
  }
}

async function remove(u: User): Promise<void> {
  const ok = await confirmAsk({
    title: `删除用户「${u.username}」？`,
    message: '删除后该账号的登录会话立即失效；审计日志里已记录的操作不受影响。',
    confirmText: '删除用户',
    danger: true,
  })
  if (!ok) return
  busy.value = 'delete:' + u.id
  try {
    await api.post('/api/users', { action: 'delete', id: u.id })
    toast('已删除：' + u.username)
    await load()
  } catch (e) {
    toast('删除失败：' + (e as Error).message)
  } finally {
    busy.value = ''
  }
}

onMounted(load)
</script>

<template>
  <section class="card users">
    <header class="uhead">
      <div class="utitle">用户与权限</div>
      <button class="btn btn-primary btn-sm" @click="addUser">新增用户</button>
    </header>

    <div v-if="loading" class="uempty">读取用户…</div>
    <div v-else-if="!users.length" class="uempty">暂无用户</div>
    <div v-else class="utable">
      <div class="urow urow-head">
        <span>用户名</span><span>姓名</span><span>角色</span><span>范围</span><span>状态</span>
        <span>最近登录</span><span class="uactions-h">操作</span>
      </div>
      <div v-for="u in users" :key="u.id" class="urow" :class="{ off: !u.enabled }">
        <span class="uname" :title="u.username">{{ u.username }}</span>
        <span class="unick" :title="u.name">
          <span class="uava" aria-hidden="true">
            <img v-if="u.avatar" :src="u.avatar" alt="">
            <template v-else>{{ (u.name || u.username).slice(0, 1).toUpperCase() }}</template>
          </span>
          <span class="unick-t">{{ u.name }}</span>
        </span>
        <span><i class="role" :data-role="u.role">{{ u.role_label }}</i></span>
        <span class="uscope">{{ scopeText(u) }}</span>
        <span class="ustate">{{ u.enabled ? '启用' : '停用' }}</span>
        <span class="ulast">{{ u.last_login_at || '—' }}</span>
        <span class="uactions">
          <button class="link" @click="editUser(u)">编辑</button>
          <button
            class="link" :disabled="busy === 'toggle:' + u.id || u.id === me?.id"
            :title="u.id === me?.id ? '不能停用当前登录账号' : ''" @click="toggle(u)"
          >{{ u.enabled ? '停用' : '启用' }}</button>
          <button
            class="link danger" :disabled="busy === 'delete:' + u.id || u.id === me?.id"
            :title="u.id === me?.id ? '不能删除当前登录账号' : ''" @click="remove(u)"
          >删除</button>
        </span>
      </div>
    </div>
  </section>

  <AppModal
    :open="open" :title="editing ? '编辑用户' : '新增用户'" width="620px" @close="open = false"
  >
    <div class="uform">
      <div class="frow">
        <label>用户名</label>
        <input
          v-model.trim="form.username" type="text" maxlength="32" spellcheck="false"
          :disabled="!!editing" placeholder="3-32 位小写字母、数字、点、下划线或短横线"
        >
      </div>
      <div class="frow">
        <label>姓名 / 展示名</label>
        <input v-model.trim="form.name" type="text" maxlength="40" placeholder="留空沿用用户名">
      </div>
      <div class="frow">
        <label>角色</label>
        <select v-model="form.role" :disabled="isSelf">
          <option v-for="r in roles" :key="r.value" :value="r.value">{{ r.label }}（{{ r.value }}）</option>
        </select>
      </div>
      <div class="frow span2">
        <label>任务权限</label>
        <div class="chips">
          <button
            v-for="t in tasks" :key="t.value" type="button" class="chip"
            :class="{ on: form.role === 'admin' || form.tasks.includes(t.value) }"
            :disabled="form.role === 'admin'" @click="toggleScope('tasks', t.value)"
          >{{ t.label }}</button>
        </div>
      </div>
      <div class="frow span2">
        <label>数据源</label>
        <div class="chips">
          <button
            v-for="s in sources" :key="s.value" type="button" class="chip"
            :class="{ on: form.role === 'admin' || form.sources.includes(s.value) }"
            :disabled="form.role === 'admin'" @click="toggleScope('sources', s.value)"
          >{{ s.label }}</button>
        </div>
      </div>
      <div class="frow">
        <label>{{ editing ? '重置口令（留空沿用）' : '初始口令' }}</label>
        <input v-model="form.password" type="password" autocomplete="new-password" placeholder="至少 6 位">
      </div>
      <label class="uck">
        <input v-model="form.enabled" type="checkbox" :disabled="isSelf">
        <span>启用该账号</span>
      </label>
      <div v-if="isSelf" class="unote">当前登录账号不能停用或降级；如需更换管理员，请先新增另一个管理员。</div>
    </div>

    <template #footer>
      <button class="btn btn-primary" :disabled="busy === 'save'" @click="save">
        <span v-if="busy === 'save'" class="spin"></span>保存
      </button>
      <button class="btn btn-ghost" @click="open = false">取消</button>
    </template>
  </AppModal>
</template>

<style scoped>
.users { padding: 18px 20px; }
.uhead { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.utitle { font-size: 15px; font-weight: 600; letter-spacing: -.01em; }
.uempty { padding: 26px 4px 12px; font-size: 12.5px; color: var(--mute); }
.utable { margin-top: 14px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
.urow {
  display: grid;
  grid-template-columns: 1.1fr 1fr .8fr 1fr .6fr 1.2fr 1.3fr;
  gap: 10px; align-items: center;
  padding: 10px 14px; font-size: 12.5px;
  border-top: 1px solid var(--line);
}
.urow:first-child { border-top: none; }
.urow-head { background: #F9FAFB; color: var(--mute); font-size: 12px; font-weight: 600; }
.urow.off { opacity: .62; }
.uname { font-family: var(--mono); font-size: 12px; overflow: hidden; text-overflow: ellipsis; }
.uscope { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--mute); }
.unick { display: flex; align-items: center; gap: 7px; min-width: 0; }
.unick-t, .ulast { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.uava {
  width: 22px; height: 22px; border-radius: 50%; overflow: hidden;
  display: inline-grid; place-items: center; flex: 0 0 auto;
  background: var(--accent-soft); color: var(--accent);
  font-size: 10.5px; font-weight: 600;
}
.uava img { width: 100%; height: 100%; object-fit: cover; display: block; }
.ulast { color: var(--mute); font-size: 11.5px; }
.role {
  display: inline-block; font-style: normal; font-size: 11px; padding: 2px 8px;
  border-radius: 999px; background: #F1F3F6; color: var(--sub); border: 1px solid var(--line);
}
.role[data-role="admin"] { background: var(--accent-soft); color: var(--accent); border-color: var(--accent-line); }
.role[data-role="viewer"] { background: #F7F8FA; color: var(--mute); }
.ustate { font-size: 11.5px; color: var(--ok); }
.urow.off .ustate { color: var(--err); }
.uactions { display: flex; gap: 12px; justify-content: flex-end; }
.uactions-h { text-align: right; }
.link {
  border: none; background: none; padding: 0; cursor: pointer;
  font-size: 12px; color: var(--accent);
}
.link:hover:not(:disabled) { text-decoration: underline; }
.link.danger { color: var(--err); }
.link:disabled { color: var(--mute); cursor: default; }
.uform { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px 20px; }
.uform .frow:first-child, .uform .frow:nth-child(2) { grid-column: span 1; }
.uform .frow { display: flex; flex-direction: column; gap: 6px; }
.uform label { font-size: 12px; color: var(--mute); }
.uform input, .uform select { width: 100%; }
.uck { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--sub); grid-column: span 2; }
.uck input { width: auto; }
.unote {
  grid-column: span 2; font-size: 11.5px; line-height: 1.7; color: var(--warn);
  background: var(--warn-soft); border-radius: 6px; padding: 7px 10px;
}
.span2 { grid-column: span 2; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  border: 1px solid var(--line); background: var(--card); border-radius: 999px;
  padding: 4px 11px; font-size: 12px; color: var(--mute); cursor: pointer;
}
.chip.on { background: var(--accent-soft); border-color: var(--accent-line); color: var(--accent); }
.chip:disabled { cursor: default; opacity: .75; }
@media (max-width: 900px) {
  .urow { grid-template-columns: 1fr .8fr 1fr .6fr 1fr; }
  .urow > span:nth-child(2), .urow > span:nth-child(6) { display: none; }
}
@media (max-width: 640px) {
  .uform { grid-template-columns: 1fr; }
  .uform .frow, .uck, .unote { grid-column: span 1; }
}
</style>