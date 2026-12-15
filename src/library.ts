import { invoke } from './utils/transport'

export interface Book {
  document_id: string
  title: string
  filename: string
  format: 'txt' | 'epub' | 'markdown'
  encoding: string
  char_count: number
  imported_at: string
  primary_genre?: 'fiction_narrative' | 'philosophy_psychology' | 'biography_nonfiction' | 'mixed_literary' | string
  primary_genre_label?: string
  short_genre_label?: string
  graph_mode?: 'compact_short' | 'concept_argument' | 'chronicle_network' | 'narrative_ledger' | string
  graph_tab_label?: string
}

export const BOOK_GENRE_OPTIONS: { value: string; label: string; shortLabel: string }[] = [
  { value: 'fiction_narrative', label: '小说/虚构叙事', shortLabel: '小说' },
  { value: 'biography_nonfiction', label: '人物传记/历史纪实', shortLabel: '传记纪实' },
  { value: 'philosophy_psychology', label: '哲学/心理学/思想专著', shortLabel: '思想专著' },
  { value: 'mixed_literary', label: '随笔/综合文集', shortLabel: '随笔文集' },
]

export interface Page {
  start_offset: number
  end_offset: number
  previous_offset: number | null
  next_offset: number | null
  text: string
  catalog?: Catalog
}

export interface Chapter {
  start_offset: number
  title: string
  level: number
}

export interface Catalog {
  chapters: Chapter[]
  navigation?: Chapter[] // EPUB 原书目录的显示顺序，可有共用定位的父子项。
  truncated: boolean
}

export interface DocumentImportPreview {
  preview_id: number
  title: string
  filename: string
  format: Book['format']
  encoding: string
  has_utf8_bom: boolean
  size_bytes: number
  char_count: number
  text: string
  catalog: Catalog
  disposition: 'new' | 'duplicate' | 'same_filename'
  existing: Book | null
}

export interface DocumentImportResult {
  document: Book
  reused: boolean
}

export interface TextRange {
  start_offset: number
  end_offset: number
}

export interface QuotedRange extends TextRange {
  quote: string
}

export interface Match extends TextRange {
  before: string
  match: string
  after: string
}

export interface SearchResult {
  matches: Match[]
  truncated: boolean
}

export interface ReadingPosition {
  page_start: number
  offset: number
}

export interface Bookmark extends QuotedRange {
  created_at: string
}

export type AnnotationColor = 'rose' | 'amber' | 'jade' | 'azure' | 'violet'
export type AnnotationStyle = 'highlight' | 'underline' | 'wave'

export const ANNOTATION_COLORS: {
  value: AnnotationColor
  label: string
}[] = [
  { value: 'rose', label: '红色' },
  { value: 'amber', label: '橙色' },
  { value: 'jade', label: '绿色' },
  { value: 'azure', label: '蓝色' },
  { value: 'violet', label: '紫色' },
]

export const ANNOTATION_STYLES: {
  value: AnnotationStyle
  label: string
}[] = [
  { value: 'highlight', label: '高亮' },
  { value: 'underline', label: '直线' },
  { value: 'wave', label: '波浪线' },
]

export function annotationColorMeta(color?: string) {
  return ANNOTATION_COLORS.find(item => item.value === color) ?? ANNOTATION_COLORS[2]!
}

export function annotationStyleMeta(style?: string) {
  return ANNOTATION_STYLES.find(item => item.value === style) ?? ANNOTATION_STYLES[0]!
}

export interface ReadingAnnotation extends TextRange {
  quote: string | null
  body: string
  color: AnnotationColor
  style?: AnnotationStyle
  updated_at: string
}

export const listDocuments = () => invoke<Book[]>('list_documents')

export const previewDocumentImport = () =>
  invoke<DocumentImportPreview | null>('preview_document_import')

export const confirmDocumentImport = (previewId: number) =>
  invoke<DocumentImportResult>('confirm_document_import', { previewId })

export const discardDocumentImport = (previewId: number) =>
  invoke<void>('discard_document_import', { previewId })

export const readDocument = (documentId: string, startOffset: number, includeCatalog: boolean) =>
  invoke<Page>('read_document', { documentId, startOffset, includeCatalog })

export const searchDocument = (documentId: string, query: string) =>
  invoke<SearchResult>('search_document', { documentId, query })

export const rebuildDocumentCatalog = (documentId: string, pattern?: string | null) =>
  invoke<Catalog>('rebuild_document_catalog', { documentId, pattern: pattern || null })

export const setBookGenre = (documentId: string, primaryGenre: string) =>
  invoke<Book>('set_book_genre', { documentId, primaryGenre })

export const deleteDocument = (documentId: string) =>
  invoke<{ deleted: boolean; document_id: string }>('delete_document', { documentId })

export const loadReadingPosition = (documentId: string) =>
  invoke<ReadingPosition | null>('load_reading_position', { documentId })

export const saveReadingPosition = (documentId: string, position: ReadingPosition) =>
  invoke<null>('save_reading_position', { documentId, pageStart: position.page_start, offset: position.offset })

export const listBookmarks = (documentId: string) =>
  invoke<Bookmark[]>('list_reading_bookmarks', { documentId })

export const setBookmark = (documentId: string, offset: number, present: boolean) =>
  invoke<null>('set_reading_bookmark', { documentId, offset, present })

export const listReadingAnnotations = (documentId: string) =>
  invoke<ReadingAnnotation[]>('list_reading_annotations', { documentId })

export const saveReadingAnnotation = (
  documentId: string,
  selection: QuotedRange,
  body: string,
  color: AnnotationColor = 'jade',
  style: AnnotationStyle = 'highlight',
) => {
  const { quote, ...range } = selection
  return invoke<ReadingAnnotation[]>('save_reading_annotation', { documentId, range, quote, body, color, style })
}

export const removeReadingAnnotation = (documentId: string, { start_offset, end_offset }: TextRange) =>
  invoke<ReadingAnnotation[]>('remove_reading_annotation', { documentId, range: { start_offset, end_offset } })

export function documentFormatName(format: Book['format']): string {
  return { txt: 'TXT', epub: 'EPUB', markdown: 'Markdown' }[format]
}

export function documentMeta(book: Book): string {
  const name = documentFormatName(book.format)
  return book.format === 'epub' ? name : [name, book.encoding].join(' · ')
}

export function chapterAt(catalog: Catalog | null, offset: number): Chapter | undefined {
  if (!catalog) return
  const chapters = catalog.chapters
  const lastChapter = chapters[chapters.length - 1]
  if (catalog.truncated && lastChapter && offset > lastChapter.start_offset) return
  for (let i = chapters.length - 1; i >= 0; i--) {
    if (chapters[i].start_offset <= offset) return chapters[i]
  }
}

export function formatCharCount(count: number): string {
  if (count >= 10_000) return `${(count / 10_000).toFixed(1)} 万字`
  return `${count.toLocaleString('zh-CN')} 字`
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

export function errorMessage(error: unknown): string {
  if (typeof error === 'string') return error
  if (error instanceof Error) return error.message
  return '无法连接本地书库。请从 Subtext 桌面应用重试。'
}
