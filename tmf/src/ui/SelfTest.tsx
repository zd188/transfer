import { useSignal } from '@preact/signals'
import { createFolder, deleteDoc, listDir, readTextFile, writeTextFile } from '../api/docsys'
import { session } from '../api/session'
import { META_DIR } from '../store/meta-store'
import { project } from '../store/state'
import { Modal } from './common'
import { selfTestOpen } from './modals'

/**
 * 接口自检。
 *
 * MxsDoc 各版本的响应字段并不完全一致（authCode 的位置、下载链接的字段名、
 * 同名上传是覆盖还是报错），而这些差异只有在真实服务器上才暴露得出来。
 * 与其让人去翻控制台，不如内置一个逐步探测的面板，直接告诉用户哪一步断了。
 */

type StepState = 'wait' | 'run' | 'ok' | 'fail' | 'skip'

interface Step {
  name: string
  state: StepState
  detail: string
}

export function SelfTest() {
  if (!selfTestOpen.value) return null
  const steps = useSignal<Step[]>([])
  const running = useSignal(false)
  const verdict = useSignal('')

  const run = async () => {
    running.value = true
    verdict.value = ''
    const list: Step[] = [
      { name: '1. 会话有效性（列出仓库根目录）', state: 'wait', detail: '' },
      { name: '2. 项目根目录可读', state: 'wait', detail: '' },
      { name: '3. 创建元数据目录 .tmf-meta', state: 'wait', detail: '' },
      { name: '4. 写入探针文件', state: 'wait', detail: '' },
      { name: '5. 读回探针文件并比对', state: 'wait', detail: '' },
      { name: '6. 覆盖写同名文件', state: 'wait', detail: '' },
      { name: '7. 清理探针文件', state: 'wait', detail: '' },
    ]
    steps.value = list
    const set = (i: number, state: StepState, detail: string) => {
      list[i] = { ...list[i]!, state, detail }
      steps.value = [...list]
    }

    const proj = project.value
    const probe = '__selftest.jsonl'
    const metaPath = proj ? `${proj.root}/${META_DIR}` : ''
    const payload = `{"probe":"tmf","ts":${Date.now()}}`

    try {
      set(0, 'run', '')
      const roots = await listDir('')
      set(0, 'ok', `账号 ${session.user}，根目录 ${roots.length} 项：${roots.slice(0, 5).map((r) => r.name).join('、')}${roots.length > 5 ? '…' : ''}`)

      if (!proj) {
        for (let i = 1; i < list.length; i++) set(i, 'skip', '未选择项目')
        verdict.value = '请先在顶部选择一个项目，再运行自检。'
        return
      }

      set(1, 'run', '')
      const items = await listDir(proj.root)
      const sample = items[0]
      set(
        1,
        'ok',
        `${items.length} 项。字段样本：${sample ? JSON.stringify(sample).slice(0, 160) : '（空目录）'}`,
      )

      set(2, 'run', '')
      await createFolder(proj.root, META_DIR)
      set(2, 'ok', metaPath)

      set(3, 'run', '')
      await writeTextFile(metaPath, probe, payload)
      set(3, 'ok', `已写入 ${payload.length} 字节`)

      set(4, 'run', '')
      const back = await readTextFile(metaPath, probe)
      if (back === null) throw new Error('读回为空：getDocFileLinkRS.do 未返回可用链接，或下载被拦截')
      if (back.trim() !== payload) {
        set(4, 'fail', `内容不一致。读回：${back.slice(0, 120)}`)
        throw new Error('读回内容与写入不一致')
      }
      set(4, 'ok', '内容一致')

      set(5, 'run', '')
      await writeTextFile(metaPath, probe, payload + '\n{"second":true}')
      const back2 = await readTextFile(metaPath, probe)
      set(5, back2?.includes('second') ? 'ok' : 'fail', back2?.includes('second') ? '覆盖写正常' : '覆盖写后内容未更新')

      set(6, 'run', '')
      await deleteDoc(metaPath, probe)
      set(6, 'ok', '已删除')

      verdict.value = '✅ 全部通过：协作模式可用，审核数据会写入 MxsDoc 并对所有人可见。'
    } catch (e) {
      const idx = list.findIndex((s) => s.state === 'run')
      if (idx >= 0) set(idx, 'fail', (e as Error).message)
      for (const [i, s] of list.entries()) if (s.state === 'wait') set(i, 'skip', '前一步失败')
      verdict.value =
        '❌ 未能全部通过。系统仍可浏览与上传文件，但审核数据将退回「本机模式」（不共享）。' +
        '请把上面失败那一步的信息发给 IT —— 通常是该账号对项目目录没有写权限，或 MxsDoc 版本的接口字段不同。'
    } finally {
      running.value = false
    }
  }

  const icon = (s: StepState) =>
    s === 'ok' ? '✅' : s === 'fail' ? '❌' : s === 'run' ? '⏳' : s === 'skip' ? '⏭️' : '⚪'

  return (
    <Modal
      title="🩺 接口自检"
      subtitle="逐个探测 MxsDoc 接口，确认协作存储是否可用"
      wide
      onClose={() => (selfTestOpen.value = false)}
      footer={
        <>
          <button class="btn primary" onClick={() => void run()} disabled={running.value}>
            {running.value ? <span class="spinner" /> : '▶'} 开始自检
          </button>
          <button class="btn" onClick={() => (selfTestOpen.value = false)}>关闭</button>
        </>
      }
    >
      {!steps.value.length && (
        <div class="muted" style="font-size:13px">
          自检会在当前项目下创建 <code class="mono">{META_DIR}/__selftest.jsonl</code>，验证读写后自动删除。
          不会修改任何业务文件。
        </div>
      )}

      {steps.value.map((s) => (
        <div key={s.name} style="padding:7px 0;border-bottom:1px solid var(--border)">
          <div class="row" style="font-size:13px">
            <span>{icon(s.state)}</span>
            <span>{s.name}</span>
          </div>
          {s.detail && (
            <div class="mono muted" style="margin-left:22px;margin-top:3px;word-break:break-all">{s.detail}</div>
          )}
        </div>
      ))}

      {verdict.value && (
        <div class={`banner ${verdict.value.startsWith('✅') ? 'warn' : 'err'}`} style="margin-top:14px">
          {verdict.value}
        </div>
      )}
    </Modal>
  )
}
