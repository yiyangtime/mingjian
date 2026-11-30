<script setup lang="ts">
/** 省级站点健康：探测结果由政策取数时落盘，这里只汇总展示，不主动发起探测。 */
import { computed, onMounted, ref } from 'vue'
import { api } from '../../../shared/api'
import { toast } from '../../../shared/composables/toast'
import type { ProvHealth, ProvSite } from '../types'

const data = ref<ProvHealth | null>(null)
const err = ref('')
const busy = ref(false)

const badSites = computed<ProvSite[]>(() => (data.value?.sites || []).filter((s) => s.available === false))
const badLine = computed(() =>
  badSites.value.map((s) => `${s.province}（${s.reason || '原因未记录'}）`).join('；'),
)

function stateOf(s: ProvSite): string {
  if (s.available === true) return '可用'
  if (s.available === false) return s.fails > 1 ? `不可达 · 连续失败 ${s.fails} 次` : '不可达'
  return '未探测'
}

function tipOf(s: ProvSite): string {
  const parts = [s.name, stateOf(s)]
  if (s.last_try) parts.push(`最近探测 ${s.last_try}`)
  if (s.reason) parts.push(`原因：${s.reason}`)
  return parts.join('｜')
}

function clsOf(s: ProvSite): string {
  if (s.available === true) return 'ok'
  return s.available === false ? 'bad' : 'idle'
}

async function load(): Promise<void> {
  busy.value = true
  try {
    data.value = await api.get<ProvHealth>('/api/governance/prov-health')
    err.value = ''
  } catch (e) {
    data.value = null
    err.value = (e as Error).message
    toast('读取省站健康失败：' + (e as Error).message)
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <section class="card">
    <div class="card-h">
      <h3>省级站点健康</h3>
      <span class="cnt">
        <template v-if="data">{{ data.total }} 个省站 · 可用 {{ data.ok }} · 异常 {{ data.bad }} · 未探测 {{ data.untested }}</template>
        <template v-else>—</template>
      </span>
      <button class="btn btn-ghost btn-sm refresh" :disabled="busy" @click="load">{{ busy ? '读取中…' : '刷新' }}</button>
    </div>
    <div v-if="err" class="empty err">读取失败：{{ err }}</div>
    <div v-else-if="!data" class="empty">加载中…</div>
    <div v-else-if="!data.sites.length" class="empty">
      还没有站点探测记录。政策雷达取数时会顺带探测各省工信厅站点，之后这里显示绿 / 红状态。
    </div>
    <template v-else>
      <div class="grid">
        <span
          v-for="s in data.sites" :key="s.province"
          class="chip" :class="clsOf(s)" :title="tipOf(s)"
        >{{ s.province }}</span>
      </div>
      <div class="foot">
        <span class="legend">
          <i class="dot ok" />可用
          <i class="dot bad" />不可达
          <i class="dot idle" />未探测
        </span>
        <span>最近探测 {{ data.checked_at || '—' }}</span>
        <span v-if="data.bad">不可达时回放 7 天内缓存，取数日志会标注</span>
      </div>
      <div v-if="badLine" class="badline">不可达：{{ badLine }}</div>
    </template>
  </section>
</template>

<style scoped>
.card-h { padding: 14px 18px; border-bottom: 1px solid var(--line); display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.card-h h3 { margin: 0; font-size: 14.5px; font-weight: 650; }
.cnt { font-size: 11.5px; color: var(--mute); }
.refresh { margin-left: auto; }

.grid { display: flex; flex-wrap: wrap; gap: 8px; padding: 16px 20px 4px; }
.chip { font-size: 12px; line-height: 1; padding: 7px 10px; border-radius: 9px; border: 1px solid transparent; cursor: default; }
.chip.ok { background: var(--ok-soft); color: var(--ok); border-color: #CFE9DF; }
.chip.bad { background: var(--err-soft); color: var(--err); border-color: #F6D5D1; }
.chip.idle { background: #F1F3F6; color: var(--mute); border-color: var(--line); }

.foot { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; padding: 10px 20px 16px; font-size: 11px; color: var(--mute); }
.legend { display: inline-flex; align-items: center; }
.dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; margin: 0 5px 0 6px; }
.dot.ok { background: var(--ok); }
.dot.bad { background: var(--err); }
.dot.idle { background: #B6BFCC; }

.badline { margin: 0 20px 16px; padding: 8px 11px; border-radius: 8px; background: var(--err-soft); color: var(--err); font-size: 11.5px; line-height: 1.7; }
.empty { padding: 26px 20px; font-size: 12.5px; color: var(--mute); line-height: 1.7; }
.empty.err { color: var(--err); }
</style>