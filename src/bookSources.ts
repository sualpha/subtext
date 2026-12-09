import { invoke } from '@tauri-apps/api/core'
import type { Book } from './library'

export type BookSourceCapability = 'search' | 'catalog' | 'download' // 搜书、追更目录和正文下载分别验证。
export interface BookSourceRepairSettings { // 保留模型路由的绑定值。
  profile: { provider: string | null; model: string | null; compat_base_url: string | null } | null // 显示已选择的引擎和端点。
  error: string | null // 路由不可用时仍可普通导入。
}

export interface BookSource {
  source_id: string
  name: string
  base_url: string
  priority: number
  request_interval_seconds: number
  download_concurrency: number
  enabled: boolean
  capability: BookSourceCapability // 按书源显示实际可用能力。
  has_explore?: boolean
  last_error: string | null
  last_checked_at: string | null
  updated_at: string
}

export interface ExploreCategory {
  title: string
  url: string
}

export interface SourceExploreList {
  source_id: string
  source_name: string
  categories: ExploreCategory[]
}

export interface SourceExploreBooks {
  books: SourceSearchBook[]
  page: number
  source_name: string
}

export interface BookSourceImportIssue {
  index: number
  name: string
  issues: string[]
}

export interface BookSourceImportResult {
  sources: BookSource[]
  total: number
  imported: number
  rejected: BookSourceImportIssue[]
}

export interface SourceSearchBook {
  source_id: string
  source_name: string
  book_url: string
  title: string
  author: string
  synopsis: string
  last_chapter: string
  capability: BookSourceCapability // 搜索结果按能力提供下一步操作。
}

export interface SourceSearchResult {
  books: SourceSearchBook[]
  errors: { source_id: string; source_name: string; message: string }[]
  page: number
}

export interface BookSubscription {
  sub_id: string
  source_id: string
  source_name: string
  book_url: string
  title: string
  author: string
  synopsis: string
  book_status: 'ongoing' | 'completed' | 'unknown'
  remote_chapters: number
  catalog_only: boolean // 目录订阅仅检查新章。
  downloaded_chapters: number
  sync_status: 'idle' | 'running' | 'paused' | 'completed' | 'catalog' | 'error' | 'access_denied' | 'rate_limited' | 'network' | 'unsupported' | 'mismatch' | 'incomplete' // 目录检查与正文下载分别显示。
  last_error: string | null
  document_id: string | null
  created_at: string
  updated_at: string
  last_sync_at: string | null
}

export interface BookSyncProgress {
  stage: string
  title?: string
  downloaded: number
  total: number
  chapter_title: string
}

export interface BookSyncFinishedData {
  subscription: BookSubscription
  document: Book | null
  partial: boolean
  error?: string
  new_chapters?: number // 只检查目录时回传新增章数。
}

export type BookSyncStatus =
  | { job_id?: number; state: 'running' | 'cancelling'; progress: BookSyncProgress }
  | { job_id?: number; state: 'finished'; result: BookSyncFinishedData; cancelled: boolean }
  | { job_id?: number; state: 'cancelled' | 'failed'; error: string }

export const listBookSources = () => invoke<BookSource[]>('list_book_sources')

export const loadBookSourceRepairSettings = () => invoke<BookSourceRepairSettings>('book_source_repair_settings') // 读取修复授权目标。

export const importBookSources = (content: string, autoRepair = false, approvedProfile?: BookSourceRepairSettings['profile']) => // 一次发起修复和导入。
  invoke<BookSourceImportResult>('import_book_sources', { content, autoRepair, approvedProfile }) // 绑定已显示的模型配置。

export const configureBookSource = (input: {
  source_id: string
  priority?: number
  enabled?: boolean
  request_interval_seconds?: number
  download_concurrency?: number
}) => invoke<BookSource>('configure_book_source', { input })

export const deleteBookSource = (sourceId: string) =>
  invoke<{ deleted: boolean }>('delete_book_source', { sourceId })

export const searchBookSources = (query: string, page = 1, sourceId?: string | null) =>
  invoke<SourceSearchResult>('search_book_sources', { query, page, sourceId: sourceId || null })

export const listSourceExplore = (sourceId: string) =>
  invoke<SourceExploreList>('list_source_explore', { sourceId })

export const fetchSourceExplore = (sourceId: string, urlTemplate: string, page = 1) =>
  invoke<SourceExploreBooks>('fetch_source_explore', { sourceId, urlTemplate, page })

export const listBookSubscriptions = () => invoke<BookSubscription[]>('list_book_subscriptions')

export const deleteBookSubscription = (subId: string) =>
  invoke<{ deleted: boolean }>('delete_book_subscription', { subId })

export const startBookSync = (input: {
  resume_task_id?: string
  resume_saved?: boolean
  source_id?: string
  book_url?: string
  sub_id?: string
  title?: string
  author?: string
  synopsis?: string
}) => invoke<number>('start_book_sync', { input })

export const activeBookSync = () => invoke<BookSyncStatus | null>('active_book_sync')

export const bookSyncStatus = (jobId: number) =>
  invoke<BookSyncStatus>('book_sync_status', { jobId })

export const cancelBookSync = (jobId: number) =>
  invoke<void>('cancel_book_sync', { jobId })
