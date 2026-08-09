import { describe, expect, it } from 'vitest'
import {
  decodeJsonl,
  encodeJsonl,
  fileKey,
  fold,
  getPlaceholders,
  getReview,
  splitFileKey,
  type AnyEvent,
} from '../src/domain/events'

let seq = 0
function ev<K extends AnyEvent['k']>(by: string, ts: number, k: K, d: unknown): AnyEvent {
  return { id: `${by}#${String(++seq).padStart(9, '0')}`, ts, by, k, d } as AnyEvent
}

describe('fileKey', () => {
  it('往返一致，且路径里的空格不会造成歧义', () => {
    const k = fileKey('a/b c/d', '文件 名.pdf')
    expect(splitFileKey(k)).toEqual({ p: 'a/b c/d', f: '文件 名.pdf' })
  })
})

describe('fold — 审核状态', () => {
  it('局部更新：改审核人不清空状态', () => {
    const m = fold([
      ev('u1', 100, 'review.set', { p: 'd', f: 'a.pdf', status: 'approved' }),
      ev('u1', 200, 'review.set', { p: 'd', f: 'a.pdf', reviewer: '张三' }),
    ])
    const r = getReview(m, 'd', 'a.pdf')
    expect(r.status).toBe('approved')
    expect(r.reviewer).toBe('张三')
  })

  it('审核时间只在状态真正变化时刷新', () => {
    const m = fold([
      ev('u1', 100, 'review.set', { p: 'd', f: 'a.pdf', status: 'approved' }),
      ev('u1', 500, 'review.set', { p: 'd', f: 'a.pdf', reviewer: '李四' }),
    ])
    expect(getReview(m, 'd', 'a.pdf').reviewedAt).toBe(100)
  })

  it('记录状态变更的操作人', () => {
    const m = fold([ev('cra01', 100, 'review.set', { p: 'd', f: 'a.pdf', status: 'rejected' })])
    expect(getReview(m, 'd', 'a.pdf').reviewedBy).toBe('cra01')
  })

  it('后写的事件覆盖先写的（按时间戳而非到达顺序）', () => {
    const later = ev('u2', 300, 'review.set', { p: 'd', f: 'a.pdf', status: 'rejected' })
    const earlier = ev('u1', 100, 'review.set', { p: 'd', f: 'a.pdf', status: 'approved' })
    // 乱序输入
    expect(getReview(fold([later, earlier]), 'd', 'a.pdf').status).toBe('rejected')
    expect(getReview(fold([earlier, later]), 'd', 'a.pdf').status).toBe('rejected')
  })

  it('同毫秒事件靠 id 保持全序，结果与输入顺序无关', () => {
    const a = { id: 'u1#000000001', ts: 100, by: 'u1', k: 'review.set', d: { p: 'd', f: 'x', status: 'approved' } } as AnyEvent
    const b = { id: 'u2#000000001', ts: 100, by: 'u2', k: 'review.set', d: { p: 'd', f: 'x', status: 'rejected' } } as AnyEvent
    expect(getReview(fold([a, b]), 'd', 'x').status).toBe(getReview(fold([b, a]), 'd', 'x').status)
  })
})

describe('fold — 占位符', () => {
  it('注释挂在 id 上，与名字无关', () => {
    const m = fold([
      ev('u1', 100, 'ph.add', { p: 'd', id: 'ph1', name: '知情同意书' }),
      ev('u1', 200, 'ph.note', { p: 'd', id: 'ph1', text: '受试者已退出' }),
    ])
    expect(getPlaceholders(m, 'd')).toEqual([{ id: 'ph1', name: '知情同意书', note: '受试者已退出' }])
  })

  it('删除后不再出现', () => {
    const m = fold([
      ev('u1', 100, 'ph.add', { p: 'd', id: 'ph1', name: 'A' }),
      ev('u1', 200, 'ph.del', { p: 'd', id: 'ph1' }),
    ])
    expect(getPlaceholders(m, 'd')).toEqual([])
  })

  it('重复 add 同一 id 不会产生重复项（分片重复合并时的幂等保证）', () => {
    const e = ev('u1', 100, 'ph.add', { p: 'd', id: 'ph1', name: 'A' })
    expect(getPlaceholders(fold([e, e]), 'd')).toHaveLength(1)
  })
})

describe('fold — 集合类事件', () => {
  it('目录激活取最后一次整集快照', () => {
    const m = fold([
      ev('u1', 100, 'siteDirs.set', { names: ['a', 'b'] }),
      ev('u2', 200, 'siteDirs.set', { names: ['c'] }),
    ])
    expect([...(m.activeSiteDirs ?? [])]).toEqual(['c'])
  })

  it('未配置过时为 null（= 全部激活）', () => {
    expect(fold([]).activeSiteDirs).toBeNull()
  })

  it('快照按月份去重，后写覆盖', () => {
    const s1 = { month: '2024-01', ts: 1, trial: z(), sites: [] }
    const s2 = { month: '2024-01', ts: 2, trial: z(), sites: [] }
    const m = fold([ev('u1', 100, 'snapshot.add', { snapshot: s1 }), ev('u1', 200, 'snapshot.add', { snapshot: s2 })])
    expect(m.snapshots).toHaveLength(1)
    expect(m.snapshots[0]!.ts).toBe(2)
  })

  it('角色表会剔除非法权限值', () => {
    const m = fold([
      ev('u1', 100, 'roles.set', {
        roles: [{ account: 'a', name: 'A', centerId: '*', role: 'CRA', perms: ['view', 'hack'] }],
      }),
    ])
    expect(m.roles[0]!.perms).toEqual(['view'])
  })
})

describe('JSONL 编解码', () => {
  it('往返一致', () => {
    const events = [ev('u1', 100, 'file.note', { p: 'd', f: 'a', text: '备注' })]
    expect(decodeJsonl(encodeJsonl(events)).events).toEqual(events)
  })

  it('单行损坏不影响其余行 —— 这是选 JSONL 的主要理由', () => {
    const good = ev('u1', 100, 'file.note', { p: 'd', f: 'a', text: 'x' })
    const text = JSON.stringify(good) + '\n{"截断的坏行\n' + JSON.stringify(good)
    const r = decodeJsonl(text)
    expect(r.events).toHaveLength(2)
    expect(r.broken).toBe(1)
  })

  it('空文本返回空数组', () => {
    expect(decodeJsonl('').events).toEqual([])
  })
})

function z() {
  return { total: 0, approved: 0, pending: 0, rejected: 0, missing: 0, annotated: 0 }
}
