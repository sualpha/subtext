import type { Book } from './library'

export type ShelfSortKey = 'recent' | 'imported' | 'chars_desc' | 'title'
export type ShelfViewMode = 'grid' | 'list'

export interface BookTaskBadge {
  state: 'running' | 'attention'
  label: string
}

const PINNED_STORAGE_KEY = 'subtext.shelf.pinned.v1'
const RECENT_STORAGE_KEY = 'subtext.shelf.recent.v1'
const VIEW_MODE_STORAGE_KEY = 'subtext.shelf.viewMode.v1'

export function loadPinnedBookIds(): string[] {
  try {
    const raw = window.localStorage.getItem(PINNED_STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string') : []
  } catch {
    return []
  }
}

export function savePinnedBookIds(ids: string[]): void {
  try {
    window.localStorage.setItem(PINNED_STORAGE_KEY, JSON.stringify(ids))
  } catch {
    // 忽略受限环境存储异常
  }
}

export function loadRecentBookMap(): Record<string, number> {
  try {
    const raw = window.localStorage.getItem(RECENT_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return {}
    const cleaned: Record<string, number> = {}
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof value === 'number' && Number.isFinite(value)) cleaned[key] = value
    }
    return cleaned
  } catch {
    return {}
  }
}

export function saveRecentBookMap(map: Record<string, number>): void {
  try {
    window.localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(map))
  } catch {
    // 忽略受限环境存储异常
  }
}

export function loadShelfViewMode(): ShelfViewMode {
  try {
    const raw = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY)
    return raw === 'list' ? 'list' : 'grid'
  } catch {
    return 'grid'
  }
}

export function saveShelfViewMode(mode: ShelfViewMode): void {
  try {
    window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, mode)
  } catch {
    // 忽略受限环境存储异常
  }
}

/**
 * 将带冗长括号副标题的书名拆分为主标题与副标题，仅用于界面排版降噪，不改变底层不可变书名。
 */
export function splitBookTitle(rawTitle: string): { main: string; subtitle: string } {
  const title = rawTitle.trim()
  if (!title) return { main: rawTitle, subtitle: '' }

  // 匹配中文全角括号或半角括号中的尾随副标题（允许末尾未闭合的截断括号）
  const match = title.match(/^(.+?)\s*[（(](.+?)[）)]?$/)
  if (match) {
    const main = match[1].trim()
    const subtitle = match[2].trim()
    if (main.length >= 2 && subtitle.length >= 2) {
      return { main, subtitle }
    }
  }
  return { main: title, subtitle: '' }
}

export function formatImportedDate(iso: string): string {
  const ts = Date.parse(iso)
  if (!Number.isFinite(ts)) return ''
  const date = new Date(ts)
  const y = date.getFullYear()
  const m = String(date.getMonth() + 1).padStart(2, '0')
  const d = String(date.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export function sortBooks(
  books: Book[],
  sortBy: ShelfSortKey,
  pinnedSet: Set<string>,
  recentMap: Record<string, number>,
): Book[] {
  return [...books].sort((a, b) => {
    const aPinned = pinnedSet.has(a.document_id) ? 1 : 0
    const bPinned = pinnedSet.has(b.document_id) ? 1 : 0
    if (aPinned !== bPinned) return bPinned - aPinned

    if (sortBy === 'recent') {
      const aRecent = recentMap[a.document_id] ?? 0
      const bRecent = recentMap[b.document_id] ?? 0
      if (aRecent !== bRecent) return bRecent - aRecent
      const aImp = Date.parse(a.imported_at) || 0
      const bImp = Date.parse(b.imported_at) || 0
      if (aImp !== bImp) return bImp - aImp
      return a.title.localeCompare(b.title, 'zh-CN')
    }

    if (sortBy === 'imported') {
      const aImp = Date.parse(a.imported_at) || 0
      const bImp = Date.parse(b.imported_at) || 0
      if (aImp !== bImp) return bImp - aImp
      return a.title.localeCompare(b.title, 'zh-CN')
    }

    if (sortBy === 'chars_desc') {
      if (a.char_count !== b.char_count) return b.char_count - a.char_count
      return a.title.localeCompare(b.title, 'zh-CN')
    }

    return a.title.localeCompare(b.title, 'zh-CN')
  })
}
