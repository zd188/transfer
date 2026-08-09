/**
 * HTTP 底层：只负责「发请求 + 把 MxsDoc 的响应归一化成异常或数据」。
 * 不知道任何业务语义，也不知道 authCode 是什么。
 */

/** 同域部署（生产）与 Vite 代理（开发）都用相对路径 */
const BASE = '/DocSystem/'

export function apiUrl(path: string): string {
  return BASE + path.replace(/^\/+/, '')
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly path: string,
    /** 上游原始响应，排查时有用 */
    readonly raw?: unknown,
    readonly kind: 'auth' | 'network' | 'server' | 'parse' = 'server',
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export interface RawResponse {
  status?: string
  data?: unknown
  msgInfo?: string
  [k: string]: unknown
}

/** 上游用中文错误信息表达鉴权失效，没有稳定错误码，只能按关键词识别 */
const AUTH_HINTS = ['authcode', '认证', '登录', '登陆', '未授权', '无权限', 'not login', 'session']

export function looksLikeAuthFailure(raw: RawResponse): boolean {
  const msg = String(raw.msgInfo ?? '').toLowerCase()
  return AUTH_HINTS.some((h) => msg.includes(h))
}

async function parse(resp: Response, path: string): Promise<RawResponse> {
  const text = await resp.text()
  try {
    return JSON.parse(text) as RawResponse
  } catch {
    // 上游返回 HTML 通常意味着：被登录页拦截、或代理没配对
    const head = text.slice(0, 200).replace(/\s+/g, ' ')
    throw new ApiError(
      `服务器返回的不是 JSON（HTTP ${resp.status}）：${head}`,
      path,
      text,
      resp.status === 401 || resp.status === 403 ? 'auth' : 'parse',
    )
  }
}

async function send(path: string, init: RequestInit): Promise<RawResponse> {
  let resp: Response
  try {
    resp = await fetch(apiUrl(path), { credentials: 'include', ...init })
  } catch (e) {
    throw new ApiError(`网络请求失败：${(e as Error).message}`, path, e, 'network')
  }
  return parse(resp, path)
}

export type Params = Record<string, string | number | undefined | null>

function encodeForm(params: Params): string {
  const body = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') body.append(k, String(v))
  }
  return body.toString()
}

/** 发 form 请求，返回**原始**响应（不判断 status，交给上层决定是否重试） */
export function postFormRaw(path: string, params: Params): Promise<RawResponse> {
  return send(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: encodeForm(params),
  })
}

export function postMultipartRaw(path: string, form: FormData): Promise<RawResponse> {
  // 不要手动设 Content-Type，浏览器要自己加 boundary
  return send(path, { method: 'POST', body: form })
}

/** UTF-8 安全的 Base64（MxsDoc 的密码与路径参数要求） */
export function base64(str: string): string {
  return btoa(
    encodeURIComponent(str).replace(/%([0-9A-F]{2})/g, (_, p: string) => String.fromCharCode(parseInt(p, 16))),
  )
}
