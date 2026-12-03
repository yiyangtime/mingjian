<script setup lang="ts">
import { ref, useId } from 'vue'
import { confirmState, settleConfirm } from '../composables/confirm'
import { useDialogFocus } from '../composables/dialogFocus'

const box = ref<HTMLElement | null>(null)
const titleId = useId()
const msgId = useId()

useDialogFocus(() => confirmState.open, box, () => settleConfirm(false))
</script>

<template>
  <Teleport to="body">
    <div v-if="confirmState.open" class="cf-ov" @click.self="settleConfirm(false)">
      <div
        ref="box" class="cf" role="dialog" aria-modal="true"
        :aria-labelledby="titleId" :aria-describedby="confirmState.message ? msgId : undefined"
        tabindex="-1"
      >
        <div :id="titleId" class="cf-t">{{ confirmState.title }}</div>
        <div v-if="confirmState.message" :id="msgId" class="cf-m">{{ confirmState.message }}</div>
        <div class="cf-f">
          <button class="btn btn-ghost btn-sm" @click="settleConfirm(false)">{{ confirmState.cancelText }}</button>
          <button
            class="btn btn-sm" :class="confirmState.danger ? 'btn-danger' : 'btn-primary'"
            data-autofocus @click="settleConfirm(true)"
          >{{ confirmState.confirmText }}</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.cf-ov {
  position: fixed; inset: 0; background: rgba(15, 23, 42, .48); backdrop-filter: blur(3px);
  display: flex; align-items: center; justify-content: center; padding: 20px; z-index: 120;
}
.cf {
  width: 400px; max-width: 100%; background: #fff; border-radius: var(--radius-lg);
  border: 1px solid rgba(15, 23, 42, .06);
  box-shadow: var(--shadow-modal); padding: 24px; outline: none;
}
.cf-t { font-size: 16px; font-weight: 600; line-height: 1.5; letter-spacing: -.01em; }
.cf-m { margin-top: 8px; font-size: 13px; color: var(--sub); line-height: 1.75; white-space: pre-wrap; }
.cf-f { margin-top: 22px; display: flex; justify-content: flex-end; gap: 8px; }
.btn-danger { background: var(--err); border-color: var(--err); color: #fff; }
.btn-danger:hover:not(:disabled) { background: #961B12; border-color: #961B12; color: #fff; }
</style>