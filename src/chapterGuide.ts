import { invoke } from '@tauri-apps/api/core'
import type { TextRange } from './library' // 沿用正文读取的码点区间类型。

export type GuideMode = 'inquiry' | 'suspense' | 'overview'

export interface GuideCastReminder {
  name: string
  tag: string
  note: string
  source?: 'local' | 'model'
}

export interface GuideWatchAnchor {
  start_offset: number
  end_offset: number
  quote_hash: string
  quote: string | null
  verified_against_snapshot: boolean
}

export interface GuideWatchPoint {
  tip: string
  anchor: GuideWatchAnchor | null
}

export interface ChapterGuideItem {
  document_id: string
  snapshot_hash: string
  start_offset: number
  end_offset: number
  guide_mode: GuideMode
  hook_or_bridge: string
  cast_reminders: GuideCastReminder[]
  watch_points: GuideWatchPoint[]
  verification_tier: string
  provider: string | null
  model: string | null
  created_at: string
  updated_at: string
}

export interface BookGuideSettings {
  document_id: string
  snapshot_hash: string
  enabled: boolean
  guide_mode: GuideMode
  default_collapsed: boolean
  granted_provider: string | null
  granted_model: string | null
  granted_endpoint: string | null
  updated_at: string | null
}

export interface GuideEngineInfo {
  provider: string | null
  provider_label: string
  model: string | null
  effort: string | null
  compat_base_url: string | null
  is_local: boolean
  route_role: 'companion' | 'subagent' | 'primary'
  ready: boolean
  error: string | null
}

export interface ChapterGuideState {
  document_id: string
  snapshot_hash: string
  genre: string
  genre_label?: string
  genre_lens_label?: string
  settings: BookGuideSettings
  active_mode: GuideMode
  engine: GuideEngineInfo
  needs_reconfirm: boolean
  endpoint_already_granted?: boolean
  guide: ChapterGuideItem | null // 当前页最多有一条启发式微导览缓存。
  local_cast?: GuideCastReminder[] // 纯本机 0ms 防剧透登场人物胶囊。
  next_page: (TextRange & { cached: boolean }) | null // 只有紧接着的一页可安排预备。
}

export interface PartialChapterGuide {
  hook_or_bridge: string
  cast_reminders: GuideCastReminder[]
  watch_points: GuideWatchPoint[]
}

export interface ChapterGuideProgress {
  phase: 'starting' | 'generating' | 'streaming' // 生成结果统一在完成事件返回。
  start_offset?: number
  end_offset?: number
  guide_mode?: GuideMode
  partial?: PartialChapterGuide
}

export interface ChapterGuideUpdateEvent {
  document_id: string
  job_id: number
  request_id: number // 用发起请求的标识拒绝旧页的更新。
  progress: ChapterGuideProgress
}

export interface ChapterGuideFinishedEvent {
  document_id: string
  job_id: number
  request_id: number // 同一原文页重新生成时也区分请求。
  state: 'finished' | 'cancelled' | 'failed'
  data?: {
    guide: ChapterGuideItem | null // 最终结果只对应本页。
    needs_reconfirm?: boolean
  }
  error?: string
}

export function guideBoundsKey(startOffset: number, endOffset: number): string {
  return `${startOffset}:${endOffset}`
}

export function getChapterGuideState(documentId: string, range?: TextRange | null) { // 可只获取书籍设置或精确读取正文页。
  return invoke<ChapterGuideState>('get_chapter_guide_state', {
    documentId,
    pageStart: range?.start_offset ?? null, // 使用已打开的阅读页起点。
    pageEnd: range?.end_offset ?? null, // 使用已打开的阅读页终点。
  })
}

export function saveChapterGuideSettings(input: {
  documentId: string
  enabled?: boolean
  guideMode?: GuideMode
  defaultCollapsed?: boolean
  confirmEndpoint?: boolean
  range?: TextRange | null // 同时返回当前页导览以即时更新显示。
}) {
  return invoke<ChapterGuideState>('save_chapter_guide_settings', {
    documentId: input.documentId,
    enabled: input.enabled ?? null,
    guideMode: input.guideMode ?? null,
    defaultCollapsed: input.defaultCollapsed ?? null,
    confirmEndpoint: input.confirmEndpoint ?? false,
    pageStart: input.range?.start_offset ?? null, // 保存后读取同一对应页的缓存。
    pageEnd: input.range?.end_offset ?? null, // 省略范围时只返回书籍设置。
  })
}

export function startChapterGuideJob(input: {
  documentId: string
  range: TextRange // 模型请求绑定当前页的实际正文区间。
  prewarmFrom?: number // 背景预备时携带正在阅读的页起点。
  requestId: number // 标识对应的本次界面请求。
  guideMode: GuideMode // 缓存与提示词使用此模式。
  forceRegenerate: boolean // 仅手动重试或重生成时跳过缓存。
}) {
  return invoke<number>('start_chapter_guide_job', {
    documentId: input.documentId,
    pageStart: input.range.start_offset, // 当前阅读页的起点。
    pageEnd: input.range.end_offset, // 当前阅读页的终点。
    prewarmFrom: input.prewarmFrom ?? null, // 后端复核下一页确实紧接当前阅读页。
    requestId: input.requestId, // Rust 在更新和完成事件中返回此值。
    guideMode: input.guideMode, // 后端按选中的模式限制正文。
    forceRegenerate: input.forceRegenerate, // 已缓存时默认复用本页。
  })
}

export function cancelBookChapterGuide(documentId: string, requestId: number) { // 页面离开后只取消已经离开的请求。
  return invoke<void>('cancel_book_chapter_guide', { documentId, requestId }) // 不会中断后续页的新任务。
} // 应用内设置关闭另由后端取消本书的所有在途导览。
