/**
 * 会话：登录、authCode 的持有与**自动续期**。
 *
 * 原系统的 ensureAuth 是 `if (authCode) return true` —— authCode 一旦拿到就永不刷新，
 * 过期之后所有请求持续失败，用户只能自己刷新页面。这里做成单飞（single-flight）续期：
 * 并发请求同时撞到失效时只发一次续期请求，其余等同一个 Promise。
 *
 * 密码只留在内存（不进 localStorage / sessionStorage），页面关闭即消失；
 * 留它是为了能静默续期 —— 否则长时间扫描扫到一半就断，用户体验更差。
 */

import { ApiError, base64, postFormRaw } from './http'

const AUTH_STORAGE_KEY = 'tmf.authCode'

class Session {
  user = ''
  authCode = ''
  /** 仅内存 */
  private pwd = ''
  private refreshing: Promise<void> | null = null

  restore(): void {
    try {
      const saved = sessionStorage.getItem(AUTH_STORAGE_KEY)
      if (saved) {
        const { user, authCode } = JSON.parse(saved) as { user: string; authCode: string }
        this.user = user ?? ''
        this.authCode = authCode ?? ''
      }
    } catch {
      /* sessionStorage 不可用时降级为「需要重新登录」 */
    }
  }

  private persist(): void {
    try {
      sessionStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ user: this.user, authCode: this.authCode }))
    } catch {
      /* 忽略 */
    }
  }

  get loggedIn(): boolean {
    return !!this.authCode
  }

  /** 能否静默续期（内存里还有密码） */
  get canRefresh(): boolean {
    return !!this.pwd
  }

  async login(user: string, pwd: string): Promise<void> {
    const code = await requestAuthCode(user, pwd)
    this.user = user
    this.pwd = pwd
    this.authCode = code
    this.persist()
  }

  async refresh(): Promise<void> {
    if (!this.canRefresh) {
      throw new ApiError('登录已过期，请重新登录', 'Bussiness/getAuthCode.do', undefined, 'auth')
    }
    // 单飞：并发调用共用同一次续期
    this.refreshing ??= (async () => {
      try {
        this.authCode = await requestAuthCode(this.user, this.pwd)
        this.persist()
      } finally {
        this.refreshing = null
      }
    })()
    return this.refreshing
  }

  logout(): void {
    this.user = ''
    this.pwd = ''
    this.authCode = ''
    try {
      sessionStorage.removeItem(AUTH_STORAGE_KEY)
    } catch {
      /* 忽略 */
    }
  }
}

async function requestAuthCode(user: string, pwd: string): Promise<string> {
  const path = 'Bussiness/getAuthCode.do'
  const raw = await postFormRaw(path, { userName: user, pwd: base64(pwd), type: 1 })
  const code = extractAuthCode(raw)
  if (!code) {
    throw new ApiError(String(raw.msgInfo || '用户名或密码错误'), path, raw, 'auth')
  }
  return code
}

/** authCode 在不同 MxsDoc 版本里的位置不一致，逐个形状尝试 */
function extractAuthCode(raw: Record<string, unknown>): string {
  const d = raw.data as Record<string, unknown> | string | undefined
  if (typeof d === 'string' && d) return d
  if (d && typeof d === 'object') {
    for (const k of ['authCode', 'authcode', 'code', 'token']) {
      const v = (d as Record<string, unknown>)[k]
      if (typeof v === 'string' && v) return v
    }
  }
  for (const k of ['authCode', 'authcode', 'token']) {
    const v = raw[k]
    if (typeof v === 'string' && v) return v
  }
  return ''
}

export const session = new Session()
