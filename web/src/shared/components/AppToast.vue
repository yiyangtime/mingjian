<script setup lang="ts">
import { toastState } from '../composables/toast'
</script>

<template>
  <div class="toast" :class="{ on: toastState.on }" role="status" aria-live="polite" aria-atomic="true">
    {{ toastState.msg }}
  </div>
</template>

<style scoped>
.toast {
  position: fixed; left: 50%; bottom: 28px;
  transform: translateX(-50%) translateY(8px);
  background: #141B27; color: #F9FAFB;
  padding: 11px 18px; border-radius: var(--radius-sm); font-size: 13px;
  border: 1px solid rgba(255, 255, 255, .08);
  box-shadow: 0 16px 40px -12px rgba(16, 24, 40, .45);
  opacity: 0; pointer-events: none; transition: opacity .2s ease, transform .2s var(--ease-out); z-index: 130;
  max-width: min(560px, calc(100vw - 32px)); text-align: center; line-height: 1.6;
  white-space: pre-wrap; word-break: break-word;
}
.toast.on { opacity: 1; transform: translateX(-50%); }
</style>