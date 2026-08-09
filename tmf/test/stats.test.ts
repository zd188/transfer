import { describe, expect, it } from 'vitest'
import { fold, type AnyEvent } from '../src/domain/events'
import { collectStats, computeRates, statsOfDir } from '../src/domain/stats'
import type { DirNode, FileRow, TreeIndex } from '../src/domain/types'

let seq = 0
function ev<K extends AnyEvent['k']>(k: K, d: unknown): AnyEvent {
  return { id: `u1#${String(++seq).padStart(9, '0')}`, ts: ++seq, by: 'u1', k, d } as AnyEvent
}

function file(name: string): FileRow {
  return { name, size: 1, docId: '1', version: '', fileDate: '', uploader: 'u', uploadedAt: 0 }
}

function node(path: string, dirs: string[], files: string[]): DirNode {
  return { path, dirs, files: files.map(file), fetchedAt: 0 }
}

function tree(...nodes: DirNode[]): TreeIndex {
  return new Map(nodes.map((n) => [n.path, n]))
}

describe('statsOfDir', () => {
  it('未审核的文件计为待审核', () => {
    const s = statsOfDir(tree(node('T', [], ['a.pdf', 'b.pdf'])), fold([]), 'T')
    expect(s).toMatchObject({ total: 2, pending: 2, approved: 0, rejected: 0 })
  })

  it('按审核状态分类', () => {
    const meta = fold([
      ev('review.set', { p: 'T', f: 'a.pdf', status: 'approved' }),
      ev('review.set', { p: 'T', f: 'b.pdf', status: 'rejected' }),
    ])
    expect(statsOfDir(tree(node('T', [], ['a.pdf', 'b.pdf', 'c.pdf'])), meta, 'T')).toMatchObject({
      total: 3,
      approved: 1,
      rejected: 1,
      pending: 1,
    })
  })

  it('占位符按有无注释分为缺失/已注释，且不计入 total', () => {
    const meta = fold([
      ev('ph.add', { p: 'T', id: 'p1', name: 'X' }),
      ev('ph.add', { p: 'T', id: 'p2', name: 'Y' }),
      ev('ph.note', { p: 'T', id: 'p2', text: '不适用' }),
    ])
    expect(statsOfDir(tree(node('T', [], [])), meta, 'T')).toMatchObject({
      total: 0,
      missing: 1,
      annotated: 1,
    })
  })
})

describe('collectStats', () => {
  const t = tree(
    node('T', ['s1', 's2'], ['root.pdf']),
    node('T/s1', [], ['a.pdf']),
    node('T/s2', [], ['b.pdf', 'c.pdf']),
    node('Other', [], ['x.pdf']),
  )

  it('递归汇总子树，且不越界到兄弟目录', () => {
    expect(collectStats(t, fold([]), 'T').total).toBe(4)
  })

  it('前缀匹配不会误伤同前缀的兄弟目录', () => {
    const t2 = tree(node('T', [], ['a.pdf']), node('TT', [], ['b.pdf', 'c.pdf']))
    expect(collectStats(t2, fold([]), 'T').total).toBe(1)
  })

  it('exclude 谓词可以把未激活目录排除在统计外', () => {
    expect(collectStats(t, fold([]), 'T', (p) => p === 'T/s2').total).toBe(2)
  })

  it('尚未抓取到树里的目录上的占位符也会被统计', () => {
    const meta = fold([ev('ph.add', { p: 'T/未加载', id: 'p1', name: 'Z' })])
    expect(collectStats(t, meta, 'T').missing).toBe(1)
  })
})

describe('computeRates', () => {
  it('应有文件数 = 实际文件 + 缺失占位符', () => {
    const r = computeRates({ total: 8, approved: 4, pending: 4, rejected: 0, missing: 2, annotated: 0 })
    expect(r.expected).toBe(10)
    expect(r.archived).toBeCloseTo(0.4)
    expect(r.complete).toBeCloseTo(0.8)
  })

  it('分母为 0 时不产生 NaN', () => {
    const r = computeRates({ total: 0, approved: 0, pending: 0, rejected: 0, missing: 0, annotated: 0 })
    expect(r.archived).toBe(0)
    expect(r.complete).toBe(0)
  })
})
