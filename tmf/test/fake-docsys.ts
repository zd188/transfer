/**
 * 内存版假 MxsDoc，用于端到端测试。
 * 只实现应用真正调用的那几个 `.do` 接口，响应形状照抄真实服务器。
 */

export interface FakeItem {
  name: string
  type: 1 | 2
  size?: number
  docId?: number
  createBy?: string
  createTime?: number
}

export class FakeDocSys {
  /** 目录路径 → 条目 */
  dirs = new Map<string, FakeItem[]>()
  /** 文件全路径 → 文本内容 */
  files = new Map<string, string>()
  /** 记录所有上传，供断言 */
  uploads: { path: string; name: string; body: string }[] = []

  constructor() {
    const PROJ = 'TMF/测试项目-eTMF'
    const TRIAL = `${PROJ}/临床试验主文件夹（TMF Trial）`
    const SITE = `${PROJ}/临床试验中心特定文件夹（TMF Site）`

    this.dirs.set('', [{ name: 'TMF', type: 2 }])
    this.dirs.set('TMF', [{ name: '测试项目-eTMF', type: 2 }])
    this.dirs.set(PROJ, [
      { name: '临床试验主文件夹（TMF Trial）', type: 2 },
      { name: '临床试验中心特定文件夹（TMF Site）', type: 2 },
    ])
    this.dirs.set(TRIAL, [{ name: '01 试验方案', type: 2 }])
    this.dirs.set(`${TRIAL}/01 试验方案`, [
      {
        name: '试验方案_V2.0_20240315.pdf',
        type: 1,
        size: 20480,
        docId: 9001,
        createBy: '张三',
        createTime: Date.UTC(2024, 2, 20),
      },
    ])
    this.dirs.set(SITE, [{ name: 'TMF-site01-协和医院', type: 2 }])
    this.dirs.set(`${SITE}/TMF-site01-协和医院`, [{ name: '01 伦理文件', type: 2 }])
    this.dirs.set(`${SITE}/TMF-site01-协和医院/01 伦理文件`, [])
  }

  /** 挂到 globalThis.fetch 上 */
  handler = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : String(input)
    const ok = (data: unknown) => new Response(JSON.stringify({ status: 'ok', data }), { status: 200 })
    const fail = (msg: string) => new Response(JSON.stringify({ status: 'fail', msgInfo: msg }), { status: 200 })

    // 下载直链
    if (url.startsWith('/dl/')) {
      const key = decodeURIComponent(url.slice(4))
      const content = this.files.get(key)
      return content === undefined ? new Response('', { status: 404 }) : new Response(content, { status: 200 })
    }

    const body = init?.body
    const params = new Map<string, string>()
    let uploadText = ''
    if (body instanceof FormData) {
      for (const [k, v] of body.entries()) {
        if (typeof v === 'string') params.set(k, v)
        else uploadText = await (v as Blob).text()
      }
    } else if (typeof body === 'string') {
      for (const [k, v] of new URLSearchParams(body).entries()) params.set(k, v)
    }

    if (url.includes('getAuthCode.do')) {
      return params.get('userName') === 'cra01' ? ok({ authCode: 'AUTH-1' }) : fail('用户名或密码错误')
    }

    if (url.includes('getSubDocListRS.do')) {
      const path = params.get('path') ?? ''
      const items = this.dirs.get(path)
      return items ? ok(items) : fail('目录不存在')
    }

    if (url.includes('addDocRS.do')) {
      const parent = params.get('path')!
      const name = params.get('name')!
      const full = `${parent}/${name}`
      if (!this.dirs.has(full)) {
        this.dirs.set(full, [])
        this.dirs.set(parent, [...(this.dirs.get(parent) ?? []), { name, type: 2 }])
      }
      return ok({})
    }

    if (url.includes('uploadDocRS.do')) {
      const parent = params.get('path')!
      const name = params.get('name')!
      this.files.set(`${parent}/${name}`, uploadText)
      this.uploads.push({ path: parent, name, body: uploadText })
      const siblings = this.dirs.get(parent) ?? []
      if (!siblings.some((s) => s.name === name)) {
        this.dirs.set(parent, [...siblings, { name, type: 1, size: uploadText.length, docId: 1 }])
      }
      return ok({})
    }

    if (url.includes('getDocFileLinkRS.do')) {
      const key = `${params.get('path')}/${params.get('name')}`
      return this.files.has(key) ? ok({ link: `/dl/${encodeURIComponent(key)}` }) : fail('文件不存在')
    }

    if (url.includes('deleteDocRS.do')) {
      const parent = params.get('path')!
      const name = params.get('name')!
      this.files.delete(`${parent}/${name}`)
      this.dirs.set(parent, (this.dirs.get(parent) ?? []).filter((s) => s.name !== name))
      return ok({})
    }

    return fail(`未实现的接口：${url}`)
  }
}
