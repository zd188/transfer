/** 统计聚合。纯函数：输入目录树 + 元数据，输出计数。可单测。 */

import { getReview, placeholderStats, type MetaState } from './events'
import { parseSiteName, siteDisplayName } from './filename'
import type { SiteStats, Stats, StatusFilter, TreeIndex } from './types'
import { ZERO_STATS } from './types'

export function addStats(a: Stats, b: Stats): Stats {
  return {
    total: a.total + b.total,
    approved: a.approved + b.approved,
    pending: a.pending + b.pending,
    rejected: a.rejected + b.rejected,
    missing: a.missing + b.missing,
    annotated: a.annotated + b.annotated,
  }
}

/** 某一层目录自身的统计（不含子目录） */
export function statsOfDir(tree: TreeIndex, meta: MetaState, dirPath: string): Stats {
  const node = tree.get(dirPath)
  const s: Stats = { ...ZERO_STATS }
  if (node) {
    for (const f of node.files) {
      s.total++
      const r = getReview(meta, dirPath, f.name)
      if (r.status === 'approved') s.approved++
      else if (r.status === 'rejected') s.rejected++
      else s.pending++
    }
  }
  const ph = placeholderStats(meta, dirPath)
  s.missing += ph.missing
  s.annotated += ph.annotated
  return s
}

/**
 * 子树聚合统计。
 *
 * 直接遍历扁平索引（而不是递归下钻），所以复杂度是 O(已加载目录数)，
 * 且不会因为树很深而爆栈。未加载的目录自然不计入 —— 调用方应先 crawl。
 */
export function collectStats(
  tree: TreeIndex,
  meta: MetaState,
  rootPath: string,
  /** 返回 true 的目录不计入统计（用于「目录激活」：未激活 = 本项目不适用） */
  exclude?: (path: string) => boolean,
): Stats {
  const prefix = rootPath ? rootPath + '/' : ''
  let acc: Stats = { ...ZERO_STATS }
  for (const path of tree.keys()) {
    if (rootPath && path !== rootPath && !path.startsWith(prefix)) continue
    if (exclude?.(path)) continue
    acc = addStats(acc, statsOfDir(tree, meta, path))
  }
  // 占位符可能挂在尚未加载进 tree 的目录上，补齐这部分
  for (const path of meta.placeholders.keys()) {
    if (tree.has(path)) continue
    if (rootPath && path !== rootPath && !path.startsWith(prefix)) continue
    if (exclude?.(path)) continue
    const ph = placeholderStats(meta, path)
    acc.missing += ph.missing
    acc.annotated += ph.annotated
  }
  return acc
}

/** 按中心汇总。siteRoot 是 Site 根目录相对路径。 */
export function collectSiteStats(
  tree: TreeIndex,
  meta: MetaState,
  siteRoot: string,
  exclude?: (path: string) => boolean,
): SiteStats[] {
  const root = tree.get(siteRoot)
  if (!root) return []
  return root.dirs.map((name) => ({
    name,
    displayName: siteDisplayName(name),
    centerId: parseSiteName(name).centerId,
    stats: collectStats(tree, meta, siteRoot + '/' + name, exclude),
  }))
}

export interface Rates {
  /** 归档率 = 已归档 / 应有文件数 */
  archived: number
  /** 完整率 = 已有文件 / (已有文件 + 缺失占位符) */
  complete: number
  /** 应有文件数 = 实际文件 + 缺失占位符 */
  expected: number
}

export function computeRates(s: Stats): Rates {
  const expected = s.total + s.missing
  return {
    expected,
    archived: expected ? s.approved / expected : 0,
    complete: expected ? s.total / expected : 0,
  }
}

export function pct(n: number): string {
  return (n * 100).toFixed(1) + '%'
}

/** 文件行是否命中当前筛选。占位符行传 isPlaceholder=true。 */
export function matchesFilter(
  filter: StatusFilter,
  opts: { isPlaceholder: boolean; status?: Stats extends never ? never : string; hasNote?: boolean },
): boolean {
  if (filter === 'all') return true
  if (opts.isPlaceholder) {
    if (filter === 'missing') return !opts.hasNote
    if (filter === 'annotated') return !!opts.hasNote
    return false
  }
  if (filter === 'missing' || filter === 'annotated') return false
  return opts.status === filter
}
