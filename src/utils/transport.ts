import type { Event, EventCallback, UnlistenFn } from '@tauri-apps/api/event'
import { ref } from 'vue'
import type { Page, ReadingAnnotation, ReadingPosition } from '../library'
import {
  annotationDrafts, cachedResponse, cacheResponse, pendingWrites, positionFromArgs,
  queueWrite, removePositions, removeWrite, type PendingWrite, type RpcArgs,
} from './offlineCache'

export type { UnlistenFn } from '@tauri-apps/api/event'

export const isTauriDesktop = () => typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window
export const companionOnline = ref(false)
export const companionAuthRequired = ref(false)
export const companionAccessRequired = ref(false)
export const companionSyncError = ref('')
export const companionConflicts = ref<Record<string, ReadingPosition | null>>({})
const PREFS_KEY = 'subtext.companion.reading-preferences'
const PAIRED_KEY = 'subtext.companion.paired'
const SESSION_PATH = '/api/auth/session'
const activePositions = new Map<string, ReadingPosition | null>()

class Offline extends Error {
  constructor(message = '离线伴读（电脑未连接）。可以继续阅读已缓存的正文。') { super(message) }
}
class AuthRequired extends Error {
  constructor() { super('需要重新完成 Subtext 伴读配对。') }
}
export const isCompanionConnectionError = (error: unknown) => error instanceof Offline || error instanceof AuthRequired

class RpcError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}

type RequestOptions = { upload?: boolean; keepalive?: boolean; signal?: AbortSignal }
let restoringSession: Promise<void> | undefined

function restoreSession() {
  restoringSession ??= request<void>(SESSION_PATH, {}, {}, false)
    .finally(() => { restoringSession = undefined })
  return restoringSession
}

async function request<T>(path: string, body: unknown, options: RequestOptions = {}, canRestore = true): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      redirect: 'manual',
      cache: 'no-store',
      headers: options.upload ? undefined : { 'Content-Type': 'application/json' },
      body: options.upload ? body as FormData : JSON.stringify(body),
      keepalive: options.keepalive,
      signal: options.signal ?? AbortSignal.timeout(options.upload ? 180_000 : 12_000),
    })
  } catch {
    companionOnline.value = false
    throw new Offline()
  }
  const isPairing = path === '/api/auth/pair'
  const payload = await response.json().catch(() => null)
  if (response.status === 401 && payload?.code === 'companion_session_required') {
    if (canRestore && !isPairing) {
      await restoreSession()
      return request<T>(path, body, options, false)
    }
    companionOnline.value = false
    if (path === SESSION_PATH) {
      companionAccessRequired.value = false
      companionAuthRequired.value = true
      try { localStorage.removeItem(PAIRED_KEY) } catch { /* 浏览器可禁用存储。 */ }
      throw new AuthRequired()
    }
    // A newly restored session can be invalidated if the gateway restarts again before the retry arrives.
    throw new Offline('正在恢复伴读连接，可以继续阅读已缓存的正文。')
  }
  if (response.type === 'opaqueredirect'
    || ([401, 403].includes(response.status) && payload?.status !== 'failure')) {
    companionOnline.value = false
    companionAccessRequired.value = true
    throw new Offline('Cloudflare Access 需要重新登录。可以继续阅读已缓存的正文。')
  }
  if (response.status === 503 || (response.status >= 500 && !payload) || (response.ok && !payload)) {
    companionOnline.value = false
    throw new Offline()
  }
  if (!response.ok || payload?.status !== 'success') {
    throw new RpcError(payload?.error || (response.status === 413 ? '单文件上限为 256 MiB。' : '伴读请求未完成。'), response.status)
  }
  companionOnline.value = true
  companionAccessRequired.value = false
  companionAuthRequired.value = false
  return payload.data as T
}

const rpc = <T>(command: string, args: RpcArgs = {}) =>
  request<T>('/api/rpc', { command, args }, { keepalive: command === 'save_reading_position' })

export async function pairCompanion(secret: string) {
  await request('/api/auth/pair', { secret })
  await rpc('companion_status')
  try { localStorage.setItem(PAIRED_KEY, '1') } catch { /* 浏览器可禁用存储。 */ }
  connectEvents()
}

export async function bootstrapCompanion() {
  try {
    await rpc('companion_status')
    try { localStorage.setItem(PAIRED_KEY, '1') } catch { /* 浏览器可禁用存储。 */ }
    return true
  } catch (error) {
    if (error instanceof AuthRequired) return false
    try { return localStorage.getItem(PAIRED_KEY) === '1' } catch { return false }
  }
}

export async function previewUploadedDocument<T>(file: File) {
  if (file.size > 256 * 1024 * 1024) throw new Error('单文件上限为 256 MiB。')
  const body = new FormData()
  body.append('file', file)
  return request<T>('/api/import/preview', body, { upload: true })
}

function readPreferences() {
  try { return JSON.parse(localStorage.getItem(PREFS_KEY) || 'null') } catch { return null }
}

export async function fetchCompanionPosition(documentId: string) {
  return rpc<ReadingPosition | null>('load_reading_position', { documentId })
}

async function readPosition(documentId: string) {
  const args = { documentId }
  const pending = (await pendingWrites().catch(() => [])).reverse().find(entry =>
    entry.command === 'save_reading_position' && entry.args.documentId === documentId,
  )
  if (pending) return positionFromArgs(pending.args)
  try {
    const position = await fetchCompanionPosition(documentId)
    activePositions.set(documentId, position)
    await cacheResponse('load_reading_position', args, position).catch(() => {})
    return position
  } catch (error) {
    if (!(error instanceof Offline)) throw error
    const position = await cachedResponse('load_reading_position', args).catch(() => undefined) as ReadingPosition | null | undefined
    return position ?? null
  }
}

type SyncResult = { conflict: boolean; position: ReadingPosition | null }

let flushing: Promise<void> | undefined

async function flushOutbox() {
  const queue = await pendingWrites().catch(() => [])
  const rejected: number[] = []
  for (const entry of queue) {
    if (entry.id === undefined || companionAuthRequired.value) break
    const { command, args, id } = entry
    const documentId = String(args.documentId)
    try {
      if (command === 'save_reading_position') {
        if (documentId in companionConflicts.value) continue
        const expected = activePositions.has(documentId)
          ? activePositions.get(documentId)
          : (await cachedResponse('load_reading_position', { documentId })) ?? null
        const result = await rpc<SyncResult>(command, { ...args, expected })
        if (result.conflict) {
          companionConflicts.value = { ...companionConflicts.value, [documentId]: result.position }
          continue
        }
        activePositions.set(documentId, result.position)
        await cacheResponse('load_reading_position', { documentId }, result.position)
      } else {
        const annotations = await rpc(command, args)
        await cacheResponse('list_reading_annotations', { documentId }, annotations)
      }
      await removeWrite(id)
      if (command !== 'save_reading_position') dispatchEvent(new CustomEvent('subtext:annotations-synced', { detail: documentId }))
    } catch (error) {
      if (error instanceof Offline || error instanceof AuthRequired || (error instanceof RpcError && error.status === 429)) break
      rejected.push(id)
      companionSyncError.value = `有 ${rejected.length} 条离线更改未能同步。草稿保留在此设备，可在连接后重试。`
    }
  }
  if (!rejected.length && companionOnline.value && !companionAuthRequired.value) companionSyncError.value = ''
}

export function syncCompanionWrites(): Promise<void> {
  if (flushing) return flushing
  const run = () => flushOutbox()
  flushing = Promise.resolve(navigator.locks ? navigator.locks.request('subtext-companion-sync', run) : run())
    .finally(() => { flushing = undefined })
  return flushing
}

export async function resolveCompanionPosition(documentId: string, keepPhone: boolean) {
  if (!(documentId in companionConflicts.value)) return
  await flushing
  const base = await fetchCompanionPosition(documentId)
  await acceptCompanionPosition(documentId, base)
  if (!keepPhone) await removePositions(documentId)
  const { [documentId]: _, ...others } = companionConflicts.value
  companionConflicts.value = others
  if (keepPhone) await syncCompanionWrites()
  return base
}

export async function acceptCompanionPosition(documentId: string, position: ReadingPosition | null) {
  activePositions.set(documentId, position)
  await cacheResponse('load_reading_position', { documentId }, position).catch(() => {})
}

export async function hasPendingPositionWrite(documentId: string): Promise<boolean> {
  const queue = await pendingWrites().catch(() => [])
  return queue.some(entry => entry.command === 'save_reading_position' && entry.args.documentId === documentId)
}

export function isKnownCompanionPosition(documentId: string, position: ReadingPosition | null): boolean {
  if (!activePositions.has(documentId)) return false
  const prev = activePositions.get(documentId) ?? null
  return prev?.page_start === position?.page_start && prev?.offset === position?.offset
}

async function readAnnotations(args: RpcArgs) {
  let base: ReadingAnnotation[]
  try {
    base = await rpc('list_reading_annotations', args)
    await cacheResponse('list_reading_annotations', args, base).catch(() => {})
  } catch (error) {
    if (!(error instanceof Offline)) throw error
    base = await cachedResponse('list_reading_annotations', args).catch(() => undefined) as ReadingAnnotation[] ?? []
  }
  return annotationDrafts(base, await pendingWrites().catch(() => []), args.documentId)
}

async function writeAnnotation(command: string, args: RpcArgs) {
  if (companionOnline.value && !(await pendingWrites().catch(() => [])).some(entry =>
    entry.args.documentId === args.documentId && entry.command.includes('annotation'),
  )) {
    try {
      const data = await rpc<ReadingAnnotation[]>(command, args)
      await cacheResponse('list_reading_annotations', { documentId: args.documentId }, data).catch(() => {})
      return annotationDrafts(data, await pendingWrites().catch(() => []), args.documentId)
    } catch (error) {
      if (!(error instanceof Offline)) throw error
    }
  }
  const entry: PendingWrite = { command, args, createdAt: new Date().toISOString() }
  await queueWrite(entry)
  if (companionOnline.value) void (flushing ?? Promise.resolve()).then(syncCompanionWrites).catch(() => {})
  const base = await cachedResponse('list_reading_annotations', { documentId: args.documentId }) as ReadingAnnotation[] ?? []
  return annotationDrafts(base, await pendingWrites(), args.documentId)
}

const IMMUTABLE_CACHE_LIMIT = 140
const immutableMemoryCache = new Map<string, unknown>()

function immutableCacheKey(command: string, args: RpcArgs): string | null {
  if (command === 'read_document' && !args.includeCatalog) {
    return `read:${args.documentId}:${args.startOffset}`
  }
  if (command === 'ensure_and_list_page_styles' && !args.forceRebuild) {
    return `styles:${args.documentId}:${args.startOffset}:${args.endOffset}`
  }
  if (command === 'ensure_and_list_page_references' && !args.forceRebuild) {
    return `refs:${args.documentId}:${args.startOffset}:${args.endOffset}`
  }
  if (command === 'ensure_and_list_epub_media' && !args.forceRebuild && !args.includeAll) {
    return `media:${args.documentId}:${args.startOffset}:${args.endOffset}`
  }
  if (command === 'read_epub_media_batch' && Array.isArray(args.mediaIds)) {
    const ids = [...(args.mediaIds as string[])].sort().join(',')
    return ids ? `media-batch:${args.documentId}:${ids}` : null
  }
  return null
}

function getImmutableMemory<T>(key: string): T | undefined {
  if (!immutableMemoryCache.has(key)) return undefined
  const value = immutableMemoryCache.get(key) as T
  // 刷新 LRU 顺序
  immutableMemoryCache.delete(key)
  immutableMemoryCache.set(key, value)
  return value
}

function setImmutableMemory(key: string, value: unknown) {
  immutableMemoryCache.delete(key)
  immutableMemoryCache.set(key, value)
  if (immutableMemoryCache.size > IMMUTABLE_CACHE_LIMIT) {
    const oldest = immutableMemoryCache.keys().next().value
    if (oldest !== undefined) immutableMemoryCache.delete(oldest)
  }
}

export async function invoke<T>(command: string, args: RpcArgs = {}): Promise<T> {
  if (isTauriDesktop()) {
    const tauri = await import('@tauri-apps/api/core')
    return tauri.invoke<T>(command, args)
  }
  switch (command) {
    case 'load_reading_preferences': return readPreferences() as T
    case 'save_reading_preferences':
      localStorage.setItem(PREFS_KEY, JSON.stringify(args.preferences))
      return args.preferences as T
    case 'list_system_fonts': return [] as T
    case 'is_window_fullscreen': return false as T
    case 'open_external_url': {
      const url = new URL(String(args.url))
      if (!['https:', 'http:'].includes(url.protocol)) throw new Error('外部链接仅支持 HTTP 或 HTTPS。')
      window.open(url, '_blank', 'noopener,noreferrer')
      return undefined as T
    }
    case 'load_reading_position': return await readPosition(String(args.documentId)) as T
    case 'save_reading_position':
      await queueWrite({ command, args, createdAt: new Date().toISOString() })
      if (companionOnline.value) void (flushing ?? Promise.resolve()).then(syncCompanionWrites).catch(() => {})
      return null as T
    case 'list_reading_annotations': return await readAnnotations(args) as T
    case 'save_reading_annotation':
    case 'remove_reading_annotation': return await writeAnnotation(command, args) as T
  }

  // CORE-01 不可变快照读取：优先命中内存 LRU → IndexedDB 本地缓存（0ms 零网络等待），未命中再请求电脑端
  const memKey = immutableCacheKey(command, args)
  if (memKey) {
    const memHit = getImmutableMemory<T>(memKey)
    if (memHit !== undefined) return memHit
    const idbHit = await cachedResponse(command, args).catch(() => undefined)
    if (idbHit !== undefined) {
      setImmutableMemory(memKey, idbHit)
      return idbHit as T
    }
  }

  try {
    const result = await rpc<T>(command, args)
    if (memKey) setImmutableMemory(memKey, result)
    await cacheResponse(command, args, result).catch(() => {})
    return result
  } catch (error) {
    if (!(error instanceof Offline)) throw error
    const cached = await cachedResponse(command, args).catch(() => undefined)
    if (cached !== undefined) {
      if (memKey) setImmutableMemory(memKey, cached)
      return cached as T
    }
    throw error
  }
}

let prefetchGeneration = 0
async function warmPageBundle(documentId: string, startOffset: number, generation: number): Promise<Page | null> {
  if (!companionOnline.value || generation !== prefetchGeneration) return null
  try {
    const p = await invoke<Page>('read_document', { documentId, startOffset, includeCatalog: false })
    if (!companionOnline.value || generation !== prefetchGeneration) return p
    // 同步预热正交排版样式、文内注码与本页插图元数据，确保切页零跳动、零闪烁
    const [, , mediaRes] = await Promise.all([
      invoke('ensure_and_list_page_styles', {
        documentId, startOffset: p.start_offset, endOffset: p.end_offset, forceRebuild: false,
      }).catch(() => {}),
      invoke('ensure_and_list_page_references', {
        documentId, startOffset: p.start_offset, endOffset: p.end_offset, forceRebuild: false,
      }).catch(() => {}),
      invoke<{ page_media?: { media_id: string }[] }>('ensure_and_list_epub_media', {
        documentId, startOffset: p.start_offset, endOffset: p.end_offset, includeAll: false, forceRebuild: false,
      }).catch(() => null),
    ])
    const mediaIds = (mediaRes?.page_media ?? []).map(item => item.media_id).slice(0, 6)
    if (mediaIds.length && companionOnline.value && generation === prefetchGeneration) {
      await invoke('read_epub_media_batch', { documentId, mediaIds }).catch(() => {})
    }
    return p
  } catch {
    return null
  }
}

export async function prefetchReadingPages(documentId: string, page: Page, extraOffsets: number[] = []) {
  const generation = ++prefetchGeneration
  const seen = new Set<number>([page.start_offset])

  // 1) 优先预加载紧邻的上一页、下一页以及相邻章节起点（左滑/右滑最高频目标）
  const immediateTargets: number[] = []
  if (page.next_offset !== null) immediateTargets.push(page.next_offset)
  if (page.previous_offset !== null) immediateTargets.push(page.previous_offset)
  for (const off of extraOffsets) {
    if (Number.isFinite(off) && off >= 0) immediateTargets.push(off)
  }

  let nextCursor: number | null = page.next_offset
  for (const target of immediateTargets) {
    if (!companionOnline.value || generation !== prefetchGeneration) return
    if (seen.has(target)) continue
    seen.add(target)
    const loaded = await warmPageBundle(documentId, target, generation)
    if (target === page.next_offset && loaded) {
      nextCursor = loaded.next_offset
    }
  }

  // 2) 继续向后静默预热后续 3 段正文与样式
  for (let index = 0; index < 3 && nextCursor !== null && companionOnline.value && generation === prefetchGeneration; index++) {
    if (seen.has(nextCursor)) break
    seen.add(nextCursor)
    const loaded = await warmPageBundle(documentId, nextCursor, generation)
    if (!loaded) break
    nextCursor = loaded.next_offset
  }
}

const listeners = new Map<string, Set<(event: MessageEvent) => void>>()
let stream: EventSource | undefined
let reconnectTimer: number | undefined
let connecting = false
let reconnectDelay = 750
let connectionGeneration = 0

export function refreshCompanionConnection() {
  if (isTauriDesktop()) return
  connectionGeneration++
  stream?.close()
  stream = undefined
  connecting = false
  if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
  reconnectTimer = undefined
  reconnectDelay = 750
  connectEvents()
}

function retryEvents() {
  if (document.hidden || companionAuthRequired.value || reconnectTimer !== undefined) return
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = undefined
    connectEvents()
  }, reconnectDelay)
  reconnectDelay = Math.min(reconnectDelay * 2, 15_000)
}

function connectEvents() {
  if (stream || connecting || document.hidden || companionAuthRequired.value) return
  connecting = true
  const generation = connectionGeneration
  void rpc<{ ticket: string }>('companion_event_ticket').then(({ ticket }) => {
    if (generation !== connectionGeneration) return
    const events = new EventSource(`/api/events?ticket=${encodeURIComponent(ticket)}`)
    stream = events
    for (const [name, callbacks] of listeners) {
      for (const callback of callbacks) events.addEventListener(name, callback)
    }
    events.onopen = () => {
      if (stream !== events) return
      companionOnline.value = true
      reconnectDelay = 750
      void syncCompanionWrites().catch(() => {})
      dispatchEvent(new Event('subtext:companion-connected'))
    }
    events.onerror = () => {
      if (stream !== events) return
      events.close()
      stream = undefined
      companionOnline.value = false
      retryEvents()
    }
  }).catch(() => {
    if (generation === connectionGeneration) retryEvents()
  }).finally(() => {
    if (generation === connectionGeneration) connecting = false
  })
}

export async function listen<T>(name: string, handler: EventCallback<T>): Promise<UnlistenFn> {
  if (isTauriDesktop()) {
    const tauri = await import('@tauri-apps/api/event')
    return tauri.listen(name, handler)
  }
  const callback = (event: MessageEvent) => {
    let payload: T
    try { payload = JSON.parse(event.data) as T } catch { return }
    handler({ event: name, id: 0, payload } satisfies Event<T>)
  }
  const callbacks = listeners.get(name) ?? new Set()
  callbacks.add(callback)
  listeners.set(name, callbacks)
  stream?.addEventListener(name, callback)
  connectEvents()
  return () => {
    callbacks.delete(callback)
    if (!callbacks.size) listeners.delete(name)
    stream?.removeEventListener(name, callback)
  }
}
