<script setup lang="ts">
import { api } from '../api'
import { toast } from '../composables/toast'

const props = defineProps<{
  runId: string
  name?: string
  word?: boolean
  facts?: boolean
}>()

/* 报告下载统一入口：md / Word（服务端 docx）/ 事实表 csv */
async function download(kind: 'md' | 'docx' | 'csv'): Promise<void> {
  const rid = props.runId
  if (!rid) return
  const name = props.name || rid
  const paths = {
    md: [`/api/company/report/${rid}.md`, `${name}_企业洞察报告_${rid}.md`],
    docx: [`/api/company/report/${rid}/docx`, `${name}_企业洞察报告_${rid}.docx`],
    csv: [`/api/company/facts/${rid}.csv`, `${name}_事实表_${rid}.csv`],
  } as const
  try {
    const [url, fallback] = paths[kind]
    const got = await api.download(url, fallback)
    toast(`已下载 ${got}`)
  } catch (e) {
    toast('下载失败：' + (e as Error).message)
  }
}
</script>

<template>
  <button class="btn btn-ghost btn-sm" @click="download('md')">下载报告</button>
  <button v-if="word !== false" class="btn btn-ghost btn-sm" @click="download('docx')">Word 版</button>
  <button v-if="facts !== false" class="btn btn-ghost btn-sm" @click="download('csv')">下载事实表</button>
</template>