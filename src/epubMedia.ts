import { invoke } from '@tauri-apps/api/core'

export interface EpubMediaItem {
  media_id: string
  ordinal: number
  anchor_offset: number
  chapter_title: string
  media_type: string
  byte_size: number
  width: number | null
  height: number | null
  alt_text: string
  caption_text: string
}

export interface EpubMediaListResponse {
  document_id: string
  snapshot_hash: string
  total_media: number
  page_media: EpubMediaItem[]
  all_media?: EpubMediaItem[]
}

export interface EpubMediaPayload {
  media_type: string
  data_base64: string
}

export const ensureAndListEpubMedia = (
  documentId: string,
  startOffset: number,
  endOffset: number,
  includeAll = false,
  forceRebuild = false,
) =>
  invoke<EpubMediaListResponse>('ensure_and_list_epub_media', {
    documentId,
    startOffset,
    endOffset,
    includeAll,
    forceRebuild,
  })

export const readEpubMediaBatch = (documentId: string, mediaIds: string[]) =>
  invoke<{ items: Record<string, EpubMediaPayload> }>('read_epub_media_batch', {
    documentId,
    mediaIds,
  })

export function mediaDisplayTitle(item: EpubMediaItem): string {
  const cap = item.caption_text.trim()
  if (cap) return cap
  const alt = item.alt_text.trim()
  if (alt) return alt
  return `原书插图 ${item.ordinal}`
}

export function base64ToObjectUrl(base64: string, mediaType: string): string {
  const binary = window.atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  const blob = new Blob([bytes], { type: mediaType })
  return URL.createObjectURL(blob)
}
