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
    throw new RpcError(payload?.error || (response.status === 413 ? '单文件上限为 50 MiB。' : '伴读请求未完成。'), response.status)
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
  if (file.size > 50 * 1024 * 1024) throw new Error('单文件上限为 50 MiB。')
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
  try {
    const result = await rpc<T>(command, args)
    await cacheResponse(command, args, result).catch(() => {})
    return result
  } catch (error) {
    if (!(error instanceof Offline)) throw error
    const cached = await cachedResponse(command, args).catch(() => undefined)
    if (cached !== undefined) return cached as T
    throw error
  }
}

let prefetchGeneration = 0
export async function prefetchReadingPages(documentId: string, page: Page) {
  const generation = ++prefetchGeneration
  let offset = page.next_offset
  for (let index = 0; index < 4 && offset !== null && companionOnline.value && generation === prefetchGeneration; index++) {
    try {
      const args = { documentId, startOffset: offset, includeCatalog: false }
      const cached = await cachedResponse('read_document', args) as Page | undefined
      const next = cached?.start_offset === offset ? cached : await invoke<Page>('read_document', args)
      offset = next.next_offset
    } catch { break }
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
