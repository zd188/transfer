/**
 * 目录树的抓取与缓存。
 *
 * 原系统每次进入看板都要把整棵树重爬一遍（大项目 10 分钟，还得靠超时兜底）。
 * 这里做两件事：
 *  1. 全局并发闸门（见 api/pool.ts），对上游的压力恒定；
 *  2. 抓到的每一层落 IndexedDB，二次打开先出缓存再后台校验 —— 秒开。
 */

import { listDir } from '../api/docsys'
import { netPool } from '../api/pool'
import { extractFileDate, extractVersion, naturalSort } from '../domain/filename'
import type { DirNode, DocItem, FileRow, TreeIndex } from '../domain/types'

const DB_NAME = 'tmf-cache'
const STORE = 'tree'
const DEFAULT_MAX_AGE = 5 * 60 * 1000

// --------------------------------------------------------------------------
// 极简 IndexedDB 封装。任何一步失败都降级为「只用内存缓存」，不影响功能。
// --------------------------------------------------------------------------

let dbPromise: Promise<IDBDatabase | null> | null = null

function openDb(): Promise<IDBDatabase | null> {
  dbPromise ??= new Promise<IDBDatabase | null>((resolve) => {
    try {
      const req = indexedDB.open(DB_NAME, 1)
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(STORE)) req.result.createObjectStore(STORE)
      }
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
  return dbPromise
}

async function idbTx<T>(mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T>): Promise<T | null> {
  const db = await openDb()
  if (!db) return null
  return new Promise<T | null>((resolve) => {
    try {
      const req = fn(db.transaction(STORE, mode).objectStore(STORE))
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
}

// --------------------------------------------------------------------------

function toFileRow(d: DocItem): FileRow {
  return {
    name: d.name,
    size: d.size ?? 0,
    docId: d.docId != null ? String(d.docId) : '',
    version: extractVersion(d.name),
    fileDate: extractFileDate(d.name),
    uploader: d.createBy || d.lastEditBy || '',
    uploadedAt: d.createTime ?? d.modifyTime ?? 0,
  }
}

export interface CrawlProgress {
  done: number
  /** 已发现的目录总数，会随抓取推进而增长 */
  found: number
  current: string
}

export class TreeStore {
  readonly index: TreeIndex = new Map()
  private inflight = new Map<string, Promise<DirNode>>()

  /** projectFullPath：项目根在仓库中的绝对路径，用作缓存命名空间 */
  constructor(private projectFullPath: string) {}

  private cacheKey(relPath: string): string {
    return `${this.projectFullPath}\u0000${relPath}`
  }

  private fullPath(relPath: string): string {
    return relPath ? `${this.projectFullPath}/${relPath}` : this.projectFullPath
  }

  /** 从 IndexedDB 恢复本项目已缓存的层级 */
  async hydrate(): Promise<number> {
    const db = await openDb()
    if (!db) return 0
    const prefix = `${this.projectFullPath}\u0000`
    return new Promise<number>((resolve) => {
      let n = 0
      try {
        const store = db.transaction(STORE, 'readonly').objectStore(STORE)
        const req = store.openCursor(IDBKeyRange.bound(prefix, prefix + '￿'))
        req.onsuccess = () => {
          const cur = req.result
          if (!cur) return resolve(n)
          const node = cur.value as DirNode
          if (node?.path !== undefined) {
            this.index.set(node.path, node)
            n++
          }
          cur.continue()
        }
        req.onerror = () => resolve(n)
      } catch {
        resolve(n)
      }
    })
  }

  get(relPath: string): DirNode | undefined {
    return this.index.get(relPath)
  }

  /**
   * 确保某一层已加载。
   * @param maxAge 缓存超过这个毫秒数就重新抓；传 0 强制刷新
   */
  async ensure(relPath: string, maxAge = DEFAULT_MAX_AGE): Promise<DirNode> {
    const cached = this.index.get(relPath)
    if (cached && Date.now() - cached.fetchedAt < maxAge) return cached

    // 同一路径的并发请求合流，避免树展开和扫描重复打同一个接口
    const running = this.inflight.get(relPath)
    if (running) return running

    const p = netPool
      .run(() => listDir(this.fullPath(relPath)))
      .then((items) => {
        const node: DirNode = {
          path: relPath,
          dirs: items
            .filter((i) => i.type === 2)
            .map((i) => i.name)
            .sort(naturalSort),
          files: items
            .filter((i) => i.type === 1)
            .map(toFileRow)
            .sort((a, b) => naturalSort(a.name, b.name)),
          fetchedAt: Date.now(),
        }
        this.index.set(relPath, node)
        void idbTx('readwrite', (s) => s.put(node, this.cacheKey(relPath)))
        return node
      })
      .finally(() => this.inflight.delete(relPath))

    this.inflight.set(relPath, p)
    return p
  }

  /**
   * 抓取整棵子树。逐层展开（BFS），每层用闸门并发。
   * 用 BFS 而不是递归：进度可预估，且不会因为树深爆栈。
   */
  async crawl(
    root: string,
    opts: { maxAge?: number; signal?: AbortSignal; onProgress?: (p: CrawlProgress) => void } = {},
  ): Promise<void> {
    const maxAge = opts.maxAge ?? DEFAULT_MAX_AGE
    let frontier = [root]
    const seen = new Set(frontier)
    let done = 0
    let found = 1

    while (frontier.length) {
      if (opts.signal?.aborted) throw new DOMException('已取消', 'AbortError')

      const layer = frontier
      frontier = []
      await netPool.map(layer, async (path) => {
        if (opts.signal?.aborted) return
        try {
          const node = await this.ensure(path, maxAge)
          for (const d of node.dirs) {
            const child = `${path}/${d}`
            if (!seen.has(child)) {
              seen.add(child)
              frontier.push(child)
              found++
            }
          }
        } catch (e) {
          // 单个目录读失败（权限/网络抖动）不应中断整次扫描
          console.warn('[tree] 目录读取失败：', path, (e as Error).message)
        } finally {
          done++
          opts.onProgress?.({ done, found, current: path })
        }
      })
    }
  }

  invalidate(relPath: string): void {
    this.index.delete(relPath)
    void idbTx('readwrite', (s) => s.delete(this.cacheKey(relPath)))
  }

  /** 目录下有文件变化后调用：清掉该层缓存，下次访问重新抓 */
  async refresh(relPath: string): Promise<DirNode> {
    return this.ensure(relPath, 0)
  }
}
