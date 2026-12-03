<script setup lang="ts">
defineProps<{ title: string }>()
</script>

<template>
  <header class="page-head">
    <div class="ph-main">
      <h1>{{ title }}</h1>
      <div v-if="$slots.meta" class="ph-meta"><slot name="meta" /></div>
    </div>
    <div v-if="$slots.actions" class="ph-actions"><slot name="actions" /></div>
  </header>
</template>

<style scoped>
.page-head {
  display: flex; align-items: flex-end; justify-content: space-between;
  gap: 20px; margin: 0 0 20px;
}
.ph-main { min-width: 0; }
.page-head h1 {
  margin: 0; color: var(--ink);
  font-size: 24px; line-height: 1.25; font-weight: 600; letter-spacing: -.02em;
}
.ph-meta { margin-top: 6px; font-size: 12.5px; color: var(--mute); line-height: 1.6; }
.ph-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; flex: none; }

@media (max-width: 720px) {
  .page-head { align-items: flex-start; flex-direction: column; gap: 12px; margin-bottom: 16px; }
  .page-head h1 { font-size: 21px; }
  .ph-actions { width: 100%; }
}
</style>