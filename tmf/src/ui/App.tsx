import { computed } from '@preact/signals'
import { getPlaceholders, getReview } from '../domain/events'
import { siteDisplayName } from '../domain/filename'
import type { StatusFilter, TabId } from '../domain/types'
import {
  chooseSite,
  filter,
  getTree,
  isPathActive,
  loggedIn,
  logout,
  meta,
  overallStats,
  project,
  projects,
  refreshMeta,
  retrySync,
  scan,
  selectProject,
  selectedSite,
  siteDir,
  switchTab,
  sync,
  tab,
  treeVersion,
  trialDir,
  user,
} from '../store/state'
import { Dashboard } from './Dashboard'
import { FileTable } from './FileTable'
import { Login } from './Login'
import { Reminders } from './Reminders'
import { SelfTest } from './SelfTest'
import { ActivationModal, Settings } from './Settings'
import { Tree } from './Tree'
import { UploadModal } from './UploadModal'
import { Empty, SyncBadge, Toasts } from './common'
import { settingsOpen } from './modals'

const TABS: { id: TabId; label: string }[] = [
  { id: 'dashboard', label: '📊 可视化面板' },
  { id: 'reminders', label: '🔔 我的提醒' },
  { id: 'trial', label: '📂 TMF Trial' },
  { id: 'site', label: '🏥 TMF Site' },
]

export function App() {
  if (!loggedIn.value) return <Login />

  const t = tab.value
  const isBrowser = t === 'trial' || t === 'site'

  return (
    <div class="app">
      <Header />
      <div class="tabs">
        {TABS.map((x) => (
          <div key={x.id} class={`tab${t === x.id ? ' active' : ''}`} onClick={() => void switchTab(x.id)}>
            {x.label}
          </div>
        ))}
      </div>

      <div class="main">
        {isBrowser && <Sidebar />}
        <div class="content">
          <div class="content-body">
            {!project.value ? (
              <Empty title="请先在顶部选择项目" hint="登录后系统会自动扫描 TMF 目录下的所有项目" />
            ) : t === 'dashboard' ? (
              <Dashboard />
            ) : t === 'reminders' ? (
              <Reminders />
            ) : (
              <FileTable />
            )}
          </div>
          <StatusBar />
        </div>
      </div>

      <Toasts />
      <Settings />
      <ActivationModal />
      <SelfTest />
      <UploadModal />
    </div>
  )
}

// ---------------------------------------------------------------------------

function Header() {
  return (
    <div class="header">
      <div class="header-row">
        <span style="font-size:19px">📋</span>
        <h1>TMF 文件管理系统</h1>
        <span class="spacer" />
        <SyncBadge onRetry={retrySync} onRefresh={() => void refreshMeta()} />
        <span class="badge" title={`已登录：${user.value}`}>
          <span class="dot ok" />
          {user.value}
        </span>
        <button class="hbtn" onClick={() => (settingsOpen.value = true)}>⚙️ 设置</button>
        <button class="hbtn" onClick={() => void logout()}>🚪 退出</button>
      </div>
      <div class="header-row">
        <label style="font-size:12px;opacity:.9">📂 项目</label>
        <select
          class="project-select"
          value={project.value?.root ?? ''}
          onChange={(e) => {
            const root = (e.currentTarget as HTMLSelectElement).value
            const p = projects.value.find((x) => x.root === root)
            if (p) void selectProject(p)
          }}
        >
          <option value="">— 请选择项目 —</option>
          {projects.value.map((p) => (
            <option key={p.root} value={p.root}>{p.code}</option>
          ))}
        </select>
        {sync.value.status === 'local-only' && (
          <span class="badge" style="background:rgba(251,191,36,.28)">
            ⚠️ 本机模式：审核数据未共享
          </span>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------

/** 全局筛选计数：跨整个已扫描范围统计，而不是只数当前目录 */
const filterCounts = computed(() => {
  treeVersion.value
  const tree = getTree()
  const m = meta.value
  const c: Record<StatusFilter, number> = { all: 0, pending: 0, approved: 0, rejected: 0, missing: 0, annotated: 0 }
  if (!tree) return c
  for (const [path, node] of tree.index) {
    if (!isPathActive(path)) continue // 未激活的目录不计入（与目录树、统计口径保持一致）
    for (const f of node.files) {
      c.all++
      c[getReview(m, path, f.name).status]++
    }
    for (const ph of getPlaceholders(m, path)) {
      c.all++
      if (ph.note.trim()) c.annotated++
      else c.missing++
    }
  }
  return c
})

const FILTERS: { id: StatusFilter; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'pending', label: '待审核' },
  { id: 'approved', label: '已归档' },
  { id: 'rejected', label: '已退回' },
  { id: 'missing', label: '缺失' },
  { id: 'annotated', label: '已注释' },
]

function Sidebar() {
  treeVersion.value
  const isSite = tab.value === 'site'
  const tree = getTree()
  const sites = isSite ? (tree?.get(siteDir.value)?.dirs ?? []) : []
  const counts = filterCounts.value

  const root = isSite ? (selectedSite.value ? `${siteDir.value}/${selectedSite.value}` : '') : trialDir.value

  return (
    <div class="sidebar">
      <div class="sidebar-head">{isSite ? '🏥 TMF Site 目录' : '📂 TMF Trial 目录'}</div>

      {isSite && (
        <div class="sidebar-block">
          <label>选择中心</label>
          <select value={selectedSite.value} onChange={(e) => void chooseSite((e.currentTarget as HTMLSelectElement).value)}>
            <option value="">— 请选择中心 —</option>
            {sites.map((s) => (
              <option key={s} value={s}>{siteDisplayName(s)}</option>
            ))}
          </select>
        </div>
      )}

      <div class="sidebar-block">
        <label>文件状态筛选</label>
        <div class="filter-btns">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              class={`filter-btn${filter.value === f.id ? ' active' : ''}`}
              onClick={() => (filter.value = f.id)}
            >
              {f.label}
              <span class="cnt">{counts[f.id]}</span>
            </button>
          ))}
        </div>
      </div>

      {root ? <Tree root={root} /> : <div class="empty" style="padding:26px 12px;font-size:12px">请先选择中心</div>}
    </div>
  )
}

// ---------------------------------------------------------------------------

function StatusBar() {
  const s = scan.value
  const o = overallStats.value
  return (
    <div class="statusbar">
      <span>
        {s.running ? `扫描中 ${s.done}/${s.found}` : project.value ? `项目：${project.value.code}` : '未选择项目'}
      </span>
      {o && (
        <span class="muted">
          已归档 {o.approved} · 待审核 {o.pending} · 已退回 {o.rejected} · 缺失 {o.missing}
        </span>
      )}
      <span style="flex:1" />
      {sync.value.message && <span class="muted">{sync.value.message}</span>}
    </div>
  )
}
