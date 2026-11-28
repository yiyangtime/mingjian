<script setup lang="ts">
/** 研究任务：固定模板 + 在册技能的多步执行，逐步留痕，可取消与续跑。 */
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../../../shared/api'
import { confirmAsk } from '../../../shared/composables/confirm'
import { toast } from '../../../shared/composables/toast'
import AppModal from '../../../shared/components/AppModal.vue'

interface FieldSpec {
  type: string
  desc?: string
  required?: boolean
  min?: number
  max?: number
  max_len?: number
  default?: string | number
}

interface Template {
  id: string
  title: string
  desc: string
  flow: string
  params: Record<string, FieldSpec>
}

interface Step {
  key: string
  title: string
  skill: string
  args: Record<string, unknown>
  status: string
  elapsed_ms: number
  summary: string
  error: string
  data: unknown
}

interface Section {
  title: string
  items: { text: string; url?: string }[]
}

interface Task {
  id: string
  template: string
  title: string
  status: string
  params: Record<string, unknown>
  steps: Step[]
  result: { sections?: Section[]; generated_at?: string } | null
  source?: string
  error: string
  created_at: string
  finished_at: string | null
}

interface TaskBrief {
  id: string
  template: string
  title: string
  status: string
  source?: string
  created_at: string
  finished_at: string | null
  error: string
}

const STEP_LABEL: Record<string, string> = {
  pending: '待执行', running: '运行中', ok: '完成', fail: '失败',
}

const templates = ref<Template[]>([])
const tasks = ref<TaskBrief[]>([])
const active = ref<Task | null>(null)
const statusText = ref<Record<string, string>>({})
const form = reactive<Record<string, any>>({ template: '', company: '', days: 30, keyword: '', products: '', region: '' })
const expanded = reactive<Record<string, boolean>>({})
const loaded = ref(false)
const starting = ref(false)
const acting = ref(false)
const schedOpen = ref(false)
const schedSaving = ref(false)
const schedForm = reactive({ freq: 'daily', weekday: 1, time: '09:00' })

const cur = computed(() => templates.value.find((t) => t.id === form.template) || null)
const fields = computed(() => Object.entries(cur.value?.params || {}))
const running = computed(() => (active.value ? ['queued', 'running'].includes(active.value.status) : false))
const doneSteps = computed(() => (active.value ? active.value.steps.filter((s) => s.status === 'ok').length : 0))

let timer: ReturnType<typeof setTimeout> | undefined
let delay = 1200

function clearTimer(): void {
  if (timer) clearTimeout(timer)
  timer = undefined
}

function hasRunningStep(): boolean {
  return !!active.value?.steps.some((s) => s.status === 'running')
}

function startPoll(): void {
  clearTimer()
  // 取消后整体状态先变 finished，但当前步骤要等技能收尾；有 running 步骤就继续收敛
  const waiting = running.value || hasRunningStep()
    || tasks.value.some((t) => ['queued', 'running'].includes(t.status))
  if (!waiting) {
    delay = 1200
    return
  }
  timer = setTimeout(async () => {
    await Promise.all([
      loadTasks(),
      active.value ? loadActive(active.value.id) : Promise.resolve(),
    ])
    delay = Math.min(6000, Math.round(delay * 1.6))
    startPoll()
  }, delay)
}

function pickTemplate(): void {
  const t = cur.value
  if (!t) return
  for (const [name, spec] of Object.entries(t.params)) {
    form[name] = spec.default !== undefined ? spec.default : ''
  }
  active.value = null
}

async function loadTemplates(): Promise<void> {
  const d = await api.get<{ templates: Template[] }>('/api/research-assistant/templates')
  templates.value = d.templates || []
  if (!cur.value && templates.value.length) {
    form.template = templates.value[0].id
    pickTemplate()
  }
}

async function loadTasks(): Promise<void> {
  try {
    const d = await api.get<{ tasks: TaskBrief[]; status_text: Record<string, string> }>(
      '/api/research-assistant/tasks', { limit: 20 })
    tasks.value = d.tasks || []
    statusText.value = d.status_text || statusText.value
  } catch (e) {
    toast('读取研究任务失败：' + (e as Error).message)
  }
}

async function loadActive(id: string): Promise<void> {
  try {
    const d = await api.get<{ task: Task; status_text: Record<string, string> }>(
      `/api/research-assistant/tasks/${id}`)
    active.value = d.task
    statusText.value = d.status_text || statusText.value
  } catch (e) {
    toast('读取任务详情失败：' + (e as Error).message)
  }
}

async function openTask(id: string): Promise<void> {
  for (const k of Object.keys(expanded)) delete expanded[k]
  await loadActive(id)
}

async function start(): Promise<void> {
  if (!cur.value) return
  const params = collectParams()
  starting.value = true
  try {
    const d = await api.post<{ task: Task }>('/api/research-assistant/tasks',
      { template: cur.value.id, params })
    active.value = d.task
    for (const k of Object.keys(expanded)) delete expanded[k]
    toast('已开始：' + d.task.title)
    await loadTasks()
    startPoll()
  } catch (e) {
    toast('启动失败：' + (e as Error).message)
  } finally {
    starting.value = false
  }
}

function collectParams(): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  for (const [name, spec] of fields.value) {
    const v = form[name]
    if (v === '' || v === undefined || v === null) continue
    params[name] = spec.type === 'number' ? Number(v) : String(v).trim()
  }
  return params
}

async function saveSchedule(): Promise<void> {
  if (!cur.value) return
  const spec: Record<string, unknown> = { freq: schedForm.freq, time: schedForm.time || '09:00' }
  if (schedForm.freq === 'weekly') spec.weekday = Number(schedForm.weekday) || 1
  schedSaving.value = true
  try {
    const d = await api.post<{ schedule: { describe?: string; next_run_at?: string } }>(
      '/api/governance/schedules', {
        kind: 'research',
        params: { template: cur.value.id, args: collectParams() },
        spec,
        enabled: true,
      })
    toast(`已保存定时：${d.schedule?.describe || ''}，下次 ${d.schedule?.next_run_at || '—'}`)
    schedOpen.value = false
  } catch (e) {
    toast('保存定时失败：' + (e as Error).message)
  } finally {
    schedSaving.value = false
  }
}

async function exportMd(): Promise<void> {
  if (!active.value) return
  try {
    const got = await api.download(
      `/api/research-assistant/tasks/${active.value.id}/export`,
      `研究任务_${active.value.id}.md`)
    toast(`已下载 ${got}`)
  } catch (e) {
    toast('导出失败：' + (e as Error).message)
  }
}

async function pushNow(): Promise<void> {
  if (!active.value) return
  acting.value = true
  try {
    const d = await api.post<{ results: { name: string; ok: boolean }[] }>(
      `/api/research-assistant/tasks/${active.value.id}/push`, {})
    const ok = d.results.filter((r) => r.ok).length
    const bad = d.results.filter((r) => !r.ok).map((r) => r.name)
    toast(bad.length
      ? `已推送 ${ok}/${d.results.length}，失败：${bad.join('、')}`
      : `已推送 ${ok}/${d.results.length} 个渠道`)
  } catch (e) {
    toast('推送失败：' + (e as Error).message)
  } finally {
    acting.value = false
  }
}

async function cancel(): Promise<void> {
  if (!active.value) return
  const ok = await confirmAsk({
    title: '取消这个研究任务？',
    message: '当前步骤跑完后停止；已完成的步骤与输出会保留，之后可以续跑。',
    confirmText: '取消任务', danger: true,
  })
  if (!ok) return
  acting.value = true
  try {
    const d = await api.post<{ task: Task }>(
      `/api/research-assistant/tasks/${active.value.id}/cancel`, {})
    active.value = d.task
    toast('已取消，可续跑')
    await loadTasks()
    delay = 800
    startPoll()
  } catch (e) {
    toast('取消失败：' + (e as Error).message)
  } finally {
    acting.value = false
  }
}

async function resume(): Promise<void> {
  if (!active.value) return
  acting.value = true
  try {
    const d = await api.post<{ task: Task }>(
      `/api/research-assistant/tasks/${active.value.id}/resume`, {})
    active.value = d.task
    toast('已续跑，只补未完成或失败的步骤')
    await loadTasks()
    startPoll()
  } catch (e) {
    toast('续跑失败：' + (e as Error).message)
  } finally {
    acting.value = false
  }
}

function jsonText(v: unknown): string {
  const text = JSON.stringify(v, null, 2) || '—'
  return text.length > 8000 ? text.slice(0, 8000) + '\n…（已截断）' : text
}

function brief(t: TaskBrief): string {
  return `${t.created_at || '—'} · ${t.template}`
}

onMounted(async () => {
  try {
    await Promise.all([loadTemplates(), loadTasks()])
  } catch (e) {
    toast('读取失败：' + (e as Error).message)
  } finally {
    loaded.value = true
  }
  startPoll()
})

onUnmounted(clearTimer)
</script>

<template>
  <section class="card rt">
    <div class="card-h">
      <h3>研究任务</h3>
      <span class="cnt">共 {{ tasks.length }} 个</span>
      <div class="tools">
        <button class="btn btn-sm" :disabled="starting || !templates.length" @click="loadTasks">刷新</button>
      </div>
    </div>

    <div class="newbar">
      <select v-model="form.template" @change="pickTemplate">
        <option v-for="t in templates" :key="t.id" :value="t.id">{{ t.title }}</option>
      </select>
      <input
        v-for="[name, spec] in fields" :key="name"
        v-model="form[name]" :type="spec.type === 'number' ? 'number' : 'text'"
        :min="spec.min" :max="spec.max" :placeholder="(spec.required ? '*' : '') + (spec.desc || name)"
        spellcheck="false"
      >
      <button class="btn btn-primary" :disabled="starting || !cur" @click="start">
        <span v-if="starting" class="spin"></span>开始研究
      </button>
      <button class="btn btn-ghost" :disabled="!cur" @click="schedOpen = true">设为定时</button>
    </div>
    <div v-if="cur" class="flow">{{ cur.desc }} · {{ cur.flow }}</div>

    <div v-if="!loaded" class="empty">加载中…</div>
    <template v-else>
      <div v-if="!tasks.length" class="empty">还没有研究任务：选模板、填参数后开始</div>
      <div v-else class="tlist">
        <button
          v-for="t in tasks" :key="t.id" type="button"
          class="trow" :class="{ on: active?.id === t.id }" @click="openTask(t.id)"
        >
          <span class="st" :class="t.status">{{ statusText[t.status] || t.status }}</span>
          <span class="tt">{{ t.title }}</span>
          <span v-if="t.source === 'schedule'" class="src">定时</span>
          <span class="tm">{{ brief(t) }}</span>
        </button>
      </div>
    </template>

    <div v-if="active" class="detail">
      <div class="dhead">
        <span class="st" :class="active.status">{{ statusText[active.status] || active.status }}</span>
        <b>{{ active.title }}</b>
        <span class="mono">{{ active.id }}</span>
        <span class="prog">{{ doneSteps }}/{{ active.steps.length }} 步</span>
        <div class="dacts">
          <button v-if="running" class="btn btn-ghost btn-sm" :disabled="acting" @click="cancel">取消</button>
          <button
            v-if="['cancelled', 'failed'].includes(active.status)"
            class="btn btn-ghost btn-sm" :disabled="acting" @click="resume"
          >续跑</button>
          <button v-if="active.status === 'done'" class="btn btn-ghost btn-sm" @click="exportMd">导出</button>
          <button v-if="active.status === 'done'" class="btn btn-ghost btn-sm" :disabled="acting" @click="pushNow">推送</button>
          <button class="btn btn-ghost btn-sm" @click="active = null">收起</button>
        </div>
      </div>

      <div class="steps">
        <div v-for="s in active.steps" :key="s.key" class="step" :class="s.status">
          <span class="dot" :class="s.status" :title="STEP_LABEL[s.status] || s.status"></span>
          <div class="sbody">
            <div class="sline">
              <b>{{ s.title }}</b>
              <span v-if="s.skill !== 'compose'" class="mono">{{ s.skill }}</span>
              <span class="se">{{ STEP_LABEL[s.status] || s.status }}</span>
              <span v-if="s.elapsed_ms" class="ms">{{ s.elapsed_ms }} ms</span>
            </div>
            <div v-if="s.summary" class="ssum" :class="{ err: s.status === 'fail' }">{{ s.summary }}</div>
            <details v-if="s.status === 'ok' || s.status === 'fail'" class="sraw">
              <summary>输入与输出</summary>
              <div class="rawgrid">
                <div><div class="rlabel">输入</div><pre>{{ jsonText(s.args) }}</pre></div>
                <div><div class="rlabel">输出</div><pre>{{ jsonText(s.data) }}</pre></div>
                <div v-if="s.error" class="rerr">{{ s.error }}</div>
              </div>
            </details>
          </div>
        </div>
      </div>

      <div v-if="active.error" class="err">{{ active.error }}</div>

      <div v-if="active.result?.sections?.length" class="res">
        <div v-for="sec in active.result.sections" :key="sec.title" class="rsec">
          <h4>{{ sec.title }}</h4>
          <ul>
            <li v-for="(it, i) in sec.items" :key="i">
              <a v-if="it.url" :href="it.url" target="_blank" rel="noreferrer">{{ it.text }}</a>
              <span v-else>{{ it.text }}</span>
            </li>
          </ul>
        </div>
        <div v-if="active.result.generated_at" class="rmeta">成稿于 {{ active.result.generated_at }}</div>
      </div>
    </div>

    <AppModal :open="schedOpen" title="设为定时研究" width="420px" @close="schedOpen = false">
      <div class="sform">
        <label>频率
          <select v-model="schedForm.freq">
            <option value="daily">每天</option>
            <option value="weekly">每周</option>
          </select>
        </label>
        <label v-if="schedForm.freq === 'weekly'">星期
          <select v-model="schedForm.weekday">
            <option v-for="(n, i) in ['一', '二', '三', '四', '五', '六', '日']" :key="i" :value="i + 1">周{{ n }}</option>
          </select>
        </label>
        <label>时间<input v-model="schedForm.time" type="time"></label>
      </div>
      <template #footer>
        <button class="btn btn-primary" :disabled="schedSaving" @click="saveSchedule">{{ schedSaving ? '保存中…' : '创建定时' }}</button>
        <button class="btn btn-ghost" @click="schedOpen = false">取消</button>
      </template>
    </AppModal>
  </section>
</template>

<style scoped>
.rt { margin-top: 16px; }
.card-h { padding: 14px 18px; border-bottom: 1px solid var(--line); display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.card-h h3 { margin: 0; font-size: 14.5px; font-weight: 650; }
.cnt { font-size: 11.5px; color: var(--mute); }
.tools { margin-left: auto; }
.btn .spin { border-color: rgba(255, 255, 255, .35); border-top-color: #fff; }

.newbar {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 14px 18px; border-bottom: 1px solid var(--line); background: #FCFDFE;
}
.newbar select { width: 140px; }
.newbar input { width: 180px; }
.flow { padding: 9px 18px; font-size: 11.5px; color: var(--mute); border-bottom: 1px solid var(--line); }

.tlist { padding: 4px 18px 8px; }
.trow {
  width: 100%; display: flex; align-items: center; gap: 10px; padding: 10px 8px;
  border: none; border-bottom: 1px solid #F1F3F6; background: none; cursor: pointer; text-align: left;
}
.trow:last-child { border-bottom: none; }
.trow:hover, .trow.on { background: #F7F9FC; }
.tt { font-size: 13px; color: var(--ink); }
.tm { margin-left: auto; font-size: 11px; color: var(--mute); }
.src { flex: none; font-size: 10.5px; padding: 2px 8px; border-radius: 10px; background: var(--accent-soft); color: var(--accent); }

.st { flex: none; font-size: 10.5px; padding: 2px 8px; border-radius: 10px; background: #F1F3F6; color: var(--sub); }
.st.running, .st.queued { background: var(--accent-soft); color: var(--accent); }
.st.done { background: var(--ok-soft); color: var(--ok); }
.st.failed, .st.cancelled { background: var(--warn-soft); color: var(--warn); }

.detail { border-top: 1px solid var(--line); }
.dhead { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 13px 18px; background: #FCFDFE; }
.dhead b { font-size: 13.5px; }
.mono { font-family: ui-monospace, Consolas, monospace; font-size: 11px; color: var(--mute); }
.prog { font-size: 11.5px; color: var(--mute); }
.dacts { margin-left: auto; display: flex; gap: 6px; }

.steps { padding: 8px 18px 4px; }
.step { display: flex; gap: 10px; padding: 9px 0; }
.dot { flex: none; width: 9px; height: 9px; border-radius: 50%; background: #D6DCE5; margin-top: 5px; }
.dot.running { background: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
.dot.ok { background: var(--ok); }
.dot.fail { background: var(--err); }
.sbody { flex: 1; min-width: 0; }
.sline { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sline b { font-size: 12.5px; font-weight: 600; }
.se { font-size: 10.5px; color: var(--mute); }
.ms { font-size: 10.5px; color: var(--mute); }
.ssum { font-size: 12px; color: var(--sub); line-height: 1.7; margin-top: 2px; }
.ssum.err { color: var(--err); }
.sraw { margin-top: 4px; }
.sraw summary { font-size: 11px; color: var(--accent); cursor: pointer; }
.rawgrid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 6px; }
.rlabel { font-size: 10.5px; color: var(--mute); margin-bottom: 4px; }
pre {
  margin: 0; padding: 10px 12px; border-radius: 9px; background: #121A28; color: #D7E2F0;
  font-size: 11px; line-height: 1.65; max-height: 260px; overflow: auto; white-space: pre-wrap; word-break: break-word;
}
.rerr { grid-column: 1 / -1; font-size: 11.5px; color: var(--err); }

.err { padding: 6px 18px 10px; font-size: 12px; color: var(--err); }

.res { border-top: 1px solid var(--line); padding: 14px 18px 18px; }
.rsec { margin-bottom: 14px; }
.rsec h4 { margin: 0 0 6px; font-size: 12.5px; font-weight: 650; color: var(--ink); }
.rsec ul { margin: 0; padding-left: 18px; }
.rsec li { font-size: 12.5px; line-height: 1.8; color: var(--sub); word-break: break-word; }
.rsec a { color: var(--accent); text-decoration: none; }
.rsec a:hover { text-decoration: underline; }
.rmeta { font-size: 11px; color: var(--mute); }

.empty { padding: 26px 18px; font-size: 12.5px; color: var(--mute); }

.sform { display: flex; gap: 14px; flex-wrap: wrap; }
.sform label { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--sub); }
.sform select, .sform input { width: 120px; }

@media (max-width: 900px) {
  .rawgrid { grid-template-columns: 1fr; }
  .newbar input { width: 100%; }
  .newbar select { width: 100%; }
}
</style>