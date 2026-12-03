<script setup lang="ts">
import { ref, useId } from 'vue'
import { useDialogFocus } from '../composables/dialogFocus'

const props = withDefaults(defineProps<{
  open: boolean
  title: string
  width?: string
  closeOnMask?: boolean
}>(), { width: '560px', closeOnMask: true })

const emit = defineEmits<{ (e: 'close'): void }>()
const box = ref<HTMLElement | null>(null)
const titleId = useId()

useDialogFocus(() => props.open, box, () => emit('close'))
</script>

<template>
  <Teleport to="body">
    <Transition name="mj-modal">
      <div v-if="open" class="mj-mask" @click.self="closeOnMask && emit('close')">
        <div
          ref="box" class="mj-box" :style="{ width }"
          role="dialog" aria-modal="true" :aria-labelledby="titleId" tabindex="-1"
        >
          <div class="mj-hd">
            <h3 :id="titleId">{{ title }}</h3>
            <button class="mj-x" type="button" aria-label="关闭" @click="emit('close')">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
                <path d="M18 6 6 18M6 6l12 12" />
              </svg>
            </button>
          </div>
          <div class="mj-bd"><slot /></div>
          <div v-if="$slots.footer" class="mj-ft"><slot name="footer" /></div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.mj-mask {
  position: fixed; inset: 0; z-index: 110;
  background: rgba(15, 23, 42, .48);
  backdrop-filter: blur(4px);
  display: flex; align-items: flex-start; justify-content: center;
  padding: 7vh 16px 32px; overflow: auto; overscroll-behavior: contain;
}
.mj-box {
  max-width: 94vw; background: #fff; border-radius: var(--radius-lg);
  border: 1px solid rgba(15, 23, 42, .06);
  box-shadow: var(--shadow-modal);
  display: flex; flex-direction: column; max-height: 84vh; outline: none;
}
.mj-hd {
  display: flex; align-items: center; gap: 12px;
  padding: 18px 24px 14px; border-bottom: 1px solid var(--line);
}
.mj-hd h3 {
  flex: 1; min-width: 0; margin: 0;
  font-size: 16px; font-weight: 600; letter-spacing: -.01em;
}
.mj-x {
  flex: none; width: 32px; height: 32px; display: grid; place-items: center;
  border: 1px solid transparent; border-radius: var(--radius-sm);
  background: transparent; color: var(--mute); cursor: pointer;
  transition: background .14s, color .14s;
}
.mj-x:hover { background: #F1F3F6; color: var(--ink); }
.mj-bd { padding: 20px 24px; overflow: auto; }
.mj-ft {
  padding: 16px 24px; border-top: 1px solid var(--line);
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
}

.mj-modal-enter-active, .mj-modal-leave-active { transition: opacity .18s ease; }
.mj-modal-enter-from, .mj-modal-leave-to { opacity: 0; }
.mj-modal-enter-active .mj-box { transition: transform .2s var(--ease-out), opacity .2s ease; }
.mj-modal-leave-active .mj-box { transition: transform .14s ease-in; }
.mj-modal-enter-from .mj-box { transform: translateY(-8px) scale(.985); opacity: 0; }
.mj-modal-leave-to .mj-box { transform: translateY(-4px) scale(.99); opacity: 0; }

@media (max-width: 560px) {
  .mj-mask { padding: 16px; align-items: flex-end; }
  .mj-box { width: 100% !important; max-height: 92vh; }
  .mj-hd { padding: 16px 18px 12px; }
  .mj-bd { padding: 16px 18px; }
  .mj-ft { padding: 14px 18px; }
  .mj-modal-enter-from .mj-box, .mj-modal-leave-to .mj-box { transform: translateY(14px); }
}
</style>