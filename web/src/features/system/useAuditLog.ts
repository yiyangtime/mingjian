import { ref } from 'vue'
import { api } from '../../shared/api'
import { toast } from '../../shared/composables/toast'
import type { AuditRow } from './types'

/** 审计日志：筛选条件、分页总数与动作词表都跟着每次刷新一起回填。 */
export function useAuditLog() {
    const rows = ref<AuditRow[]>([])
    const total = ref(0)
    const actions = ref<string[]>([])
    const q = ref('')
    const action = ref('')
    const busy = ref(false)

    async function load(): Promise<void> {
        busy.value = true
        try {
            const d = await api.get<{ audit: AuditRow[]; total: number; actions: string[] }>('/api/governance/audit', {
                limit: 200,
                q: q.value.trim() || undefined,
                action: action.value || undefined,
            })
            rows.value = d.audit || []
            total.value = typeof d.total === 'number' ? d.total : rows.value.length
            if ((d.actions || []).length) actions.value = d.actions
        } catch (e) {
            toast('读取审计日志失败：' + (e as Error).message)
            rows.value = []
            total.value = 0
        } finally {
            busy.value = false
        }
    }

    return { rows, total, actions, q, action, busy, load }
}