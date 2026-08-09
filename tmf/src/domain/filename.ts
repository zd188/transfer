/**
 * 文件名 / 目录名解析。
 *
 * 这一组是整个系统最容易「悄悄算错」的地方：解析错了看板数字就是错的，
 * 但没有任何报错。所以全部做成纯函数，并在 test/filename.test.ts 里用真实文件名覆盖。
 */

/** 从文件名提取版本号：`XXX_V2.1_20240101.pdf` → `V2.1`；取不到返回 '' */
export function extractVersion(name: string): string {
  if (!name) return ''
  // 不能用 \b：下划线算单词字符，`知情同意书_V2.1.pdf` 里 `_V` 之间没有边界。
  // 显式要求 V 前面不是字母或数字，既能吃到 `_V2.1`，又不会把 `REV2` 当版本号。
  const m = name.match(/(?:^|[^A-Za-z0-9])[Vv]\s?(\d+(?:\.\d+)*)/)
  return m ? 'V' + m[1] : ''
}

/**
 * 从文件名提取 8 位日期，返回 `YYYY-MM-DD`。
 * 文件名里常同时出现多个 8 位数字（如版本日期 + 签署日期），取**最早**的一个，
 * 与原系统行为一致。范围限定 2000–2099 以避开电话号码/编号误判。
 */
export function extractFileDate(name: string): string {
  if (!name) return ''
  const found = name.match(/\d{8}/g)
  if (!found) return ''
  const valid: string[] = []
  for (const n of new Set(found)) {
    const y = +n.slice(0, 4)
    const m = +n.slice(4, 6)
    const d = +n.slice(6, 8)
    if (y >= 2000 && y <= 2099 && m >= 1 && m <= 12 && d >= 1 && d <= 31) valid.push(n)
  }
  if (!valid.length) return ''
  valid.sort()
  const n = valid[0]!
  return `${n.slice(0, 4)}-${n.slice(4, 6)}-${n.slice(6, 8)}`
}

/** 自然排序：中文按拼音，数字按数值（site2 排在 site10 前面） */
export function naturalSort(a: string, b: string): number {
  return a.localeCompare(b, 'zh-CN', { numeric: true, sensitivity: 'base' })
}

export function pathBasename(p: string): string {
  const i = p.lastIndexOf('/')
  return i === -1 ? p : p.slice(i + 1)
}

export function pathJoin(...parts: (string | undefined | null)[]): string {
  return parts
    .filter((p): p is string => !!p)
    .join('/')
    .replace(/\/{2,}/g, '/')
}

export interface ParsedSite {
  centerId: string
  centerName: string
}

/** `TMF-site01-XX医院（一期）` → `{ centerId:'site01', centerName:'XX医院' }` */
export function parseSiteName(fullName: string): ParsedSite {
  const i1 = fullName.indexOf('-')
  if (i1 < 0) return { centerId: fullName, centerName: fullName }
  const rest = fullName.slice(i1 + 1)
  const i2 = rest.indexOf('-')
  if (i2 < 0) return { centerId: rest, centerName: rest }
  const centerName = rest
    .slice(i2 + 1)
    .replace(/[（(][^）)]*[）)]\s*$/, '')
    .trim()
  return { centerId: rest.slice(0, i2), centerName }
}

/** 中心的展示名：优先括号内内容，其次去掉 `TMF-siteNN-` 前缀 */
export function siteDisplayName(fullName: string): string {
  const paren = fullName.match(/[（(]([^）)]+)[）)]/)
  if (paren?.[1]) return paren[1]
  const stripped = fullName.replace(/^TMF[-_]?site\d+[-_]?/i, '')
  return stripped && stripped !== fullName ? stripped : fullName
}

/**
 * 在候选目录名里模糊定位目标目录。
 *
 * 现实是每个项目的目录命名都不完全一致（全角/半角括号、多余空格、中英混排），
 * 所以按「精确 → 包含 → 反向包含 → 归一化」四级降级匹配。
 * 匹配不到返回 null —— 调用方应当让用户手选，而不是直接报错中断。
 */
export function fuzzyFindDir(candidates: readonly string[], keywords: readonly string[]): string | null {
  const norm = (s: string) => s.replace(/[()（）\s_-]/g, '').toLowerCase()

  for (const kw of keywords) {
    const hit = candidates.find((c) => c.trim() === kw.trim())
    if (hit) return hit
  }
  for (const kw of keywords) {
    const hit = candidates.find((c) => c.includes(kw.trim()))
    if (hit) return hit
  }
  for (const kw of keywords) {
    const hit = candidates.find((c) => kw.trim().includes(c))
    if (hit) return hit
  }
  for (const kw of keywords) {
    const k = norm(kw)
    if (!k) continue
    const hit = candidates.find((c) => {
      const cn = norm(c)
      return cn === k || cn.includes(k) || k.includes(cn)
    })
    if (hit) return hit
  }
  return null
}

/** 项目文件夹名 → 代号：`ABC-123项目-eTMF` → `ABC-123` */
export function projectCodeOf(folderName: string): string {
  const i = folderName.indexOf('项目')
  return (i > 0 ? folderName.slice(0, i) : folderName).trim()
}

export function formatSize(bytes: number | undefined): string {
  if (!bytes || bytes < 0) return '-'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = bytes
  let u = 0
  while (v >= 1024 && u < units.length - 1) {
    v /= 1024
    u++
  }
  return `${v.toFixed(u === 0 ? 0 : 1)} ${units[u]}`
}

/** 时间戳 → `YYYY-MM-DD`；0 / 空返回 '' */
export function formatDate(ts: number | undefined): string {
  if (!ts) return ''
  const d = new Date(ts < 1e12 ? ts * 1000 : ts) // 兼容秒级时间戳
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

export function formatDateTime(ts: number | undefined): string {
  if (!ts) return ''
  const d = new Date(ts < 1e12 ? ts * 1000 : ts)
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${formatDate(ts)} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** `YYYY-MM` 月份键 */
export function monthKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

export function isLastDayOfMonth(d: Date): boolean {
  const next = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1)
  return next.getMonth() !== d.getMonth()
}
