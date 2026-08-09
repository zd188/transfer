import { useSignal } from '@preact/signals'
import { deleteDoc, viewerUrl } from '../api/docsys'
import { getNote, getPlaceholders, getReview } from '../domain/events'
import { formatDate, formatSize, pathBasename } from '../domain/filename'
import { can, craFor, reviewerOptions } from '../domain/permissions'
import type { FileRow, Placeholder, ReviewStatus } from '../domain/types'
import {
  addPlaceholder,
  afterFileChange,
  currentCenterId,
  filter,
  getTree,
  isPathActive,
  meta,
  openPath,
  project,
  removePlaceholder,
  selectedPath,
  setFileNote,
  setPlaceholderNote,
  setReview,
  sort,
  toast,
  treeVersion,
  user,
} from '../store/state'
import { Empty } from './common'
import { uploadTarget } from './modals'

const STATUS_LABEL: Record<ReviewStatus, string> = {
  pending: '待审核',
  approved: '已归档',
  rejected: '已退回',
}

export function FileTable() {
  treeVersion.value
  const path = selectedPath.value
  const tree = getTree()
  const proj = project.value

  if (!path || !tree || !proj) {
    return <Empty title="请选择左侧目录" hint="选择一个目录后可查看和管理其中的文件" />
  }
  const node = tree.get(path)
  if (!node) {
    return (
      <div class="empty">
        <span class="spinner dark" /> 正在载入目录…
      </div>
    )
  }

  const m = meta.value
  const isLeaf = node.dirs.length === 0
  // 未激活的目录（「本项目不适用」）在这里也要藏掉，否则目录树里没有、快速入口里却还在
  const visibleDirs = node.dirs.filter((d) => isPathActive(`${path}/${d}`))
  const phs = getPlaceholders(m, path)
  const centerId = currentCenterId.value
  const mayUpload = can(m, user.value, 'upload', centerId)
  const mayReview = can(m, user.value, 'review', centerId)

  return (
    <>
      <div class="breadcrumb">
        {path.split('/').map((seg, i, arr) => (
          <span key={i}>
            {i > 0 && ' / '}
            {i === arr.length - 1 ? <b>{seg}</b> : seg}
          </span>
        ))}
      </div>

      <div class="section-title">
        📁 {pathBasename(path)}
        <span class="section-count">
          {node.dirs.length > 0 && `${node.dirs.length} 个子目录`}
          {isLeaf && `${node.files.length} 个文件，${phs.length} 个占位符`}
        </span>
        <span style="flex:1" />
        {isLeaf && mayUpload && <NewPlaceholder path={path} />}
        {isLeaf && mayUpload && (
          <button class="btn primary sm" onClick={() => (uploadTarget.value = { path })}>
            📤 上传文件
          </button>
        )}
      </div>

      {visibleDirs.length > 0 && (
        <div style="margin-bottom:16px">
          <div class="muted" style="font-size:12px;margin-bottom:7px">子目录（点击进入）</div>
          <div class="row wrap">
            {visibleDirs.map((d) => (
              <button key={d} class="btn sm" onClick={() => void openPath(`${path}/${d}`)}>
                📁 {d}
              </button>
            ))}
          </div>
        </div>
      )}

      {isLeaf && (
        <FileRows
          path={path}
          files={node.files}
          placeholders={phs}
          centerId={centerId}
          mayReview={mayReview}
          mayUpload={mayUpload}
        />
      )}
    </>
  )
}

// ---------------------------------------------------------------------------

function NewPlaceholder(props: { path: string }) {
  const name = useSignal('')
  const add = () => {
    const v = name.value.trim()
    if (!v) return
    addPlaceholder(props.path, v)
    name.value = ''
    toast('已登记缺失文件', 'success')
  }
  return (
    <span class="row">
      <input
        placeholder="缺失文件名称…"
        style="padding:4px 8px;border:1px solid var(--border);border-radius:6px;width:150px;font-size:12px"
        value={name.value}
        onInput={(e) => (name.value = (e.currentTarget as HTMLInputElement).value)}
        onKeyDown={(e) => e.key === 'Enter' && add()}
      />
      <button class="btn sm" onClick={add}>+ 占位符</button>
    </span>
  )
}

const COLUMNS: { key: string; label: string; sort?: 'name' | 'fileDate' | 'uploadedAt' | 'reviewedAt' }[] = [
  { key: 'status', label: '文件状态' },
  { key: 'name', label: '文件名称', sort: 'name' },
  { key: 'version', label: '版本' },
  { key: 'fileDate', label: '文件日期', sort: 'fileDate' },
  { key: 'size', label: '大小' },
  { key: 'uploader', label: '上传人' },
  { key: 'uploadedAt', label: '上传日期', sort: 'uploadedAt' },
  { key: 'reviewer', label: '审核人' },
  { key: 'reviewedAt', label: '审核日期', sort: 'reviewedAt' },
  { key: 'reviewStatus', label: '审核状态' },
  { key: 'reason', label: '退回原因' },
  { key: 'cra', label: 'CRA' },
  { key: 'note', label: '备注' },
  { key: 'ops', label: '操作' },
]

function FileRows(props: {
  path: string
  files: FileRow[]
  placeholders: Placeholder[]
  centerId: string
  mayReview: boolean
  mayUpload: boolean
}) {
  const { path, centerId, mayReview, mayUpload } = props
  const m = meta.value
  const f = filter.value
  const s = sort.value

  const files = props.files
    .filter((file) => {
      if (f === 'all') return true
      if (f === 'missing' || f === 'annotated') return false
      return getReview(m, path, file.name).status === f
    })
    .slice()
    .sort((a, b) => {
      const dir = s.dir === 'asc' ? 1 : -1
      if (s.field === 'reviewedAt') {
        return (getReview(m, path, a.name).reviewedAt - getReview(m, path, b.name).reviewedAt) * dir
      }
      if (s.field === 'uploadedAt') return (a.uploadedAt - b.uploadedAt) * dir
      if (s.field === 'fileDate') return a.fileDate.localeCompare(b.fileDate) * dir
      return a.name.localeCompare(b.name, 'zh-CN', { numeric: true }) * dir
    })

  const placeholders = props.placeholders.filter((p) => {
    if (f === 'all') return true
    if (f === 'missing') return !p.note.trim()
    if (f === 'annotated') return !!p.note.trim()
    return false
  })

  if (!files.length && !placeholders.length) {
    return <Empty icon="📭" title="没有符合条件的记录" hint="可以调整左侧的文件状态筛选，或上传文件 / 登记缺失文件" />
  }

  const toggleSort = (field: NonNullable<(typeof COLUMNS)[number]['sort']>) => {
    sort.value = s.field === field ? { field, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { field, dir: 'asc' }
  }

  const cra = craFor(m, centerId)

  return (
    <div class="table-wrap">
      <table class="files">
        <thead>
          <tr>
            {COLUMNS.map((c) => (
              <th
                key={c.key}
                class={c.sort ? 'sortable' : undefined}
                onClick={c.sort ? () => toggleSort(c.sort!) : undefined}
              >
                {c.label}
                {c.sort && s.field === c.sort && (s.dir === 'asc' ? ' ▲' : ' ▼')}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {files.map((file) => (
            <FileRowView
              key={file.name}
              path={path}
              file={file}
              cra={cra}
              mayReview={mayReview}
              mayUpload={mayUpload}
            />
          ))}
          {placeholders.map((ph) => (
            <PlaceholderRowView key={ph.id} path={path} ph={ph} cra={cra} mayUpload={mayUpload} />
          ))}
        </tbody>
      </table>
    </div>
  )
}

function FileRowView(props: {
  path: string
  file: FileRow
  cra: string
  mayReview: boolean
  mayUpload: boolean
}) {
  const { path, file, cra, mayReview, mayUpload } = props
  const m = meta.value
  const r = getReview(m, path, file.name)
  const note = getNote(m, path, file.name)
  // 审核人候选来自角色表，并按当前中心过滤
  const reviewers = reviewerOptions(m, currentCenterId.value)
  const proj = project.value!
  const fullPath = `${proj.root}/${path}`

  const open = () => {
    if (!file.docId) {
      toast('该文件缺少编号，无法在 DocSys 中打开', 'error')
      return
    }
    window.open(viewerUrl(fullPath, file.name, file.docId), '_blank', 'noopener')
  }

  const del = async () => {
    if (!confirm(`确认删除文件「${file.name}」？此操作不可撤销。`)) return
    try {
      await deleteDoc(fullPath, file.name)
      await afterFileChange(path)
      toast('已删除', 'success')
    } catch (e) {
      toast(`删除失败：${(e as Error).message}`, 'error')
    }
  }

  return (
    <tr>
      <td>
        <span class={`pill ${r.status}`}>{STATUS_LABEL[r.status]}</span>
      </td>
      <td class="wrap">
        <a class="link" onClick={open} title={file.name}>
          📄 {file.name}
        </a>
      </td>
      <td>{file.version || '-'}</td>
      <td>{file.fileDate || '-'}</td>
      <td>{formatSize(file.size)}</td>
      <td>{file.uploader || '-'}</td>
      <td>{formatDate(file.uploadedAt) || '-'}</td>
      <td>
        <select
          disabled={!mayReview}
          value={r.reviewer}
          onChange={(e) => setReview(path, file.name, { reviewer: (e.currentTarget as HTMLSelectElement).value })}
        >
          <option value="">—</option>
          {reviewers.map((n) => (
            <option key={n} value={n}>{n}</option>
          ))}
          {/* 历史数据里的审核人可能已经不在角色表里了，保留住不然一存就被清掉 */}
          {r.reviewer && !reviewers.includes(r.reviewer) && (
            <option value={r.reviewer}>{r.reviewer}</option>
          )}
        </select>
      </td>
      <td>{r.reviewedAt ? formatDate(r.reviewedAt) : '-'}</td>
      <td>
        <select
          disabled={!mayReview}
          value={r.status}
          onChange={(e) =>
            setReview(path, file.name, { status: (e.currentTarget as HTMLSelectElement).value as ReviewStatus })
          }
        >
          <option value="pending">待审核</option>
          <option value="approved">已归档</option>
          <option value="rejected">已退回</option>
        </select>
      </td>
      <td class="wrap">
        {r.status === 'rejected' ? (
          <input
            disabled={!mayReview}
            placeholder="退回原因…"
            value={r.reason}
            onBlur={(e) => setReview(path, file.name, { reason: (e.currentTarget as HTMLInputElement).value })}
          />
        ) : (
          <span class="muted">-</span>
        )}
      </td>
      <td>{cra || '-'}</td>
      <td class="wrap">
        <input
          placeholder="备注…"
          value={note}
          onBlur={(e) => setFileNote(path, file.name, (e.currentTarget as HTMLInputElement).value)}
        />
      </td>
      <td>
        <div class="row">
          {r.status === 'rejected' && mayUpload && (
            <button
              class="btn sm"
              title="上传新版本替换被退回的文件"
              onClick={() => (uploadTarget.value = { path, replaceName: file.name })}
            >
              ♻️
            </button>
          )}
          {mayUpload && (
            <button class="btn sm danger" title="删除" onClick={del}>
              🗑
            </button>
          )}
        </div>
      </td>
    </tr>
  )
}

function PlaceholderRowView(props: { path: string; ph: Placeholder; cra: string; mayUpload: boolean }) {
  const { path, ph, cra, mayUpload } = props
  const annotated = !!ph.note.trim()
  return (
    <tr class="row-ph">
      <td>
        <span class={`pill ${annotated ? 'annotated' : 'missing'}`}>{annotated ? '已注释' : '缺失'}</span>
      </td>
      <td class="wrap">
        <span title="占位符：登记「这里应该有一份文件但还没有」">⭕ {ph.name}</span>
      </td>
      <td colSpan={5} class="muted">
        尚未上传
      </td>
      <td class="muted">-</td>
      <td class="muted">-</td>
      <td class="muted">-</td>
      <td class="muted">-</td>
      <td>{cra || '-'}</td>
      <td class="wrap">
        <input
          placeholder="缺失原因 / 注释…"
          value={ph.note}
          onBlur={(e) => setPlaceholderNote(path, ph.id, (e.currentTarget as HTMLInputElement).value)}
        />
      </td>
      <td>
        <div class="row">
          {mayUpload && (
            <button
              class="btn sm"
              title="补传该文件"
              onClick={() => (uploadTarget.value = { path, placeholderId: ph.id, placeholderName: ph.name })}
            >
              📤
            </button>
          )}
          {mayUpload && (
            <button
              class="btn sm danger"
              title="删除占位符"
              onClick={() => confirm(`删除占位符「${ph.name}」？`) && removePlaceholder(path, ph.id)}
            >
              🗑
            </button>
          )}
        </div>
      </td>
    </tr>
  )
}
