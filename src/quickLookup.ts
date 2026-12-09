import { invoke } from '@tauri-apps/api/core'

export const MAX_QUICK_LOOKUP_SELECTION = 120
export const QUOTE_MODE_THRESHOLD = 17

export interface ReferenceTargetCandidate {
  target_start: number
  target_end: number
  target_label: string
  preview_text: string
}

export interface ReferenceLink {
  ref_id: string
  ref_kind: 'footnote' | 'chapter_ref'
  marker_text: string
  source_start: number
  source_end: number
  source_quote_hash: string
  target_start: number
  target_end: number
  target_label: string
  preview_text: string
  resolution_tier: string
  alt_targets?: ReferenceTargetCandidate[]
}

export interface PageReferencesResult {
  document_id: string
  snapshot_hash: string
  total_links: number
  links: ReferenceLink[]
}

export interface LexiconIdiomEntry {
  word: string
  pinyin: string
  explanation: string
  derivation: string
  example: string
}

export interface LexiconWordEntry {
  word: string
  explanation: string
}

export interface LexiconSegmentEntry {
  word: string
  kind: 'idiom' | 'word'
  pinyin: string
  explanation: string
  derivation: string
}

export interface LexiconCharEntry {
  ch: string
  pinyin: string
  radical: string
  strokes: number
  oldword: string
  explanation: string
}

export interface LexiconResult {
  available: boolean
  error?: string
  query: string
  normalized: string
  pinyin: string
  exact_idiom: LexiconIdiomEntry | null
  exact_word: LexiconWordEntry | null
  context_words: LexiconSegmentEntry[]
  segments: LexiconSegmentEntry[]
  char_entries: LexiconCharEntry[]
}

export interface BookEntityQuickCard {
  entity_id: string
  display_name: string
  entity_kind: string
  kind_label: string
  summary: string
  visible_aliases: string[]
}

export interface EncyclopediaCard {
  channel: string
  source_label: string
  tier_label: string
  title: string
  summary: string
  url: string
  content_hash: string
}

export interface LocalQuoteMatch {
  document_id: string
  title: string
  start_offset: number
  end_offset: number
  match: string
  excerpt: string
}

export interface QuickLookupCacheItem {
  selected_text: string
  encyclopedia: EncyclopediaCard[]
  ai_summary: string
  provider: string | null
  model: string | null
  updated_at: string
}

export interface QuickLookupSettings {
  allow_encyclopedia: boolean
  allow_ai_summary: boolean
  auto_expand_context: boolean
  granted_provider: string | null
  granted_model: string | null
  granted_endpoint: string | null
  updated_at: string | null
}

export interface QuickLookupEngineInfo {
  provider: string | null
  provider_label: string
  model: string | null
  effort?: string | null
  compat_base_url: string
  is_local: boolean
  ready: boolean
  error: string | null
}

export interface QuickLookupState {
  document_id: string
  snapshot_hash: string
  settings: QuickLookupSettings
  engine: QuickLookupEngineInfo
  needs_reconfirm: boolean
}

export interface CustomLexiconEntry {
  word: string
  pinyin: string
  explanation: string
  source_name: string
}

export interface CustomLexiconStatus {
  total_count: number
  sources: { source_name: string; count: number }[]
  imported_count?: number
  source_name?: string
}

export interface LocalTermLookupResult {
  lexicon: LexiconResult
  custom_entry: CustomLexiconEntry | null
  is_quote_mode: boolean
  book_entities: BookEntityQuickCard[]
  local_quote_matches: LocalQuoteMatch[]
  cache: QuickLookupCacheItem | null
  settings: QuickLookupSettings | null
}

export interface ContextualLookupResult {
  document_id: string
  snapshot_hash: string
  start_offset: number
  end_offset: number
  selected_text: string
  is_quote_mode: boolean
  local_quote_matches: LocalQuoteMatch[]
  encyclopedia: EncyclopediaCard[]
  encyclopedia_error?: string
  ai_summary: string
  ai_error?: string
  provider?: string | null
  model?: string | null
  needs_encyclopedia_confirm?: boolean
  needs_ai_confirm?: boolean
  needs_reconfirm?: boolean
  engine?: QuickLookupEngineInfo
}

export function ensureAndListPageReferences(
  documentId: string,
  startOffset: number,
  endOffset: number,
  forceRebuild = false,
) {
  return invoke<PageReferencesResult>('ensure_and_list_page_references', {
    documentId,
    startOffset,
    endOffset,
    forceRebuild,
  })
}

export function lookupLocalTerm(params: {
  documentId: string
  term: string
  startOffset: number
  endOffset: number
  currentChapterIndex?: number
  contextBefore?: string
  contextAfter?: string
}) {
  return invoke<LocalTermLookupResult>('lookup_local_term', {
    documentId: params.documentId,
    term: params.term,
    startOffset: params.startOffset,
    endOffset: params.endOffset,
    currentChapterIndex: params.currentChapterIndex,
    contextBefore: params.contextBefore,
    contextAfter: params.contextAfter,
  })
}

export function getQuickLookupState(documentId: string) {
  return invoke<QuickLookupState>('get_quick_lookup_state', { documentId })
}

export function saveQuickLookupSettings(params: {
  documentId: string
  allowEncyclopedia?: boolean
  allowAiSummary?: boolean
  autoExpandContext?: boolean
  confirmEndpoint?: boolean
}) {
  return invoke<QuickLookupState>('save_quick_lookup_settings', {
    documentId: params.documentId,
    allowEncyclopedia: params.allowEncyclopedia,
    allowAiSummary: params.allowAiSummary,
    autoExpandContext: params.autoExpandContext,
    confirmEndpoint: params.confirmEndpoint,
  })
}

export function startContextualLookup(params: {
  documentId: string
  startOffset: number
  endOffset: number
  fetchEncyclopedia?: boolean
  runAiSummary?: boolean
  forceRefresh?: boolean
  confirmEncyclopedia?: boolean
  confirmAi?: boolean
  lexiconHint?: string
}) {
  return invoke<number>('start_contextual_lookup', {
    documentId: params.documentId,
    startOffset: params.startOffset,
    endOffset: params.endOffset,
    fetchEncyclopedia: params.fetchEncyclopedia,
    runAiSummary: params.runAiSummary,
    forceRefresh: params.forceRefresh,
    confirmEncyclopedia: params.confirmEncyclopedia,
    confirmAi: params.confirmAi,
    lexiconHint: params.lexiconHint,
  })
}

export function cancelContextualLookup(jobId?: number) {
  return invoke<void>('cancel_contextual_lookup', { jobId })
}

export function getCustomLexiconStatus() {
  return invoke<CustomLexiconStatus>('get_custom_lexicon_status')
}

export function importCustomLexicon() {
  return invoke<CustomLexiconStatus | null>('import_custom_lexicon')
}

export function clearCustomLexicon() {
  return invoke<CustomLexiconStatus>('clear_custom_lexicon')
}
