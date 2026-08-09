import { useSignal } from '@preact/signals'
import { deleteDoc, uploadFileWithProgress } from '../api/docsys'
import { formatSize } from '../domain/filename'
import { afterFileChange, project, removePlaceholder, setReview, toast } from '../store/state'
import { Modal } from './common'
import { uploadTarget } from './modals'

export function UploadModal() {
  const target = uploadTarget.value
  const file = useSignal<File | null>(null)
  const progress = useSignal(0)
  const uploading = useSignal(false)
  const dragOver = useSignal(false)

  if (!target) return null
  const proj = project.value
  if (!proj) return null

  const close = () => {
    if (uploading.value) return
    uploadTarget.value = null
    file.value = null
    progress.value = 0
  }

  const start = async () => {
    const f = file.value
    if (!f) return
    uploading.value = true
    progress.value = 0
    const fullPath = `${proj.root}/${target.path}`
    try {
      // 替换被退回的文件：先传新版本，成功后再删旧的 —— 顺序反了会在失败时丢文件
      await uploadFileWithProgress(fullPath, f.name, f, (r) => (progress.value = r))

      if (target.replaceName && target.replaceName !== f.name) {
        await deleteDoc(fullPath, target.replaceName).catch(() => {
          toast('新文件已上传，但旧文件删除失败，请手动清理', 'error')
        })
      }
      // 补传占位符：文件到位了，占位符就该消失
      if (target.placeholderId) removePlaceholder(target.path, target.placeholderId)
      // 替换后重新进入待审核
      if (target.replaceName) setReview(target.path, f.name, { status: 'pending', reason: '' })

      await afterFileChange(target.path)
      toast(`已上传 ${f.name}`, 'success')
      uploading.value = false
      uploadTarget.value = null
      file.value = null
    } catch (e) {
      toast(`上传失败：${(e as Error).message}`, 'error')
      uploading.value = false
    }
  }

  const title = target.replaceName
    ? '上传新版本（替换被退回文件）'
    : target.placeholderName
      ? `补传：${target.placeholderName}`
      : '上传文件'

  return (
    <Modal
      title={title}
      subtitle={target.path}
      onClose={close}
      footer={
        <>
          <button class="btn" onClick={close} disabled={uploading.value}>取消</button>
          <button class="btn primary" onClick={start} disabled={!file.value || uploading.value}>
            {uploading.value ? <span class="spinner" /> : '📤'} 上传
          </button>
        </>
      }
    >
      {target.replaceName && (
        <div class="banner warn">将替换原文件：{target.replaceName}（上传成功后自动删除旧文件并重置为待审核）</div>
      )}

      <label
        class={`dropzone${dragOver.value ? ' over' : ''}`}
        onDragOver={(e) => {
          e.preventDefault()
          dragOver.value = true
        }}
        onDragLeave={() => (dragOver.value = false)}
        onDrop={(e) => {
          e.preventDefault()
          dragOver.value = false
          const f = e.dataTransfer?.files?.[0]
          if (f) file.value = f
        }}
      >
        <div style="font-size:32px;margin-bottom:6px">📤</div>
        <div>点击选择文件，或拖拽到此处</div>
        <input
          type="file"
          style="display:none"
          onChange={(e) => (file.value = (e.currentTarget as HTMLInputElement).files?.[0] ?? null)}
        />
      </label>

      {file.value && (
        <div class="row" style="margin-top:12px;font-size:13px">
          <span>📄 {file.value.name}</span>
          <span class="muted" style="margin-left:auto">{formatSize(file.value.size)}</span>
        </div>
      )}

      {uploading.value && (
        <div style="margin-top:12px">
          <div class="progress"><i style={`width:${(progress.value * 100).toFixed(0)}%`} /></div>
          <div class="muted" style="font-size:11px;margin-top:4px">{(progress.value * 100).toFixed(0)}%</div>
        </div>
      )}
    </Modal>
  )
}
