import { nextTick, onBeforeUnmount, watch, type Ref } from 'vue'

// 多个弹层可能叠开：只有最上层响应 Esc，滚动锁按层计数恢复。
let locks = 0
let prevOverflow = ''
const stack: symbol[] = []

function lockScroll(): void {
    if (typeof document === 'undefined') return
    if (locks === 0) {
        prevOverflow = document.body.style.overflow
        document.body.style.overflow = 'hidden'
    }
    locks += 1
}

function unlockScroll(): void {
    if (typeof document === 'undefined' || locks === 0) return
    locks -= 1
    if (locks === 0) document.body.style.overflow = prevOverflow
}

export function useDialogFocus(
    isOpen: () => boolean,
    root: Ref<HTMLElement | null>,
    onClose: () => void,
) {
    const id = Symbol('dialog')
    let active = false
    let restoreEl: HTMLElement | null = null

    function focusables(): HTMLElement[] {
        const el = root.value
        if (!el) return []
        const nodes = el.querySelectorAll<HTMLElement>(
            'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        )
        return Array.from(nodes).filter((n) => n.getClientRects().length > 0)
    }

    function onKey(e: KeyboardEvent): void {
        if (!active || stack[stack.length - 1] !== id) return
        if (e.key === 'Escape') {
            e.preventDefault()
            onClose()
            return
        }
        if (e.key !== 'Tab') return
        const list = focusables()
        if (!list.length) {
            e.preventDefault()
            root.value?.focus({ preventScroll: true })
            return
        }
        const first = list[0]
        const last = list[list.length - 1]
        const current = document.activeElement as HTMLElement | null
        if (e.shiftKey) {
            if (!current || current === first || !root.value?.contains(current)) {
                e.preventDefault()
                last.focus({ preventScroll: true })
            }
        } else if (!current || current === last || !root.value?.contains(current)) {
            e.preventDefault()
            first.focus({ preventScroll: true })
        }
    }

    async function enter(): Promise<void> {
        if (active) return
        active = true
        restoreEl = document.activeElement instanceof HTMLElement ? document.activeElement : null
        stack.push(id)
        lockScroll()
        document.addEventListener('keydown', onKey)
        await nextTick()
        const preferred = root.value?.querySelector<HTMLElement>('[data-autofocus]')
        const target = preferred || focusables()[0] || root.value
        target?.focus({ preventScroll: true })
    }

    function leave(): void {
        if (!active) return
        active = false
        document.removeEventListener('keydown', onKey)
        const at = stack.lastIndexOf(id)
        if (at >= 0) stack.splice(at, 1)
        unlockScroll()
        if (restoreEl?.isConnected) restoreEl.focus({ preventScroll: true })
        restoreEl = null
    }

    watch(isOpen, (v) => {
        if (v) void enter()
        else leave()
    }, { immediate: true })

    onBeforeUnmount(leave)

    return { focusables }
}