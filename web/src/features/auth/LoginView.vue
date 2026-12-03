<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../shared/api'
import { loadSession, session, setUser, type SessionUser } from '../../shared/api/session'

const route = useRoute()
const router = useRouter()

const username = ref('')
const password = ref('')
const busy = ref(false)
const err = ref('')

function target(): string {
  const next = String(route.query.next || '')
  // 只接受站内路径，避免被构造成跳去外站
  return next.startsWith('/') && !next.startsWith('//') ? next : '/'
}

async function submit(): Promise<void> {
  if (!username.value.trim() || !password.value) {
    err.value = '请输入用户名与口令'
    return
  }
  busy.value = true
  err.value = ''
  try {
    const d = await api.post<{ ok: boolean; user: SessionUser }>('/api/auth/login', {
      username: username.value.trim(),
      password: password.value,
    })
    setUser(d.user)
    router.replace(target())
  } catch (e) {
    err.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await loadSession()
  // 已登录（或后端关闭了鉴权）就不必停在登录页
  if (!session.enabled.value || session.user.value) router.replace(target())
})
</script>

<template>
  <div class="login">
    <div class="panel">
      <div class="brand">
        <div class="logo">鉴</div>
        <div>
          <div class="name">明鉴 <span class="en">MingJian</span></div>
        </div>
      </div>

      <form class="form" @submit.prevent="submit">
        <label class="field">
          <span>用户名</span>
          <input
            v-model="username" type="text" autocomplete="username"
            autofocus :disabled="busy"
          >
        </label>
        <label class="field">
          <span>口令</span>
          <input
            v-model="password" type="password" autocomplete="current-password"
            :disabled="busy"
          >
        </label>

        <div v-if="err" class="err" role="alert">{{ err }}</div>

        <button class="btn-login" type="submit" :disabled="busy">
          <span v-if="busy" class="spin"></span>{{ busy ? '登录中…' : '登录' }}
        </button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.login {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 32px 16px;
  background:
    radial-gradient(1000px 520px at 10% -12%, #EAF1FD 0%, transparent 60%),
    radial-gradient(860px 460px at 94% 6%, #EDF6F3 0%, transparent 55%),
    var(--bg);
}
.panel {
  width: min(408px, 100%);
  background: #fff;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  padding: 36px 36px 30px;
  box-shadow: 0 32px 80px -32px rgba(16, 24, 40, .32), 0 2px 6px rgba(16, 24, 40, .04);
}
.brand { display: flex; align-items: center; gap: 12px; }
.logo {
  width: 44px; height: 44px; border-radius: 12px;
  background: linear-gradient(145deg, #3A7DE4, var(--accent) 58%, #1655B4);
  color: #fff; display: grid; place-items: center; font-weight: 700; font-size: 19px;
  box-shadow: 0 6px 14px rgba(31, 102, 208, .24), inset 0 1px 0 rgba(255, 255, 255, .28);
}
.name { font-weight: 600; font-size: 17px; letter-spacing: .02em; }
.name .en {
  font-weight: 500; color: var(--mute); font-size: 10.5px; margin-left: 4px;
  letter-spacing: .08em; text-transform: uppercase;
}
.form { margin-top: 28px; display: flex; flex-direction: column; gap: 18px; }
.field { display: flex; flex-direction: column; gap: 7px; }
.field span { font-size: 12.5px; color: var(--sub); font-weight: 500; }
.field input {
  width: 100%; height: 44px; padding: 0 13px; border-radius: var(--radius-sm);
  border: 1px solid var(--line-strong); background: #fff; font-size: 14px;
  transition: border-color .14s, box-shadow .14s, background .14s;
}
.field input:focus {
  outline: none; border-color: var(--accent);
  box-shadow: var(--focus-ring); background: #fff;
}
.err {
  margin-top: -4px; font-size: 12.5px; line-height: 1.6; color: var(--err);
  background: var(--err-soft); border: 1px solid #F3C2C2; border-radius: var(--radius-sm);
  padding: 9px 11px; word-break: break-word;
}
.btn-login {
  height: 44px; border: 1px solid var(--accent); border-radius: var(--radius-sm); cursor: pointer;
  background: var(--accent);
  color: #fff; font-size: 14px; font-weight: 600; letter-spacing: 0;
  display: inline-flex; align-items: center; justify-content: center; gap: 8px;
  box-shadow: 0 8px 18px -12px rgba(31, 102, 208, .7), inset 0 1px 0 rgba(255, 255, 255, .12);
  transition: background .14s, border-color .14s, transform .14s, box-shadow .14s;
}
.btn-login:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); }
.btn-login:active:not(:disabled) { transform: translateY(1px); }
.btn-login:disabled { opacity: .6; cursor: default; }
.btn-login .spin { margin-right: 0; }
</style>