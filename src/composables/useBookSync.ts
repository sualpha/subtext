import { onScopeDispose, ref } from 'vue'
import { activeBookSync, bookSyncStatus, cancelBookSync, type BookSyncProgress } from '../bookSources'
import type { Book } from '../library'
import { useJobPolling } from './useJobPolling'

export function useBookSync(onSynced: (document: Book) => void, notify: (message: string) => void) {
  const jobId = ref<number>()
  const bgSync = ref<{ progress: BookSyncProgress; cancelling: boolean } | null>(null)
  let hasTrackedJob = false
  let disposed = false
  onScopeDispose(() => { disposed = true })

  function clear() {
    jobId.value = undefined
    bgSync.value = null
  }

  useJobPolling({
    jobId: () => jobId.value,
    interval: 600,
    query: bookSyncStatus,
    failed: clear,
    update(status) {
      if (status.state === 'running' || status.state === 'cancelling') {
        bgSync.value = { progress: status.progress, cancelling: status.state === 'cancelling' }
        return
      }
      clear()
      if (status.state === 'failed') notify(`后台下载失败：${status.error}`)
      if (status.state !== 'finished') return

      const { subscription, document, partial, error } = status.result
      if (document) onSynced(document)
      if (error) {
        notify(`《${subscription.title}》后台下载中断（已保存 ${subscription.downloaded_chapters} 章）：${error}`)
      } else if (status.cancelled || partial) {
        notify(`《${subscription.title}》已暂停后台下载（已保存 ${subscription.downloaded_chapters}/${subscription.remote_chapters} 章）。`)
      } else {
        notify(`《${subscription.title}》已在后台下载完成（共 ${subscription.downloaded_chapters} 章）并入库。`)
      }
    },
  })

  function handleBookSyncStarted(id: number) {
    if (disposed || jobId.value === id) return
    hasTrackedJob = true
    bgSync.value = null
    jobId.value = id
  }

  async function restoreBookSync() {
    const active = await activeBookSync().catch(() => null)
    // 启动时的查询可能晚于用户新任务的完成响应。
    if (hasTrackedJob || !active?.job_id) return
    if (active.state === 'running' || active.state === 'cancelling') handleBookSyncStarted(active.job_id)
  }

  async function pauseBackgroundSync() {
    const id = jobId.value
    if (id === undefined || bgSync.value?.cancelling) return
    if (bgSync.value) bgSync.value.cancelling = true
    await cancelBookSync(id).catch(() => {
      if (jobId.value === id && bgSync.value) bgSync.value.cancelling = false
    })
  }

  return { bgSync, handleBookSyncStarted, restoreBookSync, pauseBackgroundSync }
}
