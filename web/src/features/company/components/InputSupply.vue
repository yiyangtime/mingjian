<script setup lang="ts">
import { ref } from 'vue'
import { api } from '../../../shared/api'
import { toast } from '../../../shared/composables/toast'

const props = defineProps<{ runId: string }>()
const emit = defineEmits<{ (e: 'submitted'): void; (e: 'skip'): void }>()

const urls = ref('')
const note = ref('')
const busy = ref(false)

async function submit(): Promise<void> {
  const list = urls.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
  if (!list.length) {
    toast('请粘贴至少一条链接')
    return
  }
  busy.value = true
  try {
    const d = await api.post<{ added: number; from_step?: number }>(
      `/api/company/run/${props.runId}/input`,
      { urls: list, note: note.value.trim() },
    )
    toast(`已补充 ${d.added} 条链接，从第 ${d.from_step || 3} 步继续`)
    urls.value = ''
    note.value = ''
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
    <div class="wm">
      可粘贴公告、资讯或政策链接（每行一条，最多 20 条），系统抓取正文后从第 3 步继续；
      也可以不补充直接继续，报告会在“待验证与数据缺口”里说明。
    </div>
    <textarea v-model="urls" rows="4" placeholder="https://example.com/news/1&#10;https://example.com/announcement.pdf"></textarea>
    <input v-model="note" maxlength="80" placeholder="备注（可选，作为材料标题）" />
    <div class="wa">
      <button class="btn btn-primary btn-sm" :disabled="busy" @click="submit">补充链接并继续</button>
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
.wm { margin-top: 4px; font-size: 12px; color: #7A5B14; line-height: 1.7; word-break: break-word; }
textarea, input {
  width: 100%; box-sizing: border-box; margin-top: 8px; padding: 8px 10px;
  border: 1px solid var(--line); border-radius: 7px; font-size: 12.5px;
  font-family: inherit; background: #fff; color: #344054;
}
textarea { min-height: 76px; resize: vertical; font-family: ui-monospace, Consolas, monospace; }
.wa { margin-top: 10px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
</style>