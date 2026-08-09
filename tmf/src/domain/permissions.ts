/**
 * 权限判定。
 *
 * ⚠️ 重要且必须写在这里：这是**客户端软权限**，只用于控制按钮显隐，
 * 不构成安全边界 —— 任何人打开控制台都能绕过。真正的强制必须落在服务端。
 * 原系统「第一个登录的人自动成为管理员，且身份存在自己浏览器的 localStorage 里」
 * 连软权限都算不上（每个人的浏览器各有一个管理员）；这里至少做到：
 *   1. 角色表是全项目共享的，所有人看到同一份；
 *   2. 每次修改都是一条带操作人和时间戳的事件，可追溯；
 *   3. 授权判定集中在这一个文件里，将来接后端时只需替换这里。
 */

import type { MetaState } from './events'
import type { Perm, Role } from './types'

/** 项目层在角色表里的中心编号 */
export const PROJECT_LEVEL = '项目层'
/** 通配：覆盖项目内所有中心 */
export const ALL_CENTERS = '*'

function matchCenter(roleCenter: string, target: string | undefined): boolean {
  if (!roleCenter || roleCenter === ALL_CENTERS) return true
  if (!target) return true
  return roleCenter === target
}

export function rolesOf(meta: MetaState, account: string): Role[] {
  const a = account.trim().toLowerCase()
  if (!a) return []
  return meta.roles.filter((r) => r.account.trim().toLowerCase() === a)
}

/**
 * 角色表是否已经配置过。
 * 未配置时系统处于「引导态」：所有登录用户拥有全部权限，否则第一个人无法完成初始配置。
 */
export function isConfigured(meta: MetaState): boolean {
  return meta.roles.some((r) => r.perms.includes('admin'))
}

export function permsFor(meta: MetaState, account: string, centerId?: string): Set<Perm> {
  if (!isConfigured(meta)) return new Set<Perm>(['view', 'upload', 'review', 'admin'])
  const out = new Set<Perm>()
  for (const r of rolesOf(meta, account)) {
    if (!matchCenter(r.centerId, centerId)) continue
    for (const p of r.perms) out.add(p)
  }
  // 管理员隐含全部权限
  if (out.has('admin')) {
    out.add('view')
    out.add('upload')
    out.add('review')
  }
  return out
}

export function can(meta: MetaState, account: string, perm: Perm, centerId?: string): boolean {
  return permsFor(meta, account, centerId).has(perm)
}

export function isAdmin(meta: MetaState, account: string): boolean {
  return can(meta, account, 'admin')
}

/**
 * 审核人下拉的候选 —— **唯一来源就是角色表**：带 review（或 admin）权限的人。
 *
 * 之前设置里另有一份手填的审核人名单，与角色表并行，两边一改就不一致：
 * 名单里有的人未必有审核权限，有审核权限的人未必在名单里。现在只留角色表这一处。
 *
 * 传 centerId 时按中心过滤：只负责 site01 的人不会出现在 site02 的下拉里。
 */
export function reviewerOptions(meta: MetaState, centerId?: string): string[] {
  const names = new Set<string>()
  for (const r of meta.roles) {
    if (!r.perms.includes('review') && !r.perms.includes('admin')) continue
    if (!matchCenter(r.centerId, centerId)) continue
    const n = r.name || r.account
    if (n) names.add(n)
  }
  return [...names]
}

/** 查某中心的 CRA/CTA 姓名，用于文件表的 CRA 列 */
export function craFor(meta: MetaState, centerId: string): string {
  const isFieldRole = (r: Role) => r.role === 'CRA' || r.role === 'CTA'
  const exact = meta.roles.find((r) => isFieldRole(r) && r.centerId === centerId)
  if (exact) return exact.name || exact.account
  const wildcard = meta.roles.find((r) => isFieldRole(r) && (r.centerId === ALL_CENTERS || !r.centerId))
  if (wildcard) return wildcard.name || wildcard.account
  return ''
}
