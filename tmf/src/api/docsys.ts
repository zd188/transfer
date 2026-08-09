/**
 * MxsDoc 业务接口封装。整个应用只有这一个文件知道 `.do` 接口长什么样，
 * 将来换文档系统只需要改这里。
 */

import { ApiError, base64, looksLikeAuthFailure, postFormRaw, postMultipartRaw, type Params, type RawResponse } from './http'
import { netPool } from './pool'
import { session } from './session'
import type { DocItem } from '../domain/types'

export const REPOS_ID = '1'

/** 带 authCode 调用；命中鉴权失效时自动续期并重试一次。 */
async function call(path: string, params: Params, form?: FormData): Promise<unknown> {
  const attempt = async (): Promise<RawResponse> => {
    if (form) {
      form.set('authCode', session.authCode)
      return postMultipartRaw(path, form)
    }
    return postFormRaw(path, { ...params, authCode: session.authCode })
  }

  let raw = await attempt()
  if (raw.status !== 'ok' && looksLikeAuthFailure(raw) && session.canRefresh) {
    await session.refresh()
    raw = await attempt()
  }
  if (raw.status !== 'ok') {
    throw new ApiError(
      String(raw.msgInfo || '接口返回失败'),
      path,
      raw,
      looksLikeAuthFailure(raw) ? 'auth' : 'server',
    )
  }
  return raw.data
}

/** 列目录。fullPath 是仓库内的绝对路径（不含仓库名）。 */
export async function listDir(fullPath: string): Promise<DocItem[]> {
  const data = await netPool.run(() =>
    call('Repos/getSubDocListRS.do', { reposId: REPOS_ID, path: fullPath }),
  )
  return Array.isArray(data) ? (data as DocItem[]) : []
}

/** 建文件夹。目录已存在时**不报错**（幂等），这是调用方普遍期望的语义。 */
export async function createFolder(parentPath: string, name: string): Promise<void> {
  try {
    await netPool.run(() =>
      call('Doc/addDocRS.do', { reposId: REPOS_ID, path: parentPath, name, type: 2 }),
    )
  } catch (e) {
    const msg = (e as ApiError).message ?? ''
    if (/已存在|exist/i.test(msg)) return
    throw e
  }
}

export async function uploadFile(parentPath: string, name: string, blob: Blob): Promise<void> {
  const form = new FormData()
  form.set('reposId', REPOS_ID)
  form.set('path', parentPath)
  form.set('name', name)
  form.set('size', String(blob.size))
  form.set('uploadFile', blob, name)
  await netPool.run(() => call('Doc/uploadDocRS.do', {}, form))
}

/**
 * 带进度的上传。fetch 拿不到上传进度，大文件（TMF 里几十 MB 的扫描件很常见）
 * 没有进度条的体验很差，所以这一条路径单独用 XHR。
 */
export function uploadFileWithProgress(
  parentPath: string,
  name: string,
  blob: Blob,
  onProgress: (ratio: number) => void,
): Promise<void> {
  const send = () =>
    new Promise<RawResponse>((resolve, reject) => {
      const form = new FormData()
      form.set('reposId', REPOS_ID)
      form.set('path', parentPath)
      form.set('name', name)
      form.set('size', String(blob.size))
      form.set('authCode', session.authCode)
      form.set('uploadFile', blob, name)

      const xhr = new XMLHttpRequest()
      xhr.open('POST', '/DocSystem/Doc/uploadDocRS.do')
      xhr.withCredentials = true
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total)
      xhr.onload = () => {
        try {
          resolve(JSON.parse(xhr.responseText) as RawResponse)
        } catch {
          reject(new ApiError(`服务器返回非 JSON（HTTP ${xhr.status}）`, 'Doc/uploadDocRS.do', xhr.responseText, 'parse'))
        }
      }
      xhr.onerror = () => reject(new ApiError('网络中断，上传失败', 'Doc/uploadDocRS.do', undefined, 'network'))
      xhr.send(form)
    })

  return (async () => {
    let raw = await send()
    if (raw.status !== 'ok' && looksLikeAuthFailure(raw) && session.canRefresh) {
      await session.refresh()
      raw = await send()
    }
    if (raw.status !== 'ok') {
      throw new ApiError(String(raw.msgInfo || '上传失败'), 'Doc/uploadDocRS.do', raw)
    }
  })()
}

export async function deleteDoc(parentPath: string, name: string): Promise<void> {
  await netPool.run(() => call('Doc/deleteDocRS.do', { reposId: REPOS_ID, path: parentPath, name }))
}

/** 取文件下载直链 */
export async function getFileLink(parentPath: string, name: string): Promise<string> {
  const data = await netPool.run(() =>
    call('Doc/getDocFileLinkRS.do', { reposId: REPOS_ID, path: parentPath, name }),
  )
  const link = extractLink(data)
  if (!link) throw new ApiError('接口未返回下载链接', 'Doc/getDocFileLinkRS.do', data)
  return link
}

/** 下载链接字段名各版本不一致，逐个形状尝试 */
function extractLink(data: unknown): string {
  if (typeof data === 'string') return data
  if (data && typeof data === 'object') {
    for (const k of ['link', 'url', 'downloadLink', 'fileLink', 'path']) {
      const v = (data as Record<string, unknown>)[k]
      if (typeof v === 'string' && v) return v
    }
  }
  return ''
}

/**
 * 读取文本文件内容（元数据分片就靠它）。
 * 文件不存在时返回 null 而不是抛错 —— 「还没人写过元数据」是正常状态。
 */
export async function readTextFile(parentPath: string, name: string): Promise<string | null> {
  let link: string
  try {
    link = await getFileLink(parentPath, name)
  } catch (e) {
    if (/不存在|not.*exist|no such/i.test((e as Error).message)) return null
    throw e
  }
  const url = link.startsWith('http') || link.startsWith('/') ? link : '/DocSystem/' + link.replace(/^\/+/, '')
  const resp = await fetch(url, { credentials: 'include' })
  if (resp.status === 404) return null
  if (!resp.ok) throw new ApiError(`下载失败 HTTP ${resp.status}`, url, undefined, 'network')
  return resp.text()
}

/**
 * 覆盖写文本文件。
 * 上游对同名上传的处理各版本不一致（有的覆盖、有的报错），所以失败时降级为「先删后传」。
 */
export async function writeTextFile(parentPath: string, name: string, text: string): Promise<void> {
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
  try {
    await uploadFile(parentPath, name, blob)
  } catch (e) {
    if (!/已存在|exist/i.test((e as Error).message)) throw e
    await deleteDoc(parentPath, name)
    await uploadFile(parentPath, name, blob)
  }
}

/** MxsDoc 自带的文件查看页 URL（只跳转，不下载） */
export function viewerUrl(fullPath: string, name: string, docId: string): string {
  const q = new URLSearchParams({
    vid: REPOS_ID,
    doc: docId,
    path: base64(fullPath),
    name: base64(name),
    showType: '1',
  })
  return `${location.origin}/DocSystem/web/project.html?${q.toString()}`
}
