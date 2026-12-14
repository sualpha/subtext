import { invoke, isTauriDesktop } from './utils/transport'
import { markdownQuote, shareCompanionMarkdown } from './utils/companionExport'
import { stripInlineCitations } from './utils/inlineCitations'
import type { Provider } from './integrations'
import type { TextRange } from './library'

export type ResearchScopeKind = 'full_book' | 'chapter' | 'range'
export type ResearchDepth = 'quick' | 'deep' | 'exhaustive'
export type ResearchStrategyMode = 'auto' | 'direct_full' | 'llm_wiki' | 'hybrid_rag' | 'safe_rlm'
export type ClaimType = 'explicit_fact' | 'attribution' | 'inference' | 'interpretation'

export interface BookProfile {
  document_id: string
  snapshot_hash: string
  title: string
  char_count: number
  chapter_count: number
  length_tier: 'short' | 'medium' | 'long' | 'mega'
  length_tier_label: string
  short_direct_limit: number
  primary_genre: 'fiction_narrative' | 'philosophy_psychology' | 'biography_nonfiction' | 'mixed_literary'
  primary_genre_label: string
  secondary_genre: string
  dialogue_ratio: number
  conceptual_density: number
  chronicle_density: number
  recommended_strategy: Exclude<ResearchStrategyMode, 'auto'>
  recommended_strategy_label: string
  graph_mode?: 'compact_short' | 'concept_argument' | 'chronicle_network' | 'narrative_ledger' | string
  graph_tab_label?: string
  skip_background_index?: boolean
  should_suggest_wiki: boolean
  updated_at: string
  wiki_stats?: {
    total_pages: number
    compiled_chapters: number
    total_chapters: number
    link_count?: number
  }
}

export interface StrategyEvent {
  requested_mode: string
  resolved_strategy: string
  strategy_label: string
  genre: string
  genre_label: string
  length_tier: string
  reason: string
}

export interface RlmProgressEvent {
  completed_chapters: number
  total_chapters: number
  matched_chapters: number
  verified_quotes: number
  in_flight?: number
  discarded_quotes?: number
  current_chapter?: string | null
}

export interface WikiWritebackSummary {
  updated_pages?: {
    slug: string
    title: string
    page_type: string
    page_type_label?: string
    version: number
    added_anchors: number
  }[]
}

export const CLAIM_TYPE_LABELS: Record<ClaimType, string> = {
  explicit_fact: '原文事实',
  attribution: '人物言说/视角',
  inference: '文本推断',
  interpretation: '文学解读',
}

export interface ResearchExcerpt {
  index: number
  start_offset: number
  end_offset: number
  quote_hash: string
  chapter: string | null
  reason: string
  text?: string
}

export interface ResearchPoint {
  evidence_id?: string | null
  claim_type: ClaimType
  attribution?: string
  interpretation: string
  start_offset: number
  end_offset: number
  quote_hash: string
  chapter: string | null
  quote: string | null
}

export interface ResearchTraceStep {
  step_index: number
  tool: string
  label?: string
  summary: string
  chapter_hint: string | null
  pinned_count: number
}

export interface ResearchDeliverableSection {
  heading: string
  content: string
  evidence_ids: string[]
}

export interface ResearchDeliverable {
  agenda?: {
    methods: string[]
    questions: { id: string; question: string; evidence_needed: string; evidence_ids: string[] }[]
  } | null
  sections?: ResearchDeliverableSection[]
  follow_up_suggestions?: string[]
  clarifications?: { question: string; answer: string }[]
}

export interface UserQuestionEvent {
  request_id: string
  question: string
  reason?: string
  options?: string[]
  reminder?: boolean // 收尾时重新提示同一条追问。
}

export type TurnFeedbackVerdict = 'helpful' | 'doubtful' | 'inaccurate'

export interface ResearchTurnFeedback {
  turn_id: string
  verdict: TurnFeedbackVerdict
  category: string
  note: string
  updated_at: string
}

export interface ResearchFeedbackMetrics {
  total_turns: number
  responded_turns: number
  helpful_count: number
  doubtful_count: number
  inaccurate_count: number
  response_rate: number | null
  helpful_rate: number | null
}

export interface ExternalRefExcerpt {
  ref_id: string
  title: string
  author: string
  source_edition: string
  license_note: string
  source_layer: 'external_opinion'
  reason: string
  snippet: string
}

export interface WebSourceEvidence {
  evidence_id: string
  source_id?: string
  channel: string
  source_tier: 'primary_classic' | 'primary_database' | 'academic' | 'encyclopedia' | 'web_commentary' | string
  tier_label: string
  source_label: string
  title: string
  url: string
  domain: string
  published_or_era?: string
  snippet: string
  snippet_hash: string
  note: string
  claim_category: 'allusion' | 'era_context' | 'prototype' | 'adaptation_diff' | string
  retrieved_at?: string
}

export interface TopicGraphEvidenceRef {
  evidence_id: string
  document_id?: string
  start_offset: number
  end_offset: number
  quote: string
  chapter?: string | null
}

export interface TopicGraphGroup {
  group_id: string
  label: string
  group_kind?: string
  parent_group_id?: string | null
  zone_hint?: string
  accent_tone?: string
  summary?: string
}

export interface TopicGraphNode {
  id: string
  name: string
  entity_kind?: string
  role_badge?: string
  role_summary?: string
  group_id?: string | null
  visual_tier?: string
  layer_rank?: number | null
  evidence_ids: string[]
  evidence: TopicGraphEvidenceRef[]
}

export interface TopicGraphEdge {
  id: string
  source_id: string
  target_id: string
  source_name: string
  target_name: string
  relation_kind: string
  rel_category?: string
  rel_type?: string
  label: string
  stage?: string
  directed?: boolean
  visual_priority?: string
  claim_type?: string
  summary?: string
  evidence_ids: string[]
  evidence: TopicGraphEvidenceRef[]
}

export interface TopicGraphDiagram {
  diagram_id: string
  title: string
  scope_caption?: string
  archetype: string
  direction: string
  groups: TopicGraphGroup[]
  nodes: TopicGraphNode[]
  edges: TopicGraphEdge[]
  spatial_constraints: {
    kind: string
    entity?: string
    entity_a?: string
    entity_b?: string
    higher?: string
    lower?: string
    group_a?: string
    group_b?: string
    groups?: string[]
    axis?: string
  }[]
  linter_report?: {
    metrics?: {
      character_count?: number
      group_count?: number
      visible_edge_count?: number
      estimated_crossings?: number
    }
  }
}

export interface ResearchTurn {
  turn_id: string
  session_id: string
  document_id: string
  snapshot_hash: string
  question: string
  scope_start: number
  scope_end: number
  scope_label: string
  depth: ResearchDepth
  strategy_mode?: string
  retrieval_mode:
    | 'lexical_hits'
    | 'hybrid'
    | 'semantic_hits'
    | 'broad_sampling'
    | 'agent_harness'
    | 'agent_hybrid'
    | 'agent_semantic'
    | 'agent_direct_full'
    | 'agent_llm_wiki'
    | 'agent_hybrid_rag'
    | 'agent_rlm'
    | 'agent_longitudinal_arc'
  coverage_note: string
  provider: Provider | string
  model: string | null
  effort: string | null
  status: 'completed' | 'insufficient_evidence' | 'partial' | 'cancelled' | 'failed'
  summary: string
  limitations: string
  excerpts: ResearchExcerpt[]
  points: ResearchPoint[]
  web_sources?: WebSourceEvidence[]
  diagrams?: (TopicGraphDiagram | import('./topicMaps').TopicMapRecord & { kind?: 'topic_map'; diagram_id?: string })[]
  trace?: ResearchTraceStep[]
  deliverable?: ResearchDeliverable
  wiki_writeback?: WikiWritebackSummary
  omitted: number
  attempts: number
  created_at: string
  feedback?: ResearchTurnFeedback | null
}

export interface ResearchSessionSummary {
  session_id: string
  document_id: string
  snapshot_hash: string
  title: string
  scope_kind: ResearchScopeKind
  scope_start: number
  scope_end: number
  scope_label: string
  depth: ResearchDepth
  created_at: string
  updated_at: string
  turn_count?: number
}

export interface ResearchSession extends ResearchSessionSummary {
  turns: ResearchTurn[]
}

export interface ResearchTurnPreview {
  session_id: string
  document_id: string
  document_title: string
  snapshot_hash: string
  question: string
  depth: ResearchDepth
  scope_kind: ResearchScopeKind
  scope_start: number
  scope_end: number
  scope_label: string
  keywords: string[]
  retrieval_mode: 'lexical_hits' | 'hybrid' | 'semantic_hits' | 'broad_sampling'
  coverage_note: string
  excerpts: Required<ResearchExcerpt>[]
  include_external_refs?: boolean
  external_excerpts?: ExternalRefExcerpt[]
  provider: Provider | null
  model: string | null
  effort: string | null
  verify_provider?: Provider | null
  verify_model?: string | null
  verify_effort?: string | null
  engine_error: string | null
  preview_id: string
  compat_base_url?: string | null
  verify_compat_base_url?: string | null
}

export type ResearchPhase = 'exploring' | 'waiting_user' | 'retrieving' | 'generating' | 'reviewing' | 'reviewing_remaining' | 'saving'

export type ResearchTurnStatus =
  | {
    state: 'running' | 'cancelling'
    phase: ResearchPhase
    strategy?: StrategyEvent | null
    rlm_progress?: RlmProgressEvent | null
    pending_question?: UserQuestionEvent | null
    trace?: ResearchTraceStep[]
  }
  | { state: 'cancelled' }
  | { state: 'failed'; error: string }
  | { state: 'finished'; session: ResearchSession }

export const getBookProfile = (documentId: string, force = false) =>
  invoke<BookProfile>('get_book_profile', { documentId, force })

export const listResearchSessions = (documentId: string) =>
  invoke<ResearchSessionSummary[]>('list_research_sessions', { documentId })

export const createResearchSession = (input: {
  document_id: string
  title?: string
  scope_kind?: ResearchScopeKind
  scope_start?: number
  scope_end?: number
  scope_label?: string
  depth?: ResearchDepth
}) => invoke<ResearchSession>('create_research_session', { input })

export const getResearchSession = (documentId: string, sessionId: string) =>
  invoke<ResearchSession>('get_research_session', { documentId, sessionId })

export const updateResearchSession = (input: {
  document_id: string
  session_id: string
  title?: string
  scope_kind?: ResearchScopeKind
  scope_start?: number
  scope_end?: number
  scope_label?: string
  depth?: ResearchDepth
}) => invoke<ResearchSession>('update_research_session', { input })

export const deleteResearchSession = (documentId: string, sessionId: string) =>
  invoke<{ deleted: boolean }>('delete_research_session', { documentId, sessionId })

export const startResearchTurn = (request: {
  resume_task_id?: string
  document_id: string
  session_id: string
  question: string
  depth?: ResearchDepth
  scope_kind?: ResearchScopeKind
  scope_start?: number
  scope_end?: number
  scope_label?: string
  focus_keywords?: string
  attached_range?: TextRange | null
  include_external_refs?: boolean
  enable_web_fact_check?: boolean
  mode?: 'harness' | 'legacy'
  strategy_mode?: ResearchStrategyMode
  max_chapter_index?: number | null
  preview_id?: string | null
  authorized: true
}) => invoke<number>('start_research_turn', { request })

export const researchTurnStatus = (jobId: number) =>
  invoke<ResearchTurnStatus>('research_turn_status', { jobId })

export const replyResearchQuestion = (jobId: number, requestId: string, answer: string) =>
  invoke<void>('reply_research_question', { jobId, requestId, answer })

export const steerResearchTurn = (jobId: number, message: string) =>
  invoke<void>('steer_research_turn', { jobId, message })

export const cancelResearchTurn = (jobId: number) =>
  invoke<void>('cancel_research_turn', { jobId })

export const saveResearchTurnFeedback = (input: {
  documentId: string
  turnId: string
  verdict: TurnFeedbackVerdict
  category?: string
  note?: string
}) => invoke<ResearchTurnFeedback>('save_research_turn_feedback', input)

export async function exportResearchSession(documentId: string, sessionId: string) {
  if (isTauriDesktop()) return invoke<{ filename: string } | null>('export_research_session', { documentId, sessionId })
  const session = await getResearchSession(documentId, sessionId)
  const turns = session.turns.flatMap(turn => [
    `## ${turn.question}`,
    stripInlineCitations(turn.summary),
    ...(turn.deliverable?.sections ?? []).flatMap(sec => [
      `### ${sec.heading}`,
      stripInlineCitations(sec.content),
    ]),
    stripInlineCitations(turn.limitations),
    ...turn.points.flatMap(point => [
      `### ${CLAIM_TYPE_LABELS[point.claim_type]} · ${point.start_offset}–${point.end_offset}`,
      stripInlineCitations(point.interpretation), point.quote ? markdownQuote(point.quote) : '',
    ]),
  ])
  return shareCompanionMarkdown(session.title, [
    `# ${session.title}`, `原文快照 ${documentId} · SHA-256 ${session.snapshot_hash}`, ...turns,
  ].filter(Boolean).join('\n\n'))
}
