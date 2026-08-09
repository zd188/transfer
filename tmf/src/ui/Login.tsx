import { useSignal } from '@preact/signals'
import { busy, login, loginError } from '../store/state'

export function Login() {
  const u = useSignal('')
  const p = useSignal('')
  const submitting = useSignal(false)

  const submit = async (e?: Event) => {
    e?.preventDefault()
    if (!u.value.trim() || !p.value) {
      loginError.value = '请输入用户名和密码'
      return
    }
    submitting.value = true
    try {
      await login(u.value, p.value)
    } catch {
      /* 错误信息已写入 loginError */
    } finally {
      submitting.value = false
      p.value = ''
    }
  }

  return (
    <div class="login">
      <form class="login-card" onSubmit={submit}>
        <h2>📋 TMF 文件管理系统</h2>
        <div class="sub">请使用 DocSys 账号登录</div>

        <div class="field">
          <label>用户名</label>
          <input
            type="text"
            autocomplete="username"
            value={u.value}
            onInput={(e) => (u.value = (e.currentTarget as HTMLInputElement).value)}
            autofocus
          />
        </div>
        <div class="field">
          <label>密码</label>
          <input
            type="password"
            autocomplete="current-password"
            value={p.value}
            onInput={(e) => (p.value = (e.currentTarget as HTMLInputElement).value)}
          />
        </div>

        <div class="login-err">{loginError.value}</div>

        <button class="btn primary" type="submit" style="width:100%" disabled={submitting.value}>
          {submitting.value ? <span class="spinner" /> : '🔗'} {busy.value || '登录并连接'}
        </button>
      </form>
    </div>
  )
}
