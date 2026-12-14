import { onScopeDispose, ref, watch, type Ref } from 'vue'
import { errorMessage, type Book } from '../library'
import {
  activeLlmWikiCompile, cancelLlmWikiCompile, llmWikiCompileStatus, previewLlmWikiCompile,
  startLlmWikiCompile, type LlmWikiCompileOutcome, type LlmWikiCompileRun,
} from '../wiki'
import { useJobPolling } from './useJobPolling'

type CompilePreview = Awaited<ReturnType<typeof previewLlmWikiCompile>> & { documentId: string; title: string }

export function useWikiCompile(book: Readonly<Ref<Book | null>>, refreshUsage: () => void) {
  const wikiCompile = ref<LlmWikiCompileRun>()
  const wikiCompileOutcome = ref<LlmWikiCompileOutcome>()
  const wikiCompilePreview = ref<CompilePreview>()
  let previewLoading = false
  let runRevision = 0
  let disposed = false
  onScopeDispose(() => { disposed = true })

  // 切书不改变在途任务的快照归属。
  function finish(status: LlmWikiCompileOutcome['status']) {
    if (!wikiCompile.value) return
    wikiCompileOutcome.value = { documentId: wikiCompile.value.documentId, status }
    wikiCompile.value = undefined
    refreshUsage()
  }

  useJobPolling({
    jobId: () => wikiCompile.value?.jobId,
    interval: 450,
    query: llmWikiCompileStatus,
    failed: error => finish({ state: 'failed', error: errorMessage(error) }),
    update(status) {
      const current = wikiCompile.value
      if (!current) return
      if (status.state === 'running' || status.state === 'cancelling') {
        current.progress = status.progress
        if (status.state === 'cancelling') current.cancelling = true
      } else {
        finish(status)
      }
    },
  })

  watch(() => book.value?.document_id, async (documentId, _, onCleanup) => {
    if (!documentId || wikiCompile.value) return
    let stale = false
    onCleanup(() => { stale = true })
    const revision = runRevision
    const active = await activeLlmWikiCompile(documentId).catch(() => null)
    if (!active || stale || revision !== runRevision || book.value?.document_id !== documentId) return
    wikiCompile.value = {
      documentId, jobId: active.job_id, progress: active.progress, cancelling: active.state === 'cancelling',
    }
  }, { immediate: true })

  async function startWorkspaceWikiCompile(input: Parameters<typeof startLlmWikiCompile>[0]) {
    if (wikiCompile.value) throw new Error('已有 LLM-Wiki 预编译任务正在运行，请等待完成或先取消。')
    const { documentId } = input
    runRevision++
    wikiCompileOutcome.value = undefined
    wikiCompile.value = { documentId }
    try {
      const jobId = await startLlmWikiCompile(input)
      if (!disposed) wikiCompile.value = { documentId, jobId }
    } catch (error) {
      wikiCompile.value = undefined
      throw error
    }
  }

  async function startCurrentWikiCompile() {
    const current = book.value
    if (!current || wikiCompile.value || previewLoading) return
    const documentId = current.document_id
    previewLoading = true
    try {
      const preview = await previewLlmWikiCompile(documentId)
      if (!disposed && !wikiCompile.value && book.value?.document_id === documentId) {
        wikiCompilePreview.value = { ...preview, documentId, title: current.title }
      }
    } catch (error) {
      if (!disposed && !wikiCompile.value && book.value?.document_id === documentId) {
        wikiCompileOutcome.value = { documentId, status: { state: 'failed', error: errorMessage(error) } }
      }
    } finally {
      previewLoading = false
    }
  }

  async function confirmWikiCompile() {
    const preview = wikiCompilePreview.value
    if (!preview || preview.engine_error || !preview.chapter_indices.length || wikiCompile.value) return
    try {
      await startWorkspaceWikiCompile({
        documentId: preview.documentId, chapterIndices: preview.chapter_indices,
        previewId: preview.preview_id, authorized: true,
      })
      wikiCompilePreview.value = undefined
    } catch (error) {
      wikiCompilePreview.value = { ...preview, engine_error: errorMessage(error) }
    }
  }

  async function stopWorkspaceWikiCompile() {
    const current = wikiCompile.value
    if (current?.jobId === undefined || current.cancelling) return
    current.cancelling = true
    try {
      await cancelLlmWikiCompile(current.jobId)
    } catch {
      current.cancelling = false
    }
  }

  return {
    wikiCompile, wikiCompileOutcome, wikiCompilePreview, startCurrentWikiCompile,
    confirmWikiCompile, startWorkspaceWikiCompile, stopWorkspaceWikiCompile,
  }
}
