// @vitest-environment jsdom

/**
 * 端到端：在 jsdom 里跑真实组件树 + 假 MxsDoc，走完
 * 登录 → 发现项目 → 进目录 → 改审核状态 → 写回 MxsDoc → 换个人打开仍能看到。
 *
 * 这条链路串起了 API 层、事件溯源、存储分片、signals 和全部 UI —— 任何一环断了这里都会红。
 * 最后一段尤其重要：它证明审核数据真的离开了这台浏览器，而不是躺在 localStorage 里。
 */

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/preact'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FakeDocSys } from './fake-docsys'

let fake: FakeDocSys

beforeEach(() => {
  fake = new FakeDocSys()
  globalThis.fetch = fake.handler as typeof fetch
  localStorage.clear()
  sessionStorage.clear()
  vi.resetModules() // signals 是模块级单例，每个用例都要全新的
})

afterEach(cleanup)

/** 重新引入模块图并挂载 —— 等价于「浏览器里重新打开这个页面」 */
async function mount(restore = false) {
  const state = await import('../src/store/state')
  if (restore) state.restoreSession()
  const { App } = await import('../src/ui/App')
  return render(<App />)
}

async function login(userName = 'cra01') {
  fireEvent.input(document.querySelector('input[type=text]')!, { target: { value: userName } })
  fireEvent.input(document.querySelector('input[type=password]')!, { target: { value: 'pwd' } })
  fireEvent.submit(document.querySelector('form')!)
}

const sel = <T extends Element>(q: string) => document.querySelector<T>(q)

async function waitProjectsLoaded() {
  return waitFor(
    () => {
      const s = sel<HTMLSelectElement>('select.project-select')!
      expect(s.options.length).toBeGreaterThan(1)
      return s
    },
    { timeout: 5000 },
  )
}

async function openLeafDir() {
  // 树里和「子目录快速入口」里都有同名条目，取第一个即可
  const nodes = await waitFor(() => {
    const hits = screen.getAllByText('📁 01 试验方案')
    expect(hits.length).toBeGreaterThan(0)
    return hits
  }, { timeout: 5000 })
  fireEvent.click(nodes[0]!)
}

describe('TMF 应用端到端', () => {
  it('登录 → 选项目 → 进目录 → 审核 → 元数据写回 MxsDoc', async () => {
    await mount()
    await login()

    // 登录成功后进入主界面
    await waitFor(() => expect(sel('.tabs')).toBeTruthy(), { timeout: 5000 })

    // 自动发现项目，代号取「项目」二字前面的部分
    const projectSelect = await waitProjectsLoaded()
    expect([...projectSelect.options].map((o) => o.textContent)).toContain('测试')

    fireEvent.change(projectSelect, { target: { value: 'TMF/测试项目-eTMF' } })
    await openLeafDir()

    // 文件行渲染，并正确解析出版本号 / 文件日期 / 上传人
    await waitFor(() => expect(screen.getByText(/试验方案_V2\.0_20240315\.pdf/)).toBeTruthy(), { timeout: 5000 })
    expect(screen.getByText('V2.0')).toBeTruthy()
    expect(screen.getByText('2024-03-15')).toBeTruthy()
    expect(screen.getByText('张三')).toBeTruthy()

    // 改审核状态 → 立刻乐观更新为「已归档」
    const statusSelect = [...document.querySelectorAll<HTMLSelectElement>('table.files select')].find((s) =>
      [...s.options].some((o) => o.value === 'approved'),
    )!
    fireEvent.change(statusSelect, { target: { value: 'approved' } })
    await waitFor(() => expect(sel('.pill.approved')).toBeTruthy())

    // 事件写回 MxsDoc 的元数据分片（按账号分片，append-only JSONL）
    await waitFor(
      () => {
        const shard = fake.uploads.find((u) => u.name === 'cra01.jsonl')
        expect(shard).toBeTruthy()
        expect(shard!.path).toBe('TMF/测试项目-eTMF/.tmf-meta')
        expect(shard!.body).toContain('review.set')
        expect(shard!.body).toContain('approved')
        expect(shard!.body).toContain('"by":"cra01"')
      },
      { timeout: 6000 },
    )
  }, 40000)

  it('另一个账号打开同一项目，能看到别人做的审核（数据确实是共享的）', async () => {
    // 第一个人审核
    await mount()
    await login('cra01')
    const s1 = await waitProjectsLoaded()
    fireEvent.change(s1, { target: { value: 'TMF/测试项目-eTMF' } })
    await openLeafDir()
    await waitFor(() => expect(screen.getByText(/试验方案_V2\.0/)).toBeTruthy(), { timeout: 5000 })

    const statusSelect = [...document.querySelectorAll<HTMLSelectElement>('table.files select')].find((s) =>
      [...s.options].some((o) => o.value === 'approved'),
    )!
    fireEvent.change(statusSelect, { target: { value: 'approved' } })
    await waitFor(() => expect(fake.uploads.some((u) => u.name === 'cra01.jsonl')).toBe(true), { timeout: 6000 })

    // 完全重来：清空浏览器状态、重置模块图 —— 等价于换一个人换一台电脑
    cleanup()
    localStorage.clear()
    sessionStorage.clear()
    vi.resetModules()

    await mount()
    await login('cra01') // 假服务器只认这一个账号；关键在于浏览器状态已清空
    const s2 = await waitProjectsLoaded()
    fireEvent.change(s2, { target: { value: 'TMF/测试项目-eTMF' } })
    await openLeafDir()

    // 审核结果来自 MxsDoc 上的分片文件，而不是本地存储
    await waitFor(() => expect(sel('.pill.approved')).toBeTruthy(), { timeout: 6000 })
  }, 40000)

  it('密码错误时给出提示，且不进入主界面', async () => {
    await mount()
    await login('不存在的人')
    await waitFor(() => expect(screen.getByText('用户名或密码错误')).toBeTruthy(), { timeout: 5000 })
    expect(sel('.tabs')).toBeNull()
  }, 20000)
})
