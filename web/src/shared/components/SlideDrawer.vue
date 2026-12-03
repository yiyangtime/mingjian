<script setup lang="ts">
import { ref, useId } from 'vue'
import { useDialogFocus } from '../composables/dialogFocus'

const props = defineProps<{ open: boolean; title?: string; subtitle?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const panel = ref<HTMLElement | null>(null)
const titleId = useId()
useDialogFocus(() => props.open, panel, () => emit('close'))
</script>

<template>
  <Teleport to="body">
    <div class="dw-ov" :class="{ on: open }" @click="emit('close')"></div>
    <aside
      ref="panel" class="dw" :class="{ on: open }"
      role="dialog" aria-modal="true" :aria-labelledby="titleId"
      :aria-hidden="!open" :inert="!open" tabindex="-1"
    >
      <div class="dw-head">
        <div class="dw-title">
          <h2 :id="titleId" class="t">{{ title }}</h2>
          <div v-if="subtitle" class="s">{{ subtitle }}</div>
        </div>
        <button class="dw-x" type="button" aria-label="关闭" @click="emit('close')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
            <path d="M18 6 6 18M6 6l12 12" />
          </svg>
        </button>
      </div>
      <div class="dw-body"><slot /></div>
      <div v-if="$slots.footer" class="dw-foot"><slot name="footer" /></div>
    </aside>
  </Teleport>
</template>

<style scoped>
.dw-ov {
  position: fixed; inset: 0; background: rgba(15, 23, 42, .42); backdrop-filter: blur(2px);
  opacity: 0; pointer-events: none; transition: opacity .2s ease; z-index: 60;
}
.dw-ov.on { opacity: 1; pointer-events: auto; }
.dw {
  position: fixed; top: 0; right: 0; height: 100%; width: 560px; max-width: 94vw;
  background: #fff; box-shadow: -24px 0 64px -24px rgba(15, 23, 42, .32);
  transform: translateX(102%); transition: transform .28s var(--ease-out);
  z-index: 61; display: flex; flex-direction: column; outline: none;
}
.dw.on { transform: none; }
.dw-head {
  padding: 20px 24px; border-bottom: 1px solid var(--line);
  display: flex; gap: 16px; align-items: flex-start;
}
.dw-title { flex: 1; min-width: 0; }
.dw-head .t { margin: 0; font-weight: 600; font-size: 16px; letter-spacing: -.01em; line-height: 1.4; }
.dw-head .s { font-size: 12px; color: var(--mute); margin-top: 4px; line-height: 1.6; }
.dw-x {
  margin-left: auto; width: 32px; height: 32px; flex: none;
  display: grid; place-items: center; background: transparent; border: 1px solid transparent;
  border-radius: var(--radius-sm); color: var(--mute); cursor: pointer;
  transition: background .14s, color .14s;
}
.dw-x:hover { background: #F1F3F6; color: var(--ink); }
.dw-body { flex: 1; overflow: auto; padding: 22px 24px; overscroll-behavior: contain; }
.dw-foot {
  padding: 16px 24px; border-top: 1px solid var(--line);
  display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
}

@media (max-width: 560px) {
  .dw { width: 100%; max-width: 100%; }
  .dw-head { padding: 16px 18px; }
  .dw-body { padding: 18px; }
  .dw-foot { padding: 14px 18px; }
}
</style>