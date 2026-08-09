import type { ComponentChildren } from 'preact'
import { sync, toasts } from '../store/state'

export function Toasts() {
  return (
    <div class="toasts">
      {toasts.value.map((t) => (
        <div key={t.id} class={`toast ${t.kind}`}>
          {t.text}
        </div>
      ))}
    </div>
  )
}

export function Modal(props: {
  title: string
  subtitle?: string
  wide?: boolean
  onClose: () => void
  footer?: ComponentChildren
  children: ComponentChildren
}) {
  return (
    <div class="overlay" onClick={props.onClose}>
      <div class={`modal${props.wide ? ' wide' : ''}`} onClick={(e) => e.stopPropagation()}>
        <div class="modal-head">
          <h3>{props.title}</h3>
          {props.subtitle && <p>{props.subtitle}</p>}
        </div>
        <div class="modal-body">{props.children}</div>
        <div class="modal-foot">{props.footer ?? <button class="btn" onClick={props.onClose}>关闭</button>}</div>
      </div>
    </div>
  )
}

export function Empty(props: { icon?: string; title: string; hint?: string }) {
  return (
    <div class="empty">
      <div class="icon">{props.icon ?? '📋'}</div>
      <h3 style="margin:0 0 6px;font-size:15px;color:var(--text-2)">{props.title}</h3>
      {props.hint && <p style="margin:0;font-size:12px">{props.hint}</p>}
    </div>
  )
}

/**
 * 同步状态指示。
 * 这是新架构里最需要被用户看见的一件事：审核数据是共享的、正在保存 / 保存失败 / 未同步。
 * 原系统写 localStorage 永远「成功」，用户根本不知道数据没出过自己的浏览器。
 */
export function SyncBadge(props: { onRetry: () => void; onRefresh: () => void }) {
  const s = sync.value
  const map = {
    idle: { dot: 'ok', text: s.pending ? `${s.pending} 项待保存` : '已同步' },
    loading: { dot: 'warn', text: '载入中…' },
    saving: { dot: 'warn', text: '保存中…' },
    error: { dot: 'err', text: '保存失败' },
    'local-only': { dot: 'warn', text: '本机模式' },
  } as const
  const v = map[s.status]
  return (
    <span
      class="badge"
      title={s.message || (s.lastSyncedAt ? `上次同步 ${new Date(s.lastSyncedAt).toLocaleTimeString('zh-CN')}` : '')}
      onClick={() => (s.status === 'error' ? props.onRetry() : props.onRefresh())}
      style="cursor:pointer"
    >
      <span class={`dot ${v.dot}`} />
      {v.text}
    </span>
  )
}
