/**
 * 元数据存储：审核状态、备注、占位符、角色、目录激活、月度快照。
 *
 * ── 为什么要重做 ─────────────────────────────────────────────
 * 原系统把这些全放在 localStorage，且键里带用户名。后果是：
 * CRA 在自己电脑上点了「已归档」，PM 打开看到的还是「待审核」——
 * 审核流实际上是单机单人的，看板上的归档率是某一个人的归档率。
 *
 * ── 这里的做法 ───────────────────────────────────────────────
 * 元数据写回 MxsDoc 自身：`<项目根>/.tmf-meta/<账号>.jsonl`
 *
 *   · 每个用户**只写自己那一个分片**，所以并发写在物理上不可能互相覆盖
 *     （这是选择「分片 + 读时合并」而不是「单文件 + 乐观锁」的全部理由：
 *      乐观锁在这种上游上必然出现 ABA 与丢写，而分片根本不会产生冲突）；
 *   · 读取时把所有分片合并、按事件全序折叠，所有人看到完全一致的结果；
 *   · 文件是 append-only 的事件流，天然带审计轨迹。
 *
 * ── 边界 ─────────────────────────────────────────────────────
 * 客户端仍然能伪造 `by` 字段。要做到真正合规的不可抵赖，必须由服务端签发，
 * 见 ApiMetaStore 的位置（本文件末尾说明）。
 */

import { createFolder, listDir, readTextFile, writeTextFile } from '../api/docsys'
import {
  decodeJsonl,
  emptyMeta,
  encodeJsonl,
  fold,
  type AnyEvent,
  type EventKind,
  type EventPayloads,
  type MetaState,
} from '../domain/events'

export const META_DIR = '.tmf-meta'

export type SyncStatus = 'idle' | 'loading' | 'saving' | 'error' | 'local-only'

export interface SyncState {
  status: SyncStatus
  /** 待写入的事件数 */
  pending: number
  message: string
  lastSyncedAt: number
}

/** 调用方只需要提供事件类型和载荷，id/ts/by 由存储层补齐 */
export type EventInput = { [K in EventKind]: { k: K; d: EventPayloads[K] } }[EventKind]

type Listener = () => void

/** 账号可能含有不适合做文件名的字符 */
function shardName(actor: string): string {
  const safe = actor.replace(/[^\w.\-一-龥]/g, '_') || 'anon'
  return `${safe}.jsonl`
}

export abstract class MetaStore {
  meta: MetaState = emptyMeta()
  sync: SyncState = { status: 'idle', pending: 0, message: '', lastSyncedAt: 0 }

  protected all: AnyEvent[] = []
  protected mine: AnyEvent[] = []
  protected seq = 0
  /**
   * 实例令牌。同一个账号可能同时开着两个标签页，两边的序号都从 0 起算，
   * 只用 `账号#序号` 会撞 id，合并时互相吞掉对方的事件（有测试守住这一点）。
   */
  private readonly token = Math.random().toString(36).slice(2, 8)
  private listeners = new Set<Listener>()
  private flushTimer: ReturnType<typeof setTimeout> | null = null
  private flushing: Promise<void> | null = null

  constructor(readonly actor: string) {}

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }

  protected notify(): void {
    for (const fn of this.listeners) fn()
  }

  protected setSync(patch: Partial<SyncState>): void {
    this.sync = { ...this.sync, ...patch }
    this.notify()
  }

  /** 载入全部分片并折叠 */
  async load(): Promise<void> {
    this.setSync({ status: 'loading', message: '正在载入协作数据…' })
    try {
      const { all, mine, maxSeq } = await this.readAll()
      this.all = all
      this.mine = mine
      this.seq = maxSeq
      this.meta = fold(this.all)
      this.setSync({ status: 'idle', message: '', pending: 0, lastSyncedAt: Date.now() })
    } catch (e) {
      this.setSync({ status: 'error', message: `载入协作数据失败：${(e as Error).message}` })
      throw e
    }
  }

  /** 提交事件：立即生效（乐观更新），随后异步落盘 */
  emit(...inputs: EventInput[]): void {
    if (!inputs.length) return
    const now = Date.now()
    for (const input of inputs) {
      const ev = {
        id: `${this.actor}#${this.token}#${String(++this.seq).padStart(9, '0')}`,
        ts: now,
        by: this.actor,
        k: input.k,
        d: input.d,
      } as AnyEvent
      this.all.push(ev)
      this.mine.push(ev)
    }
    this.meta = fold(this.all)
    this.setSync({ pending: this.sync.pending + inputs.length })
    this.scheduleFlush()
  }

  private scheduleFlush(): void {
    if (this.flushTimer) clearTimeout(this.flushTimer)
    // 合并连击（连续勾选一批文件）为一次上传
    this.flushTimer = setTimeout(() => void this.flush(), 800)
  }

  /** 立即落盘。并发调用共用同一次写入。 */
  async flush(): Promise<void> {
    if (this.flushTimer) {
      clearTimeout(this.flushTimer)
      this.flushTimer = null
    }
    if (!this.sync.pending && this.sync.status !== 'error') return
    if (this.flushing) return this.flushing

    this.flushing = (async () => {
      const target = this.sync.pending
      this.setSync({ status: 'saving', message: '正在保存…' })
      try {
        await this.writeMine()
        this.setSync({
          status: 'idle',
          message: '',
          pending: Math.max(0, this.sync.pending - target),
          lastSyncedAt: Date.now(),
        })
      } catch (e) {
        // 保留 pending，下次 emit 或手动重试时会再试；绝不静默丢事件
        this.setSync({ status: 'error', message: `保存失败：${(e as Error).message}（数据仍在本地，可重试）` })
      } finally {
        this.flushing = null
      }
    })()
    return this.flushing
  }

  /** 拉取他人的最新改动并合并（轮询/手动刷新） */
  async refresh(): Promise<void> {
    if (this.sync.pending) await this.flush()
    const { all, mine, maxSeq } = await this.readAll()
    this.all = all
    this.mine = mine
    this.seq = Math.max(this.seq, maxSeq)
    this.meta = fold(this.all)
    this.setSync({ lastSyncedAt: Date.now() })
  }

  hasUnsaved(): boolean {
    return this.sync.pending > 0
  }

  protected abstract readAll(): Promise<{ all: AnyEvent[]; mine: AnyEvent[]; maxSeq: number }>
  protected abstract writeMine(): Promise<void>

  protected seqOf(events: readonly AnyEvent[]): number {
    let max = 0
    for (const e of events) {
      const n = Number(e.id.slice(e.id.lastIndexOf('#') + 1))
      if (Number.isFinite(n) && n > max) max = n
    }
    return max
  }
}

// ---------------------------------------------------------------------------
// 生产实现：元数据存进 MxsDoc 自身
// ---------------------------------------------------------------------------

export class DocSysMetaStore extends MetaStore {
  private metaPath: string

  constructor(actor: string, projectFullPath: string) {
    super(actor)
    this.metaPath = `${projectFullPath}/${META_DIR}`
  }

  protected async readAll(): Promise<{ all: AnyEvent[]; mine: AnyEvent[]; maxSeq: number }> {
    // 首次使用时目录还不存在；createFolder 是幂等的
    await createFolder(this.metaPath.slice(0, this.metaPath.lastIndexOf('/')), META_DIR)

    const items = await listDir(this.metaPath)
    const shards = items.filter((i) => i.type === 1 && i.name.endsWith('.jsonl'))
    const myShard = shardName(this.actor)

    // 限流在 readTextFile 内部的闸门里，这里不能再包一层（会死锁）
    const texts = await Promise.all(
      shards.map(async (s) => ({
        name: s.name,
        text: (await readTextFile(this.metaPath, s.name).catch(() => null)) ?? '',
      })),
    )

    const all: AnyEvent[] = []
    let mine: AnyEvent[] = []
    let brokenTotal = 0
    for (const { name, text } of texts) {
      const { events, broken } = decodeJsonl(text)
      brokenTotal += broken
      all.push(...events)
      if (name === myShard) mine = events
    }
    if (brokenTotal) {
      console.warn(`[meta] 跳过 ${brokenTotal} 行无法解析的事件（JSONL 逐行容错，其余数据不受影响）`)
    }
    return { all, mine, maxSeq: this.seqOf(mine) }
  }

  protected async writeMine(): Promise<void> {
    // 同一账号可能开了两个标签页：写之前先把远端自己的分片读回来按 id 并集，
    // 避免后写的标签页覆盖先写的那个。
    const remoteText = (await readTextFile(this.metaPath, shardName(this.actor)).catch(() => null)) ?? ''
    const remote = decodeJsonl(remoteText).events
    const byId = new Map<string, AnyEvent>()
    for (const e of remote) byId.set(e.id, e)
    for (const e of this.mine) byId.set(e.id, e)

    const merged = [...byId.values()].sort((a, b) => a.ts - b.ts || (a.id < b.id ? -1 : 1))
    this.mine = merged
    this.seq = Math.max(this.seq, this.seqOf(merged))

    await writeTextFile(this.metaPath, shardName(this.actor), encodeJsonl(merged))

    // 远端可能有本地还没见过的自己的事件（另一个标签页写的），合并进全量
    const known = new Set(this.all.map((e) => e.id))
    for (const e of merged) if (!known.has(e.id)) this.all.push(e)
    this.meta = fold(this.all)
  }
}

// ---------------------------------------------------------------------------
// 降级实现：写不进 MxsDoc 时用它，但必须在 UI 上显著提示「数据未共享」
// ---------------------------------------------------------------------------

export class LocalMetaStore extends MetaStore {
  private key: string

  constructor(actor: string, projectFullPath: string) {
    super(actor)
    this.key = `tmf.meta.local.${projectFullPath}`
  }

  protected async readAll(): Promise<{ all: AnyEvent[]; mine: AnyEvent[]; maxSeq: number }> {
    const text = localStorage.getItem(this.key) ?? ''
    const { events } = decodeJsonl(text)
    const mine = events.filter((e) => e.by === this.actor)
    this.setSync({ status: 'local-only', message: '⚠️ 当前为本机模式，审核数据不会同步给其他人' })
    return { all: events, mine, maxSeq: this.seqOf(mine) }
  }

  protected async writeMine(): Promise<void> {
    localStorage.setItem(this.key, encodeJsonl(this.all))
    this.setSync({ status: 'local-only', message: '⚠️ 当前为本机模式，审核数据不会同步给其他人' })
  }
}

/**
 * 将来接后端时在这里加 `ApiMetaStore extends MetaStore`：
 * readAll → GET /api/meta?project=...，writeMine → POST /api/events。
 * 服务端从会话取 `by`、拒绝客户端伪造，即可获得真正合规的审计轨迹。
 * UI 与领域层不需要任何改动 —— 这就是把存储抽成接口的意义。
 */
