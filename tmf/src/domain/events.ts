/**
 * 事件溯源。
 *
 * 为什么不直接存「当前状态」：
 *  1. TMF 是受监管文档体系，审核动作必须可追溯 —— 谁、什么时候、把什么改成了什么。
 *     只存当前状态就永远补不出审计轨迹。
 *  2. 多人并发写同一份元数据时，append-only 的事件流可以「按用户分片 + 读时合并」，
 *     物理上不可能互相覆盖（见 store/meta-store.ts）。合并两份状态快照则必然丢数据。
 *
 * 落盘格式是 JSONL：一行一个 Envelope，天然 append-only，损坏一行不影响其余行。
 */

import type { Perm, Placeholder, Review, ReviewStatus, Role, Snapshot, Stats } from './types'
import { EMPTY_REVIEW } from './types'

export type EventKind =
  | 'review.set'
  | 'file.note'
  | 'ph.add'
  | 'ph.del'
  | 'ph.note'
  | 'siteDirs.set'
  | 'roles.set'
  | 'reviewers.set'
  | 'snapshot.add'

export interface EventPayloads {
  /** 审核信息局部更新：只覆盖显式给出的字段，避免改审核人时清掉状态 */
  'review.set': { p: string; f: string; status?: ReviewStatus; reviewer?: string; reason?: string }
  'file.note': { p: string; f: string; text: string }
  'ph.add': { p: string; id: string; name: string }
  'ph.del': { p: string; id: string }
  'ph.note': { p: string; id: string; text: string }
  /** 目录激活整集快照（集合语义，增量表达没有意义） */
  'siteDirs.set': { names: string[] }
  'roles.set': { roles: Role[] }
  'reviewers.set': { list: string[] }
  'snapshot.add': { snapshot: Snapshot }
}

export interface Envelope<K extends EventKind = EventKind> {
  /** `账号#序号`：全局唯一，且同一作者内单调递增 —— 同毫秒事件靠它稳定排序 */
  id: string
  ts: number
  /** 操作人账号 */
  by: string
  k: K
  d: EventPayloads[K]
}

export type AnyEvent = { [K in EventKind]: Envelope<K> }[EventKind]

/** 文件唯一键。用 \u0000 分隔，避免与路径/文件名里的任何合法字符冲突。 */
export function fileKey(dirPath: string, fileName: string): string {
  return dirPath + '\u0000' + fileName
}

export function splitFileKey(key: string): { p: string; f: string } {
  const i = key.indexOf('\u0000')
  return i < 0 ? { p: key, f: '' } : { p: key.slice(0, i), f: key.slice(i + 1) }
}

/** 折叠后的当前状态。UI 只读这个结构。 */
export interface MetaState {
  reviews: Map<string, Review>
  notes: Map<string, string>
  /** 目录路径 → 该目录下的占位符列表（保持添加顺序） */
  placeholders: Map<string, Placeholder[]>
  /** 已激活的 Site 子目录名集合；null = 从未配置过 = 全部激活 */
  activeSiteDirs: Set<string> | null
  roles: Role[]
  /** @deprecated 审核人已统一由角色表推导，这里只为让历史事件仍能正常解析而保留 */
  reviewers: string[]
  /** 按 month 去重，最新的一次写入生效；按月份升序 */
  snapshots: Snapshot[]
}

export function emptyMeta(): MetaState {
  return {
    reviews: new Map(),
    notes: new Map(),
    placeholders: new Map(),
    activeSiteDirs: null,
    roles: [],
    reviewers: [],
    snapshots: [],
  }
}

/**
 * 折叠事件流为当前状态。
 *
 * 排序规则：先按 ts，再按 id。必须是**全序**且与输入顺序无关 —— 不同用户的分片
 * 到达顺序是任意的，只有全序才能保证所有人看到完全一致的结果。
 */
export function fold(events: readonly AnyEvent[]): MetaState {
  const st = emptyMeta()
  const sorted = [...events].sort((a, b) => a.ts - b.ts || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
  const snapshotByMonth = new Map<string, Snapshot>()

  for (const ev of sorted) {
    switch (ev.k) {
      case 'review.set': {
        const d = ev.d as EventPayloads['review.set']
        const key = fileKey(d.p, d.f)
        const prev = st.reviews.get(key) ?? EMPTY_REVIEW
        const next: Review = { ...prev }
        if (d.reviewer !== undefined) next.reviewer = d.reviewer
        if (d.reason !== undefined) next.reason = d.reason
        if (d.status !== undefined && d.status !== prev.status) {
          next.status = d.status
          // 审核时间/审核人只在状态真正变化时刷新，改备注不应改审核日期
          next.reviewedAt = ev.ts
          next.reviewedBy = ev.by
        }
        st.reviews.set(key, next)
        break
      }
      case 'file.note': {
        const d = ev.d as EventPayloads['file.note']
        const key = fileKey(d.p, d.f)
        if (d.text) st.notes.set(key, d.text)
        else st.notes.delete(key)
        break
      }
      case 'ph.add': {
        const d = ev.d as EventPayloads['ph.add']
        const list = st.placeholders.get(d.p) ?? []
        if (!list.some((x) => x.id === d.id)) {
          list.push({ id: d.id, name: d.name, note: '' })
          st.placeholders.set(d.p, list)
        }
        break
      }
      case 'ph.del': {
        const d = ev.d as EventPayloads['ph.del']
        const list = st.placeholders.get(d.p)
        if (list) st.placeholders.set(d.p, list.filter((x) => x.id !== d.id))
        break
      }
      case 'ph.note': {
        const d = ev.d as EventPayloads['ph.note']
        const list = st.placeholders.get(d.p)
        const hit = list?.find((x) => x.id === d.id)
        // 占位符注释挂在 id 上而不是名字上：改名不会丢注释
        if (hit) hit.note = d.text
        break
      }
      case 'siteDirs.set': {
        st.activeSiteDirs = new Set((ev.d as EventPayloads['siteDirs.set']).names)
        break
      }
      case 'roles.set': {
        st.roles = (ev.d as EventPayloads['roles.set']).roles.map(normalizeRole)
        break
      }
      case 'reviewers.set': {
        st.reviewers = [...(ev.d as EventPayloads['reviewers.set']).list]
        break
      }
      case 'snapshot.add': {
        const s = (ev.d as EventPayloads['snapshot.add']).snapshot
        snapshotByMonth.set(s.month, s)
        break
      }
    }
  }

  st.snapshots = [...snapshotByMonth.values()].sort((a, b) => (a.month < b.month ? -1 : 1))
  return st
}

const VALID_PERMS: readonly Perm[] = ['view', 'upload', 'review', 'admin']

function normalizeRole(r: Role): Role {
  return {
    account: (r.account ?? '').trim(),
    name: (r.name ?? '').trim(),
    centerId: (r.centerId ?? '').trim(),
    role: (r.role ?? '').trim(),
    perms: Array.isArray(r.perms) ? r.perms.filter((p): p is Perm => VALID_PERMS.includes(p)) : ['view'],
  }
}

// ---------------------------------------------------------------------------
// JSONL 编解码
// ---------------------------------------------------------------------------

export function encodeJsonl(events: readonly AnyEvent[]): string {
  return events.map((e) => JSON.stringify(e)).join('\n') + (events.length ? '\n' : '')
}

/**
 * 解析 JSONL。**单行损坏不影响其余行** —— 这是选 JSONL 而不是单个 JSON 数组的主要原因：
 * 上传被截断时，最坏情况只丢最后一条事件，而不是整份元数据。
 */
export function decodeJsonl(text: string): { events: AnyEvent[]; broken: number } {
  const events: AnyEvent[] = []
  let broken = 0
  for (const line of text.split('\n')) {
    const s = line.trim()
    if (!s) continue
    try {
      const o = JSON.parse(s)
      if (o && typeof o.id === 'string' && typeof o.ts === 'number' && typeof o.k === 'string') {
        events.push(o as AnyEvent)
      } else {
        broken++
      }
    } catch {
      broken++
    }
  }
  return { events, broken }
}

// ---------------------------------------------------------------------------
// 查询辅助
// ---------------------------------------------------------------------------

export function getReview(meta: MetaState, dirPath: string, fileName: string): Review {
  return meta.reviews.get(fileKey(dirPath, fileName)) ?? EMPTY_REVIEW
}

export function getNote(meta: MetaState, dirPath: string, fileName: string): string {
  return meta.notes.get(fileKey(dirPath, fileName)) ?? ''
}

export function getPlaceholders(meta: MetaState, dirPath: string): Placeholder[] {
  return meta.placeholders.get(dirPath) ?? []
}

/** 某目录下占位符的缺失/已注释计数 */
export function placeholderStats(meta: MetaState, dirPath: string): Pick<Stats, 'missing' | 'annotated'> {
  let missing = 0
  let annotated = 0
  for (const p of getPlaceholders(meta, dirPath)) {
    if (p.note.trim()) annotated++
    else missing++
  }
  return { missing, annotated }
}
