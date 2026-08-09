import { useSignal } from '@preact/signals'
import { ALL_CENTERS, isAdmin, isConfigured, PROJECT_LEVEL } from '../domain/permissions'
import type { Perm, Role } from '../domain/types'
import {
  getTree,
  meta,
  project,
  saveActiveSiteDirs,
  saveReviewers,
  saveRoles,
  siteDir,
  toast,
  treeVersion,
  user,
} from '../store/state'
import { Modal } from './common'
import { activationOpen, selfTestOpen, settingsOpen } from './modals'

const PERM_LABEL: Record<Perm, string> = { view: '查看', upload: '上传', review: '审核', admin: '管理员' }
const ALL_PERMS: Perm[] = ['view', 'upload', 'review', 'admin']

export function Settings() {
  if (!settingsOpen.value) return null
  const m = meta.value
  const admin = isAdmin(m, user.value)

  return (
    <Modal
      title="⚙️ 系统设置"
      subtitle={project.value ? `当前项目：${project.value.code}` : '未选择项目'}
      wide
      onClose={() => (settingsOpen.value = false)}
    >
      {!isConfigured(m) && (
        <div class="banner warn">
          尚未配置任何管理员，当前所有登录用户都拥有全部权限。请在下方「角色权限」中至少指定一名管理员。
        </div>
      )}

      <ReviewerSection />
      <hr style="border:none;border-top:1px solid var(--border);margin:18px 0" />
      <RolesSection canEdit={admin} />
      <hr style="border:none;border-top:1px solid var(--border);margin:18px 0" />

      <div class="row wrap">
        <button class="btn" onClick={() => (activationOpen.value = true)}>📋 Site 目录激活</button>
        <button class="btn" onClick={() => (selfTestOpen.value = true)} title="逐个探测 MxsDoc 接口，排查部署问题">
          🩺 接口自检
        </button>
      </div>
      <div class="muted" style="font-size:11px;margin-top:8px">
        目录激活：控制各中心下哪些子目录参与展示与统计（不适用的目录取消勾选后不再计入缺失）。
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------

function ReviewerSection() {
  const m = meta.value
  const text = useSignal(m.reviewers.join('\n'))
  return (
    <div>
      <div class="section-title" style="font-size:14px">👥 审核人选项</div>
      <div class="field">
        <label>一行一个。留空时自动使用角色表里有审核权限的人。</label>
        <textarea
          rows={4}
          value={text.value}
          onInput={(e) => (text.value = (e.currentTarget as HTMLTextAreaElement).value)}
          placeholder={'张审核\n王审核\n李审核'}
        />
      </div>
      <div class="right">
        <button
          class="btn primary sm"
          onClick={() => saveReviewers(text.value.split('\n').map((s) => s.trim()).filter(Boolean))}
        >
          💾 保存审核人
        </button>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------

function RolesSection(props: { canEdit: boolean }) {
  const m = meta.value
  const rows = useSignal<Role[]>(m.roles.map((r) => ({ ...r, perms: [...r.perms] })))

  const update = (i: number, patch: Partial<Role>) => {
    rows.value = rows.value.map((r, idx) => (idx === i ? { ...r, ...patch } : r))
  }
  const togglePerm = (i: number, p: Perm) => {
    const cur = rows.value[i]!
    const has = cur.perms.includes(p)
    update(i, { perms: has ? cur.perms.filter((x) => x !== p) : [...cur.perms, p] })
  }

  const importFile = async (file: File) => {
    try {
      const parsed = file.name.toLowerCase().endsWith('.csv')
        ? parseCsvRoles(await file.text())
        : await parseXlsxRoles(file)
      if (!parsed.length) {
        toast('未从文件中解析出任何角色行', 'error')
        return
      }
      rows.value = parsed
      toast(`已解析 ${parsed.length} 条角色，请确认后点击保存`, 'success')
    } catch (e) {
      toast(`导入失败：${(e as Error).message}。可在 Excel 中「另存为 CSV」后再导入。`, 'error')
    }
  }

  return (
    <div>
      <div class="section-title" style="font-size:14px">
        🔑 角色权限
        <span class="section-count">{rows.value.length} 条</span>
        <span style="flex:1" />
        {props.canEdit && (
          <>
            <label class="btn sm" style="cursor:pointer">
              📥 导入
              <input
                type="file"
                accept=".xlsx,.xls,.csv"
                style="display:none"
                onChange={(e) => {
                  const f = (e.currentTarget as HTMLInputElement).files?.[0]
                  if (f) void importFile(f)
                }}
              />
            </label>
            <button class="btn sm" onClick={() => exportCsv(rows.value)}>📤 导出 CSV</button>
            <button
              class="btn sm"
              onClick={() =>
                (rows.value = [
                  ...rows.value,
                  { account: '', name: '', centerId: ALL_CENTERS, role: '', perms: ['view'] },
                ])
              }
            >
              + 新增
            </button>
          </>
        )}
      </div>

      {!props.canEdit && <div class="banner warn">只有管理员可以修改角色权限，当前为只读。</div>}

      <div class="table-wrap" style="max-height:34vh;overflow:auto">
        <table class="files">
          <thead>
            <tr>
              <th style="width:110px">账号</th>
              <th style="width:90px">姓名</th>
              <th style="width:110px">中心编号</th>
              <th style="width:80px">岗位</th>
              <th>权限</th>
              <th style="width:44px" />
            </tr>
          </thead>
          <tbody>
            {rows.value.map((r, i) => (
              <tr key={i}>
                <td>
                  <input
                    disabled={!props.canEdit}
                    value={r.account}
                    onInput={(e) => update(i, { account: (e.currentTarget as HTMLInputElement).value })}
                  />
                </td>
                <td>
                  <input
                    disabled={!props.canEdit}
                    value={r.name}
                    onInput={(e) => update(i, { name: (e.currentTarget as HTMLInputElement).value })}
                  />
                </td>
                <td>
                  <input
                    disabled={!props.canEdit}
                    value={r.centerId}
                    placeholder={`${ALL_CENTERS} 或 site01`}
                    title={`${ALL_CENTERS}=全部中心；${PROJECT_LEVEL}=项目层`}
                    onInput={(e) => update(i, { centerId: (e.currentTarget as HTMLInputElement).value })}
                  />
                </td>
                <td>
                  <input
                    disabled={!props.canEdit}
                    value={r.role}
                    placeholder="CRA"
                    onInput={(e) => update(i, { role: (e.currentTarget as HTMLInputElement).value })}
                  />
                </td>
                <td style="white-space:nowrap">
                  {ALL_PERMS.map((p) => (
                    <label key={p} style="margin-right:10px;font-size:11px;cursor:pointer">
                      <input
                        type="checkbox"
                        disabled={!props.canEdit}
                        checked={r.perms.includes(p)}
                        onChange={() => togglePerm(i, p)}
                      />{' '}
                      {PERM_LABEL[p]}
                    </label>
                  ))}
                </td>
                <td>
                  {props.canEdit && (
                    <button
                      class="btn sm danger"
                      onClick={() => (rows.value = rows.value.filter((_, idx) => idx !== i))}
                    >
                      🗑
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {!rows.value.length && (
              <tr>
                <td colSpan={6} class="muted" style="text-align:center;padding:16px">
                  尚未配置角色
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {props.canEdit && (
        <div class="right" style="margin-top:10px">
          <button class="btn primary sm" onClick={() => saveRoles(rows.value.filter((r) => r.account.trim()))}>
            💾 保存角色权限
          </button>
        </div>
      )}
      <div class="muted" style="font-size:11px;margin-top:6px">
        ⚠️ 这是客户端软权限，只控制按钮显隐，不构成安全边界。真正的强制需要服务端参与。
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 角色导入导出
// ---------------------------------------------------------------------------

const PERM_FROM_CN: Record<string, Perm> = {
  查看: 'view', 只读: 'view', view: 'view',
  上传: 'upload', upload: 'upload',
  审核: 'review', review: 'review',
  管理员: 'admin', 管理: 'admin', admin: 'admin',
}

function rowsToRoles(rows: string[][]): Role[] {
  const out: Role[] = []
  for (const raw of rows) {
    const [account, name, centerId, role, permStr] = raw.map((c) => String(c ?? '').trim())
    if (!account || account === '账号') continue // 跳过表头
    const perms = (permStr || '查看')
      .split(/[,，、/]/)
      .map((s) => PERM_FROM_CN[s.trim()])
      .filter((p): p is Perm => !!p)
    out.push({
      account,
      name: name ?? '',
      centerId: centerId || ALL_CENTERS,
      role: role ?? '',
      perms: perms.length ? perms : ['view'],
    })
  }
  return out
}

function parseCsvRoles(text: string): Role[] {
  const rows = text
    .replace(/^﻿/, '')
    .split(/\r?\n/)
    .filter((l) => l.trim())
    .map((l) => l.split(',').map((c) => c.replace(/^"|"$/g, '')))
  return rowsToRoles(rows)
}

/**
 * xlsx.full.min.js 有 945KB，而它只在管理员导入 Excel 角色表时才用得到。
 * 所以不打进主包（否则首屏要多下 900 多 KB），改成按需插 script 标签加载。
 * 加载失败也不影响使用 —— CSV 导入是零依赖的等价路径。
 */
async function loadXlsx(): Promise<any> {
  const w = window as unknown as { XLSX?: any }
  if (w.XLSX) return w.XLSX
  await new Promise<void>((resolve, reject) => {
    const s = document.createElement('script')
    s.src = new URL('./xlsx.full.min.js', document.baseURI).href
    s.onload = () => resolve()
    s.onerror = () => reject(new Error('未能加载 xlsx.full.min.js，请确认它与 index.html 放在同一目录'))
    document.head.appendChild(s)
  })
  if (!w.XLSX) throw new Error('Excel 解析库加载后未注册全局对象')
  return w.XLSX
}

async function parseXlsxRoles(file: File): Promise<Role[]> {
  const XLSX = await loadXlsx()
  const wb = XLSX.read(await file.arrayBuffer(), { type: 'array' })
  const sheet = wb.Sheets[wb.SheetNames[0]]
  const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, raw: false }) as string[][]
  return rowsToRoles(rows)
}

function exportCsv(roles: Role[]): void {
  const head = '账号,姓名,中心编号,岗位,权限'
  const body = roles
    .map((r) => [r.account, r.name, r.centerId, r.role, r.perms.map((p) => PERM_LABEL[p]).join('、')].join(','))
    .join('\n')
  const blob = new Blob(['﻿' + head + '\n' + body], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `角色权限-${project.value?.code ?? 'tmf'}.csv`
  a.click()
  URL.revokeObjectURL(a.href)
}

// ---------------------------------------------------------------------------
// Site 目录激活
// ---------------------------------------------------------------------------

export function ActivationModal() {
  if (!activationOpen.value) return null
  treeVersion.value

  const tree = getTree()
  const sd = siteDir.value
  const m = meta.value

  // 所有中心下出现过的子目录名（各中心结构一致，按名字统一生效）
  const names = new Set<string>()
  if (tree && sd) {
    for (const [path, node] of tree.index) {
      if (path === sd || !path.startsWith(sd + '/')) continue
      const depth = path.slice(sd.length + 1).split('/').length
      if (depth >= 1) for (const d of node.dirs) names.add(d)
    }
  }
  const all = [...names].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  const checked = useSignal<Set<string>>(new Set(m.activeSiteDirs ?? all))

  const toggle = (n: string) => {
    const next = new Set(checked.value)
    next.has(n) ? next.delete(n) : next.add(n)
    checked.value = next
  }

  return (
    <Modal
      title="📋 Site 目录激活"
      subtitle="取消勾选的目录将在所有中心隐藏，且不计入统计（视为「本项目不适用」）"
      wide
      onClose={() => (activationOpen.value = false)}
      footer={
        <>
          <button class="btn" onClick={() => (checked.value = new Set(all))}>全选</button>
          <button class="btn" onClick={() => (checked.value = new Set())}>全不选</button>
          <span style="flex:1" />
          <button class="btn" onClick={() => (activationOpen.value = false)}>取消</button>
          <button
            class="btn primary"
            onClick={() => {
              saveActiveSiteDirs([...checked.value])
              activationOpen.value = false
            }}
          >
            💾 保存并应用
          </button>
        </>
      }
    >
      {!all.length ? (
        <div class="muted">尚未扫描到中心子目录，请先在「可视化面板」执行一次扫描。</div>
      ) : (
        <div style="columns:2;column-gap:20px">
          {all.map((n) => (
            <label key={n} class="row" style="font-size:13px;padding:3px 0;break-inside:avoid;cursor:pointer">
              <input type="checkbox" checked={checked.value.has(n)} onChange={() => toggle(n)} />
              <span>{n}</span>
            </label>
          ))}
        </div>
      )}
    </Modal>
  )
}
