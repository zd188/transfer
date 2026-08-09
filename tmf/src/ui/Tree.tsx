import { getReview } from '../domain/events'
import { pathBasename } from '../domain/filename'
import {
  expanded,
  getTree,
  isPathActive,
  meta,
  openPath,
  selectedPath,
  toggleNode,
  treeVersion,
} from '../store/state'

/**
 * 目录树。
 *
 * 只渲染「已展开」的分支 —— 折叠的子树不进 DOM。原系统每次都把整棵树拼成
 * 一个大字符串塞进 innerHTML，节点一多就卡，且展开状态、滚动位置全得手动恢复。
 */
export function Tree(props: { root: string }) {
  treeVersion.value // 订阅目录内容变化
  const tree = getTree()
  if (!tree || !props.root) {
    return <div class="empty" style="padding:30px 12px;font-size:12px">请先选择项目</div>
  }
  return (
    <div class="tree">
      <TreeNode path={props.root} depth={0} />
    </div>
  )
}

function TreeNode(props: { path: string; depth: number }) {
  const { path, depth } = props
  const tree = getTree()
  const node = tree?.get(path)
  const isOpen = expanded.value.has(path)
  const isActive = selectedPath.value === path
  const hasChildren = !node || node.dirs.length > 0

  return (
    <>
      <div
        class={`tree-row${isActive ? ' active' : ''}`}
        style={`padding-left:${8 + depth * 14}px`}
        onClick={() => void openPath(path)}
        title={path}
      >
        <span
          class={`tree-caret${isOpen ? ' open' : ''}`}
          onClick={(e) => {
            e.stopPropagation()
            void toggleNode(path)
          }}
        >
          {hasChildren ? '▶' : ''}
        </span>
        <span class="tree-name">
          {isOpen ? '📂' : '📁'} {pathBasename(path)}
        </span>
        <TreeTag path={path} />
      </div>

      {isOpen &&
        (node ? (
          node.dirs
            .filter((d) => isPathActive(`${path}/${d}`))
            .map((d) => <TreeNode key={d} path={`${path}/${d}`} depth={depth + 1} />)
        ) : (
          <div class="muted" style={`padding:4px 0 4px ${8 + (depth + 1) * 14}px;font-size:11px`}>
            <span class="spinner dark" /> 载入中…
          </div>
        ))}
    </>
  )
}

/** 叶子目录上标注文件数与待办数，让人一眼看出哪里没做完 */
function TreeTag(props: { path: string }) {
  const node = getTree()?.get(props.path)
  if (!node || node.dirs.length > 0) return null

  const m = meta.value
  const phs = m.placeholders.get(props.path) ?? []
  const missing = phs.filter((p) => !p.note.trim()).length
  const rejected = node.files.filter((f) => getReview(m, props.path, f.name).status === 'rejected').length

  if (!node.files.length && !phs.length) return <span class="tree-tag">空</span>
  return (
    <span class="tree-tag">
      {node.files.length > 0 && `${node.files.length}`}
      {rejected > 0 && <span style="color:var(--danger)"> ⚠{rejected}</span>}
      {missing > 0 && <span style="color:var(--warning)"> ○{missing}</span>}
    </span>
  )
}
