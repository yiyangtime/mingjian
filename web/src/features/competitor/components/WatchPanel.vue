<script setup lang="ts">
/** 页面监控面板：监控目标的增删改、立即检查、变化历史；数据与主视图的名单隔离。 */
import { computed, onMounted, reactive, ref } from 'vue'
import AppModal from '../../../shared/components/AppModal.vue'
import { api } from '../../../shared/api'
import { toast } from '../../../shared/composables/toast'
import { confirmAsk } from '../../../shared/composables/confirm'
import type { Monitor } from '../types'
import type {
  WatchCheck, WatchResp, WatchSnapshot, WatchTarget,
} from '../types'

const props = defineProps<{ monitors: Monitor[] }>()

const watches = ref<WatchTarget[]>([])
const running = ref(false)
const loading = ref(false)
const limits = ref({ interval_min: 60, interval_max: 10080, targets: 20 })
const open = ref(false)
const editId = ref('')
const busy = ref(false)
const checking = ref('')
const histOpen = ref(false)
const hist = ref<WatchSnapshot[]>([])
const histUrl = ref('')
const form = reactive({
  company: '', url: '', selector: '', interval_min: 1440, keywords: '',
})

const companyOptions = computed(() => {
  const names = props.monitors.map((m) => m.name)
  if (form.company && !names.includes(form.company)) names.unshift(form.company)
  return names
})

const STATUS: Record<string, string> = {
  new: '待首次检查', baseline: '已建基线', checking: '检查中',
  unchanged: '无变化', changed: '有变化', error: '检查失败',
}

function intervalText(min: number): string {
  const m = Number(min) || 0
  if (m >= 1440 && m % 1440 === 0) return `${m / 1440} 天`
  if (m >= 60 && m % 60 === 0) return `${m / 60} 小时`
  return `${m} 分钟`
}

function statusText(w: WatchTarget): string {
  const s = STATUS[w.last_status] || w.last_status || '—'
  return w.last_status === 'error' && w.last_error ? `${s}：${w.last_error}` : s
}

function snapLabel(s: WatchSnapshot): string {
  if (s.changed) return '有变化'
  // 基线没有 diff；未命中关注词的变化会留 diff，据此区分两者
  return s.diff_excerpt ? '未命中' : '基线'
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const d = await api.get<WatchResp>('/api/competitor-tracking/watch')
    watches.value = d.targets || []
    running.value = !!d.running
    if (d.limits) limits.value = d.limits
  } catch (e) {
    toast('监控列表加载失败：' + (e as Error).message)
  } finally {
    loading.value = false
  }
}

function openEditor(t?: WatchTarget): void {
  if (!t && !props.monitors.length) {
    toast('先添加监测对象')
    return
  }
  editId.value = t?.id || ''
  form.company = t?.company || props.monitors[0].name
  form.url = t?.url || ''
  form.selector = t?.selector || ''
  form.interval_min = t?.interval_min || 1440
  form.keywords = t?.keywords || ''
  open.value = true
}

async function save(): Promise<void> {
  if (!form.company || !form.url.trim()) {
    toast('先填监控对象和页面地址')
    return
  }
  busy.value = true
  try {
    const body = {
      company: form.company,
      url: form.url.trim(),
      selector: form.selector.trim(),
      interval_min: Number(form.interval_min) || 1440,
      keywords: form.keywords.trim(),
    }
    if (editId.value) {
      await api.post(`/api/competitor-tracking/watch/${editId.value}`, body)
      toast('已保存')
    } else {
      const d = await api.post<WatchCheck>('/api/competitor-tracking/watch', body)
      const st = d.check?.status || ''
      toast(st === 'error' ? `已添加，首次检查失败：${d.check?.error || d.check?.note || ''}`
        : st === 'changed' ? '已建立基线，发现变化' : '已建立基线')
    }
    open.value = false
    await load()
  } catch (e) {
    toast('保存失败：' + (e as Error).message)
  } finally {
    busy.value = false
  }
}

async function check(w: WatchTarget): Promise<void> {
  checking.value = w.id
  try {
    const d = await api.post<WatchCheck>(`/api/competitor-tracking/watch/${w.id}/check`)
    const st = d.check?.status || ''
    if (st === 'error') toast('检查失败：' + (d.check?.error || '未知原因'))
    else if (st === 'changed') toast('发现变化，已记录')
    else toast(d.check?.note || (st === 'baseline' ? '已建立基线' : '无变化'))
    await load()
  } catch (e) {
    toast('检查失败：' + (e as Error).message)
  } finally {
    checking.value = ''
  }
}

async function remove(w: WatchTarget): Promise<void> {
  const ok = await confirmAsk({
    title: '删除这个监控页？',
    message: `${w.company} ${w.url}\n\n删除后不再自动检查，历史变化记录一并删除。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  try {
    await api.post(`/api/competitor-tracking/watch/${w.id}/delete`)
    await load()
    toast('已删除')
  } catch (e) {
    toast('删除失败：' + (e as Error).message)
  }
}

async function openHistory(w: WatchTarget): Promise<void> {
  histUrl.value = `${w.company} ${w.url}`
  histOpen.value = true
  hist.value = []
  try {
    const d = await api.get<{ snapshots: WatchSnapshot[] }>(
      `/api/competitor-tracking/watch/${w.id}/snapshots`, { limit: 20 })
    hist.value = d.snapshots || []
  } catch (e) {
    toast('记录加载失败：' + (e as Error).message)
  }
}

onMounted(load)
</script>

<template>
  <section class="card">
    <div class="sec-h">
      <h3>页面监控</h3>
      <span class="note">{{ watches.length }} 个页面{{ running ? ' · 后台检查中' : '' }}</span>
      <button class="btn btn-ghost btn-sm" :disabled="loading" @click="load">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
      <button class="btn btn-primary btn-sm" :disabled="!monitors.length" @click="openEditor()">新增监控页</button>
    </div>
    <div class="pad">
      <div v-if="watches.length" class="watch-scroll">
        <table class="watch-table">
          <thead>
            <tr>
              <th style="width:120px">监控对象</th><th>页面</th>
              <th style="width:86px">频率</th><th style="width:150px">最近检查</th>
              <th>最近变化</th><th style="width:210px"></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="w in watches" :key="w.id">
              <td>{{ w.company }}</td>
              <td class="w-url">
                <a :href="w.url" target="_blank" rel="noopener">{{ w.url }}</a>
                <div v-if="w.keywords" class="mute">关注：{{ w.keywords }}</div>
              </td>
              <td>{{ intervalText(w.interval_min) }}</td>
              <td>
                <div>{{ w.last_run_at || '—' }}</div>
                <div class="mute">{{ statusText(w) }}</div>
              </td>
              <td class="w-diff">
                <template v-if="w.last">
                  <div class="mute">{{ w.last.run_at }}</div>
                  <div>{{ w.last.diff_excerpt || w.last.note || '—' }}</div>
                </template>
                <span v-else class="mute">—</span>
              </td>
              <td class="w-acts">
                <button class="btn btn-ghost btn-xs" :disabled="checking === w.id" @click="check(w)">
                  {{ checking === w.id ? '检查中…' : '立即检查' }}
                </button>
                <button class="btn btn-ghost btn-xs" @click="openHistory(w)">变化</button>
                <button class="btn btn-ghost btn-xs" @click="openEditor(w)">编辑</button>
                <button class="btn btn-ghost btn-xs" @click="remove(w)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty" style="padding: 14px">还没有监控页</div>
    </div>

    <AppModal :open="open" :title="editId ? '编辑监控页' : '新增监控页'" width="560px" @close="open = false">
      <div class="mform2">
        <div class="mf">
          <label>监控对象</label>
          <select v-model="form.company">
            <option v-for="name in companyOptions" :key="name" :value="name">{{ name }}</option>
          </select>
        </div>
        <div class="mf">
          <label>检查频率（分钟）</label>
          <input v-model.number="form.interval_min" type="number" :min="limits.interval_min" :max="limits.interval_max">
        </div>
        <div class="mf wide">
          <label>页面地址</label>
          <input v-model.trim="form.url" class="fi" type="url" placeholder="https://">
        </div>
        <div class="mf wide">
          <label>正文选择器</label>
          <input v-model.trim="form.selector" class="fi" type="text" placeholder="可选">
        </div>
        <div class="mf wide">
          <label>关注词</label>
          <input v-model.trim="form.keywords" class="fi" type="text" placeholder="可选，逗号分隔">
        </div>
      </div>
      <template #footer>
        <button class="btn btn-primary" :disabled="busy" @click="save">{{ busy ? '保存中…' : '保存' }}</button>
        <button class="btn btn-ghost" :disabled="busy" @click="open = false">取消</button>
      </template>
    </AppModal>

    <AppModal :open="histOpen" title="变化记录" width="720px" @close="histOpen = false">
      <div class="hist-url">{{ histUrl }}</div>
      <div v-if="hist.length">
        <div v-for="(s, i) in hist" :key="s.id || i" class="hist-row">
          <div class="hist-h">
            <span>{{ s.run_at }}</span>
            <span class="w-chg" :class="{ on: !!s.changed }">{{ snapLabel(s) }}</span>
            <span class="mute">{{ s.note }}</span>
          </div>
          <div v-if="s.diff_excerpt" class="hist-diff">{{ s.diff_excerpt }}</div>
        </div>
      </div>
      <div v-else class="empty" style="padding: 14px">还没有记录</div>
    </AppModal>
  </section>
</template>

<style scoped>
.sec-h {
  display: flex; align-items: center; gap: 10px; padding: 16px 20px;
  border-bottom: 1px solid var(--line); flex-wrap: wrap;
}
.sec-h h3 { margin: 0; font-size: 15px; font-weight: 600; }
.sec-h .note { font-size: 12px; color: var(--mute); margin-left: auto; }
.sec-h .btn { flex: 0 0 auto; }
.pad { padding: 18px 20px 20px; }
.mform2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px 16px; }
.mf { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.mf.wide { grid-column: span 2; }
.mf label { font-size: 12px; color: var(--mute); }
.mf select { width: 100%; }
@media (max-width: 560px) {
  .mform2 { grid-template-columns: 1fr; }
  .mf.wide { grid-column: span 1; }
}
.watch-scroll { overflow-x: auto; }
.watch-table { width: 100%; border-collapse: collapse; }
.watch-table th, .watch-table td { padding: 9px 10px; text-align: left; font-size: 12.5px; vertical-align: top; }
.watch-table th {
  background: #F9FAFB; border-bottom: 1px solid var(--line); color: var(--mute);
  font-size: 12px; font-weight: 600; white-space: nowrap;
}
.watch-table td { border-bottom: 1px solid #F2F4F7; }
.watch-table .w-url a { color: var(--accent); text-decoration: none; word-break: break-all; }
.watch-table .w-url a:hover { text-decoration: underline; }
.watch-table .w-diff { max-width: 360px; line-height: 1.7; }
.watch-table .w-acts { text-align: right; white-space: nowrap; }
.watch-table .mute { color: var(--mute); font-size: 11.5px; }
.w-chg { font-size: 10.5px; border-radius: 4px; padding: 1px 6px; background: #F1F3F6; color: var(--sub); }
.w-chg.on { background: var(--warn-soft); color: var(--warn); }
.hist-url { font-size: 12px; color: var(--mute); word-break: break-all; margin-bottom: 10px; }
.hist-row { padding: 10px 0; border-bottom: 1px solid #F2F4F7; }
.hist-h { display: flex; gap: 8px; align-items: center; font-size: 12px; color: var(--sub); flex-wrap: wrap; }
.hist-diff { font-size: 12px; color: var(--mute); line-height: 1.7; margin-top: 4px; word-break: break-word; }
</style>