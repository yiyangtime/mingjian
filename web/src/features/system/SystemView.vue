<script setup lang="ts">
import { onMounted, ref } from 'vue'
import AppHeader from '../../shared/components/AppHeader.vue'
import PageHeader from '../../shared/components/PageHeader.vue'
import { api } from '../../shared/api'
import SystemStatusCard from './components/SystemStatusCard.vue'
import ScheduleCard from './components/ScheduleCard.vue'
import ProvHealthCard from './components/ProvHealthCard.vue'
import AuditCard from './components/AuditCard.vue'
import { useAuditLog } from './useAuditLog'
import type { SystemInfo } from './types'

const sys = ref<SystemInfo | null>(null)
const sysErr = ref('')

const {
  rows: auditRows, total: auditTotal, actions: auditActions,
  q: auditQ, action: auditAction, busy: auditBusy, load: loadAudit,
} = useAuditLog()

async function loadSystem(): Promise<void> {
  try {
    sys.value = await api.get<SystemInfo>('/api/governance/system')
    sysErr.value = ''
  } catch (e) {
    sys.value = null
    sysErr.value = (e as Error).message
  }
}

onMounted(() => {
  loadSystem()
  loadAudit()
})

// 定时任务增删启停都会落审计，状态卡的数据规模也一变同步刷新
function reloadCards(): void {
  loadSystem()
  loadAudit()
}
</script>

<template>
  <AppHeader />

  <div class="wrap">
    <PageHeader title="运行治理" />

    <SystemStatusCard :sys="sys" :error="sysErr" @refresh="loadSystem" />

    <ScheduleCard @changed="reloadCards" />

    <ProvHealthCard />

    <AuditCard
      v-model:q="auditQ" v-model:action="auditAction"
      :rows="auditRows" :total="auditTotal" :actions="auditActions" :busy="auditBusy"
      @refresh="loadAudit"
    />
  </div>
</template>

<style scoped>
.wrap {
  width: 100%; max-width: 1560px; margin: 0 auto;
  padding: 24px clamp(20px, 2.4vw, 40px) 72px;
  display: flex; flex-direction: column; gap: 16px;
}
/* flex 间隙已经接管纵向节奏，页头只留 4px 就构成 20px 的视觉间距 */
.wrap > :deep(.page-head) { margin-bottom: 4px; }
@media (max-width: 640px) {
  .wrap { padding: 20px 16px 48px; }
}
</style>