<script setup lang="ts">
import { ref } from 'vue'
import { toast } from '../../../shared/composables/toast'
import { DEFAULT_ACTOR, actorName, setActorName } from '../../../shared/composables/identity'

const actor = ref(actorName())

function saveActor(): void {
  const v = actor.value.trim() || DEFAULT_ACTOR
  actor.value = v
  if (v === actorName()) return
  setActorName(v)
  toast('操作人已保存：' + v)
}
</script>

<template>
  <section class="card who">
    <div class="who-l">
      <div class="who-k">操作人署名</div>
    </div>
    <input
      v-model="actor" class="who-i" type="text" maxlength="24"
      placeholder="姓名 / 部门"
      @keydown.enter="saveActor" @blur="saveActor"
    >
    <button class="btn btn-ghost btn-sm" @click="saveActor">保存署名</button>
  </section>
</template>

<style scoped>
.who { display: flex; align-items: center; gap: 14px; padding: 16px 20px; flex-wrap: wrap; }
.who-l { flex: 1; min-width: 220px; }
.who-k { font-size: 15px; font-weight: 600; letter-spacing: -.01em; }
.who-i { width: 280px; }
@media (max-width: 640px) {
  .who { padding: 14px 16px; }
  .who-i { width: 100%; }
}
</style>