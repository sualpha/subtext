import type { Catalog, Page, ReadingAnnotation, ReadingPosition } from '../library'

export type RpcArgs = Record<string, unknown>

interface CachedValue {
  key: string
  group: string
  data: unknown
  time: number
}

export interface PendingWrite {
  id?: number
  command: string
  args: RpcArgs
  createdAt: string
}

const CACHE_LIMITS = new Map([
  ['list_documents', 1], ['load_book_covers', 18], ['catalog', 16],
  ['read_document', 80], ['ensure_and_list_epub_media', 65], ['read_epub_media_batch', 16],
  ['ensure_and_list_page_references', 65], ['list_reading_bookmarks', 24], ['list_reading_annotations', 24],
  ['load_reading_position', 24], ['get_chapter_guide_state', 65], ['lookup_local_term', 60],
  ['get_quick_lookup_state', 16], ['load_engine_settings', 1], ['load_task_routing', 1],
  ['list_research_sessions', 16], ['get_research_session', 24], ['list_topic_maps', 16], ['get_topic_map', 24],
])

let opening: Promise<IDBDatabase> | undefined
function openDatabase() {
  opening ??= new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('subtext-companion', 1)
    request.onupgradeneeded = () => {
      const db = request.result
      db.createObjectStore('cache', { keyPath: 'key' }).createIndex('group', 'group')
      db.createObjectStore('outbox', { keyPath: 'id', autoIncrement: true })
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  })
  return opening
}

async function read<T>(storeName: string, operation: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await openDatabase()
  return new Promise((resolve, reject) => {
    const request = operation(db.transaction(storeName).objectStore(storeName))
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  })
}

async function write(storeName: string, operation: (store: IDBObjectStore) => void): Promise<void> {
  const db = await openDatabase()
  return new Promise((resolve, reject) => {
    const transaction = db.transaction(storeName, 'readwrite')
    transaction.oncomplete = () => resolve()
    transaction.onabort = () => reject(transaction.error)
    operation(transaction.objectStore(storeName))
  })
}

function cacheKey(command: string, args: RpcArgs) {
  if (command === 'read_document') return JSON.stringify([command, args.documentId, args.startOffset])
  if (command === 'get_chapter_guide_state') {
    return JSON.stringify([command, args.documentId, args.pageStart ?? null, args.pageEnd ?? null, args.guideMode ?? null])
  }
  return JSON.stringify([command, Object.fromEntries(Object.entries(args).sort(([a], [b]) => a.localeCompare(b)))])
}

async function putCache(command: string, args: RpcArgs, data: unknown) {
  const limit = CACHE_LIMITS.get(command)
  if (!limit) return
  const key = cacheKey(command, args)
  await write('cache', store => {
    store.put({ key, group: command, data, time: Date.now() } satisfies CachedValue)
    const recent = store.index('group').getAll(command)
    recent.onsuccess = () => {
      const excess = (recent.result as CachedValue[]).sort((a, b) => b.time - a.time).slice(limit)
      for (const item of excess) store.delete(item.key)
    }
  })
}

export async function cacheResponse(command: string, args: RpcArgs, data: unknown) {
  if (command === 'read_document') {
    const { catalog, ...page } = data as Page
    if (catalog) await putCache('catalog', { documentId: args.documentId }, catalog)
    await putCache(command, args, page)
  } else {
    await putCache(command, args, data)
  }
}

export async function cachedResponse(command: string, args: RpcArgs): Promise<unknown> {
  if (!CACHE_LIMITS.has(command)) return undefined
  const key = cacheKey(command, args)
  const item: CachedValue | undefined = await read('cache', store => store.get(key))
  if (command === 'read_document') {
    const offset = Number(args.startOffset)
    const candidates: CachedValue[] = item ? [item] : await read('cache', store => store.index('group').getAll(command))
    const match = candidates.filter(candidate => {
      const [, documentId] = JSON.parse(candidate.key) as [string, string]
      const page = candidate.data as Page
      return documentId === args.documentId && page.start_offset <= offset && offset < page.end_offset
    }).sort((a, b) => (b.data as Page).end_offset - (a.data as Page).end_offset)[0]
    if (!match) return undefined
    const page = match.data as Page
    const catalog = args.includeCatalog ? await cachedResponse('catalog', { documentId: args.documentId }) as Catalog | undefined : undefined
    return catalog ? { ...page, catalog } : page
  }
  return item?.data
}

export const pendingWrites = () => read<PendingWrite[]>('outbox', store => store.getAll())

export function queueWrite(entry: PendingWrite) {
  return write('outbox', store => {
    if (entry.command !== 'save_reading_position') {
      store.add(entry)
      return
    }
    const cursor = store.openCursor()
    cursor.onsuccess = () => {
      const item = cursor.result
      if (!item) {
        store.add(entry)
        return
      }
      const previous = item.value as PendingWrite
      if (previous.command === entry.command && previous.args.documentId === entry.args.documentId) item.delete()
      item.continue()
    }
  })
}

export const removeWrite = (id: number) => write('outbox', store => { store.delete(id) })

export function removePositions(documentId: string, throughId = Infinity) {
  return write('outbox', store => {
    const cursor = store.openCursor()
    cursor.onsuccess = () => {
      const item = cursor.result
      if (!item) return
      const entry = item.value as PendingWrite
      if (entry.command === 'save_reading_position' && entry.args.documentId === documentId && entry.id! <= throughId) item.delete()
      item.continue()
    }
  })
}

export const positionFromArgs = (args: RpcArgs): ReadingPosition => ({
  page_start: Number(args.pageStart), offset: Number(args.offset),
})

export function annotationDrafts(base: ReadingAnnotation[], entries: PendingWrite[], documentId: unknown) {
  const result = new Map(base.map(item => [`${item.start_offset}:${item.end_offset}`, item]))
  for (const entry of entries) {
    if (entry.args.documentId !== documentId) continue
    if (entry.command !== 'save_reading_annotation' && entry.command !== 'remove_reading_annotation') continue
    const range = entry.args.range as Pick<ReadingAnnotation, 'start_offset' | 'end_offset'>
    const key = `${range.start_offset}:${range.end_offset}`
    if (entry.command === 'remove_reading_annotation') {
      result.delete(key)
    } else {
      result.set(key, {
        ...range,
        quote: String(entry.args.quote ?? ''),
        body: String(entry.args.body ?? ''),
        color: (entry.args.color ?? 'jade') as ReadingAnnotation['color'],
        updated_at: entry.createdAt,
      })
    }
  }
  return [...result.values()].sort((a, b) => a.start_offset - b.start_offset || a.end_offset - b.end_offset)
}
