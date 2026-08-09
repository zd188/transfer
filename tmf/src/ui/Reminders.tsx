import { useSignal } from '@preact/signals'
import { getPlaceholders, getReview } from '../domain/events'
import { formatDate, parseSiteName, pathBasename, siteDisplayName } from '../domain/filename'
import {
  getTree,
  isPathActive,
  meta,
  openPath,
  selectedSite,
  siteDir,
  switchTab,
  tab,
  treeVersion,
  trialDir,
  user,
} from '../store/state'
import { Empty } from './common'

type ItemKind = 'rejected' | 'pending-mine' | 'missing'

interface ReminderItem {
  kind: ItemKind
  path: string
  /** 文件名或占位符名 */
  name: string
  center: string
  reviewer: string
  at: number
}

const KIND_LABEL: Record<ItemKind, string> = {
  rejected: '已退回 · 待重传',
  'pending-mine': '待我审核',
  missing: '缺失 · 待补充说明',
}

const KIND_PILL: Record<ItemKind, string> = {
  rejected: 'rejected',
  'pending-mine': 'pending',
  missing: 'missing',
}

/**
 * 我的提醒：把「需要有人动手」的条目集中到一页。
 * 全部由目录树 + 元数据实时派生，不存任何额外状态 —— 状态变了这里自然就变了。
 */
export function Reminders() {
  treeVersion.value
  const onlyMine = useSignal(true)
  const kindFilter = useSignal<ItemKind | 'all'>('all')

  const tree = getTree()
  const m = meta.value
  if (!tree) return <Empty title="请先选择项目" />

  const items: ReminderItem[] = []
  const centerOf = (path: string): string => {
    const sd = siteDir.value
    if (sd && path.startsWith(sd + '/')) {
      const seg = path.slice(sd.length + 1).split('/')[0] ?? ''
      return siteDisplayName(seg)
    }
    return '项目层'
  }

  for (const [path, node] of tree.index) {
    if (!isPathActive(path)) continue // 「本项目不适用」的目录不该产生待办
    for (const f of node.files) {
      const r = getReview(m, path, f.name)
      if (r.status === 'rejected') {
        items.push({ kind: 'rejected', path, name: f.name, center: centerOf(path), reviewer: r.reviewer, at: r.reviewedAt })
      } else if (r.status === 'pending' && r.reviewer) {
        items.push({ kind: 'pending-mine', path, name: f.name, center: centerOf(path), reviewer: r.reviewer, at: f.uploadedAt })
      }
    }
    for (const ph of getPlaceholders(m, path)) {
      if (!ph.note.trim()) {
        items.push({ kind: 'missing', path, name: ph.name, center: centerOf(path), reviewer: '', at: 0 })
      }
    }
  }

  const me = user.value
  const visible = items
    .filter((it) => kindFilter.value === 'all' || it.kind === kindFilter.value)
    .filter((it) => {
      if (!onlyMine.value) return true
      // 「与我相关」= 指派给我审核的，或者没有指派人的公共待办
      if (it.kind === 'pending-mine') return it.reviewer === me || !it.reviewer
      return true
    })
    .sort((a, b) => a.center.localeCompare(b.center, 'zh-CN') || b.at - a.at)

  const counts = {
    rejected: items.filter((i) => i.kind === 'rejected').length,
    'pending-mine': items.filter((i) => i.kind === 'pending-mine').length,
    missing: items.filter((i) => i.kind === 'missing').length,
  }

  const goto = async (path: string) => {
    const sd = siteDir.value
    if (sd && path.startsWith(sd + '/')) {
      selectedSite.value = path.slice(sd.length + 1).split('/')[0] ?? ''
      await switchTab('site')
    } else if (trialDir.value && path.startsWith(trialDir.value)) {
      await switchTab('trial')
    }
    tab.value = sd && path.startsWith(sd + '/') ? 'site' : 'trial'
    await openPath(path)
  }

  return (
    <>
      <div class="section-title">
        🔔 我的提醒
        <span class="section-count">共 {visible.length} 条</span>
        <span style="flex:1" />
        <label class="row muted" style="font-size:12px;cursor:pointer">
          <input
            type="checkbox"
            checked={onlyMine.value}
            onChange={(e) => (onlyMine.value = (e.currentTarget as HTMLInputElement).checked)}
          />
          只看与我相关
        </label>
      </div>

      <div class="row wrap" style="margin-bottom:14px">
        <button
          class={`filter-btn${kindFilter.value === 'all' ? ' active' : ''}`}
          onClick={() => (kindFilter.value = 'all')}
        >
          全部 <span class="cnt">{items.length}</span>
        </button>
        {(['rejected', 'pending-mine', 'missing'] as ItemKind[]).map((k) => (
          <button
            key={k}
            class={`filter-btn${kindFilter.value === k ? ' active' : ''}`}
            onClick={() => (kindFilter.value = k)}
          >
            {KIND_LABEL[k]} <span class="cnt">{counts[k]}</span>
          </button>
        ))}
      </div>

      {!visible.length ? (
        <Empty icon="✅" title="没有待办事项" hint="所有文件都已归档，且没有未说明的缺失文件" />
      ) : (
        <div class="table-wrap">
          <table class="files">
            <thead>
              <tr>
                <th style="width:120px">类型</th>
                <th>名称</th>
                <th style="width:130px">中心</th>
                <th>所在目录</th>
                <th style="width:100px">审核人</th>
                <th style="width:100px">时间</th>
                <th style="width:70px">操作</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((it, i) => (
                <tr key={`${it.path}/${it.name}/${i}`}>
                  <td><span class={`pill ${KIND_PILL[it.kind]}`}>{KIND_LABEL[it.kind]}</span></td>
                  <td class="wrap">{it.name}</td>
                  <td>{it.center}</td>
                  <td class="wrap muted" title={it.path}>{pathBasename(it.path)}</td>
                  <td>{it.reviewer || '-'}</td>
                  <td>{it.at ? formatDate(it.at) : '-'}</td>
                  <td>
                    <button class="btn sm" onClick={() => void goto(it.path)}>前往</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div class="muted" style="font-size:11px;margin-top:10px">
        提示：提醒只统计**已扫描过**的目录。若条目不全，请到「可视化面板」执行一次完整扫描。
      </div>
    </>
  )
}

// 保留给未来按中心分组时使用
export { parseSiteName }
