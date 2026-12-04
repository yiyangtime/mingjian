import { nextTick, ref, useTemplateRef, watch } from 'vue'
import { stamp } from '../../shared/lib/format'

/** 运行日志：本地追加、跟随滚动与重放前的清空。 */
export function useRunLogs() {
    const logs = ref<{ ts: string; msg: string; level: string }[]>([])
    // 与模板中的 ref="logsEl" 按名称绑定，调用方无需再把元素传进来
    const logsEl = useTemplateRef<HTMLElement>('logsEl')
    const logFollow = ref(true)

    function addLog(msg: string, level = 'i', ts?: string): void {
        logs.value.push({ ts: ts || stamp(), msg, level })
    }

    watch(
        () => logs.value.length,
        () => nextTick(() => {
            // 用户往上翻看时不要强行拽回底部
            if (logsEl.value && logFollow.value) logsEl.value.scrollTop = logsEl.value.scrollHeight
        }),
    )

    function onLogScroll(): void {
        const el = logsEl.value
        if (!el) return
        logFollow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 36
    }

    function jumpLatest(): void {
        logFollow.value = true
        nextTick(() => {
            if (logsEl.value) logsEl.value.scrollTop = logsEl.value.scrollHeight
        })
    }

    /** 轮询从 seq 0 回放已落库事件前调用，避免与本地已有日志重复。 */
    function resetLogs(): void {
        logs.value = []
        logFollow.value = true
    }

    return { logs, logFollow, addLog, onLogScroll, jumpLatest, resetLogs }
}