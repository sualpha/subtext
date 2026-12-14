import { watch } from 'vue'

// 每个任务只允许一个在途查询。切换编号、进入终态或离开工作区时，
// 同时清除计时器并丢弃尚未返回的查询结果（包括失败响应）。
export function useJobPolling<T>(options: {
  jobId: () => number | undefined
  interval: number
  query: (jobId: number) => Promise<T>
  update: (status: T) => void
  failed: (error: unknown) => void
}) {
  watch(options.jobId, (id, _, onCleanup) => {
    if (id === undefined) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    onCleanup(() => {
      active = false
      clearTimeout(timer)
    })

    async function poll(jobId: number) {
      let status: T
      try {
        status = await options.query(jobId)
      } catch (error) {
        if (active) options.failed(error)
        return
      }
      if (!active) return
      options.update(status)
      // 终态处理会同步清空任务编号，触发上面的清理。
      if (active) timer = setTimeout(() => void poll(jobId), options.interval)
    }
    void poll(id)
  }, { immediate: true, flush: 'sync' })
}
