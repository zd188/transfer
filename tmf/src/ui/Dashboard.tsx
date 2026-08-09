import { useSignal } from '@preact/signals'
import { computeRates, pct } from '../domain/stats'
import type { SiteStats, Snapshot, Stats } from '../domain/types'
import {
  archiveNow,
  cancelScan,
  meta,
  overallStats,
  scan,
  scanAll,
  siteStats,
  trialStats,
} from '../store/state'
import { Empty } from './common'

export function Dashboard() {
  const overall = overallStats.value
  const s = scan.value

  return (
    <>
      <div class="card scanbar">
        {s.running ? (
          <>
            <span class="spinner dark" />
            <span>正在扫描 {s.done}/{s.found} 个目录</span>
            <div class="progress">
              <i style={`width:${s.found ? (s.done / s.found) * 100 : 0}%`} />
            </div>
            <span class="muted mono" style="max-width:280px;overflow:hidden;text-overflow:ellipsis">{s.message}</span>
            <button class="btn sm" onClick={cancelScan}>取消</button>
          </>
        ) : (
          <>
            <span>{s.message || '尚未扫描'}</span>
            <span style="flex:1" />
            <button class="btn sm" onClick={() => void scanAll(false)}>🔄 扫描</button>
            <button class="btn sm" onClick={() => void scanAll(true)} title="忽略缓存，重新读取全部目录">
              ♻️ 强制重扫
            </button>
            <button class="btn sm" onClick={archiveNow} title="把当前统计存为本月快照，用于趋势对比">
              📌 存档本月
            </button>
          </>
        )}
      </div>

      {!overall ? (
        <Empty icon="📊" title="还没有统计数据" hint="点击上方「扫描」读取项目目录后生成" />
      ) : (
        <>
          <Kpis stats={overall} />
          <div class="card" style="padding:14px 16px;margin-bottom:18px">
            <div class="section-title" style="font-size:14px;margin-bottom:10px">📈 归档率趋势</div>
            <Trend snapshots={meta.value.snapshots} />
          </div>
          <SiteTable trial={trialStats.value} sites={siteStats.value} />
        </>
      )}
    </>
  )
}

function Kpis(props: { stats: Stats }) {
  const s = props.stats
  const r = computeRates(s)
  const cards: { label: string; value: string; sub?: string }[] = [
    { label: '应有文件', value: String(r.expected), sub: `实际 ${s.total} + 缺失 ${s.missing}` },
    { label: '已归档', value: String(s.approved), sub: `归档率 ${pct(r.archived)}` },
    { label: '待审核', value: String(s.pending) },
    { label: '已退回', value: String(s.rejected) },
    { label: '缺失文件', value: String(s.missing), sub: `已注释 ${s.annotated}` },
    { label: '完整率', value: pct(r.complete) },
  ]
  return (
    <>
      <div class="kpis">
        {cards.map((c) => (
          <div class="card kpi" key={c.label}>
            <div class="label">{c.label}</div>
            <div class="value">{c.value}</div>
            {c.sub && <div class="sub">{c.sub}</div>}
          </div>
        ))}
      </div>
      <div class="card" style="padding:14px 16px;margin-bottom:18px">
        <div class="row" style="font-size:12px;margin-bottom:8px">
          <span>整体构成</span>
          <span class="muted" style="margin-left:auto">
            已归档 {s.approved} · 待审核 {s.pending} · 已退回 {s.rejected} · 缺失 {s.missing}
          </span>
        </div>
        <StatusBarView stats={s} />
      </div>
    </>
  )
}

function StatusBarView(props: { stats: Stats }) {
  const s = props.stats
  const total = s.approved + s.pending + s.rejected + s.missing || 1
  const w = (n: number) => `${(n / total) * 100}%`
  return (
    <div class="bar">
      <i class="approved" style={`width:${w(s.approved)}`} title={`已归档 ${s.approved}`} />
      <i class="pending" style={`width:${w(s.pending)}`} title={`待审核 ${s.pending}`} />
      <i class="rejected" style={`width:${w(s.rejected)}`} title={`已退回 ${s.rejected}`} />
      <i class="missing" style={`width:${w(s.missing)}`} title={`缺失 ${s.missing}`} />
    </div>
  )
}

/** 归档率趋势。纯 SVG，不引图表库 —— 一条折线不值得几十 KB 依赖。 */
function Trend(props: { snapshots: Snapshot[] }) {
  const snaps = props.snapshots
  if (snaps.length < 2) {
    return <div class="muted" style="font-size:12px;padding:16px 0">至少需要 2 个月的存档才能显示趋势（当前 {snaps.length} 个）</div>
  }

  const W = 640
  const H = 180
  const PAD = { l: 40, r: 12, t: 12, b: 26 }
  const pts = snaps.map((s) => {
    const all = s.sites.reduce((acc, x) => addStats(acc, x.stats), s.trial)
    return { month: s.month, rate: computeRates(all).archived }
  })
  const x = (i: number) => PAD.l + (i * (W - PAD.l - PAD.r)) / Math.max(1, pts.length - 1)
  const y = (v: number) => PAD.t + (1 - v) * (H - PAD.t - PAD.b)
  const path = pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.rate).toFixed(1)}`).join(' ')

  return (
    <svg class="trend" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet">
      {[0, 0.25, 0.5, 0.75, 1].map((g) => (
        <g key={g}>
          <line x1={PAD.l} x2={W - PAD.r} y1={y(g)} y2={y(g)} stroke="#eceef5" />
          <text x={PAD.l - 6} y={y(g) + 4} text-anchor="end" font-size="10" fill="#9aa2b1">
            {(g * 100).toFixed(0)}%
          </text>
        </g>
      ))}
      <path d={path} fill="none" stroke="var(--primary)" stroke-width="2" />
      {pts.map((p, i) => (
        <g key={p.month}>
          <circle cx={x(i)} cy={y(p.rate)} r="3.5" fill="var(--primary)" />
          <title>{`${p.month}：${pct(p.rate)}`}</title>
          <text x={x(i)} y={H - 8} text-anchor="middle" font-size="10" fill="#9aa2b1">
            {p.month.slice(2)}
          </text>
        </g>
      ))}
    </svg>
  )
}

function addStats(a: Stats, b: Stats): Stats {
  return {
    total: a.total + b.total,
    approved: a.approved + b.approved,
    pending: a.pending + b.pending,
    rejected: a.rejected + b.rejected,
    missing: a.missing + b.missing,
    annotated: a.annotated + b.annotated,
  }
}

type SortKey = 'name' | 'expected' | 'approved' | 'pending' | 'rejected' | 'missing' | 'rate'

function SiteTable(props: { trial: Stats | null; sites: SiteStats[] }) {
  const sortKey = useSignal<SortKey>('name')
  const asc = useSignal(true)

  const rows = props.sites.slice().sort((a, b) => {
    const dir = asc.value ? 1 : -1
    const k = sortKey.value
    if (k === 'name') return a.displayName.localeCompare(b.displayName, 'zh-CN', { numeric: true }) * dir
    if (k === 'expected') return (computeRates(a.stats).expected - computeRates(b.stats).expected) * dir
    if (k === 'rate') return (computeRates(a.stats).archived - computeRates(b.stats).archived) * dir
    return (a.stats[k] - b.stats[k]) * dir
  })

  const head = (key: SortKey, label: string, num = true) => (
    <th
      class={num ? 'num' : undefined}
      onClick={() => {
        if (sortKey.value === key) asc.value = !asc.value
        else {
          sortKey.value = key
          asc.value = true
        }
      }}
    >
      {label}
      {sortKey.value === key && (asc.value ? ' ▲' : ' ▼')}
    </th>
  )

  return (
    <div class="card" style="overflow:hidden">
      <div style="padding:12px 16px;font-weight:600;font-size:14px">🏥 各中心明细</div>
      <div style="overflow-x:auto">
        <table class="dash-table">
          <thead>
            <tr>
              {head('name', '中心', false)}
              {head('expected', '应有')}
              {head('approved', '已归档')}
              {head('pending', '待审核')}
              {head('rejected', '已退回')}
              {head('missing', '缺失')}
              {head('rate', '归档率')}
              <th style="width:140px">构成</th>
            </tr>
          </thead>
          <tbody>
            {props.trial && (
              <tr style="background:#fafbff">
                <td><b>项目层（Trial）</b></td>
                <StatCells stats={props.trial} />
              </tr>
            )}
            {rows.map((s) => (
              <tr key={s.name}>
                <td title={s.name}>{s.displayName}</td>
                <StatCells stats={s.stats} />
              </tr>
            ))}
            {!rows.length && (
              <tr>
                <td colSpan={8} class="muted" style="text-align:center;padding:20px">未发现中心目录</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function StatCells(props: { stats: Stats }) {
  const s = props.stats
  const r = computeRates(s)
  return (
    <>
      <td class="num">{r.expected}</td>
      <td class="num" style="color:var(--success)">{s.approved}</td>
      <td class="num" style="color:var(--warning)">{s.pending}</td>
      <td class="num" style={s.rejected ? 'color:var(--danger)' : ''}>{s.rejected}</td>
      <td class="num">{s.missing}</td>
      <td class="num"><b>{pct(r.archived)}</b></td>
      <td><StatusBarView stats={s} /></td>
    </>
  )
}
