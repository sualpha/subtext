import { invoke } from '@tauri-apps/api/core'
import { base64ToObjectUrl } from './epubMedia'

export type CoverSourceKind = 'custom' | 'epub' | 'book_source' | 'none'

export interface BookCoverPayload {
  source_kind: CoverSourceKind
  media_type: string
  data_base64: string | null
  width: number | null
  height: number | null
}

export interface BookCoverEntry {
  sourceKind: CoverSourceKind
  url: string | null
  width: number | null
  height: number | null
}

export interface LoadBookCoversResponse {
  covers: Record<string, BookCoverPayload>
  progress: Record<string, number>
}

export const loadBookCovers = (documentIds: string[]) =>
  invoke<LoadBookCoversResponse>('load_book_covers', { documentIds })

export const pickAndSetBookCover = (documentId: string) =>
  invoke<{ document_id: string; cover: BookCoverPayload } | null>('pick_and_set_book_cover', { documentId })

export const resetBookCover = (documentId: string) =>
  invoke<{ document_id: string; cover: BookCoverPayload }>('reset_book_cover', { documentId })

export function payloadToCoverEntry(payload?: BookCoverPayload | null): BookCoverEntry {
  if (!payload || !payload.data_base64 || !payload.media_type) {
    return {
      sourceKind: payload?.source_kind ?? 'none',
      url: null,
      width: null,
      height: null,
    }
  }
  return {
    sourceKind: payload.source_kind,
    url: base64ToObjectUrl(payload.data_base64, payload.media_type),
    width: payload.width,
    height: payload.height,
  }
}
