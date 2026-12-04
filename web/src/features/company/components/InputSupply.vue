<script setup lang="ts">
import { ref } from 'vue'
import { api } from '../../../shared/api'
import { toast } from '../../../shared/composables/toast'
import { b64EncodeBytes, fmtBytes } from '../../../shared/lib/format'

const props = defineProps<{ runId: string }>()
const emit = defineEmits<{ (e: 'submitted'): void; (e: 'skip'): void }>()

const MAX_FILES = 10
const MAX_SIZE = 40 * 1024 * 1024
const MAX_TOTAL = 80 * 1024 * 1024
const ACCEPT = '.pdf,.docx,.xlsx,.txt,.md,.markdown,.html,.htm'
const EXTS = ACCEPT.split(',')

type Picked = { name: string; size: number; b64: string }

const urls = ref('')
const note = ref('')
const busy = ref(false)
const dragOver = ref(false)
const picked = ref<Picked[]>([])
const fileInput = ref<HTMLInputElement | null>(null)

async function addFiles(list: File[]): Promise<void> {
  const room = MAX_FILES - picked.value.length
  if (room <= 0) {
    toast(`最多 ${MAX_FILES} 份文件`)
    return
  }
  const names = new Set(picked.value.map((f) => f.name))
  let total = picked.value.reduce((n, f) => n + f.size, 0)
  const batch: File[] = []
  const skipped: string[] = []
  for (const f of list) {
    const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase()
    if (!EXTS.includes(ext)) skipped.push(`${f.name}：不支持的类型`)
    else if (f.size > MAX_SIZE) skipped.push(`${f.name}：超过 40MB`)
    else if (names.has(f.name)) skipped.push(`${f.name}：同名重复`)
    else if (batch.length >= room) skipped.push(`${f.name}：超出数量上限`)
    else if (total + f.size > MAX_TOTAL) skipped.push(`${f.name}：累计超过 80MB`)
    else {
      names.add(f.name)
      total += f.size
      batch.push(f)
    }
  }
  const read = await Promise.all(batch.map(async (f) => {
    try {
      return { name: f.name, size: f.size, b64: b64EncodeBytes(await f.arrayBuffer()) }
    } catch {
      return null
    }
  }))
  picked.value.push(...read.filter(Boolean) as Picked[])
  if (skipped.length) toast(skipped.slice(0, 2).join('；') + (skipped.length > 2 ? ` 等 ${skipped.length} 份` : ''))
}

function onPick(e: Event): void {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (files.length) void addFiles(files)
}

function onDrop(e: DragEvent): void {
  dragOver.value = false
  const files = Array.from(e.dataTransfer?.files || [])
  if (files.length) void addFiles(files)
}

async function submit(): Promise<void> {
  const list = urls.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
  if (!list.length && !picked.value.length) {
    toast('请至少提供一条链接或一份文件')
    return
  }
  busy.value = true
  try {
    const d = await api.post<{ added: number; from_step?: number; skipped?: string[] }>(
      `/api/company/run/${props.runId}/input`,
      {
        urls: list,
        note: note.value.trim(),
        files: picked.value.map((f) => ({ name: f.name, b64: f.b64 })),
      },
    )
    const miss = d.skipped?.length ? `，${d.skipped.length} 份未读入` : ''
    toast(`已补充 ${d.added} 份材料${miss}，从第 ${d.from_step || 3} 步继续`)
    urls.value = ''
    note.value = ''
    picked.value = []
    emit('submitted')
  } catch (e) {
    toast('补充失败：' + (e as Error).message)
  } finally {
    busy.value = false
  }
}

function skip(): void {
  if (!busy.value) emit('skip')
}
</script>

<template>
  <div class="wait-box">
    <div class="wt">自动检索未取得材料，等待补充</div>
    <textarea v-model="urls" rows="3" placeholder="https://example.com/news/1&#10;https://example.com/announcement.pdf"></textarea>
    <div
      class="fdrop" :class="{ over: dragOver }" role="button" tabindex="0"
      @click="fileInput?.click()"
      @keydown.enter.prevent="fileInput?.click()" @keydown.space.prevent="fileInput?.click()"
      @dragover.prevent="dragOver = true" @dragleave="dragOver = false" @drop.prevent="onDrop"
    >
      <span class="fd-ico">＋</span>
      <span class="fd-t">拖入文件或点击选择</span>
      <input ref="fileInput" type="file" multiple hidden :accept="ACCEPT" @change="onPick">
    </div>
    <div v-if="picked.length" class="fchips">
      <span v-for="(f, i) in picked" :key="f.name" class="fchip">
        <span class="fc-n">{{ f.name }}</span>
        <em>{{ fmtBytes(f.size) }}</em>
        <button type="button" class="fc-x" :aria-label="`移除 ${f.name}`" @click.stop="picked.splice(i, 1)">×</button>
      </span>
    </div>
    <input v-model="note" maxlength="80" placeholder="备注">
    <div class="wa">
      <button class="btn btn-primary btn-sm" :disabled="busy" @click="submit">
        <span v-if="busy" class="spin"></span>补充并继续
      </button>
      <button class="btn btn-sm" :disabled="busy" @click="skip">无材料继续</button>
    </div>
  </div>
</template>

<style scoped>
.wait-box {
  margin: 12px 18px 0; border: 1px solid #F3D9A4; background: var(--warn-soft);
  border-radius: 9px; padding: 12px 14px;
}
.wt { font-size: 13px; font-weight: 600; color: var(--warn); }
textarea, input {
  width: 100%; box-sizing: border-box; margin-top: 8px; padding: 8px 10px;
  border: 1px solid var(--line); border-radius: 7px; font-size: 12.5px;
  font-family: inherit; background: #fff; color: var(--sub);
}
textarea { min-height: 68px; resize: vertical; font-family: var(--mono); }
textarea:focus, input:focus { outline: none; border-color: var(--accent); box-shadow: var(--focus-ring); }
.fdrop {
  margin-top: 8px; display: flex; align-items: center; gap: 8px; padding: 9px 12px;
  border: 1px dashed var(--line-strong); border-radius: 7px; background: #fff;
  cursor: pointer; transition: border-color .16s, background .16s;
}
.fdrop:hover, .fdrop.over { border-color: var(--accent); background: var(--accent-soft); }
.fdrop:focus-visible { outline: none; border-color: var(--accent); box-shadow: var(--focus-ring); }
.fd-ico {
  width: 20px; height: 20px; border-radius: 50%; display: grid; place-items: center; flex: none;
  border: 1px solid var(--line-strong); color: var(--mute); font-size: 13px; line-height: 1;
}
.fd-t { font-size: 12.5px; color: var(--sub); }
.fchips { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 6px; }
.fchip {
  display: inline-flex; align-items: center; gap: 6px; max-width: 100%;
  padding: 3px 4px 3px 8px; border: 1px solid var(--line); border-radius: 6px;
  background: #fff; font-size: 12px; color: var(--ink);
}
.fc-n { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 220px; }
.fchip em { font-style: normal; color: var(--mute); font-size: 11px; font-variant-numeric: tabular-nums; }
.fc-x {
  width: 18px; height: 18px; padding: 0; border: 0; border-radius: 4px; flex: none;
  background: transparent; color: var(--mute); font-size: 13px; line-height: 1; cursor: pointer;
}
.fc-x:hover { background: #F1F3F6; color: var(--ink); }
.wa { margin-top: 10px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
</style>