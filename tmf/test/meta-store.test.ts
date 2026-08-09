import { beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 用内存假文件系统替掉 MxsDoc，验证元数据存储最关键的性质：
 * 多人并发写不会互相覆盖 —— 这是整个重写的核心论点，必须有测试守住。
 */
const fs = new Map<string, string>()

vi.mock('../src/api/docsys', () => ({
  createFolder: vi.fn(async () => {}),
  listDir: vi.fn(async (path: string) =>
    [...fs.keys()]
      .filter((k) => k.startsWith(path + '/'))
      .map((k) => ({ name: k.slice(path.length + 1), type: 1 as const })),
  ),
  readTextFile: vi.fn(async (dir: string, name: string) => fs.get(`${dir}/${name}`) ?? null),
  writeTextFile: vi.fn(async (dir: string, name: string, text: string) => {
    fs.set(`${dir}/${name}`, text)
  }),
}))

const { DocSysMetaStore } = await import('../src/store/meta-store')
const { getReview, getPlaceholders, getNote } = await import('../src/domain/events')

const ROOT = 'TMF/测试项目-eTMF'

async function storeFor(actor: string) {
  const s = new DocSysMetaStore(actor, ROOT)
  await s.load()
  return s
}

describe('DocSysMetaStore', () => {
  beforeEach(() => fs.clear())

  it('写入后能读回，并落到自己的分片文件', async () => {
    const s = await storeFor('cra01')
    s.emit({ k: 'review.set', d: { p: 'T/a', f: 'x.pdf', status: 'approved' } })
    await s.flush()

    expect([...fs.keys()]).toEqual([`${ROOT}/.tmf-meta/cra01.jsonl`])
    const reloaded = await storeFor('cra01')
    expect(getReview(reloaded.meta, 'T/a', 'x.pdf').status).toBe('approved')
  })

  it('两个用户各写各的分片，互不覆盖', async () => {
    const a = await storeFor('userA')
    const b = await storeFor('userB')

    a.emit({ k: 'review.set', d: { p: 'T', f: 'a.pdf', status: 'approved' } })
    b.emit({ k: 'review.set', d: { p: 'T', f: 'b.pdf', status: 'rejected' } })
    // 同时落盘 —— 这在「单文件 + 乐观锁」方案里正是会丢写的场景
    await Promise.all([a.flush(), b.flush()])

    expect(fs.size).toBe(2)
    const fresh = await storeFor('userC')
    expect(getReview(fresh.meta, 'T', 'a.pdf').status).toBe('approved')
    expect(getReview(fresh.meta, 'T', 'b.pdf').status).toBe('rejected')
  })

  it('对同一份文件的先后修改，按时间戳决出最终状态', async () => {
    const a = await storeFor('userA')
    a.emit({ k: 'review.set', d: { p: 'T', f: 'x.pdf', status: 'approved' } })
    await a.flush()

    await new Promise((r) => setTimeout(r, 2))
    const b = await storeFor('userB')
    b.emit({ k: 'review.set', d: { p: 'T', f: 'x.pdf', status: 'rejected' } })
    await b.flush()

    const fresh = await storeFor('userC')
    expect(getReview(fresh.meta, 'T', 'x.pdf').status).toBe('rejected')
    expect(getReview(fresh.meta, 'T', 'x.pdf').reviewedBy).toBe('userB')
  })

  it('同一账号开两个标签页，后写的不会吞掉先写的', async () => {
    const tab1 = await storeFor('same')
    const tab2 = await storeFor('same')

    tab1.emit({ k: 'ph.add', d: { p: 'T', id: 'p1', name: '来自标签页1' } })
    await tab1.flush()

    tab2.emit({ k: 'ph.add', d: { p: 'T', id: 'p2', name: '来自标签页2' } })
    await tab2.flush()

    const fresh = await storeFor('other')
    expect(getPlaceholders(fresh.meta, 'T').map((p) => p.name).sort()).toEqual(['来自标签页1', '来自标签页2'])
  })

  it('某个分片损坏时，其余用户的数据照常可用', async () => {
    fs.set(`${ROOT}/.tmf-meta/broken.jsonl`, '{"这是半行坏数据')
    const a = await storeFor('userA')
    a.emit({ k: 'review.set', d: { p: 'T', f: 'a.pdf', status: 'approved' } })
    await a.flush()

    const fresh = await storeFor('userB')
    expect(getReview(fresh.meta, 'T', 'a.pdf').status).toBe('approved')
  })

  it('保存失败时保留 pending，不静默丢事件', async () => {
    const docsys = await import('../src/api/docsys')
    const s = await storeFor('userA')
    vi.mocked(docsys.writeTextFile).mockRejectedValueOnce(new Error('403 无写入权限'))

    s.emit({ k: 'review.set', d: { p: 'T', f: 'a.pdf', status: 'approved' } })
    await s.flush()

    expect(s.sync.status).toBe('error')
    expect(s.hasUnsaved()).toBe(true)

    // 重试成功后 pending 清零
    await s.flush()
    expect(s.sync.status).toBe('idle')
    expect(s.hasUnsaved()).toBe(false)
  })

  it('乐观更新：emit 后立刻可读，不必等落盘', async () => {
    const s = await storeFor('userA')
    s.emit({ k: 'file.note', d: { p: 'T', f: 'a.pdf', text: '已核对' } })
    expect(getNote(s.meta, 'T', 'a.pdf')).toBe('已核对')
    expect(s.sync.pending).toBe(1)
  })
})
