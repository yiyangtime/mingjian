<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import AppModal from './AppModal.vue'
import { api } from '../api'
import { session, setUser } from '../api/session'
import type { SessionUser } from '../api/session'
import { isAvatarSpec, renderAvatarSpec } from '../lib/avatar'
import type { AvatarSpec } from '../lib/avatar'
import { toast } from '../composables/toast'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'saved'): void
}>()

const user = computed(() => session.user.value)
const initial = computed(() => (user.value?.name || user.value?.username || '?').slice(0, 1).toUpperCase())
const hint = ref('')
const spec = ref<AvatarSpec | null>(null)
const generating = ref(false)
const saving = ref(false)
const error = ref('')
const needConfig = computed(() => error.value.includes('未配置模型'))

const preview = computed(() => {
  try {
    return spec.value ? renderAvatarSpec(spec.value) : ''
  } catch {
    return ''
  }
})

watch(() => props.open, (open) => {
  if (!open) return
  hint.value = ''
  spec.value = null
  error.value = ''
}, { immediate: true })

async function generate(): Promise<void> {
  if (generating.value) return
  generating.value = true
  error.value = ''
  try {
    const d = await api.post<{ spec: AvatarSpec }>('/api/auth/avatar/generate', { hint: hint.value })
    if (!isAvatarSpec(d.spec)) throw new Error('模型返回的头像方案不合法')
    spec.value = d.spec
  } catch (err) {
    error.value = (err as Error).message || '生成失败，请重试'
  } finally {
    generating.value = false
  }
}

async function save(): Promise<void> {
  if (!preview.value || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const d = await api.post<{ user: SessionUser }>('/api/auth/avatar', { avatar: preview.value })
    setUser(d.user)
    toast('头像已更新')
    emit('saved')
    emit('update:open', false)
  } catch (err) {
    error.value = '保存失败：' + (err as Error).message
  } finally {
    saving.value = false
  }
}

function close(): void {
  if (!saving.value) emit('update:open', false)
}
</script>

<template>
  <AppModal
    :open="open" title="AI 生成头像"
    width="440px" @close="close"
  >
    <div class="ag">
      <div class="ag-pv">
        <img v-if="preview || user?.avatar" :src="preview || user?.avatar" alt="">
        <span v-else>{{ initial }}</span>
      </div>
      <input
        v-model="hint" class="ag-in" type="text" maxlength="80"
        placeholder="风格偏好" aria-label="风格偏好"
      >
      <p v-if="error" class="ag-err" role="alert">
        {{ error }}
        <RouterLink v-if="needConfig" to="/access-center" @click="close">去接入中心配置</RouterLink>
      </p>
    </div>
    <template #footer>
      <button class="btn btn-primary" type="button" :disabled="generating" @click="generate">
        <span v-if="generating" class="spin"></span>{{ generating ? '生成中…' : (spec ? '换一张' : '生成') }}
      </button>
      <button class="btn btn-ghost" type="button" :disabled="!preview || saving" @click="save">
        {{ saving ? '保存中…' : '使用这张' }}
      </button>
      <button class="btn btn-ghost" type="button" :disabled="saving" @click="close">取消</button>
    </template>
  </AppModal>
</template>

<style scoped>
.ag { display: flex; flex-direction: column; gap: 14px; }
.ag-pv {
  width: 104px; height: 104px; border-radius: 50%; overflow: hidden;
  display: grid; place-items: center; flex: 0 0 auto; align-self: center;
  background: var(--accent-soft); color: var(--accent);
  border: 1px solid var(--line);
  font-size: 38px; font-weight: 600;
}
.ag-pv img { width: 100%; height: 100%; object-fit: cover; display: block; }
.ag-in { width: 100%; }
.ag-err {
  width: 100%; margin: 0; font-size: 12px; line-height: 1.65; color: var(--err);
  background: var(--err-soft); border-radius: var(--radius-sm); padding: 9px 11px;
}
.ag-err a { margin-left: 4px; color: var(--err); text-decoration: underline; }
</style>