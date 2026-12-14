import { invoke, isTauriDesktop } from './utils/transport'
import { shareCompanionMarkdown } from './utils/companionExport'

export type WikiCardKind = 'entity' | 'event' | 'session'

export interface WikiCardSummary {
  card_id: string
  card_kind: WikiCardKind
  subject_id: string
  version: number
  title: string
  scope_label: string
  drift_status: 'up_to_date' | 'needs_review' | 'source_missing'
  drift_reasons: string[]
  created_at: string
}

export interface WikiCardEntry {
  assertion_id: string
  claim_type: string
  lifecycle: string
  verification: string
  attribution: string | null
  content: string
  evidence: {
    start_offset: number
    end_offset: number
    quote_hash: string
    chapter: string | null
    stance: string
    quote: string | null
  }[]
}

export interface WikiCardDetail extends WikiCardSummary {
  document_id: string
  snapshot_hash: string
  content: {
    notice: string
    sections: {
      heading: string
      kind: string
      summary?: string
      aliases?: string[]
      entries: WikiCardEntry[]
    }[]
  }
  versions: { card_id: string; version: number; created_at: string }[]
}

export interface ResearchTopicSummary {
  topic_id: string
  document_id: string
  title: string
  tags: string[]
  thesis_note: string
  item_count: number
  created_at: string
  updated_at: string
}

export interface ResearchTopicItem {
  item_id: string
  item_kind: 'study' | 'session' | 'wiki_card' | 'note'
  ref_id: string
  ref_title: string
  ref_status: 'available' | 'missing'
  revision_hint: string | null
  personal_note: string
  created_at: string
}

export interface ResearchTopicDetail extends ResearchTopicSummary {
  snapshot_hash: string
  items: ResearchTopicItem[]
}

export const generateWikiCard = (documentId: string, cardKind: WikiCardKind, subjectId: string) =>
  invoke<WikiCardDetail>('generate_wiki_card', { documentId, cardKind, subjectId })

export const listWikiCards = (documentId: string) =>
  invoke<WikiCardSummary[]>('list_wiki_cards', { documentId })

export const getWikiCard = (documentId: string, cardId: string) =>
  invoke<WikiCardDetail>('get_wiki_card', { documentId, cardId })

export async function exportWikiCard(documentId: string, cardId: string) {
  if (isTauriDesktop()) return invoke<{ filename: string } | null>('export_wiki_card', { documentId, cardId })
  const card = await getWikiCard(documentId, cardId)
  const content = card.content
  return shareCompanionMarkdown(card.title, [
    `# ${card.title}`, `原文快照 ${documentId}`, content.notice,
    ...content.sections.flatMap(section => [`## ${section.heading}`, section.summary ?? '',
      ...section.entries.map(entry => entry.content)]),
  ].filter(Boolean).join('\n\n'))
}

// --- Harness v2.0 Compounding LLM-Wiki APIs ---
export type LlmWikiPageType =
  | 'book_index'
  | 'chapter_digest' | 'volume_digest'
  | 'concept'
  | 'argument_chain'
  | 'person_arc'
  | 'motif_thread'

export interface LlmWikiPageSummary {
  page_id: string
  slug: string
  page_type: LlmWikiPageType
  page_type_label: string
  title: string
  summary: string
  verification_tier: 'verified' | 'mixed' | 'navigational_candidate'
  verification_tier_label: string
  version: number
  anchor_count: number
  updated_at: string
}

export interface LlmWikiIndex {
  document_id: string
  title: string
  snapshot_hash: string
  total_chapters: number
  compiled_chapters: number
  total_pages: number
  link_count: number
  page_counts_by_type: Record<string, number>
  book_index_summary: string
  pages: LlmWikiPageSummary[]
}

export interface LlmWikiAnchor {
  chapter: string | null
  start_offset: number
  end_offset: number
  quote_hash: string
  quote: string | null
  claim_type: string
  attribution?: string
  proposition: string
  verification_status: string
  verified_against_snapshot: boolean
}

export interface LlmWikiPageDetail extends LlmWikiPageSummary {
  document_id: string
  snapshot_hash: string
  markdown_body: string
  anchors: LlmWikiAnchor[]
  outgoing_links: { to_slug: string; relation_label: string }[]
  backlinks: { from_slug: string; relation_label: string }[]
  revisions: { version: number; verification_tier: string; change_note: string; created_at: string }[]
  source_turn_ids: string[]
}

export interface LlmWikiCompileProgress {
  phase: string
  completed: number
  total: number
  current_chapter?: string
  pages_created?: number
}

export type LlmWikiCompileStatus =
  | { state: 'running'; progress?: LlmWikiCompileProgress | null } // 运行时可以返回章节进度。
  | { state: 'cancelling'; progress?: LlmWikiCompileProgress | null } // 正在停止时仍保留进度。
  | { state: 'cancelled' }
  | { state: 'failed'; error: string }
  | { state: 'finished'; data: { compiled_chapters: number; index?: LlmWikiIndex } }

export interface LlmWikiCompileRun { // 工作区共享的任务状态，两处入口按原文快照匹配。
  documentId: string // 绑定发起任务时的快照。
  jobId?: number // 等待启动响应期间尚未取得任务编号。
  progress?: LlmWikiCompileProgress | null // 保存最近一次后端进度。
  cancelling?: boolean // 防止重复发送停止请求。
} // 两处视图共同消费这份运行状态。

export type LlmWikiCompileOutcome = { // 结束状态带上快照，避免把消息显示到别的书里。
  documentId: string // 对应产生本次结果的原文快照。
  status: Exclude<LlmWikiCompileStatus, { state: 'running' | 'cancelling' }> // 仅包含终态。
} // 供两个入口展示编译结果。

export function wikiCompileSummary({ compiled_chapters, index }: Extract<LlmWikiCompileStatus, { state: 'finished' }>['data']) { // 两处入口统一报告本批新增和全书状态。
  const complete = index && index.total_chapters > 0 && index.compiled_chapters >= index.total_chapters // 根据同次结果确认全书是否覆盖。
  if (compiled_chapters > 0) return `本次新增 ${compiled_chapters} 章。${complete ? '全书已编译完成。' : ''}` // 区分批次新增与累计完成。
  return complete ? '全书已编译完成。' : '本次未新增章节。' // 零新增时不显示误导性的完成提示。
} // 保留非全书任务的真实进度。

export const getLlmWikiIndex = (documentId: string) =>
  invoke<LlmWikiIndex>('get_llm_wiki_index', { documentId })

export const getLlmWikiPage = (documentId: string, slug: string) =>
  invoke<LlmWikiPageDetail>('get_llm_wiki_page', { documentId, slug })

export const searchLlmWiki = (documentId: string, query: string, pageTypes?: LlmWikiPageType[] | null) =>
  invoke<LlmWikiPageSummary[]>('search_llm_wiki', { documentId, query, pageTypes: pageTypes || null })

export async function exportLlmWikiNotebook(documentId: string) {
  if (isTauriDesktop()) return invoke<{ filename: string } | null>('export_llm_wiki_notebook', { documentId })
  const index = await getLlmWikiIndex(documentId)
  const sections: string[] = []
  for (const item of index.pages) {
    const page = await getLlmWikiPage(documentId, item.slug)
    sections.push(`## ${page.title}\n\n${page.markdown_body}`)
  }
  return shareCompanionMarkdown(`Subtext-Wiki-${documentId.slice(0, 8)}`, [
    '# LLM-Wiki 笔记本', `原文快照 ${documentId}`, ...sections,
  ].join('\n\n'))
}

export const previewLlmWikiCompile = (documentId: string, chapterIndices?: number[], focusAspect?: string) =>
  invoke<{
    preview_id: string
    chapter_indices: number[]
    engine_error: string | null
    provider: string | null
    model: string | null
    endpoint: string | null
  }>('preview_llm_wiki_compile', { documentId, chapterIndices, focusAspect })

export const startLlmWikiCompile = (input: {
  documentId: string
  chapterIndices?: number[] | null
  focusAspect?: string
  previewId: string
  resumeTaskId?: string
  authorized: true
}) =>
  invoke<number>('start_llm_wiki_compile', {
    documentId: input.documentId,
    chapterIndices: input.chapterIndices ?? null,
    focusAspect: input.focusAspect ?? 'auto',
    previewId: input.previewId,
    resumeTaskId: input.resumeTaskId ?? null,
    authorized: input.authorized,
  })

export const activeLlmWikiCompile = (documentId: string) =>
  invoke<{ job_id: number; state: 'running' | 'cancelling'; progress?: LlmWikiCompileProgress | null } | null>(
    'active_llm_wiki_compile',
    { documentId },
  )

export const llmWikiCompileStatus = (jobId: number) =>
  invoke<LlmWikiCompileStatus>('llm_wiki_compile_status', { jobId })

export const cancelLlmWikiCompile = (jobId: number) =>
  invoke<void>('cancel_llm_wiki_compile', { jobId })
