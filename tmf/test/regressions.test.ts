// @vitest-environment jsdom

/**
 * 回归用例：这里每一条都对应一个真实出过的线上问题，删之前先确认问题不会再来。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { FakeDocSys } from './fake-docsys'

let fake: FakeDocSys

beforeEach(() => {
  fake = new FakeDocSys()
  // 假接口是同步返回的，会掩盖并发问题；真实网盘有延迟，这里补上
  const inner = fake.handler
  globalThis.fetch = (async (...a: Parameters<typeof inner>) => {
    await new Promise((r) => setTimeout(r, 15))
    return inner(...a)
  }) as typeof fetch
  localStorage.clear()
  sessionStorage.clear()
  vi.resetModules() // signals 是模块级单例，每个用例都要全新的
})

describe('项目发现', () => {
  /**
   * 曾经：listDir 内部已经占了一个并发闸门槽位，调用方又用 netPool.map 在外面再占一次。
   * 闸门不可重入 —— 外层任务占满全部槽位、又都在等内层的槽，整个扫描永远不返回，
   * 表现是项目下拉框一直是空的。根目录文件夹一多必现，所以这里放 12 个。
   */
  it('根目录有很多一级文件夹时，扫描不会卡死', async () => {
    const roots = Array.from({ length: 12 }, (_, i) => `部门${i}`)
    fake.dirs.set('', roots.map((n) => ({ name: n, type: 2 as const })))
    for (const r of roots) fake.dirs.set(r, [])
    fake.dirs.set('部门3', [{ name: 'TMF', type: 2 }])
    fake.dirs.set('部门3/TMF', [{ name: 'ABC-123项目-eTMF', type: 2 }])
    fake.dirs.set('部门3/TMF/ABC-123项目-eTMF', [])

    const { session } = await import('../src/api/session')
    await session.login('cra01', 'pwd')
    const state = await import('../src/store/state')

    const timeout = new Promise((_, rej) =>
      setTimeout(() => rej(new Error('discoverProjects 超时未返回（并发闸门死锁？）')), 4000),
    )
    await Promise.race([state.discoverProjects(), timeout])

    // 代号 = 「项目」二字之前的部分
    expect(state.projects.value.map((p) => p.code)).toEqual(['ABC-123'])
  }, 10000)
})

describe('Site 目录激活', () => {
  const SITE = '临床试验中心特定文件夹（TMF Site）'

  it('全不选之后，中心下的子目录判为未激活', async () => {
    const state = await import('../src/store/state')
    const { emptyMeta } = await import('../src/domain/events')

    state.siteDir.value = SITE
    const m = emptyMeta()
    m.activeSiteDirs = new Set()
    state.meta.value = m

    expect(state.isPathActive(`${SITE}/TMF-site01-协和医院`)).toBe(true) // 中心本身始终显示
    expect(state.isPathActive(`${SITE}/TMF-site01-协和医院/01 伦理文件`)).toBe(false)
    expect(state.isPathActive(`${SITE}/TMF-site01-协和医院/01 伦理文件/子目录`)).toBe(false)
  })

  it('从未配置过时视为全部激活', async () => {
    const state = await import('../src/store/state')
    const { emptyMeta } = await import('../src/domain/events')

    state.siteDir.value = SITE
    state.meta.value = emptyMeta() // activeSiteDirs = null
    expect(state.isPathActive(`${SITE}/TMF-site01-协和医院/01 伦理文件`)).toBe(true)
  })

  it('只勾选部分目录时，未勾选的不激活', async () => {
    const state = await import('../src/store/state')
    const { emptyMeta } = await import('../src/domain/events')

    state.siteDir.value = SITE
    const m = emptyMeta()
    m.activeSiteDirs = new Set(['01 伦理文件'])
    state.meta.value = m

    expect(state.isPathActive(`${SITE}/TMF-site01-协和医院/01 伦理文件`)).toBe(true)
    expect(state.isPathActive(`${SITE}/TMF-site01-协和医院/02 研究者文件`)).toBe(false)
  })
})
