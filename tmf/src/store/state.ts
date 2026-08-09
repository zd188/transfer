/**
 * 应用状态与动作。
 *
 * 原系统是一个 60+ 字段的全局可变 `state` 对象 + 手动调 render()。
 * 这里改成细粒度 signal：谁读了哪个 signal，谁就在它变化时重渲染，不需要任何手动刷新调用。
 * TreeStore 内部是 Map（不可被 signal 观测），所以用 treeVersion 计数器显式触发。
 */

import { batch, computed, signal } from '@preact/signals'
import { listDir } from '../api/docsys'
import { netPool } from '../api/pool'
import { session } from '../api/session'
import { emptyMeta, type MetaState } from '../domain/events'
import { fuzzyFindDir, monthKey, naturalSort, parseSiteName, projectCodeOf, siteDisplayName } from '../domain/filename'
import { collectSiteStats, collectStats } from '../domain/stats'
import type { Snapshot, StatusFilter, TabId } from '../domain/types'
import { DocSysMetaStore, LocalMetaStore, MetaStore, type SyncState } from './meta-store'
import { TreeStore } from './tree'

export interface ProjectRef {
  code: string
  name: string
  /** 仓库内绝对路径，如 `某公司/TMF/ABC-123项目-eTMF` */
  root: string
}

export interface ToastMsg {
  id: number
  text: string
  kind: 'info' | 'success' | 'error'
}

// ---------------------------------------------------------------------------
// signals
// ---------------------------------------------------------------------------

export const user = signal('')
export const loggedIn = signal(false)
export const loginError = signal('')
export const busy = signal('')

export const projects = signal<ProjectRef[]>([])
export const project = signal<ProjectRef | null>(null)

export const trialDir = signal('')
export const siteDir = signal('')
export const selectedSite = signal('')

export const tab = signal<TabId>('trial')
export const selectedPath = signal<string | null>(null)
export const expanded = signal<ReadonlySet<string>>(new Set())
export const filter = signal<StatusFilter>('all')
export const sort = signal<{ field: 'name' | 'fileDate' | 'uploadedAt' | 'reviewedAt'; dir: 'asc' | 'desc' }>({
  field: 'name',
  dir: 'asc',
})

export const meta = signal<MetaState>(emptyMeta())
export const sync = signal<SyncState>({ status: 'idle', pending: 0, message: '', lastSyncedAt: 0 })
/** 目录树内容版本号，Map 变更后 +1 触发依赖它的组件重渲染 */
export const treeVersion = signal(0)

export const scan = signal<{ running: boolean; done: number; found: number; message: string }>({
  running: false,
  done: 0,
  found: 0,
  message: '',
})

export const toasts = signal<ToastMsg[]>([])

// 非响应式的持有者
let tree: TreeStore | null = null
let store: MetaStore | null = null
let scanAbort: AbortController | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null

export function getTree(): TreeStore | null {
  return tree
}

// ---------------------------------------------------------------------------
// 派生状态
// ---------------------------------------------------------------------------

/**
 * 目录是否处于「激活」状态。未激活 = 本项目不适用：既不显示，也不计入统计
 * （否则一个用不上的目录会永远挂在「缺失」里，看板数字失真）。
 * 中心目录本身（Site 下第一层）不受激活控制。
 */
export function isPathActive(path: string): boolean {
  const active = meta.value.activeSiteDirs
  const sd = siteDir.value
  if (!active || !sd) return true
  if (path !== sd && !path.startsWith(sd + '/')) return true
  const rest = path.slice(sd.length + 1)
  if (!rest) return true
  return rest.split('/').slice(1).every((seg) => active.has(seg))
}

const excludeInactive = (p: string) => !isPathActive(p)

export const trialStats = computed(() => {
  treeVersion.value // 依赖声明
  if (!tree || !trialDir.value) return null
  return collectStats(tree.index, meta.value, trialDir.value)
})

export const siteStats = computed(() => {
  treeVersion.value
  if (!tree || !siteDir.value) return []
  return collectSiteStats(tree.index, meta.value, siteDir.value, excludeInactive)
})

export const overallStats = computed(() => {
  const t = trialStats.value
  const sites = siteStats.value
  if (!t) return null
  return sites.reduce(
    (acc, s) => ({
      total: acc.total + s.stats.total,
      approved: acc.approved + s.stats.approved,
      pending: acc.pending + s.stats.pending,
      rejected: acc.rejected + s.stats.rejected,
      missing: acc.missing + s.stats.missing,
      annotated: acc.annotated + s.stats.annotated,
    }),
    t,
  )
})

/** 当前所在中心编号（Trial 页为「项目层」） */
export const currentCenterId = computed(() =>
  tab.value === 'site' && selectedSite.value ? parseSiteName(selectedSite.value).centerId : '项目层',
)

// ---------------------------------------------------------------------------
// toast
// ---------------------------------------------------------------------------

let toastSeq = 0
export function toast(text: string, kind: ToastMsg['kind'] = 'info'): void {
  const id = ++toastSeq
  toasts.value = [...toasts.value, { id, text, kind }]
  setTimeout(() => {
    toasts.value = toasts.value.filter((t) => t.id !== id)
  }, kind === 'error' ? 6000 : 3000)
}

// ---------------------------------------------------------------------------
// 登录
// ---------------------------------------------------------------------------

export async function login(u: string, pwd: string): Promise<void> {
  loginError.value = ''
  busy.value = '正在连接…'
  try {
    await session.login(u.trim(), pwd)
    batch(() => {
      user.value = session.user
      loggedIn.value = true
    })
    toast('登录成功', 'success')
    void discoverProjects()
  } catch (e) {
    loginError.value = (e as Error).message
    throw e
  } finally {
    busy.value = ''
  }
}

export function restoreSession(): void {
  session.restore()
  if (session.loggedIn) {
    user.value = session.user
    loggedIn.value = true
    void discoverProjects()
  }
}

export async function logout(): Promise<void> {
  if (store?.hasUnsaved()) await store.flush().catch(() => {})
  session.logout()
  location.reload()
}

// ---------------------------------------------------------------------------
// 项目发现
// ---------------------------------------------------------------------------

const LAST_PROJECT_KEY = () => `tmf.lastProject.${user.value}`

export async function discoverProjects(): Promise<void> {
  busy.value = '正在扫描项目…'
  try {
    const isTMF = (n: string) => n.trim().toUpperCase() === 'TMF'
    const rootDirs = (await listDir('')).filter((i) => i.type === 2)

    // TMF 可能在仓库根，也可能在某个一级目录下，两种都支持
    const tmfPaths = rootDirs.filter((d) => isTMF(d.name)).map((d) => d.name)
    const level1 = rootDirs.filter((d) => !isTMF(d.name))
    const level2 = await netPool.map(level1, (d) => listDir(d.name).catch(() => []))
    level1.forEach((d, i) => {
      for (const c of level2[i] ?? []) if (c.type === 2 && isTMF(c.name)) tmfPaths.push(`${d.name}/${c.name}`)
    })

    const childLists = await netPool.map(tmfPaths, (p) => listDir(p).catch(() => []))
    const found: ProjectRef[] = []
    tmfPaths.forEach((p, i) => {
      for (const c of childLists[i] ?? []) {
        if (c.type === 2 && c.name.includes('项目')) {
          found.push({ code: projectCodeOf(c.name), name: c.name, root: `${p}/${c.name}` })
        }
      }
    })

    // 不同 TMF 下同名代号时补上所在一级目录以区分
    const count = new Map<string, number>()
    for (const p of found) count.set(p.code, (count.get(p.code) ?? 0) + 1)
    for (const p of found) {
      if ((count.get(p.code) ?? 0) > 1) p.code = `${p.code}（${p.root.split('/')[0]}）`
    }
    found.sort((a, b) => naturalSort(a.code, b.code))
    projects.value = found

    if (!found.length) {
      toast('未在 TMF 文件夹下找到含「项目」的文件夹', 'error')
      return
    }
    const last = localStorage.getItem(LAST_PROJECT_KEY())
    const restore = found.find((p) => p.root === last)
    if (restore) await selectProject(restore)
  } catch (e) {
    toast(`扫描项目失败：${(e as Error).message}`, 'error')
  } finally {
    busy.value = ''
  }
}

// ---------------------------------------------------------------------------
// 选择项目：建树、接元数据、定位 Trial/Site 根目录
// ---------------------------------------------------------------------------

export async function selectProject(ref: ProjectRef): Promise<void> {
  if (store?.hasUnsaved()) await store.flush().catch(() => {})
  stopPolling()

  batch(() => {
    project.value = ref
    selectedPath.value = null
    selectedSite.value = ''
    expanded.value = new Set()
    trialDir.value = ''
    siteDir.value = ''
    meta.value = emptyMeta()
  })
  localStorage.setItem(LAST_PROJECT_KEY(), ref.root)

  tree = new TreeStore(ref.root)
  busy.value = '正在打开项目…'
  try {
    const cached = await tree.hydrate()
    if (cached) treeVersion.value++

    // 元数据与目录结构并行拉取
    const [, root] = await Promise.all([openMetaStore(ref), tree.ensure('', 0)])

    const t = fuzzyFindDir(root.dirs, ['临床试验主文件夹（TMF Trial）', '临床试验主文件夹', 'TMF Trial', 'Trial'])
    const s = fuzzyFindDir(root.dirs, ['临床试验中心特定文件夹（TMF Site）', '临床试验中心特定文件夹', 'TMF Site', 'Site'])
    batch(() => {
      trialDir.value = t ?? ''
      siteDir.value = s ?? ''
    })
    if (!t) toast(`未能定位 Trial 主文件夹（当前候选：${root.dirs.join('、') || '空'}）`, 'error')

    if (t) await tree.ensure(t, 0)
    if (s) await tree.ensure(s, 0)
    treeVersion.value++

    if (t) {
      expanded.value = new Set([t])
      selectedPath.value = t
    }
    startPolling()
  } catch (e) {
    toast(`打开项目失败：${(e as Error).message}`, 'error')
  } finally {
    busy.value = ''
  }
}

async function openMetaStore(ref: ProjectRef): Promise<void> {
  const bind = (s: MetaStore) => {
    store = s
    s.subscribe(() => {
      meta.value = s.meta
      sync.value = s.sync
    })
  }

  const primary = new DocSysMetaStore(session.user, ref.root)
  try {
    await primary.load()
    bind(primary)
    meta.value = primary.meta
    sync.value = primary.sync
  } catch (e) {
    // 写不进 MxsDoc（权限/接口不兼容）时降级为本机模式，但必须让用户看见
    console.error('[meta] 共享存储不可用，降级本机模式', e)
    const fallback = new LocalMetaStore(session.user, ref.root)
    await fallback.load()
    bind(fallback)
    meta.value = fallback.meta
    sync.value = fallback.sync
    toast('协作存储不可用，已切换为本机模式：审核数据不会同步给其他人', 'error')
  }
}

function startPolling(): void {
  stopPolling()
  // 每 60 秒把别人的改动拉进来
  pollTimer = setInterval(() => {
    void store?.refresh().catch(() => {})
  }, 60_000)
}

function stopPolling(): void {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = null
}

export async function refreshMeta(): Promise<void> {
  if (!store) return
  await store.refresh()
  toast('已同步最新协作数据', 'success')
}

export function retrySync(): void {
  void store?.flush()
}

// ---------------------------------------------------------------------------
// 目录树交互
// ---------------------------------------------------------------------------

export async function toggleNode(path: string): Promise<void> {
  const next = new Set(expanded.value)
  if (next.has(path)) {
    next.delete(path)
    expanded.value = next
    return
  }
  next.add(path)
  expanded.value = next
  await ensureLoaded(path)
}

export async function ensureLoaded(path: string): Promise<void> {
  if (!tree) return
  try {
    await tree.ensure(path)
    treeVersion.value++
  } catch (e) {
    toast(`读取目录失败：${(e as Error).message}`, 'error')
  }
}

export async function openPath(path: string): Promise<void> {
  selectedPath.value = path
  await ensureLoaded(path)
}

export async function switchTab(next: TabId): Promise<void> {
  tab.value = next
  if (next === 'trial' && trialDir.value) await openPath(trialDir.value)
  if (next === 'site' && selectedSite.value) await openPath(`${siteDir.value}/${selectedSite.value}`)
  if (next === 'dashboard' && tree && !scan.value.running && !scan.value.done) void scanAll()
}

export async function chooseSite(name: string): Promise<void> {
  selectedSite.value = name
  if (!name) {
    selectedPath.value = null
    return
  }
  const path = `${siteDir.value}/${name}`
  expanded.value = new Set([path])
  await openPath(path)
}

// ---------------------------------------------------------------------------
// 全量扫描
// ---------------------------------------------------------------------------

export async function scanAll(force = false): Promise<void> {
  if (!tree || scan.value.running) return
  scanAbort?.abort()
  scanAbort = new AbortController()
  const signal = scanAbort.signal
  const maxAge = force ? 0 : 5 * 60 * 1000

  scan.value = { running: true, done: 0, found: 0, message: '正在扫描…' }
  try {
    const roots = [trialDir.value, siteDir.value].filter(Boolean)
    for (const root of roots) {
      await tree.crawl(root, {
        maxAge,
        signal,
        onProgress: (p) => {
          scan.value = { running: true, done: p.done, found: p.found, message: p.current }
          // 边扫边出数：每 20 个目录刷新一次派生统计
          if (p.done % 20 === 0) treeVersion.value++
        },
      })
    }
    treeVersion.value++
    scan.value = { running: false, done: scan.value.done, found: scan.value.found, message: '扫描完成' }
    maybeArchiveMonth()
  } catch (e) {
    if ((e as Error).name === 'AbortError') {
      scan.value = { running: false, done: 0, found: 0, message: '已取消' }
    } else {
      scan.value = { running: false, done: 0, found: 0, message: `扫描失败：${(e as Error).message}` }
      toast(`扫描失败：${(e as Error).message}`, 'error')
    }
  }
}

export function cancelScan(): void {
  scanAbort?.abort()
}

// ---------------------------------------------------------------------------
// 元数据写入动作
// ---------------------------------------------------------------------------

function emit(...events: Parameters<MetaStore['emit']>): void {
  if (!store) {
    toast('尚未打开项目，无法保存', 'error')
    return
  }
  store.emit(...events)
}

export function setReview(
  p: string,
  f: string,
  patch: { status?: 'pending' | 'approved' | 'rejected'; reviewer?: string; reason?: string },
): void {
  emit({ k: 'review.set', d: { p, f, ...patch } })
}

export function setFileNote(p: string, f: string, text: string): void {
  emit({ k: 'file.note', d: { p, f, text } })
}

export function addPlaceholder(p: string, name: string): void {
  const id = `ph_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`
  emit({ k: 'ph.add', d: { p, id, name } })
}

export function removePlaceholder(p: string, id: string): void {
  emit({ k: 'ph.del', d: { p, id } })
}

export function setPlaceholderNote(p: string, id: string, text: string): void {
  emit({ k: 'ph.note', d: { p, id, text } })
}

export function saveActiveSiteDirs(names: string[]): void {
  emit({ k: 'siteDirs.set', d: { names } })
  toast('目录激活设置已保存', 'success')
}

export function saveRoles(roles: MetaState['roles']): void {
  emit({ k: 'roles.set', d: { roles } })
  toast('角色权限已保存', 'success')
}

export function saveReviewers(list: string[]): void {
  emit({ k: 'reviewers.set', d: { list } })
  toast('审核人列表已保存', 'success')
}

// ---------------------------------------------------------------------------
// 月度存档
// ---------------------------------------------------------------------------

export function buildSnapshot(): Snapshot | null {
  const t = trialStats.value
  if (!t) return null
  return { month: monthKey(new Date()), ts: Date.now(), trial: t, sites: siteStats.value }
}

export function archiveNow(): void {
  const snap = buildSnapshot()
  if (!snap) {
    toast('请先完成一次扫描', 'error')
    return
  }
  emit({ k: 'snapshot.add', d: { snapshot: snap } })
  toast(`已存档 ${snap.month} 快照`, 'success')
}

/** 月末自动存档：本月尚未存档时补一张，供趋势图对比 */
function maybeArchiveMonth(): void {
  const m = monthKey(new Date())
  if (meta.value.snapshots.some((s) => s.month === m)) return
  const snap = buildSnapshot()
  if (snap) emit({ k: 'snapshot.add', d: { snapshot: snap } })
}

// ---------------------------------------------------------------------------
// 上传 / 删除
// ---------------------------------------------------------------------------

export { siteDisplayName }

export async function afterFileChange(path: string): Promise<void> {
  if (!tree) return
  await tree.refresh(path)
  treeVersion.value++
}

// 关页面前尽最大努力把未保存的事件写出去
window.addEventListener('beforeunload', (e) => {
  if (store?.hasUnsaved()) {
    void store.flush()
    e.preventDefault()
    e.returnValue = ''
  }
})
