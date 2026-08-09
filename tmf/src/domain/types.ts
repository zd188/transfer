/** 领域类型。这一层不依赖 DOM、不依赖网络，可以直接单测。 */

export type ReviewStatus = 'pending' | 'approved' | 'rejected'

/** 权限原子。centerId 为 '*' 表示项目内所有中心。 */
export type Perm = 'view' | 'upload' | 'review' | 'admin'

/** MxsDoc getSubDocListRS.do 返回的条目。type: 1=文件, 2=文件夹 */
export interface DocItem {
  name: string
  type: 1 | 2
  size?: number
  docId?: string | number
  createTime?: number
  modifyTime?: number
  createBy?: string
  lastEditBy?: string
}

/** 规格化后的文件行（解析过版本号/日期，UI 直接用） */
export interface FileRow {
  name: string
  size: number
  docId: string
  /** 从文件名解析，如 "V2.1"，解析不出为 '' */
  version: string
  /** 从文件名解析的 8 位日期，格式 YYYY-MM-DD，解析不出为 '' */
  fileDate: string
  uploader: string
  uploadedAt: number
}

/** 目录树的一个节点（一层，不含孙辈） */
export interface DirNode {
  path: string
  dirs: string[]
  files: FileRow[]
  /** 抓取时间戳，用于缓存新鲜度判断 */
  fetchedAt: number
}

/** 目录树扁平索引：相对 projectRoot 的路径 → 该层内容 */
export type TreeIndex = Map<string, DirNode>

export interface Review {
  status: ReviewStatus
  reviewer: string
  /** 退回原因，仅 status==='rejected' 有意义 */
  reason: string
  /** 最后一次状态变更时间，0 表示从未审核 */
  reviewedAt: number
  /** 最后一次状态变更的操作人账号 */
  reviewedBy: string
}

export const EMPTY_REVIEW: Readonly<Review> = Object.freeze({
  status: 'pending' as ReviewStatus,
  reviewer: '',
  reason: '',
  reviewedAt: 0,
  reviewedBy: '',
})

/** 占位符 = 「这里应该有一份文件但还没有」，即 TMF 的缺失文件登记 */
export interface Placeholder {
  id: string
  name: string
  /** 注释：说明为什么缺失。有注释 = 「已注释」，无注释 = 「缺失」 */
  note: string
}

export interface Role {
  account: string
  name: string
  /** 中心编号，如 'site01'；'项目层' 表示 Trial 层；'*' 表示全部中心 */
  centerId: string
  /** 岗位名称，如 CRA / CTA / PM，仅用于展示与 CRA 归属查询 */
  role: string
  perms: Perm[]
}

export interface Stats {
  total: number
  approved: number
  pending: number
  rejected: number
  missing: number
  annotated: number
}

export const ZERO_STATS: Readonly<Stats> = Object.freeze({
  total: 0,
  approved: 0,
  pending: 0,
  rejected: 0,
  missing: 0,
  annotated: 0,
})

export interface SiteStats {
  /** 目录全名，如 TMF-site01-XX医院 */
  name: string
  /** 展示名，如 XX医院 */
  displayName: string
  centerId: string
  stats: Stats
}

/** 月度存档快照 */
export interface Snapshot {
  /** YYYY-MM */
  month: string
  ts: number
  trial: Stats
  sites: SiteStats[]
}

export type TabId = 'dashboard' | 'reminders' | 'trial' | 'site'

/** 文件状态筛选器 */
export type StatusFilter = 'all' | 'pending' | 'approved' | 'rejected' | 'missing' | 'annotated'
