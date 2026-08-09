import { signal } from '@preact/signals'

export const settingsOpen = signal(false)
export const selfTestOpen = signal(false)
export const activationOpen = signal(false)

export interface UploadTarget {
  /** 目标目录相对路径 */
  path: string
  /** 若来自占位符「补传」，带上占位符信息，上传成功后自动删除该占位符 */
  placeholderId?: string
  placeholderName?: string
  /** 若是替换被退回的文件，带上原文件名 */
  replaceName?: string
}

export const uploadTarget = signal<UploadTarget | null>(null)
