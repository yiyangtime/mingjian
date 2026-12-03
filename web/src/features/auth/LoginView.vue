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
          <div class="sub">产业情报工作台</div>
        </div>
      </div>

      <form class="form" @submit.prevent="submit">
        <label class="field">
          <span>用户名</span>
          <input
            v-model="username" type="text" autocomplete="username"
            placeholder="请输入用户名" autofocus :disabled="busy"
          >
        </label>
        <label class="field">
          <span>口令</span>
          <input
            v-model="password" type="password" autocomplete="current-password"
            placeholder="请输入口令" :disabled="busy"
          >
        </label>

        <div v-if="err" class="err">{{ err }}</div>

        <button class="btn-login" type="submit" :disabled="busy">
          <span v-if="busy" class="spin"></span>{{ busy ? '登录中…' : '登 录' }}
        </button>
      </form>

      <div class="hint">
        首次部署使用管理员账号登录；初始口令由 <code>MINGJIAN_ADMIN_PASSWORD</code>
        指定，未指定时见服务启动日志。登录后可在「接入中心」管理用户与角色。
      </div>
    </div>
    <div class="foot">数据来自公开渠道，结论均可回溯 · 明鉴</div>
  </div>
</template>

<style scoped>
.login {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 32px 16px 64px;
  background:
    radial-gradient(1100px 520px at 12% -10%, #E8F0FE 0%, transparent 60%),
    radial-gradient(900px 460px at 92% 8%, #EDF6F3 0%, transparent 55%),
    #F5F7FB;
}
.panel {
  width: min(400px, 100%);
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 18px;
  padding: 32px 32px 26px;
  box-shadow: 0 24px 60px -28px rgba(16, 24, 40, .28), 0 2px 6px rgba(16, 24, 40, .04);
}
.brand { display: flex; align-items: center; gap: 12px; }
.logo {
  width: 42px; height: 42px; border-radius: 12px;
  background: linear-gradient(145deg, #3A7DE4, var(--accent) 58%, #1655B4);
  color: #fff; display: grid; place-items: center; font-weight: 700; font-size: 19px;
  box-shadow: 0 6px 14px rgba(31, 102, 208, .28), inset 0 1px 0 rgba(255, 255, 255, .28);
}
.name { font-weight: 650; font-size: 17px; letter-spacing: .02em; }
.name .en {
  font-weight: 500; color: var(--mute); font-size: 10px; margin-left: 4px;
  letter-spacing: .10em; text-transform: uppercase;
}
.sub { margin-top: 3px; font-size: 12px; color: var(--mute); }
.form { margin-top: 26px; display: flex; flex-direction: column; gap: 16px; }
.field { display: flex; flex-direction: column; gap: 7px; }
.field span { font-size: 12.5px; color: var(--sub); font-weight: 500; }
.field input {
  width: 100%; height: 42px; padding: 0 13px; border-radius: 9px;
  border: 1px solid var(--line-strong); background: #FCFDFE; font-size: 14px;
  transition: border-color .14s, box-shadow .14s;
}
.field input:focus {
  outline: none; border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(26, 109, 213, .12); background: #fff;
}
.err {
  margin-top: -4px; font-size: 12px; line-height: 1.6; color: var(--err);
  background: var(--err-soft); border-radius: 8px; padding: 9px 11px; word-break: break-all;
}
.btn-login {
  height: 44px; border: none; border-radius: 10px; cursor: pointer;
  background: linear-gradient(135deg, #2F6FD6, var(--accent));
  color: #fff; font-size: 14.5px; font-weight: 600; letter-spacing: .18em;
  display: inline-flex; align-items: center; justify-content: center; gap: 8px;
  box-shadow: 0 10px 22px -12px rgba(26, 109, 213, .7);
  transition: filter .14s, transform .14s;
}
.btn-login:hover:not(:disabled) { filter: brightness(1.05); }
.btn-login:active:not(:disabled) { transform: translateY(1px); }
.btn-login:disabled { opacity: .68; cursor: default; }
.spin {
  width: 14px; height: 14px; border-radius: 50%;
  border: 2px solid rgba(255, 255, 255, .5); border-top-color: #fff;
  animation: spin .8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
.hint {
  margin-top: 22px; padding-top: 16px; border-top: 1px dashed var(--line);
  font-size: 11.5px; line-height: 1.8; color: var(--mute);
}
.hint code { font-family: var(--mono); font-size: 11px; color: var(--sub); }
.foot { margin-top: 20px; font-size: 11.5px; color: var(--mute); letter-spacing: .04em; }
</style>