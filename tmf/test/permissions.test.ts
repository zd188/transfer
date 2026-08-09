import { describe, expect, it } from 'vitest'
import { fold, type AnyEvent } from '../src/domain/events'
import { can, craFor, isAdmin, isConfigured, reviewerOptions } from '../src/domain/permissions'
import type { Role } from '../src/domain/types'

function withRoles(roles: Role[]) {
  const e = { id: 'u1#1', ts: 1, by: 'u1', k: 'roles.set', d: { roles } } as AnyEvent
  return fold([e])
}

describe('引导态', () => {
  it('未配置任何管理员时，所有登录用户拥有全部权限（否则第一个人无法完成初始配置）', () => {
    const m = fold([])
    expect(isConfigured(m)).toBe(false)
    expect(isAdmin(m, '任意账号')).toBe(true)
    expect(can(m, '任意账号', 'review')).toBe(true)
  })

  it('一旦指定了管理员就转为严格模式', () => {
    const m = withRoles([{ account: 'boss', name: '', centerId: '*', role: '', perms: ['admin'] }])
    expect(isConfigured(m)).toBe(true)
    expect(isAdmin(m, 'boss')).toBe(true)
    expect(isAdmin(m, '路人')).toBe(false)
    expect(can(m, '路人', 'view')).toBe(false)
  })
})

describe('中心范围', () => {
  const m = withRoles([
    { account: 'boss', name: '', centerId: '*', role: '', perms: ['admin'] },
    { account: 'cra1', name: '张三', centerId: 'site01', role: 'CRA', perms: ['view', 'review'] },
  ])

  it('只在自己负责的中心有权限', () => {
    expect(can(m, 'cra1', 'review', 'site01')).toBe(true)
    expect(can(m, 'cra1', 'review', 'site02')).toBe(false)
  })

  it('通配中心覆盖全部', () => {
    expect(can(m, 'boss', 'review', 'site99')).toBe(true)
  })

  it('管理员隐含查看/上传/审核', () => {
    expect(can(m, 'boss', 'upload')).toBe(true)
    expect(can(m, 'boss', 'view')).toBe(true)
  })

  it('账号比对忽略大小写与首尾空格', () => {
    expect(can(m, '  CRA1 ', 'review', 'site01')).toBe(true)
  })
})

describe('reviewerOptions', () => {
  it('只取角色表里有审核权限的人', () => {
    const m = withRoles([
      { account: 'a', name: '张三', centerId: '*', role: '', perms: ['review'] },
      { account: 'b', name: '王五', centerId: '*', role: '', perms: ['view'] },
      { account: 'c', name: '赵管理', centerId: '*', role: '', perms: ['admin'] },
    ])
    expect(reviewerOptions(m)).toEqual(['张三', '赵管理'])
  })

  it('传中心时只列该中心（含通配）的审核人', () => {
    const m = withRoles([
      { account: 'a', name: '张三', centerId: 'site01', role: '', perms: ['review'] },
      { account: 'b', name: '李四', centerId: 'site02', role: '', perms: ['review'] },
      { account: 'c', name: '通用审核', centerId: '*', role: '', perms: ['review'] },
    ])
    expect(reviewerOptions(m, 'site01')).toEqual(['张三', '通用审核'])
  })

  it('历史遗留的审核人名单不再生效（已统一由角色表决定）', () => {
    const base = withRoles([{ account: 'a', name: '张三', centerId: '*', role: '', perms: ['review'] }])
    const m = fold([
      { id: 'u1#1', ts: 1, by: 'u1', k: 'roles.set', d: { roles: base.roles } } as AnyEvent,
      { id: 'u1#2', ts: 2, by: 'u1', k: 'reviewers.set', d: { list: ['李四'] } } as AnyEvent,
    ])
    expect(reviewerOptions(m)).toEqual(['张三'])
  })
})

describe('craFor', () => {
  const m = withRoles([
    { account: 'a', name: '张三', centerId: 'site01', role: 'CRA', perms: ['view'] },
    { account: 'b', name: '李四', centerId: '*', role: 'CTA', perms: ['view'] },
  ])

  it('精确匹配中心优先', () => {
    expect(craFor(m, 'site01')).toBe('张三')
  })

  it('没有精确匹配时回退到通配角色', () => {
    expect(craFor(m, 'site09')).toBe('李四')
  })
})
