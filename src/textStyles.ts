import { invoke } from './utils/transport'

export type StyleBlockKind =
  | 'heading'
  | 'callout-title'
  | 'figure-title'
  | 'caption'
  | 'signature'
  | 'poetry'
  | 'quote'
  | 'note'
  | 'meta'
  | 'code'
  | 'hidden'
  | 'body'

export type StyleContainerKind = '' | 'callout' | 'blockquote' | 'notes' | 'codeblock'

export interface StyleBlockSpan {
  start_offset: number
  end_offset: number
  kind: StyleBlockKind
  level: number
  align: '' | 'center' | 'right'
  container_kind: StyleContainerKind
  container_group: number
  scene_break_before: number
}

export interface StyleInlineSpan {
  start_offset: number
  end_offset: number
  styles: string
}

export interface PageTextStyles {
  document_id: string
  snapshot_hash: string
  blocks: StyleBlockSpan[]
  inlines: StyleInlineSpan[]
}

export function ensureAndListPageStyles(
  documentId: string,
  startOffset: number,
  endOffset: number,
  forceRebuild = false,
): Promise<PageTextStyles> {
  return invoke<PageTextStyles>('ensure_and_list_page_styles', {
    documentId,
    startOffset,
    endOffset,
    forceRebuild,
  })
}
