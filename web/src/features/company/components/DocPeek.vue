<script setup lang="ts">
/** 事实「查看原文」：拉取材料正文，按证据偏移高亮并滚动；失效时按证据句重定位。 */
import { computed, nextTick, ref, watch } from 'vue'
import { api, ApiError } from '../../../shared/api'
import { toast } from '../../../shared/composables/toast'
import type { DocText, Fact } from '../../../shared/types'

const props = defineProps<{ fact: Fact | null }>()

const doc = ref<DocText | null>(null)
const loading = ref(false)
const parts = ref<{ before: string; quote: string; after: string } | null>(null)
const note = ref('')
const box = ref<HTMLElement | null>(null)
const mark = ref<HTMLElement | null>(null)

const pageNo = computed(() => Number(props.fact?.page_no) || 0)

// 切换到别的事实就丢掉上一份正文，避免把 A 的高亮显示在 B 的抽屉里
watch(() => props.fact?.id, () => reset())

function reset(): void {
  doc.value = null
  parts.value = null
  note.value = ''
}

async function open(): Promise<void> {
  const f = props.fact
  if (!f?.doc_id) {
    toast('该事实没有绑定材料')
    return
  }
  if (doc.value?.id === f.doc_id) {
    await locate(f)
    return
  }
  loading.value = true
  try {
    const d = await api.get<DocText>(`/api/company/doc/${encodeURIComponent(f.doc_id)}`)
    if (!d.body) {
      toast('该材料没有正文，已保留原文链接')
      return
    }
    doc.value = d
    await locate(f)
  } catch (e) {
    const err = e as ApiError
    toast(err.status === 404 ? '本地未存该材料正文' : `原文读取失败：${err.message}`)
  } finally {
    loading.value = false
  }
}

async function locate(f: Fact): Promise<void> {
  const body = doc.value?.body || ''
  const start = Number(f.quote_start ?? -1)
  const end = Number(f.quote_end ?? -1)
  parts.value = null
  note.value = ''
  if (start >= 0 && end > start && end <= body.length) {
    parts.value = {
      before: body.slice(0, start), quote: body.slice(start, end), after: body.slice(end),
    }
  } else if (f.evidence_quote && body.includes(f.evidence_quote)) {
    // 偏移失效（材料更新或旧数据）时按证据句重新定位，仍找不到就展示全文
    const i = body.indexOf(f.evidence_quote)
    parts.value = {
      before: body.slice(0, i), quote: f.evidence_quote,
      after: body.slice(i + f.evidence_quote.length),
    }
  } else {
    note.value = '证据定位不可用，以下为材料全文'
  }
  await nextTick()
  const b = box.value
  const m = mark.value
  if (b && m) {
    const top = m.getBoundingClientRect().top - b.getBoundingClientRect().top + b.scrollTop
    b.scrollTop = Math.max(0, top - b.clientHeight / 3)
  }
}
</script>

<template>
  <div class="peek-acts">
    <button v-if="fact?.doc_id" class="btn btn-ghost btn-sm" :disabled="loading" @click="open">
      {{ loading ? '读取中…' : '查看原文' }}
    </button>
    <span v-if="pageNo" class="peek-page">第 {{ pageNo }} 页</span>
  </div>
  <div v-if="doc" class="peek">
    <div class="peek-h">
      <span class="peek-t">{{ doc.title || doc.id }}</span>
      <span v-if="note" class="peek-warn">{{ note }}</span>
      <button class="btn btn-ghost btn-xs" @click="reset">收起</button>
    </div>
    <div ref="box" class="peek-body"><template v-if="parts"><span>{{ parts.before }}</span><mark ref="mark" class="peek-mark">{{ parts.quote }}</mark><span>{{ parts.after }}</span></template><template v-else>{{ doc.body }}</template></div>
  </div>
</template>

<style scoped>
.peek-acts { display: flex; align-items: center; gap: 10px; margin-top: 10px; }
.peek-page { font-size: 11.5px; color: var(--mute); }
.peek { margin-top: 14px; border: 1px solid var(--line); border-radius: var(--radius-sm); overflow: hidden; }
.peek-h { display: flex; align-items: center; gap: 10px; padding: 8px 10px; background: #F9FAFB; border-bottom: 1px solid var(--line); }
.peek-t { flex: 1; min-width: 0; font-size: 12px; color: var(--sub); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.peek-warn { flex: none; font-size: 11px; color: var(--warn); }
.peek-body { max-height: 46vh; overflow: auto; padding: 12px 14px; font-size: 12.5px; line-height: 1.9; white-space: pre-wrap; word-break: break-word; color: var(--sub); }
.peek-mark { background: #FFF1B8; color: var(--ink); padding: 1px 0; }
</style>