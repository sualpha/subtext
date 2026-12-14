<script setup lang="ts">
import {
  AlertCircle, BookMarked, Check, ChevronDown, ChevronRight, Compass, Copy, Download, ExternalLink, Flag, Globe, Info, Layers, Loader2,
  Plus, RefreshCw, Send, Settings, Sparkles, Square, ThumbsUp, Trash2, X,
} from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import type { AgentResume } from '../agentTasks'
import InlineTopicMapCard, { type TopicMapLike } from './InlineTopicMapCard.vue'
import {
  deleteTopicMap, getTopicMap, listTopicMaps,
  type TopicMapRecord, type TopicMapSummary,
} from '../topicMaps'
import {
  cancelCrossWork, crossWorkStatus, deleteCrossWorkReport, exportCrossWorkReport,
  getCrossWorkReport, listCrossWorkReports, listExternalReferences, startCrossWork,
  type CrossWorkReport, type CrossWorkReportSummary,
} from '../globalResearch'
import { openExternalUrl, type EngineSettings } from '../integrations'
import { errorMessage, type Book, type Catalog, type QuotedRange, type TextRange } from '../library'
import {
  cancelResearchTurn, CLAIM_TYPE_LABELS, createResearchSession, deleteResearchSession,
  exportResearchSession, getBookProfile, getResearchSession, listResearchSessions,
  replyResearchQuestion, researchTurnStatus, saveResearchTurnFeedback, startResearchTurn,
  steerResearchTurn, updateResearchSession,
  type BookProfile, type ResearchDepth, type ResearchPhase, type ResearchPoint, type ResearchScopeKind,
  type ResearchSession, type ResearchSessionSummary, type ResearchStrategyMode, type ResearchTraceStep,
  type ResearchTurn, type RlmProgressEvent, type StrategyEvent, type TurnFeedbackVerdict,
  type UserQuestionEvent, type WebSourceEvidence,
} from '../research'
import { companionOnline, isCompanionConnectionError, isTauriDesktop } from '../utils/transport'
import {
  buildTurnCitationIndex, displayLabelForEvidence, formatCleanTurnText, parseInlineCitationSegments,
  stripInlineCitations,
  type InlineAnswerSegment, type InlineCitationItem, type TurnCitationIndex,
} from '../utils/inlineCitations'
import { generateWikiCard, wikiCompileSummary, type LlmWikiCompileOutcome, type LlmWikiCompileRun } from '../wiki' // 从工作区读取统一的 Wiki 预编译状态。

const remote = !isTauriDesktop()

const props = defineProps<{
  section?: 'chat' | 'maps'
  book: Book | null
  books: Book[]
  catalog: Catalog | null
  engineSettings?: EngineSettings | null
  currentChapterOffset?: number | null
  attachedSelection: QuotedRange | null
  resumeDraft?: AgentResume | null
  wikiCompile?: LlmWikiCompileRun // 与概览同步显示同一个任务。
  wikiCompileOutcome?: LlmWikiCompileOutcome // 接收当前快照的任务反馈。
  pendingPrompt: { id: number; title: string; question: string; depth: ResearchDepth; prefillOnly?: boolean } | null
}>()

const emit = defineEmits<{
  sectionChange: [section: 'chat' | 'maps']
  mapCountChange: [count: number]
  cite: [payload: { start_offset: number; end_offset: number; quote: string; documentId: string }]
  clearAttachment: []
  openEngines: []
  openLlmWiki: [slug?: string]
  selectBook: [documentId: string]
  sessionsChanged: [count: number]
  usageChanged: []
  startWikiCompile: [] // 通知工作区开始预编译。
  stopWikiCompile: [] // 通知工作区停止共享任务。
}>()

const sessions = ref<ResearchSessionSummary[]>([])
const activeSession = ref<ResearchSession | null>(null)
const loadingSessions = ref(false)
const sessionError = ref('')

const resumedScope = ref<(AgentResume['payload'] & { task_id?: string }) | null>(null)
const depth = ref<ResearchDepth>('quick')
const strategyMode = ref<ResearchStrategyMode>('auto')
const scopeKind = ref<ResearchScopeKind>('full_book')
const selectedChapterOffset = ref<number | ''>('')
const linkedRefCount = ref(0)
const includeExternalRefs = ref(false)
const enableWebFactCheck = ref(false)
const requestTopicMap = ref(false)
const sidebarSection = ref<'chat' | 'maps'>(props.section ?? 'chat')
const bookTopicMaps = ref<TopicMapSummary[]>([])

watch(
  () => props.section,
  sec => {
    if (sec && sec !== sidebarSection.value) {
      sidebarSection.value = sec
      if (sec === 'maps') void refreshBookTopicMaps()
    }
  },
)

watch(
  () => bookTopicMaps.value.length,
  count => emit('mapCountChange', count),
  { immediate: true },
)

function setSidebarSection(sec: 'chat' | 'maps') {
  sidebarSection.value = sec
  emit('sectionChange', sec)
}
const activeBookMap = ref<TopicMapRecord | null>(null)
const loadingBookMaps = ref(false)
const topicMapError = ref('')

async function refreshBookTopicMaps(docId?: string, autoSelectId?: string) {
  const id = docId || props.book?.document_id
  if (!id) {
    bookTopicMaps.value = []
    activeBookMap.value = null
    return
  }
  loadingBookMaps.value = true
  topicMapError.value = ''
  try {
    const list = await listTopicMaps(id)
    if (props.book?.document_id !== id) return
    bookTopicMaps.value = list
    const targetId = autoSelectId || activeBookMap.value?.map_id || list[0]?.map_id
    if (targetId && list.some(m => m.map_id === targetId)) {
      activeBookMap.value = await getTopicMap(id, targetId)
    } else {
      activeBookMap.value = null
    }
  } catch (err) {
    topicMapError.value = errorMessage(err)
  } finally {
    loadingBookMaps.value = false
  }
}

async function selectSavedBookMap(mapId: string) {
  const id = props.book?.document_id
  if (!id || !mapId) return
  topicMapError.value = ''
  try {
    activeBookMap.value = await getTopicMap(id, mapId)
  } catch (err) {
    topicMapError.value = errorMessage(err)
  }
}

async function handleDeleteSavedMap(mapId: string) {
  const id = props.book?.document_id
  if (!id) return
  try {
    await deleteTopicMap(id, mapId)
    if (activeBookMap.value?.map_id === mapId) activeBookMap.value = null
    await refreshBookTopicMaps(id)
  } catch (err) {
    topicMapError.value = errorMessage(err)
  }
}

function pinMapToSidebar(mapId: string) {
  setSidebarSection('maps')
  void refreshBookTopicMaps(props.book?.document_id, mapId)
}

function startNewMapInChat(prefill = '') {
  setSidebarSection('chat')
  requestTopicMap.value = true
  if (prefill) question.value = prefill
  void nextTick(() => {
    const input = document.querySelector<HTMLTextAreaElement>('.research-composer textarea')
    input?.focus()
  })
}

function refineMapInChat(m: TopicMapLike) {
  startNewMapInChat(`请基于《${m.title}》调整内容，或换一种更合适的图重新绘制：`)
}

function topicMapDiagramsForTurn(turn: ResearchTurn): TopicMapLike[] {
  return ((turn.diagrams || []) as unknown as TopicMapLike[]).filter(
    d => d && Array.isArray(d.nodes) && d.nodes.length >= 2,
  )
}

watch(
  () => props.book?.document_id,
  id => {
    activeBookMap.value = null
    void refreshBookTopicMaps(id)
  },
  { immediate: true },
)
const expandedWebSourceKey = ref<string | null>(null)

function webCategoryLabel(category: string | undefined) {
  if (category === 'allusion') return '典故本源'
  if (category === 'prototype') return '现实原型'
  if (category === 'adaptation_diff') return '改编差异'
  return '时代史实'
}

function toggleWebSource(key: string) {
  expandedWebSourceKey.value = expandedWebSourceKey.value === key ? null : key
}

async function openWebSourceLink(url: string) {
  if (!url) return
  try {
    await openExternalUrl(url)
  } catch (err) {
    sessionError.value = errorMessage(err)
  }
}

// --- Book Profile & Decision #2(B) Background LLM-Wiki Precompile Prompt ---
const bookProfile = ref<BookProfile | null>(null)
const wikiPromptDismissed = ref<Record<string, boolean>>({})
const currentWikiCompile = computed(() => props.wikiCompile?.documentId === props.book?.document_id ? props.wikiCompile : undefined) // 仅渲染当前快照的进度。
const wikiCompileProgress = computed(() => currentWikiCompile.value?.progress) // 读取工作区统一轮询的进度。

const showWikiPrecompileBanner = computed(() => {
  const p = bookProfile.value
  if (remote || !p || !props.book || p.document_id !== props.book.document_id) return false
  if (currentWikiCompile.value) return true // 正在编译时即使先前关闭了建议也显示进度。
  if (wikiPromptDismissed.value[p.document_id]) return false
  return Boolean(
    p.should_suggest_wiki
    && (p.wiki_stats?.compiled_chapters ?? 0) === 0
    && (p.wiki_stats?.total_pages ?? 0) === 0,
  )
})

async function refreshBookProfile(docId: string) {
  try {
    const prof = await getBookProfile(docId)
    if (props.book?.document_id === docId) bookProfile.value = prof
  } catch {
    if (props.book?.document_id === docId) bookProfile.value = null
  }
}

// --- Inline Multi-Book Selection ---
const selectedBookIds = ref<string[]>([])
const showBookPicker = ref(false)
const multiReports = ref<CrossWorkReportSummary[]>([])
const activeMultiReport = ref<CrossWorkReport | null>(null)
let jumpingMultiCitation = false

const validSelectedBookIds = computed(() => {
  const existing = new Set(props.books.map(b => b.document_id))
  const list = selectedBookIds.value.filter(id => existing.has(id))
  if (!list.length && props.book) return [props.book.document_id]
  return list
})

const isMultiBook = computed(() => validSelectedBookIds.value.length >= 2)

const otherBooks = computed(() =>
  props.books.filter(b => b.document_id !== props.book?.document_id),
)

const activeEngineSummary = computed(() => {
  const active = props.engineSettings?.active
  if (!active) return null
  const model = props.engineSettings?.profiles[active]?.model
  return `${providerLabel(active)}${model ? ` · ${model}` : ''}`
})

function bookTitleById(docId: string) {
  return props.books.find(b => b.document_id === docId)?.title ?? '未知作品'
}

function toggleBookInSelection(docId: string) {
  resumedScope.value = null
  const cur = [...validSelectedBookIds.value]
  if (cur.includes(docId)) {
    if (cur.length <= 1) return
    selectedBookIds.value = cur.filter(id => id !== docId)
  } else if (cur.length < 12) {
    selectedBookIds.value = [...cur, docId]
  }
  if (validSelectedBookIds.value.length >= 2) {
    if (multiExecution.running && multiExecution.documentIds) selectedBookIds.value = [...multiExecution.documentIds]
    void refreshMultiReports()
  }
}

function resetToSingleBook() {
  if (!props.book) return
  selectedBookIds.value = [props.book.document_id]
  showBookPicker.value = false
  activeMultiReport.value = null
}

async function refreshMultiReports() {
  if (remote) return
  try {
    multiReports.value = await listCrossWorkReports()
  } catch {
    multiReports.value = []
  }
}

async function refreshLinkedRefs(docId: string) {
  try {
    const refs = await listExternalReferences(docId)
    if (props.book?.document_id === docId) {
      linkedRefCount.value = refs.length
      if (!refs.length) includeExternalRefs.value = false
    }
  } catch {
    linkedRefCount.value = 0
    includeExternalRefs.value = false
  }
}

async function openMultiReport(reportId: string) {
  if (!reportId) {
    activeMultiReport.value = null
    return
  }
  sessionError.value = ''
  try {
    const loaded = await getCrossWorkReport(reportId)
    activeMultiReport.value = loaded
    const existing = new Set(props.books.map(b => b.document_id))
    const ids = loaded.works.map(w => w.document_id).filter(id => existing.has(id))
    if (ids.length >= 2) selectedBookIds.value = ids
  } catch (err) {
    sessionError.value = errorMessage(err)
  }
}

async function exportCurrentMultiReport() {
  if (!activeMultiReport.value) return
  statusNotice.value = ''
  sessionError.value = ''
  try {
    const res = await exportCrossWorkReport(activeMultiReport.value.report_id)
    if (res) statusNotice.value = `已导出多书问答至 ${res.filename}`
  } catch (err) {
    sessionError.value = errorMessage(err)
  }
}

async function removeCurrentMultiReport() {
  if (!activeMultiReport.value || running.value) return
  try {
    await deleteCrossWorkReport(activeMultiReport.value.report_id)
    activeMultiReport.value = null
    await refreshMultiReports()
  } catch (err) {
    sessionError.value = errorMessage(err)
  }
}

function jumpToMultiCitation(documentId: string, startOffset: number, endOffset: number, quote: string) {
  jumpingMultiCitation = true
  emit('cite', { documentId, start_offset: startOffset, end_offset: endOffset, quote })
  setTimeout(() => { jumpingMultiCitation = false }, 350)
}

// Inline evidence drawer, trace drawer & local turn feedback state
const streamRef = ref<HTMLElement | null>(null)
const expandedEvidenceKey = ref<string | null>(null)
const expandedTraceIds = ref<Record<string, boolean>>({})
const expandedLedgerIds = ref<Record<string, boolean>>({})
const expandedQuotesIds = ref<Record<string, boolean>>({})
const expandedWritebackIds = ref<Record<string, boolean>>({})
const feedbackTurnId = ref<string | null>(null)
const feedbackVerdict = ref<TurnFeedbackVerdict>('doubtful')
const feedbackCategory = ref('归属或推断存疑')
const feedbackNote = ref('')
const feedbackSaving = ref(false)
const wikiGeneratingTurnId = ref<string | null>(null)

function scrollStreamToBottom() {
  void nextTick(() => {
    const el = streamRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

function toggleTrace(id: string) {
  expandedTraceIds.value = { ...expandedTraceIds.value, [id]: !expandedTraceIds.value[id] }
}

function toggleLedger(id: string) {
  expandedLedgerIds.value = { ...expandedLedgerIds.value, [id]: !expandedLedgerIds.value[id] }
}

function toggleQuotes(id: string) {
  expandedQuotesIds.value = { ...expandedQuotesIds.value, [id]: !expandedQuotesIds.value[id] }
}

function toggleWriteback(id: string) {
  expandedWritebackIds.value = { ...expandedWritebackIds.value, [id]: !expandedWritebackIds.value[id] }
}

function writebackGroups(turn: ResearchTurn) {
  const all = turn.wiki_writeback?.updated_pages ?? []
  const primary = all.filter(wp => wp.page_type !== 'chapter_digest' && wp.page_type !== 'volume_digest')
  const digests = all.filter(wp => wp.page_type === 'chapter_digest' || wp.page_type === 'volume_digest')
  return {
    visible: expandedWritebackIds.value[turn.turn_id] ? all : (primary.length ? primary : all.slice(0, 2)),
    hiddenCount: expandedWritebackIds.value[turn.turn_id] ? 0 : (primary.length ? digests.length : Math.max(0, all.length - 2)),
  }
}

function visibleQuotesForTurn(turn: ResearchTurn): ResearchPoint[] {
  const all = compactQuotesForTurn(turn)
  if (all.length <= 5 || expandedQuotesIds.value[turn.turn_id]) return all
  return all.slice(0, 4)
}

interface ActiveCitePopover {
  key: string
  turnId: string
  documentId: string
  items: InlineCitationItem[]
  top: number
  left: number
  width: number
  placement: 'bottom' | 'top'
}

const activeCitePopover = ref<ActiveCitePopover | null>(null)
const copiedTurnId = ref<string | null>(null)
let copiedTurnTimer: number | undefined
const citeIndexCache = new WeakMap<ResearchTurn, TurnCitationIndex>()

function handleAnswerCopy(event: ClipboardEvent) {
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed) return
  const raw = sel.toString()
  if (!raw || !/\[[EW]\d+\]/.test(raw)) return
  const cleaned = stripInlineCitations(raw)
  if (event.clipboardData) {
    event.clipboardData.setData('text/plain', cleaned)
    event.preventDefault()
  }
}

async function copyCleanTurn(turn: ResearchTurn) {
  const clean = formatCleanTurnText(turn)
  if (!clean) return
  try {
    await navigator.clipboard.writeText(clean)
  } catch {
    const area = document.createElement('textarea')
    area.value = clean
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    document.execCommand('copy')
    document.body.removeChild(area)
  }
  copiedTurnId.value = turn.turn_id
  if (copiedTurnTimer !== undefined) window.clearTimeout(copiedTurnTimer)
  copiedTurnTimer = window.setTimeout(() => {
    copiedTurnTimer = undefined
    if (copiedTurnId.value === turn.turn_id) copiedTurnId.value = null
  }, 1800)
}

function citationIndexForTurn(turn: ResearchTurn): TurnCitationIndex {
  let cached = citeIndexCache.get(turn)
  if (!cached) {
    cached = buildTurnCitationIndex(turn)
    citeIndexCache.set(turn, cached)
  }
  return cached
}

function citationLabel(turn: ResearchTurn, evidenceId?: string | null): string | null {
  return displayLabelForEvidence(citationIndexForTurn(turn), evidenceId) ?? evidenceId ?? null
}

function answerSegments(turn: ResearchTurn, text: string): InlineAnswerSegment[] {
  return parseInlineCitationSegments(turn, text, citationIndexForTurn(turn))
}

function closeCitePopover() {
  if (!activeCitePopover.value) return
  activeCitePopover.value = null
  detachCitePopoverListeners()
}

function onCitePopoverPointerDown(event: PointerEvent) {
  const target = event.target as HTMLElement | null
  if (target?.closest('.inline-cite-popover') || target?.closest('.inline-cite-ref')) return
  closeCitePopover()
}

function onCitePopoverKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape') closeCitePopover()
}

function onCitePopoverScroll(event: Event) {
  const target = event.target as HTMLElement | null
  if (target?.closest?.('.inline-cite-popover')) return
  closeCitePopover()
}

function attachCitePopoverListeners() {
  window.addEventListener('pointerdown', onCitePopoverPointerDown, true)
  window.addEventListener('keydown', onCitePopoverKeyDown)
  window.addEventListener('resize', closeCitePopover)
  window.addEventListener('scroll', onCitePopoverScroll, true)
}

function detachCitePopoverListeners() {
  window.removeEventListener('pointerdown', onCitePopoverPointerDown, true)
  window.removeEventListener('keydown', onCitePopoverKeyDown)
  window.removeEventListener('resize', closeCitePopover)
  window.removeEventListener('scroll', onCitePopoverScroll, true)
}

function activateInlineCitationItem(item: InlineCitationItem, turnId: string, documentId: string) {
  closeCitePopover()
  if (item.kind === 'point') {
    jumpToPoint(item.point, documentId)
  } else {
    toggleWebSource(`${turnId}:${item.index}`)
  }
}

function handleCiteGroupClick(
  event: MouseEvent,
  turn: ResearchTurn,
  groupKey: string,
  items: InlineCitationItem[],
) {
  if (!items.length) return
  if (items.length === 1) {
    activateInlineCitationItem(items[0]!, turn.turn_id, turn.document_id)
    return
  }
  if (activeCitePopover.value?.key === groupKey) {
    closeCitePopover()
    return
  }
  const el = event.currentTarget as HTMLElement | null
  if (!el) return
  const rect = el.getBoundingClientRect()
  const width = Math.min(340, Math.max(240, window.innerWidth - 24))
  const left = Math.max(12, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 12))
  const spaceBelow = window.innerHeight - rect.bottom
  const placement: 'bottom' | 'top' = spaceBelow >= 240 || spaceBelow >= rect.top ? 'bottom' : 'top'
  const top = placement === 'bottom' ? rect.bottom + 6 : rect.top - 6
  activeCitePopover.value = {
    key: groupKey,
    turnId: turn.turn_id,
    documentId: turn.document_id,
    items,
    top,
    left,
    width,
    placement,
  }
  attachCitePopoverListeners()
}

function turnActionStepCount(turn: ResearchTurn): number {
  const trace = turn.trace ?? []
  if (!trace.length) return 0
  const meaningful = trace.filter(
    step => step.tool !== 'pin_evidence' && step.tool !== 'strategy_resolved' && step.tool !== 'get_corpus_map',
  ).length
  return meaningful || trace.length
}

function compactQuotesForTurn(turn: ResearchTurn): ResearchPoint[] {
  const seen = new Set<string>()
  const out: ResearchPoint[] = []
  for (const pt of turn.points) {
    if (pt.quote === null) continue
    const key = `${pt.start_offset}:${pt.end_offset}`
    if (seen.has(key)) continue
    seen.add(key)
    out.push(pt)
  }
  const index = citationIndexForTurn(turn)
  out.sort((a, b) => {
    const na = a.evidence_id ? (index.pointNumbers.get(a.evidence_id) ?? Number.MAX_SAFE_INTEGER) : Number.MAX_SAFE_INTEGER
    const nb = b.evidence_id ? (index.pointNumbers.get(b.evidence_id) ?? Number.MAX_SAFE_INTEGER) : Number.MAX_SAFE_INTEGER
    return na - nb
  })
  return out
}

function providerLabel(provider: string | null | undefined) {
  if (provider === 'codex') return 'Codex'
  if (provider === 'openai_compat') return 'OpenAI 兼容/本地'
  if (provider === 'workbuddy') return 'WorkBuddy'
  return provider || '未配置引擎'
}

function retrievalModeLabel(mode: ResearchTurn['retrieval_mode']) {
  if (mode === 'agent_direct_full') return '全文直读'
  if (mode === 'agent_llm_wiki') return '知识库深挖'
  if (mode === 'agent_hybrid_rag') return '全书混合检索'
  if (mode === 'agent_rlm') return '逐章全书扫描'
  if (mode === 'agent_longitudinal_arc') return '全书脉络追踪'
  if (mode === 'agent_harness') return '自主翻书研究'
  if (mode === 'agent_hybrid') return '全书混合检索'
  if (mode === 'agent_semantic') return '混合语义检索'
  if (mode === 'hybrid') return '混合检索'
  if (mode === 'semantic_hits') return '混合语义检索'
  if (mode === 'lexical_hits') return '词法检索'
  return '均匀采样'
}

function effectiveDepthForRun(): ResearchDepth {
  if (strategyMode.value === 'safe_rlm') return 'exhaustive'
  return depth.value
}

function sectionEvidences(turn: ResearchTurn, ids: string[]) {
  const map = new Map<string, ResearchPoint>()
  for (const pt of turn.points) {
    if (pt.evidence_id) map.set(pt.evidence_id, pt)
  }
  return ids.map(id => map.get(id)).filter((pt): pt is ResearchPoint => Boolean(pt))
}

function toggleEvidenceDetail(turnId: string, idx: number) {
  const key = `${turnId}:${idx}`
  expandedEvidenceKey.value = expandedEvidenceKey.value === key ? null : key
}

async function markTurnHelpful(turn: ResearchTurn) {
  if (!props.book || feedbackSaving.value) return
  feedbackSaving.value = true
  try {
    const saved = await saveResearchTurnFeedback({
      documentId: props.book.document_id,
      turnId: turn.turn_id,
      verdict: 'helpful',
      category: '',
      note: '',
    })
    turn.feedback = saved
    statusNotice.value = '已在本机记录「帮助理解」反馈（不自动上传）。'
  } catch (err) {
    sessionError.value = errorMessage(err)
  } finally {
    feedbackSaving.value = false
  }
}

function openFeedbackEditor(turn: ResearchTurn) {
  if (feedbackTurnId.value === turn.turn_id) {
    feedbackTurnId.value = null
    return
  }
  feedbackTurnId.value = turn.turn_id
  feedbackVerdict.value = turn.feedback?.verdict === 'inaccurate' ? 'inaccurate' : 'doubtful'
  feedbackCategory.value = turn.feedback?.category || '归属或推断存疑'
  feedbackNote.value = turn.feedback?.note || ''
}

async function submitTurnFeedback(turn: ResearchTurn) {
  if (!props.book || feedbackSaving.value) return
  feedbackSaving.value = true
  try {
    const saved = await saveResearchTurnFeedback({
      documentId: props.book.document_id,
      turnId: turn.turn_id,
      verdict: feedbackVerdict.value,
      category: feedbackCategory.value,
      note: feedbackNote.value.trim(),
    })
    turn.feedback = saved
    feedbackTurnId.value = null
    statusNotice.value = '已在本机保存该轮次存疑反馈。'
  } catch (err) {
    sessionError.value = errorMessage(err)
  } finally {
    feedbackSaving.value = false
  }
}

async function recheckTurn(turn: ResearchTurn) {
  if (running.value) return
  question.value = turn.question
  depth.value = turn.depth
  if (turn.web_sources?.length) enableWebFactCheck.value = true
  statusNotice.value = '正在按原问题重新运行自主研究，保留原回答记录…'
  await submitResearch()
}

async function saveTurnAsWikiCard(turn: ResearchTurn) {
  if (!props.book || !activeSession.value || wikiGeneratingTurnId.value) return
  wikiGeneratingTurnId.value = turn.turn_id
  sessionError.value = ''
  try {
    const card = await generateWikiCard(props.book.document_id, 'session', activeSession.value.session_id)
    statusNotice.value = `已生成知识卡「${card.title}」（v${card.version}），可在「我的研究 → 本书 Wiki」查看。`
  } catch (err) {
    sessionError.value = errorMessage(err)
  } finally {
    wikiGeneratingTurnId.value = null
  }
}

interface ResearchExecution {
  documentId: string | null
  title: string
  sessionId?: string
  documentIds?: string[]
  jobId?: number
  timer?: ReturnType<typeof setTimeout>
  running: boolean
  cancelling: boolean
  replyingQuestion: boolean
  question: string
  activeQuestion: string
  failedQuestion: string
  runError: string
  statusNotice: string
  researchPhase: ResearchPhase
  liveThinkingOpen: boolean
  liveStrategy: StrategyEvent | null
  liveRlmProgress: RlmProgressEvent | null
  pendingQuestion: UserQuestionEvent | null
  liveTrace: ResearchTraceStep[]
}

function createExecution(documentId: string | null, title: string): ResearchExecution {
  return {
    documentId, title, running: false, cancelling: false, replyingQuestion: false,
    question: '', activeQuestion: '', failedQuestion: '', runError: '', statusNotice: '',
    researchPhase: 'exploring', liveThinkingOpen: true, liveStrategy: null,
    liveRlmProgress: null, pendingQuestion: null, liveTrace: [],
  }
}

const bookExecutions = reactive(new Map<string, ResearchExecution>())
const multiExecution = reactive(createExecution(null, '多书联合研究'))
const emptyExecution = reactive(createExecution(null, ''))
const bookExecution = computed(() => {
  if (!props.book) return emptyExecution
  const id = props.book.document_id
  let state = bookExecutions.get(id)
  if (!state) {
    state = reactive(createExecution(id, props.book.title))
    bookExecutions.set(id, state)
  }
  return state
})
const execution = computed(() => isMultiBook.value ? multiExecution : bookExecution.value)
const backgroundExecutions = computed(() => {
  const current = execution.value
  return [...bookExecutions.values(), multiExecution].filter(state => state !== current && state.running)
})

function executionField<K extends keyof ResearchExecution>(field: K) {
  return computed({
    get: () => execution.value[field],
    set: (value: ResearchExecution[K]) => { execution.value[field] = value },
  })
}
const running = executionField('running')
const question = executionField('question')
const activeQuestion = executionField('activeQuestion')
const runError = executionField('runError')
const failedQuestion = executionField('failedQuestion')
const statusNotice = executionField('statusNotice')
const researchPhase = executionField('researchPhase')
const liveThinkingOpen = executionField('liveThinkingOpen')
const liveStrategy = executionField('liveStrategy')
const liveRlmProgress = executionField('liveRlmProgress')
const pendingQuestion = executionField('pendingQuestion')
const replyingQuestion = executionField('replyingQuestion')
const liveTrace = executionField('liveTrace')
const cancelling = executionField('cancelling')

const phaseLabel: Record<string, string> = {
  exploring: 'Agent 正在自主思考、检索与精读原文…',
  waiting_user: '已查完可独立核对的线索，等待你补充…', // 只在收尾等待时显示。
  retrieving: '正在校验检索范围和原文线索…',
  generating: '正在基于已锁定证据撰写深度文学分析…',
  reviewing: '正在核对引文、语境与覆盖范围…',
  reviewing_remaining: '正在核对剩余引文与专题导图…',
  saving: '正在持久化已核验结论与原文锚点…',
}
let disposed = false

const activeChapterBounds = computed(() => {
  if (!props.book || !props.catalog?.chapters.length || selectedChapterOffset.value === '') return null
  const idx = props.catalog.chapters.findIndex(c => c.start_offset === selectedChapterOffset.value)
  if (idx < 0) return null
  const chapter = props.catalog.chapters[idx]!
  const next = props.catalog.chapters[idx + 1]
  return {
    start: chapter.start_offset,
    end: next ? next.start_offset : props.book.char_count,
    label: chapter.title,
  }
})

function resolveCurrentScope() {
  const resumed = resumedScope.value
  if (resumed?.scope_kind && resumed.scope_start !== undefined && resumed.scope_end !== undefined) {
    return { scope_kind: resumed.scope_kind, scope_start: resumed.scope_start, scope_end: resumed.scope_end,
      scope_label: resumed.scope_label ?? '原研究范围' }
  }
  if (!props.book) return { scope_kind: 'full_book' as ResearchScopeKind, scope_start: 0, scope_end: 1, scope_label: '全书范围' }
  if (scopeKind.value === 'chapter' && activeChapterBounds.value) {
    return {
      scope_kind: 'chapter' as ResearchScopeKind,
      scope_start: activeChapterBounds.value.start,
      scope_end: activeChapterBounds.value.end,
      scope_label: activeChapterBounds.value.label,
    }
  }
  return {
    scope_kind: 'full_book' as ResearchScopeKind,
    scope_start: 0,
    scope_end: props.book.char_count,
    scope_label: '全书范围',
  }
}

async function cancelActiveJob(state = execution.value) {
  if (state.cancelling || state.jobId === undefined) return
  state.cancelling = true
  try {
    await (state.documentId ? cancelResearchTurn(state.jobId) : cancelCrossWork(state.jobId))
  } catch (err) {
    state.runError = errorMessage(err)
    state.cancelling = false
  }
}

let sessionLoad = 0
let sessionOpen = 0

async function loadSessionsForBook() {
  if (jumpingMultiCitation && isMultiBook.value) {
    return
  }
  const seq = ++sessionLoad
  sessionOpen += 1
  sessions.value = []
  activeSession.value = null
  scopeKind.value = 'full_book'
  selectedChapterOffset.value = ''
  linkedRefCount.value = 0
  includeExternalRefs.value = false
  if (!props.book) {
    loadingSessions.value = false
    selectedBookIds.value = []
    emit('sessionsChanged', 0)
    return
  }
  if (!isMultiBook.value) {
    selectedBookIds.value = [props.book.document_id]
  }
  loadingSessions.value = true
  sessionError.value = ''
  const docId = props.book.document_id
  void refreshMultiReports()
  void refreshLinkedRefs(docId)
  void refreshBookProfile(docId)
  try {
    const list = await listResearchSessions(docId)
    if (seq !== sessionLoad || props.book?.document_id !== docId) return
    sessions.value = list
    emit('sessionsChanged', list.length)
    if (list.length) {
      const runningSession = bookExecution.value.sessionId
      const targetSessionId = list.some(item => item.session_id === runningSession) ? runningSession! : list[0]!.session_id
      await openSession(targetSessionId)
    } else {
      activeSession.value = null
    }
  } catch (err) {
    if (seq === sessionLoad && props.book?.document_id === docId) sessionError.value = errorMessage(err)
  } finally {
    if (seq === sessionLoad && props.book?.document_id === docId) loadingSessions.value = false
  }
}

async function openSession(sessionId: string) {
  if (!props.book) return
  const docId = props.book.document_id
  const seq = ++sessionOpen
  try {
    const loaded = await getResearchSession(docId, sessionId)
    if (seq !== sessionOpen || props.book?.document_id !== docId) return
    activeSession.value = loaded
    scrollStreamToBottom()
    if (loaded.depth === 'quick' || loaded.depth === 'deep' || loaded.depth === 'exhaustive') {
      depth.value = loaded.depth
    }
    scopeKind.value = loaded.scope_kind === 'chapter' ? 'chapter' : 'full_book'
    if (loaded.scope_kind === 'chapter') selectedChapterOffset.value = loaded.scope_start
  } catch (err) {
    if (seq === sessionOpen && props.book?.document_id === docId) sessionError.value = errorMessage(err)
  }
}

async function createNewSession(title?: string, preferredDepth?: ResearchDepth, allowWhileStarting = false) {
  if (!props.book || (running.value && !allowWhileStarting)) return null
  sessionError.value = ''
  statusNotice.value = ''
  const scope = resolveCurrentScope()
  const docId = props.book.document_id
  try {
    const created = await createResearchSession({
      document_id: docId,
      title: title || '新建研究会话',
      depth: preferredDepth || depth.value,
      ...scope,
    })
    if (props.book?.document_id === docId) {
      activeSession.value = created
      void refreshSessionSummaries(docId)
    }
    return created
  } catch (err) {
    if (props.book?.document_id === docId) sessionError.value = errorMessage(err)
    return null
  }
}

async function refreshSessionSummaries(docId: string) {
  try {
    const list = await listResearchSessions(docId)
    if (!disposed && props.book?.document_id === docId) {
      sessions.value = list
      emit('sessionsChanged', list.length)
    }
  } catch {
    // The stored result remains available when the book is reopened.
  }
}

async function removeCurrentSession() {
  if (!props.book || !activeSession.value || running.value) return
  const targetId = activeSession.value.session_id
  try {
    await deleteResearchSession(props.book.document_id, targetId)
    const list = await listResearchSessions(props.book.document_id)
    sessions.value = list
    emit('sessionsChanged', list.length)
    if (list.length) await openSession(list[0]!.session_id)
    else activeSession.value = null
  } catch (err) {
    sessionError.value = errorMessage(err)
  }
}

async function exportCurrentSession() {
  if (!props.book || !activeSession.value) return
  statusNotice.value = ''
  sessionError.value = ''
  try {
    const result = await exportResearchSession(props.book.document_id, activeSession.value.session_id)
    if (result) statusNotice.value = `已导出会话至 ${result.filename}`
  } catch (err) {
    sessionError.value = errorMessage(err)
  }
}

const customClarificationInput = ref('')
const pendingDrawConfirm = ref(false)
const DRAW_INTENT_RE = /(?:画一?[张幅个份]?|绘制|帮我画|继续画|重画|生成一?[张幅个]?|做一?[张幅个]?).{0,14}(?:图|导图|时间轴|时间线|鱼骨|闭环|矩阵|金字塔|流程|脉络)|(?:人物关系图|关系网|思维导图|主题导图|鱼骨图|流程图|时间轴|结构图|关系图谱|继续画)/

watch(
  () => pendingQuestion.value?.request_id,
  () => {
    customClarificationInput.value = ''
  },
)

watch(requestTopicMap, enabled => {
  if (enabled) pendingDrawConfirm.value = false
})

async function submitCustomClarification() {
  const txt = customClarificationInput.value.trim()
  if (!txt) return
  customClarificationInput.value = ''
  await replyToAgentQuestion(txt)
}

async function replyToAgentQuestion(answerText: string, state = execution.value) {
  const answer = answerText.trim()
  if (!state.pendingQuestion || state.jobId === undefined || state.replyingQuestion) return
  const requestId = state.pendingQuestion.request_id // 只处理这次发送时对应的追问。
  state.replyingQuestion = true
  state.runError = ''
  if (answer) state.question = ''
  try {
    await replyResearchQuestion(state.jobId, requestId, answer) // 即便研究仍在查证也可发送。
    if (state.pendingQuestion?.request_id === requestId) state.pendingQuestion = null // 避免较慢的回复覆盖下一条追问。
  } catch (err) {
    state.runError = errorMessage(err)
    if (answer) state.question = answer
  } finally {
    state.replyingQuestion = false
  }
}

async function sendMidFlightSteer(text: string) {
  const state = execution.value
  const message = text.trim()
  if (!message || state.jobId === undefined || state.replyingQuestion) return
  state.replyingQuestion = true
  state.runError = ''
  state.question = ''
  try {
    await steerResearchTurn(state.jobId, message)
    state.statusNotice = '已发送补充线索。'
  } catch (err) {
    state.runError = errorMessage(err)
    state.question = message
  } finally {
    state.replyingQuestion = false
  }
}

function askFollowUp(suggestion: string) {
  if (running.value) return
  question.value = suggestion
  void submitResearch()
}

function retryFailedQuestion() {
  if (running.value || !failedQuestion.value.trim()) return
  const q = failedQuestion.value.trim()
  failedQuestion.value = ''
  runError.value = ''
  question.value = q
  void submitResearch()
}

async function submitResearch(preset?: { title: string; depth: ResearchDepth }, skipDrawPrompt = false) {
  const state = execution.value
  const book = props.book
  if (remote && !companionOnline.value) {
    execution.value.runError = '连接桌面端后可发起新研究。'
    return
  }
  const cleanQ = state.question.trim()
  if (!book || !cleanQ || (!preset && state.documentId && loadingSessions.value)) return

  if (state.running) {
    if (!state.documentId || state.jobId === undefined || state.cancelling) return
    if (state.pendingQuestion) await replyToAgentQuestion(cleanQ)
    else await sendMidFlightSteer(cleanQ)
    return
  }

  // 智能画图意图提醒：单书模式下检测到用户在要求画图但尚未点亮「画导图」时，先温柔确认再启动
  if (!preset && !skipDrawPrompt && !!state.documentId && !requestTopicMap.value && DRAW_INTENT_RE.test(cleanQ)) {
    pendingDrawConfirm.value = true
    return
  }
  pendingDrawConfirm.value = false

  const runDepth = preset?.depth ?? effectiveDepthForRun()
  const scope = resolveCurrentScope()
  const strategy = strategyMode.value
  const resume = resumedScope.value
  const selection = props.attachedSelection
  const attached = resume?.attached_range ?? (selection
    ? { start_offset: selection.start_offset, end_offset: selection.end_offset } : null)
  const includeRefs = includeExternalRefs.value && linkedRefCount.value > 0
  const selectedIds = [...validSelectedBookIds.value]
  const wantsMap = requestTopicMap.value && !!state.documentId
  const outboundQuestion = wantsMap
    ? `${cleanQ}\n[导图要求：若意图有歧义请先调用 ask_user 反问确认；若我已明确说出形态（如思维导图→tree、层级图/世系树→org、时间轴→timeline、鱼骨图→fishbone、流程图→flowchart等）必须严格采用该形态，未指定时再从10种视觉形态中挑选最便于理解的1种调用 render_topic_map 绘制]`
    : cleanQ
  requestTopicMap.value = false
  resumedScope.value = null
  Object.assign(state, {
    question: '', runError: '', failedQuestion: '', statusNotice: '', liveTrace: [],
    liveStrategy: null, liveRlmProgress: null, pendingQuestion: null, activeQuestion: cleanQ,
    liveThinkingOpen: true, running: true, cancelling: false, researchPhase: 'exploring',
  })
  scrollStreamToBottom()

  try {
    if (!state.documentId) {
      state.documentIds = selectedIds
      state.title = `多书联合研究（${selectedIds.length} 本）`
      state.jobId = await startCrossWork({
        group_id: null, resume_task_id: resume?.task_id, document_ids: selectedIds, ref_ids: [],
        question: outboundQuestion, depth: runDepth, mode: 'harness', strategy_mode: strategy,
        enable_web_fact_check: enableWebFactCheck.value, authorized: true,
      })
    } else {
      let session = !preset && activeSession.value?.document_id === book.document_id ? activeSession.value : null
      session ??= await createNewSession(preset?.title ?? cleanQ.slice(0, 28), runDepth, true)
      if (!session) {
        state.question = cleanQ
        state.running = false
        return
      }
      if (disposed) return
      state.sessionId = session.session_id
      state.jobId = await startResearchTurn({
        ...scope, document_id: book.document_id, resume_task_id: resume?.task_id, session_id: session.session_id,
        question: outboundQuestion, depth: runDepth, attached_range: attached, include_external_refs: includeRefs,
        enable_web_fact_check: enableWebFactCheck.value,
        mode: 'harness', strategy_mode: strategy, max_chapter_index: null, authorized: true,
      })
      if (execution.value === state && props.attachedSelection === selection && selection) emit('clearAttachment')
    }
    if (disposed) {
      await cancelActiveJob(state)
      return
    }
    void pollJob(state, state.jobId)
  } catch (err) {
    state.runError = errorMessage(err)
    state.question = cleanQ
    state.running = false
  }
}

async function pollJob(state: ResearchExecution, jobId: number) {
  const docId = state.documentId
  try {
    if (remote && document.hidden) {
      state.timer = setTimeout(() => { void pollJob(state, jobId) }, 1200)
      return
    }
    const update = await (docId ? researchTurnStatus(jobId) : crossWorkStatus(jobId))
    if (disposed) return
    if (update.state === 'running' || update.state === 'cancelling') {
      const prevLen = state.liveTrace.length
      if (update.phase) state.researchPhase = update.phase as ResearchPhase
      if (update.rlm_progress) state.liveRlmProgress = update.rlm_progress
      if ('strategy' in update && update.strategy) state.liveStrategy = update.strategy
      const previousQuestion = state.pendingQuestion // 仅在新追问或收尾提醒出现时主动定位卡片。
      state.pendingQuestion = 'pending_question' in update ? update.pending_question ?? null : null
      const questionChanged = state.pendingQuestion && (state.pendingQuestion.request_id !== previousQuestion?.request_id || state.pendingQuestion.reminder !== previousQuestion?.reminder) // 长时间挂起时保持正常滚动。
      if (update.trace) state.liveTrace = update.trace
      if (execution.value === state && (state.liveTrace.length > prevLen || questionChanged)) scrollStreamToBottom() // 新进度或新提醒才定位到流底部。
      state.timer = setTimeout(() => { void pollJob(state, jobId) }, 320)
      return
    }
    emit('usageChanged')
    if (update.state === 'finished') {
      if ('session' in update && docId) {
        if (props.book?.document_id === docId) {
          sessionOpen += 1
          activeSession.value = update.session
          void refreshSessionSummaries(docId)
          void refreshBookProfile(docId)
        }
        const latestTurn = update.session.turns.at(-1)
        if (latestTurn?.diagrams?.length) {
          const newest = (latestTurn.diagrams as unknown as TopicMapLike[]).at(-1)
          void refreshBookTopicMaps(docId, newest?.map_id || newest?.diagram_id)
        }
        if (latestTurn?.status === 'partial') {
          state.statusNotice = '研究已中断，已保存中断前锁定的原文证据与轨迹。'
        } else if (latestTurn?.wiki_writeback?.updated_pages?.length) {
          const names = latestTurn.wiki_writeback.updated_pages.map(page => `《${page.title}》`).join('、')
          state.statusNotice = `已将核实结论同步至本书知识库：${names}`
        }
      } else if ('report' in update) {
        if (isMultiBook.value) activeMultiReport.value = update.report
        void refreshMultiReports()
        state.statusNotice = update.report.status === 'partial'
          ? '多书研究已中断，已保存阶段性依据与覆盖缺口。'
          : '多书研究报告已保存。'
      }
      if (execution.value === state) scrollStreamToBottom()
    } else if (update.state === 'failed') {
      state.failedQuestion = state.activeQuestion
      state.runError = update.error
    } else if (update.state === 'cancelled') {
      state.statusNotice = '本次研究已取消。'
    }
  } catch (err) {
    if (disposed) return
    if (remote && isCompanionConnectionError(err)) {
      state.timer = setTimeout(() => { void pollJob(state, jobId) }, 1600)
      return
    }
    state.failedQuestion = state.activeQuestion
    state.runError = errorMessage(err)
    await cancelActiveJob(state)
  }
  state.jobId = undefined
  state.running = false
  state.cancelling = false
  state.pendingQuestion = null
  state.activeQuestion = ''
  state.liveTrace = []
  state.liveStrategy = null
  state.liveRlmProgress = null
}

function jumpToPoint(point: ResearchPoint, documentId: string) {
  if (point.quote !== null) {
    emit('cite', {
      start_offset: point.start_offset,
      end_offset: point.end_offset,
      quote: point.quote,
      documentId,
    })
  }
}

async function syncScopePreference() {
  resumedScope.value = null
  if (!props.book || !activeSession.value) return
  const scope = resolveCurrentScope()
  try {
    activeSession.value = await updateResearchSession({
      document_id: props.book.document_id,
      session_id: activeSession.value.session_id,
      depth: depth.value,
      ...scope,
    })
  } catch {
    // 范围会在下次研究时校验
  }
}

watch(() => props.book?.document_id, () => {
  resumedScope.value = null
  void loadSessionsForBook()
}, { immediate: true })

watch(() => props.wikiCompileOutcome, outcome => { // 在当前作品内展示共享任务的结果。
  if (!outcome || props.book?.document_id !== outcome.documentId) return // 切书后不展示其他作品的任务结果。
  const { status, documentId } = outcome // 使用结果原有的快照归属。
  const label = `《${bookTitleById(documentId)}》Wiki 预编译` // 保留反馈中明确的书名。
  if (status.state === 'failed') { // 编译失败沿用侧栏错误提示。
    sessionError.value = `${label}失败。${status.error}` // 说明后端报告的错误。
    return // 失败时保留当前画像。
  } // 完成和停止都可能保存了章回结果。
  statusNotice.value = status.state === 'finished' // 分别显示任务完成和停止的文案。
    ? wikiCompileSummary(status.data) // 与概览一致，只报告本批新增和实际覆盖。
    : `${label}已停止，已编译的章节已保留。` // 告知已保存的部分仍然可用。
  void refreshBookProfile(documentId) // 重新读取当前快照的 Wiki 统计。
}) // 工作区完成一次轮询即可通知两个入口。

watch(() => props.resumeDraft, async draft => {
  if (!draft || !props.book || running.value) return
  const original = draft.payload
  if (draft.document_id && draft.document_id !== props.book.document_id) return
  selectedBookIds.value = original.document_ids ?? [props.book.document_id]
  question.value = original.question ?? ''
  depth.value = original.depth ?? 'deep'
  strategyMode.value = (original.strategy_mode?.split(':')[0] || 'auto') as ResearchStrategyMode
  scopeKind.value = original.scope_kind ?? 'full_book'
  selectedChapterOffset.value = original.scope_start ?? ''
  includeExternalRefs.value = original.include_external_refs === true
  enableWebFactCheck.value = original.enable_web_fact_check === true
  resumedScope.value = { ...original, task_id: draft.task_id }
  if (original.session_id) await openSession(original.session_id)
  if (props.resumeDraft === draft && original.scope_kind) {
    scopeKind.value = original.scope_kind
    selectedChapterOffset.value = original.scope_start ?? ''
  }
})

watch(() => props.pendingPrompt, async prompt => {
  if (!prompt || !props.book) return
  if (prompt.prefillOnly) {
    question.value = prompt.question
    const input = document.querySelector<HTMLTextAreaElement>('.research-composer textarea')
    input?.focus()
    return
  }
  if (bookExecution.value.running) return
  resumedScope.value = null
  selectedBookIds.value = [props.book.document_id]
  showBookPicker.value = false
  question.value = prompt.question
  depth.value = prompt.depth
  await submitResearch(prompt)
})

defineExpose({
  prefillQuestion(text: string) {
    setSidebarSection('chat')
    question.value = text
    const input = document.querySelector<HTMLTextAreaElement>('.research-composer textarea')
    input?.focus()
  },
  startNewSession() {
    setSidebarSection('chat')
    void createNewSession()
  },
  openTopicMaps(mapId?: string) {
    setSidebarSection('maps')
    void refreshBookTopicMaps(props.book?.document_id, mapId)
  },
  openChatTab() {
    setSidebarSection('chat')
  },
})

onBeforeUnmount(() => {
  disposed = true
  detachCitePopoverListeners()
  if (copiedTurnTimer !== undefined) window.clearTimeout(copiedTurnTimer)
  for (const state of [...bookExecutions.values(), multiExecution]) {
    if (state.timer !== undefined) clearTimeout(state.timer)
    if (!remote && state.jobId !== undefined) void cancelActiveJob(state)
  }
})
</script>

<template>
  <div class="companion-body">
    <div v-if="!book" class="search-sidebar-body">
      <div class="rail-empty" style="margin-top: 20px;">
        打开一部作品后，即可在此向自主文学研究 Agent 提问。<br />Agent 会自动查目录、跨章精读原文并给出可跳转的精确引文。
      </div>
    </div>

    <template v-else>
      <!-- ── 主题导图栏（由顶部单层「对话｜导图｜搜索」直接切换）── -->
      <div v-if="sidebarSection === 'maps'" class="rs-maps-pane">
        <div class="session-bar">
          <select
            class="select session-select"
            aria-label="切换已保存的主题导图"
            :disabled="loadingBookMaps || !bookTopicMaps.length"
            :value="activeBookMap?.map_id ?? ''"
            @change="selectSavedBookMap(($event.target as HTMLSelectElement).value)"
          >
            <option v-if="!bookTopicMaps.length" value="">暂无主题导图</option>
            <option v-for="m in bookTopicMaps" :key="m.map_id" :value="m.map_id">
              {{ m.title }}（{{ m.node_count }}节点）
            </option>
          </select>
          <button
            class="btn btn-sm btn-soft"
            style="height: 28px; padding: 0 9px; font-size: 11.5px; flex-shrink: 0;"
            type="button"
            title="在 AI 研究对话中围绕新主题生成导图（支持全套翻书工具与反问确认）"
            @click="startNewMapInChat()"
          >
            <Plus aria-hidden="true" />画新导图
          </button>
        </div>

        <div v-if="topicMapError" class="callout callout-danger" style="margin: 8px 10px 0;">
          <div class="callout-body">{{ topicMapError }}</div>
        </div>

        <div v-if="activeBookMap" class="rs-maps-canvas-host">
          <InlineTopicMapCard
            :map="activeBookMap"
            :document-id="book.document_id"
            :compact="false"
            show-refine
            :show-delete="!remote"
            @cite="emit('cite', $event)"
            @refine-in-chat="refineMapInChat"
            @delete-map="handleDeleteSavedMap"
          />
        </div>

        <div v-else class="rs-maps-empty">
          <Compass class="rs-maps-empty-icon" aria-hidden="true" />
          <strong>边读原文，边查主题导图</strong>
          <p>
            点击下方按钮在 AI 对话中描述你想梳理的主题（如“塔拉的家庭成员关系”“人物觉醒时间线”），Agent 会先翻书核实，拿不准时主动反问确认，再从 10 种视觉形态中择优绘出导图并自动沉淀于此。
          </p>
          <button type="button" class="btn btn-primary btn-sm" @click="startNewMapInChat()">
            <Sparkles aria-hidden="true" />在对话中生成第一张导图
          </button>
        </div>
      </div>

      <!-- ── 子栏目 1：全功能 Research Harness 研究对话 ── -->
      <template v-else>
      <!-- Top Bar: Single-Book Sessions OR Multi-Book QA History -->
      <div v-if="isMultiBook" class="session-bar">
        <select
          class="select session-select"
          aria-label="切换多书联合问答记录"
          :disabled="running || !multiReports.length"
          :value="activeMultiReport?.report_id ?? ''"
          @change="openMultiReport(($event.target as HTMLSelectElement).value)"
        >
          <option value="">{{ multiReports.length ? `多书问答历史（${multiReports.length}条）` : '暂无多书问答记录' }}</option>
          <option v-for="r in multiReports" :key="r.report_id" :value="r.report_id">
            {{ r.question.slice(0, 26) }}{{ r.question.length > 26 ? '…' : '' }}（{{ r.works.length }}本）
          </option>
        </select>
        <button
          v-if="activeMultiReport"
          class="btn btn-icon-sm btn-ghost"
          type="button"
          title="导出多书回答为 Markdown"
          aria-label="导出多书回答"
          :disabled="running"
          @click="exportCurrentMultiReport"
        >
          <Download aria-hidden="true" />
        </button>
        <button
          v-if="activeMultiReport"
          class="btn btn-icon-sm btn-ghost"
          type="button"
          title="删除当前多书回答"
          aria-label="删除多书回答"
          :disabled="running"
          @click="removeCurrentMultiReport"
        >
          <Trash2 aria-hidden="true" />
        </button>
        <button
          class="btn btn-sm btn-ghost"
          style="height: 26px; padding: 0 8px; font-size: 11.5px; flex-shrink: 0;"
          type="button"
          :disabled="running"
          @click="resetToSingleBook"
        >
          返回单书
        </button>
      </div>

      <div v-else data-tour="research-scope" class="session-bar">
        <select
          class="select session-select"
          aria-label="切换研究会话"
          :disabled="loadingSessions || running || !sessions.length"
          :value="activeSession?.session_id ?? ''"
          @change="openSession(($event.target as HTMLSelectElement).value)"
        >
          <option v-if="!sessions.length" value="">暂无会话（提问自动创建）</option>
          <option v-for="item in sessions" :key="item.session_id" :value="item.session_id">
            {{ item.title }}（{{ item.turn_count ?? 0 }}轮）
          </option>
        </select>
        <select
          v-model="scopeKind"
          class="select"
          style="width: auto; max-width: 82px; height: 26px; padding: 0 6px; font-size: 11px; flex-shrink: 0;"
          aria-label="研究范围"
          title="限定 AI 查阅范围（可锁定前 N 章防剧透）"
          :disabled="running"
          @change="void syncScopePreference()"
        >
          <option value="full_book">全书</option>
          <option v-if="catalog?.chapters.length" value="chapter">限章</option>
        </select>
        <button
          class="btn btn-icon-sm btn-soft"
          type="button"
          title="新建独立研究会话"
          aria-label="新建独立研究会话"
          :disabled="running"
          @click="createNewSession()"
        >
          <Plus aria-hidden="true" />
        </button>
        <button
          v-if="activeSession"
          class="btn btn-icon-sm btn-ghost"
          type="button"
          title="导出会话为 Markdown"
          aria-label="导出会话"
          :disabled="running"
          @click="exportCurrentSession"
        >
          <Download aria-hidden="true" />
        </button>
        <button
          v-if="activeSession && !remote"
          class="btn btn-icon-sm btn-ghost"
          type="button"
          title="删除当前会话"
          aria-label="删除当前会话"
          :disabled="running"
          @click="removeCurrentSession"
        >
          <Trash2 aria-hidden="true" />
        </button>
      </div>

      <!-- 仅在「限章」或存在外部考据资料或开启多书时才显示额外条件条，平时彻底零冗余 -->
      <div
        v-if="(isMultiBook || (scopeKind === 'chapter' && catalog?.chapters.length) || (!isMultiBook && linkedRefCount > 0))"
        class="scope-strip"
        style="gap: 6px; padding: 5px 12px;"
      >
        <template v-if="!isMultiBook">
          <select
            v-if="scopeKind === 'chapter' && catalog?.chapters.length"
            v-model="selectedChapterOffset"
            class="select"
            style="flex: 1; min-width: 90px; height: 25px; padding: 0 7px; font-size: 11.5px;"
            aria-label="选择章节范围"
            :disabled="running"
            @change="void syncScopePreference()"
          >
            <option disabled value="">选择章节…</option>
            <option v-for="chap in catalog.chapters" :key="chap.start_offset" :value="chap.start_offset">
              {{ chap.title }}
            </option>
          </select>
        </template>

        <template v-else>
          <span class="badge badge-accent" style="font-size: 11px;">多书联合 · {{ validSelectedBookIds.length }} 本</span>
          <button
            class="btn btn-sm btn-ghost"
            style="height: 24px; padding: 0 7px; font-size: 11px;"
            type="button"
            :disabled="running"
            @click="showBookPicker = !showBookPicker"
          >
            {{ showBookPicker ? '收起书单' : '调整书目' }}
          </button>
        </template>
      </div>

      <!-- Compact Background Knowledge Base Precompile Suggestion Banner -->
      <div
        v-if="showWikiPrecompileBanner && !isMultiBook && bookProfile"
        class="wiki-precompile-bar"
      >
        <template v-if="currentWikiCompile">
          <span class="wiki-precompile-text">
            <Loader2 class="spin" style="width: 12px; height: 12px; flex-shrink: 0;" aria-hidden="true" />
            <span>
              正在后台预编译全书知识库
              <template v-if="wikiCompileProgress?.total">
                （{{ wikiCompileProgress.completed }}/{{ wikiCompileProgress.total }} 章<template v-if="wikiCompileProgress.current_chapter"> · {{ wikiCompileProgress.current_chapter }}</template>）
              </template>
            </span>
          </span>
          <button class="btn btn-sm btn-ghost wiki-precompile-btn" type="button" :disabled="currentWikiCompile.jobId === undefined || currentWikiCompile.cancelling" @click="$emit('stopWikiCompile')">
            停止
          </button>
        </template>
        <template v-else>
          <span class="wiki-precompile-text" :title="`已识别为${bookProfile.primary_genre_label}（${bookProfile.length_tier_label}），可后台预编译全书知识库骨架以加快跨章检索`">
            <strong>{{ bookProfile.length_tier_label }}</strong> · 可后台预编译全书知识库
          </span>
          <div class="wiki-precompile-actions">
            <button class="btn btn-sm btn-primary wiki-precompile-btn" type="button" :disabled="!!wikiCompile" @click="sessionError = ''; statusNotice = ''; $emit('startWikiCompile')">
              预编译
            </button>
            <button
              class="btn btn-icon-sm btn-ghost"
              style="width: 22px; height: 22px;"
              type="button"
              title="暂不预编译"
              aria-label="关闭预编译提示"
              @click="wikiPromptDismissed[bookProfile.document_id] = true"
            >
              <X style="width: 12px; height: 12px;" aria-hidden="true" />
            </button>
          </div>
        </template>
      </div>

      <!-- Fixed Non-Scrolling Notice Bars (never clipped by stream auto-scroll) -->
      <div v-if="sessionError" class="rs-notice-bar is-danger" role="alert">
        <span class="rs-notice-text">{{ sessionError }}</span>
        <button type="button" class="btn btn-icon-sm btn-ghost rs-notice-close" aria-label="关闭错误提示" @click="sessionError = ''">
          <X aria-hidden="true" />
        </button>
      </div>
      <div v-if="statusNotice" class="rs-notice-bar is-success" role="status">
        <span class="rs-notice-text">{{ statusNotice }}</span>
        <button type="button" class="btn btn-icon-sm btn-ghost rs-notice-close" aria-label="关闭状态提示" @click="statusNotice = ''">
          <X aria-hidden="true" />
        </button>
      </div>

      <!-- Main Stream -->
      <div ref="streamRef" class="research-stream chat-flow-stream">

        <!-- MULTI-BOOK STREAM -->
        <template v-if="isMultiBook">
          <div style="display: flex; flex-wrap: wrap; gap: 5px;">
            <span
              v-for="docId in validSelectedBookIds"
              :key="docId"
              class="badge badge-neutral"
              style="display: inline-flex; align-items: center; gap: 4px;"
            >
              《{{ bookTitleById(docId) }}》
              <button
                v-if="validSelectedBookIds.length > 1"
                type="button"
                style="border: none; background: transparent; color: inherit; cursor: pointer; padding: 0; line-height: 1;"
                :disabled="running"
                aria-label="移出此书"
                @click="toggleBookInSelection(docId)"
              >
                ×
              </button>
            </span>
          </div>

          <article v-if="activeMultiReport" class="turn-card">
            <h3 class="turn-question">{{ activeMultiReport.question }}</h3>
            <div class="turn-meta">
              <span class="badge badge-accent">多书自主研究 · {{ activeMultiReport.works.length }} 本</span>
              <span>{{ providerLabel(activeMultiReport.provider) }}{{ activeMultiReport.model ? ` · ${activeMultiReport.model}` : '' }}</span>
            </div>
            <p class="field-help" style="margin: 0;">
              范围：{{ activeMultiReport.works.map(w => `《${w.title}》`).join('、') }}
            </p>

            <!-- Collapsible Trace for Multi-Book Report -->
            <div v-if="activeMultiReport.trace?.length" class="harness-trace-box">
              <button type="button" class="harness-trace-toggle" @click="toggleTrace(activeMultiReport.report_id)">
                <span>已自主执行 {{ activeMultiReport.trace.length }} 步跨书探索</span>
                <ChevronDown v-if="expandedTraceIds[activeMultiReport.report_id]" style="width: 14px; height: 14px;" />
                <ChevronRight v-else style="width: 14px; height: 14px;" />
              </button>
              <div v-if="expandedTraceIds[activeMultiReport.report_id]" class="harness-trace-list">
                <div v-for="step in activeMultiReport.trace" :key="step.step_index" class="harness-trace-item">
                  <span class="harness-trace-step-num">#{{ step.step_index }}</span>
                  <span>{{ step.summary }}</span>
                </div>
              </div>
            </div>

            <p class="turn-summary">{{ activeMultiReport.summary }}</p>

            <div v-if="activeMultiReport.points.length" class="deliverable-sections">
              <div v-for="(pt, idx) in activeMultiReport.points" :key="idx" class="deliverable-section">
                <h4 class="deliverable-section-heading">{{ idx + 1 }}. {{ pt.dimension }}</h4>
                <p class="deliverable-section-body">{{ pt.analysis }}</p>
                <div v-if="pt.citations.length" class="deliverable-cite-row">
                  <button
                    v-for="(c, ci) in pt.citations"
                    :key="ci"
                    type="button"
                    class="quote-pill-btn"
                    :disabled="c.quote === null"
                    @click="c.quote && jumpToMultiCitation(c.document_id, c.start_offset, c.end_offset, c.quote)"
                  >
                    <BookMarked aria-hidden="true" />
                    <span>
                      <strong>《{{ c.work_title }}》</strong><template v-if="c.chapter"> · {{ c.chapter }}</template>：{{ c.quote ? `「${c.quote}」` : '原快照引文暂不可用' }}
                    </span>
                  </button>
                </div>
              </div>
            </div>

            <!-- External Historical / Prototype Web Snapshot Capsules (Multi-Book) -->
            <div v-if="activeMultiReport.web_sources?.length" class="chat-web-strip">
              <div
                v-for="(ws, wIdx) in activeMultiReport.web_sources"
                :key="ws.evidence_id || wIdx"
                class="chat-web-item"
              >
                <button
                  type="button"
                  class="chat-web-chip"
                  :aria-expanded="expandedWebSourceKey === `multi:${activeMultiReport.report_id}:${wIdx}`"
                  @click="toggleWebSource(`multi:${activeMultiReport.report_id}:${wIdx}`)"
                >
                  <Globe aria-hidden="true" />
                  <span class="chat-web-chip-main">
                    <span class="chat-web-tier">{{ ws.tier_label || '外部考据' }}</span>
                    <strong>{{ ws.source_label || ws.domain }}</strong>
                    <span class="chat-web-title">· {{ ws.title }}</span>
                  </span>
                </button>
                <div
                  v-if="expandedWebSourceKey === `multi:${activeMultiReport.report_id}:${wIdx}`"
                  class="chat-web-snapshot"
                >
                  <div class="chat-web-snapshot-head">
                    <span class="badge badge-neutral">{{ webCategoryLabel(ws.claim_category) }}</span>
                    <span v-if="ws.published_or_era" class="muted">{{ ws.published_or_era }}</span>
                    <button
                      v-if="ws.url"
                      type="button"
                      class="btn btn-sm btn-ghost chat-web-open-btn"
                      @click="openWebSourceLink(ws.url)"
                    >
                      打开原网页 <ExternalLink style="width: 11px; height: 11px;" aria-hidden="true" />
                    </button>
                  </div>
                  <p v-if="ws.note" class="chat-web-note">{{ ws.note }}</p>
                  <blockquote v-if="ws.snippet" class="chat-web-quote">「{{ ws.snippet }}」</blockquote>
                </div>
              </div>
            </div>

            <div class="turn-limitations">{{ activeMultiReport.limitations }}</div>
          </article>

          <div v-else-if="!running" class="rail-empty" style="margin-top: 10px;">
            <Sparkles style="color: var(--accent); margin-bottom: 6px;" aria-hidden="true" /><br />
            已选中 {{ validSelectedBookIds.length }} 部作品。<br />
            直接输入问题，Harness Agent 会自主跨书查目录、精读原文并给出带可跳转引文的深度分析。
          </div>
        </template>

        <!-- SINGLE-BOOK STREAM (DeepSeek-Harness Chat Flow: Conversation First, Process Folded) -->
        <template v-else>
          <template v-if="activeSession?.turns.length">
            <article
              v-for="(turn, tIdx) in activeSession.turns"
              :key="turn.turn_id"
              class="chat-turn"
              :class="{ 'is-latest': tIdx === activeSession.turns.length - 1 }"
            >
              <!-- 1. User Message Bubble -->
              <div class="chat-user-row">
                <div class="chat-user-bubble">{{ turn.question.replace(/\s*\[导图要求：[\s\S]*?\]\s*/g, '').trim() }}</div>
              </div>

              <!-- 2. Assistant Turn: Folded Process Toggle + Prominent Dialogue Reply -->
              <div class="chat-assistant-block">
                <!-- DeepSeek-Harness TurnProcess: Always folded after completion, 1-click expandable -->
                <button
                  type="button"
                  class="turn-process-toggle"
                  :aria-expanded="Boolean(expandedTraceIds[turn.turn_id])"
                  @click="toggleTrace(turn.turn_id)"
                >
                  <span class="turn-process-label">
                    <template v-if="turn.status === 'partial'">已中断（部分结果）</template>
                    <template v-else>研究过程</template>
                    <template v-if="turnActionStepCount(turn)"> · {{ turnActionStepCount(turn) }} 步</template>
                    <template v-if="turn.points.length"> · 核实 {{ turn.points.length }} 处原文</template>
                    <template v-if="turn.web_sources?.length"> · 考据 {{ turn.web_sources.length }} 条史料</template>
                    <span class="turn-process-sub">（{{ retrievalModeLabel(turn.retrieval_mode) }}）</span>
                  </span>
                  <ChevronDown v-if="expandedTraceIds[turn.turn_id]" class="turn-process-chevron" aria-hidden="true" />
                  <ChevronRight v-else class="turn-process-chevron" aria-hidden="true" />
                </button>

                <!-- Folded Details Panel: Thinking Steps + Evidence Ledger + Limitations + Wiki -->
                <div v-if="expandedTraceIds[turn.turn_id]" class="turn-process-panel">
                  <div v-if="turn.deliverable?.agenda" class="research-agenda">
                    <strong>查证计划</strong>
                    <span>{{ turn.deliverable.agenda.methods.join(' · ') }}</span>
                    <ol>
                      <li v-for="item in turn.deliverable.agenda.questions" :key="item.id">
                        {{ item.question }}
                        <div v-if="item.evidence_needed" class="field-help">{{ item.evidence_needed }}</div>
                      </li>
                    </ol>
                  </div>
                  <div v-if="turn.trace?.length" class="turn-process-steps">
                    <div v-for="step in turn.trace" :key="step.step_index" class="harness-trace-item">
                      <span class="harness-trace-step-num">#{{ step.step_index }}</span>
                      <span v-if="step.tool === 'agent_thought'" style="color: var(--ink-primary);">💭 {{ step.summary }}</span>
                      <span v-else-if="step.tool === 'ask_user'" style="color: var(--accent);">💬 {{ step.summary }}</span>
                      <span v-else-if="step.tool === 'user_steer'" style="color: var(--success);">🗣️ {{ step.summary }}</span>
                      <span v-else>{{ step.summary }}</span>
                    </div>
                  </div>

                  <div v-if="turn.points.length" class="turn-process-subblock">
                    <button type="button" class="harness-trace-toggle" @click="toggleLedger(turn.turn_id)">
                      <span>原文证据坐标明细（{{ turn.points.length }} 条）</span>
                      <ChevronDown v-if="expandedLedgerIds[turn.turn_id]" style="width: 13px; height: 13px;" />
                      <ChevronRight v-else style="width: 13px; height: 13px;" />
                    </button>
                    <div v-if="expandedLedgerIds[turn.turn_id]" style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px;">
                      <div v-for="(pt, idx) in turn.points" :key="idx" class="point-card">
                        <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px;">
                          <div style="display: flex; align-items: center; gap: 5px; flex-wrap: wrap;">
                            <span
                              v-if="pt.evidence_id"
                              class="badge badge-neutral mono"
                              :title="`内部证据编号：${pt.evidence_id}`"
                            >
                              #{{ citationLabel(turn, pt.evidence_id) }}
                            </span>
                            <span class="badge" :class="`badge-claim-${pt.claim_type}`">
                              {{ CLAIM_TYPE_LABELS[pt.claim_type] }}
                            </span>
                            <span v-if="pt.chapter" class="muted" style="font-size: 11px;">{{ pt.chapter }}</span>
                          </div>
                          <button
                            type="button"
                            class="btn btn-icon-sm btn-ghost"
                            title="查看快照哈希与码点坐标"
                            aria-label="证据详情"
                            @click="toggleEvidenceDetail(turn.turn_id, idx)"
                          >
                            <Info aria-hidden="true" />
                          </button>
                        </div>
                        <p class="point-interpretation">{{ pt.interpretation }}</p>
                        <div
                          v-if="expandedEvidenceKey === `${turn.turn_id}:${idx}`"
                          class="field-help mono"
                          style="margin-top: 4px; padding: 5px 7px; border-radius: var(--radius-sm); background: var(--bg-surface); font-size: 10.5px;"
                        >
                          快照 {{ turn.snapshot_hash.slice(0, 12) }}… · 码点 [{{ pt.start_offset }}, {{ pt.end_offset }})
                        </div>
                      </div>
                    </div>
                  </div>

                  <p v-if="turn.limitations" class="field-help" style="margin: 0; font-size: 11px; line-height: 1.55;">
                    {{ turn.limitations }}
                  </p>

                  <div
                    v-if="turn.wiki_writeback?.updated_pages?.length"
                    style="display: flex; align-items: center; gap: 5px; flex-wrap: wrap; font-size: 11px;"
                  >
                    <span class="muted">✨ 已沉淀至本书知识库：</span>
                    <button
                      v-for="wp in writebackGroups(turn).visible"
                      :key="wp.slug"
                      type="button"
                      class="btn btn-sm btn-soft"
                      style="height: 20px; padding: 0 6px; font-size: 10.5px;"
                      @click="emit('openLlmWiki', wp.slug)"
                    >
                      《{{ wp.title }}》
                    </button>
                    <button
                      v-if="writebackGroups(turn).hiddenCount > 0"
                      type="button"
                      class="btn btn-sm btn-ghost"
                      style="height: 20px; padding: 0 6px; font-size: 10.5px; color: var(--accent);"
                      @click="toggleWriteback(turn.turn_id)"
                    >
                      +{{ writebackGroups(turn).hiddenCount }} 篇关联章回
                    </button>
                    <button
                      v-else-if="expandedWritebackIds[turn.turn_id] && (turn.wiki_writeback?.updated_pages?.length ?? 0) > 2"
                      type="button"
                      class="btn btn-sm btn-ghost"
                      style="height: 20px; padding: 0 6px; font-size: 10.5px;"
                      @click="toggleWriteback(turn.turn_id)"
                    >
                      收起
                    </button>
                  </div>

                  <div class="field-help" style="margin: 0; font-size: 10.5px;">
                    范围：{{ turn.scope_label }} · 引擎：{{ providerLabel(turn.provider) }}{{ turn.model ? ` · ${turn.model}` : '' }}
                  </div>
                </div>

                <!-- Primary AI Conversation Reply (Front and Center, with Clickable Inline Citations) -->
                <div class="chat-assistant-body" @copy="handleAnswerCopy">
                  <p class="chat-answer-text">
                    <template v-for="(seg, segIdx) in answerSegments(turn, turn.summary)" :key="segIdx">
                      <button
                        v-if="seg.kind === 'cite_group'"
                        type="button"
                        class="inline-cite-ref"
                        :class="{
                          'is-cluster': seg.items.length > 1,
                          'is-web': seg.isWebOnly,
                          'is-open': activeCitePopover?.key === `${turn.turn_id}:sum:${segIdx}`,
                        }"
                        :data-cite-label="seg.label"
                        :aria-label="seg.tooltip"
                        :aria-expanded="seg.items.length > 1 ? activeCitePopover?.key === `${turn.turn_id}:sum:${segIdx}` : undefined"
                        :title="seg.tooltip"
                        @click="handleCiteGroupClick($event, turn, `${turn.turn_id}:sum:${segIdx}`, seg.items)"
                      ></button>
                      <template v-else>{{ seg.text }}</template>
                    </template>
                  </p>

                  <div v-if="turn.deliverable?.sections?.length" class="chat-sections">
                    <div v-for="(sec, sIdx) in turn.deliverable.sections" :key="sIdx" class="chat-section">
                      <h4 class="chat-section-heading">{{ sec.heading }}</h4>
                      <p class="chat-answer-text">
                        <template v-for="(seg, segIdx) in answerSegments(turn, sec.content)" :key="segIdx">
                          <button
                            v-if="seg.kind === 'cite_group'"
                            type="button"
                            class="inline-cite-ref"
                            :class="{
                              'is-cluster': seg.items.length > 1,
                              'is-web': seg.isWebOnly,
                              'is-open': activeCitePopover?.key === `${turn.turn_id}:sec:${sIdx}:${segIdx}`,
                            }"
                            :data-cite-label="seg.label"
                            :aria-label="seg.tooltip"
                            :aria-expanded="seg.items.length > 1 ? activeCitePopover?.key === `${turn.turn_id}:sec:${sIdx}:${segIdx}` : undefined"
                            :title="seg.tooltip"
                            @click="handleCiteGroupClick($event, turn, `${turn.turn_id}:sec:${sIdx}:${segIdx}`, seg.items)"
                          ></button>
                          <template v-else>{{ seg.text }}</template>
                        </template>
                      </p>
                    </div>
                  </div>

                  <!-- Inline Interactive 10-Form Topic Maps generated by Research Harness -->
                  <div v-if="topicMapDiagramsForTurn(turn).length" class="chat-diagrams-strip">
                    <InlineTopicMapCard
                      v-for="(diag, dIdx) in topicMapDiagramsForTurn(turn)"
                      :key="diag.map_id || diag.diagram_id || dIdx"
                      :map="diag"
                      :document-id="turn.document_id"
                      compact
                      show-pin
                      show-refine
                      @cite="emit('cite', $event)"
                      @pin-to-library="pinMapToSidebar"
                      @refine-in-chat="refineMapInChat"
                    />
                  </div>

                  <!-- Compact Inline Clickable Original-Text Citations -->
                  <div v-if="compactQuotesForTurn(turn).length" class="chat-cite-strip">
                    <button
                      v-for="(pt, pIdx) in visibleQuotesForTurn(turn)"
                      :key="pt.evidence_id || pIdx"
                      type="button"
                      class="chat-cite-chip"
                      :title="`点击跳回原文：${pt.chapter || '正文'}`"
                      @click="jumpToPoint(pt, turn.document_id)"
                    >
                      <span
                        v-if="pt.evidence_id"
                        class="chat-cite-id"
                        :title="`原证据编号：${pt.evidence_id}`"
                      >
                        {{ citationLabel(turn, pt.evidence_id) }}
                      </span>
                      <BookMarked v-else aria-hidden="true" />
                      <span class="chat-cite-text">
                        <strong v-if="pt.chapter">{{ pt.chapter }} · </strong>「{{ pt.quote }}」
                      </span>
                    </button>
                    <button
                      v-if="compactQuotesForTurn(turn).length > 5"
                      type="button"
                      class="chat-cite-more-btn"
                      @click="toggleQuotes(turn.turn_id)"
                    >
                      {{
                        expandedQuotesIds[turn.turn_id]
                          ? '收起部分原文出处'
                          : `展开全部 ${compactQuotesForTurn(turn).length} 处原文出处`
                      }}
                    </button>
                  </div>

                  <!-- Compact External Historical / Prototype Web Snapshot Capsules -->
                  <div v-if="turn.web_sources?.length" class="chat-web-strip">
                    <div
                      v-for="(ws, wIdx) in turn.web_sources"
                      :key="ws.evidence_id || wIdx"
                      class="chat-web-item"
                    >
                      <button
                        type="button"
                        class="chat-web-chip"
                        :aria-expanded="expandedWebSourceKey === `${turn.turn_id}:${wIdx}`"
                        :title="`点击展开本次抓取的外部考据快照：${ws.title}`"
                        @click="toggleWebSource(`${turn.turn_id}:${wIdx}`)"
                      >
                        <Globe aria-hidden="true" />
                        <span class="chat-web-chip-main">
                          <span v-if="ws.evidence_id" class="chat-cite-id is-web">{{ citationLabel(turn, ws.evidence_id) }}</span>
                          <span class="chat-web-tier">{{ ws.tier_label || '外部考据' }}</span>
                          <strong>{{ ws.source_label || ws.domain }}</strong>
                          <span class="chat-web-title">· {{ ws.title }}</span>
                        </span>
                      </button>
                      <div
                        v-if="expandedWebSourceKey === `${turn.turn_id}:${wIdx}`"
                        class="chat-web-snapshot"
                      >
                        <div class="chat-web-snapshot-head">
                          <span class="badge badge-neutral">{{ webCategoryLabel(ws.claim_category) }}</span>
                          <span v-if="ws.published_or_era" class="muted">{{ ws.published_or_era }}</span>
                          <span class="muted" style="font-size: 10.5px;">非原著正文 · 外部快照</span>
                          <button
                            v-if="ws.url"
                            type="button"
                            class="btn btn-sm btn-ghost chat-web-open-btn"
                            @click="openWebSourceLink(ws.url)"
                          >
                            打开原网页 <ExternalLink style="width: 11px; height: 11px;" aria-hidden="true" />
                          </button>
                        </div>
                        <p v-if="ws.note" class="chat-web-note">{{ ws.note }}</p>
                        <blockquote v-if="ws.snippet" class="chat-web-quote">「{{ ws.snippet }}」</blockquote>
                        <div v-if="ws.retrieved_at" class="field-help mono" style="margin: 0; font-size: 10px;">
                          快照抓取（UTC）：{{ ws.retrieved_at }}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>

                <!-- Follow-up Suggestions (Only on the latest turn to keep history clean) -->
                <div
                  v-if="tIdx === activeSession.turns.length - 1 && !running && turn.deliverable?.follow_up_suggestions?.length"
                  class="chat-followups"
                >
                  <button
                    v-for="(sug, fIdx) in turn.deliverable.follow_up_suggestions.slice(0, 3)"
                    :key="fIdx"
                    type="button"
                    class="chat-followup-chip"
                    @click="askFollowUp(sug)"
                  >
                    {{ sug }}
                  </button>
                </div>

                <!-- DeepSeek-Harness TurnTail: Lightweight Icon Actions -->
                <div class="chat-tail-actions">
                  <button
                    type="button"
                    class="btn btn-icon-sm btn-ghost"
                    :style="copiedTurnId === turn.turn_id ? 'color: var(--accent);' : ''"
                    :title="copiedTurnId === turn.turn_id ? '已复制纯净文本（不含引文编码）' : '复制纯净文本（不含引文编码）'"
                    aria-label="复制纯净文本"
                    @click="copyCleanTurn(turn)"
                  >
                    <Check v-if="copiedTurnId === turn.turn_id" aria-hidden="true" />
                    <Copy v-else aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    class="btn btn-icon-sm btn-ghost"
                    :style="turn.feedback?.verdict === 'helpful' ? 'color: var(--accent);' : ''"
                    :title="turn.feedback?.verdict === 'helpful' ? '已评有帮助' : '有帮助'"
                    aria-label="帮助理解"
                    :disabled="feedbackSaving"
                    @click="markTurnHelpful(turn)"
                  >
                    <ThumbsUp aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    class="btn btn-icon-sm btn-ghost"
                    :style="turn.feedback && turn.feedback.verdict !== 'helpful' ? 'color: var(--warn);' : ''"
                    title="标记存疑或纠错"
                    aria-label="标记存疑"
                    @click="openFeedbackEditor(turn)"
                  >
                    <Flag aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    class="btn btn-icon-sm btn-ghost"
                    :disabled="running"
                    title="按同问题重新核查"
                    aria-label="重新核查"
                    @click="recheckTurn(turn)"
                  >
                    <RefreshCw aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    class="btn btn-icon-sm btn-ghost"
                    :disabled="wikiGeneratingTurnId === turn.turn_id"
                    title="存为知识卡"
                    aria-label="存为知识卡"
                    v-if="!remote"
                    @click="saveTurnAsWikiCard(turn)"
                  >
                    <Layers aria-hidden="true" />
                  </button>
                </div>

                <div
                  v-if="feedbackTurnId === turn.turn_id"
                  style="margin-top: 6px; padding: 10px; border-radius: var(--radius-md); background: var(--bg-rail); display: flex; flex-direction: column; gap: 8px;"
                >
                  <div style="display: flex; gap: 8px; flex-wrap: wrap;">
                    <select v-model="feedbackVerdict" class="select" style="height: 28px; font-size: 12px; width: auto;">
                      <option value="doubtful">标记存疑（待复核）</option>
                      <option value="inaccurate">事实或引文有误</option>
                    </select>
                    <select v-model="feedbackCategory" class="select" style="height: 28px; font-size: 12px; flex: 1;">
                      <option value="归属或推断存疑">归属或推断存疑</option>
                      <option value="引文支持不足">引文支持不足</option>
                      <option value="检索范围遗漏">检索范围遗漏</option>
                      <option value="其他文学解读争议">其他文学解读争议</option>
                    </select>
                  </div>
                  <input
                    v-model="feedbackNote"
                    class="input"
                    style="height: 30px; font-size: 12px;"
                    maxlength="240"
                    placeholder="可选：记录具体存疑之处（仅存本机）"
                  />
                  <div style="display: flex; justify-content: flex-end; gap: 6px;">
                    <button class="btn btn-sm btn-ghost" type="button" @click="feedbackTurnId = null">取消</button>
                    <button class="btn btn-sm btn-primary" type="button" :disabled="feedbackSaving" @click="submitTurnFeedback(turn)">
                      保存反馈
                    </button>
                  </div>
                </div>
              </div>
            </article>
          </template>

          <div v-else-if="!running" class="rail-empty" style="margin-top: 24px;">
            <Sparkles style="color: var(--accent); margin-bottom: 6px;" aria-hidden="true" /><br />
            直接像聊天一样提问人物、情节或细节；<br />
            AI 会自主翻书核对原文并附带可点击跳回正文的出处。
          </div>
        </template>

        <!-- BACKGROUND NOTICE WHEN ANOTHER BOOK IS RUNNING -->
        <div
          v-for="background in backgroundExecutions"
          :key="background.documentId ?? 'multi'"
          class="callout callout-info"
          style="padding: 9px 11px; font-size: 12px;"
          role="status"
        >
          <div class="callout-body" style="gap: 6px;">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
              <span>
                <Loader2 class="spin" style="width: 12px; height: 12px; vertical-align: -2px; margin-right: 4px;" aria-hidden="true" />
                后台研究进行中：<strong>{{ background.documentId ? `《${background.title}》` : background.title }}</strong>
                <template v-if="background.pendingQuestion">（{{ background.pendingQuestion.reminder ? '等待你回复追问' : '正在查证，可随时补充' }}）</template>
              </span>
              <div style="display: flex; align-items: center; gap: 6px;">
                <button
                  v-if="background.documentId"
                  class="btn btn-sm btn-secondary"
                  style="height: 22px; padding: 0 8px; font-size: 11px;"
                  type="button"
                  @click="resetToSingleBook(); emit('selectBook', background.documentId)"
                >
                  切回查看
                </button>
                <button v-else-if="background.documentIds" class="btn btn-sm btn-secondary" type="button"
                  @click="selectedBookIds = [...background.documentIds]">
                  查看联合研究
                </button>
                <button v-if="background.pendingQuestion" class="btn btn-sm btn-secondary" type="button"
                  :disabled="background.replyingQuestion || background.cancelling"
                  @click="replyToAgentQuestion('', background)">
                  跳过追问
                </button>
                <button
                  class="btn btn-sm btn-ghost"
                  style="height: 22px; padding: 0 7px; font-size: 11px; color: var(--danger);"
                  type="button"
                  :disabled="background.cancelling || background.jobId === undefined"
                  @click="cancelActiveJob(background)"
                >
                  {{ background.cancelling ? '取消中…' : '取消' }}
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- LIVE THINKING TURN (DeepSeek-Harness Style: User Bubble + Expanded Live Process) -->
        <section v-if="running" class="chat-turn is-latest" aria-label="AI 正在思考">
          <div v-if="activeQuestion" class="chat-user-row">
            <div class="chat-user-bubble">{{ activeQuestion }}</div>
          </div>

          <div class="chat-assistant-block">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
              <button
                type="button"
                class="turn-process-toggle is-live"
                :aria-expanded="liveThinkingOpen"
                @click="liveThinkingOpen = !liveThinkingOpen"
              >
                <Loader2 v-if="researchPhase !== 'waiting_user'" class="spin" style="width: 13px; height: 13px;" aria-hidden="true" />
                <span class="turn-process-label">
                  {{
                    cancelling && researchPhase !== 'saving'
                      ? '正在停止并保存已核实内容…'
                      : phaseLabel[researchPhase] || '正在思考与翻阅原文…'
                  }}
                </span>
                <ChevronDown v-if="liveThinkingOpen" class="turn-process-chevron" aria-hidden="true" />
                <ChevronRight v-else class="turn-process-chevron" aria-hidden="true" />
              </button>
              <button class="btn btn-sm btn-ghost" style="height: 22px; padding: 0 7px; font-size: 11px; color: var(--danger);" type="button" :disabled="cancelling || execution.jobId === undefined" @click="cancelActiveJob()">
                <Square style="width: 10px; height: 10px;" aria-hidden="true" />{{ cancelling ? '停止中' : '停止' }}
              </button>
            </div>

            <!-- Expanded Live Thinking Stream FIRST (always visible at top, never pushed off-screen by ask_user) -->
            <div v-if="liveThinkingOpen" class="turn-process-panel is-live" style="max-height: 165px; overflow-y: auto;">
              <div
                v-if="liveRlmProgress && liveRlmProgress.total_chapters > 0"
                style="padding: 5px 8px; border-radius: var(--radius-sm); background: var(--bg-surface); font-size: 11.5px;"
              >
                <strong>并行逐章精读</strong>
                <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px;">
                  <span>排队 {{ Math.max(0, liveRlmProgress.total_chapters - liveRlmProgress.completed_chapters - (liveRlmProgress.in_flight ?? 0)) }}</span>
                  <span>运行 {{ liveRlmProgress.in_flight ?? 0 }}</span>
                  <span>已扫描 {{ liveRlmProgress.completed_chapters }}</span>
                </div>
                已校验引文 {{ liveRlmProgress.verified_quotes }} 条 · 丢弃 {{ liveRlmProgress.discarded_quotes ?? 0 }} 条
                <template v-if="liveRlmProgress.current_chapter">（{{ liveRlmProgress.current_chapter }}）</template>
              </div>
              <div v-if="liveStrategy" class="field-help">起步方法 · {{ liveStrategy.strategy_label }}</div>
              <div v-if="liveTrace.length" class="turn-process-steps">
                <div v-for="step in liveTrace" :key="step.step_index" class="harness-trace-item">
                  <span class="harness-trace-step-num">#{{ step.step_index }}</span>
                  <span v-if="step.tool === 'agent_thought'" style="color: var(--ink-primary);">💭 {{ step.summary }}</span>
                  <span v-else-if="step.tool === 'ask_user'" style="color: var(--accent);">💬 {{ step.summary }}</span>
                  <span v-else-if="step.tool === 'user_steer'" style="color: var(--success);">🗣️ {{ step.summary }}</span>
                  <span v-else>{{ step.summary }}</span>
                </div>
              </div>
              <span v-else class="field-help" style="margin: 0; font-size: 11.5px;">正在连接原文索引并规划检索…</span>
            </div>

            <!-- Interactive ask_user Clarification Card (placed cleanly below live thinking; option buttons wrap neatly) -->
            <div
              v-if="pendingQuestion"
              class="callout callout-info"
              style="margin: 4px 0; padding: 10px 12px;"
              role="region"
              aria-label="AI 追问澄清"
            >
              <div class="callout-body" style="gap: 8px; min-width: 0; width: 100%;">
                <strong style="font-size: 13px; line-height: 1.45; word-break: break-word;">💬 {{ pendingQuestion.reminder ? '查证后仍需确认 · ' : '' }}{{ pendingQuestion.question }}</strong>
                <p v-if="pendingQuestion.reason" class="field-help" style="margin: 0; word-break: break-word;">
                  {{ pendingQuestion.reason }}
                </p>
                <div v-if="pendingQuestion.options?.length" class="clarify-options-list">
                  <button
                    v-for="(opt, oIdx) in pendingQuestion.options"
                    :key="oIdx"
                    type="button"
                    class="btn btn-sm btn-primary clarify-option-btn"
                    :disabled="replyingQuestion"
                    @click="replyToAgentQuestion(opt)"
                  >
                    {{ opt }}
                  </button>
                </div>
                <div class="clarify-custom-row">
                  <input
                    v-model="customClarificationInput"
                    type="text"
                    class="input clarify-custom-input"
                    placeholder="自定义回复或补充你的具体画法/关注点…"
                    :disabled="replyingQuestion"
                    @keydown.enter.prevent="submitCustomClarification"
                  />
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    :disabled="replyingQuestion || !customClarificationInput.trim()"
                    @click="submitCustomClarification"
                  >
                    发送
                  </button>
                </div>
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                  <button class="btn btn-sm btn-secondary" type="button" :disabled="replyingQuestion"
                    @click="replyToAgentQuestion('')">跳过追问</button>
                  <span class="field-help" style="margin: 0; font-size: 11px;">
                    {{ pendingQuestion.reminder ? '30 秒内可回复或跳过' : '可直接点选项、自定义输入或跳过' }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- FAILED TURN CARD AT STREAM BOTTOM (NEVER HIDDEN OFF-SCREEN) -->
        <div v-if="runError" class="callout callout-danger" role="alert">
          <AlertCircle aria-hidden="true" />
          <div class="callout-body" style="gap: 6px;">
            <strong v-if="failedQuestion" style="font-size: 13px;">{{ failedQuestion }}</strong>
            <span>{{ runError }}</span>
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 2px;">
              <button
                v-if="failedQuestion && !running"
                class="btn btn-sm btn-primary"
                type="button"
                @click="retryFailedQuestion"
              >
                <RefreshCw aria-hidden="true" />重试此问题
              </button>
              <button
                v-if="runError.includes('AI 引擎') || runError.includes('WorkBuddy')"
                class="btn btn-sm btn-secondary"
                type="button"
                @click="emit('openEngines')"
              >
                <Settings aria-hidden="true" />检查 AI 引擎
              </button>
              <button
                class="btn btn-sm btn-ghost"
                type="button"
                @click="runError = ''; failedQuestion = ''"
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Composer -->
      <form class="research-composer" @submit.prevent="submitResearch()">
        <!-- Conditional Multi-Book / External Refs Bar (only shown when active or picker open) -->
        <div
          v-if="showBookPicker || isMultiBook || (!isMultiBook && linkedRefCount > 0)"
          style="display: flex; flex-direction: column; gap: 6px;"
        >
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap;">
            <span v-if="isMultiBook" class="badge badge-accent" style="font-size: 11px;">
              已选 {{ validSelectedBookIds.length }} 本书联合提问
            </span>
            <button
              v-if="isMultiBook"
              type="button"
              class="btn btn-sm btn-ghost"
              style="height: 22px; padding: 0 6px; font-size: 11px;"
              @click="resetToSingleBook"
            >
              仅问当前书
            </button>
            <label
              v-if="!isMultiBook && linkedRefCount > 0"
              style="display: inline-flex; align-items: center; gap: 4px; font-size: 11px; color: var(--ink-secondary); cursor: pointer;"
            >
              <input v-model="includeExternalRefs" type="checkbox" :disabled="running" />
              <span>附带已关联考据（{{ linkedRefCount }}）</span>
            </label>
          </div>

          <div
            v-if="showBookPicker"
            style="padding: 8px 10px; border-radius: var(--radius-md); background: var(--bg-rail); border: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px; max-height: 150px; overflow-y: auto;"
          >
            <span class="field-help" style="font-size: 11px; margin: 0;">
              {{ otherBooks.length ? '勾选要一起提问的书籍（最多 12 本）：' : '书库目前只有 1 本书；导入或下载更多书后，即可在此勾选多本一起提问：' }}
            </span>
            <label
              v-for="b in books"
              :key="b.document_id"
              style="display: flex; align-items: center; gap: 6px; font-size: 12px; cursor: pointer;"
            >
              <input
                type="checkbox"
                :checked="validSelectedBookIds.includes(b.document_id)"
                :disabled="(isMultiBook && running) || (validSelectedBookIds.length <= 1 && validSelectedBookIds.includes(b.document_id)) || (!validSelectedBookIds.includes(b.document_id) && validSelectedBookIds.length >= 12)"
                @change="toggleBookInSelection(b.document_id)"
              />
              <span class="serif" style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{{ b.title }}</span>
              <span v-if="b.document_id === book.document_id" class="badge badge-neutral" style="font-size: 10px; margin-left: auto;">当前</span>
            </label>
          </div>
        </div>

        <div v-if="attachedSelection && !isMultiBook" class="composer-context-chip">
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
            已附选段：「{{ attachedSelection.quote.slice(0, 24) }}{{ attachedSelection.quote.length > 24 ? '…' : '' }}」
          </span>
          <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="移除所选上下文" @click="emit('clearAttachment')">
            <X aria-hidden="true" />
          </button>
        </div>

        <div v-if="pendingDrawConfirm && !isMultiBook && !running" class="draw-intent-banner" role="alert">
          <div class="draw-intent-text">
            <Compass aria-hidden="true" />
            <span>检测到你想要绘制导图，但尚未开启「画导图」模式，是否先开启再开始绘画？</span>
          </div>
          <div class="draw-intent-actions">
            <button
              type="button"
              class="btn btn-sm btn-primary"
              @click="requestTopicMap = true; pendingDrawConfirm = false; void submitResearch(undefined, true)"
            >
              开启「画导图」并绘画
            </button>
            <button
              type="button"
              class="btn btn-sm btn-secondary"
              @click="pendingDrawConfirm = false; void submitResearch(undefined, true)"
            >
              仅文字回答
            </button>
            <button
              type="button"
              class="btn btn-sm btn-ghost"
              @click="pendingDrawConfirm = false"
            >
              取消
            </button>
          </div>
        </div>

        <textarea
          v-model="question"
          class="textarea"
          rows="2"
          maxlength="300"
          :disabled="(running && isMultiBook) || replyingQuestion"
          :placeholder="
            running && pendingQuestion
                ? '回复 Agent 的追问或补充更多细节（⌘/Ctrl + Enter 发送）…'
                : running && !isMultiBook
                  ? 'Agent 正在思考中…可随时补充线索（如大致章节、人物别称）实时发送给它…'
                  : isMultiBook
                    ? `对已选 ${validSelectedBookIds.length} 本书联合提问，Agent 会自主跨书检索与精读…`
                    : '输入文学研究问题，随时与 Agent 交流追问…'
          "
          @keydown.meta.enter.prevent="submitResearch()"
          @keydown.ctrl.enter.prevent="submitResearch()"
        />

        <div class="composer-footer-stack">
          <div data-tour="composer-modes" class="composer-engine-bar">
            <div class="segmented" style="height: 24px; flex-shrink: 0;" role="group" aria-label="研究响应模式">
              <button
                type="button"
                class="segmented-btn"
                style="height: 20px; padding: 0 7px; font-size: 11px;"
                :aria-pressed="depth === 'quick'"
                :disabled="running"
                title="较小的查证预算。简单问题直接查找，复杂问题可自动规划。"
                @click="depth = 'quick'"
              >
                快速
              </button>
              <button
                type="button"
                class="segmented-btn"
                style="height: 20px; padding: 0 7px; font-size: 11px;"
                :aria-pressed="depth === 'deep'"
                :disabled="running"
                title="深度模式：多轮跨章深挖与语境核验"
                @click="depth = 'deep'"
              >
                深度
              </button>
              <button
                type="button"
                class="segmented-btn"
                style="height: 20px; padding: 0 7px; font-size: 11px;"
                :aria-pressed="depth === 'exhaustive'"
                :disabled="running"
                title="扩大查证和补查预算，按实际查阅范围说明缺口。可能增加耗时和模型用量。"
                @click="depth = 'exhaustive'"
              >
                穷尽
              </button>
            </div>
            <button
              v-if="!isMultiBook"
              type="button"
              data-tour="topic-map-toggle"
              class="fact-check-toggle"
              :class="{ 'is-active': requestTopicMap }"
              :aria-pressed="requestTopicMap"
              :disabled="running"
              title="开启后将核查原文并从 10 种视觉形态中择优生成可交互主题导图"
              @click="requestTopicMap = !requestTopicMap"
            >
              <Compass aria-hidden="true" />
              <span>画导图</span>
            </button>
            <button
              type="button"
              class="fact-check-toggle"
              :class="{ 'is-active': enableWebFactCheck }"
              :aria-pressed="enableWebFactCheck"
              :disabled="running"
              title="开启后将联动人文专库与已配搜索源，核查历史典故、时代背景与现实原型"
              @click="enableWebFactCheck = !enableWebFactCheck"
            >
              <Globe aria-hidden="true" />
              <span>史实</span>
            </button>
            <button
              v-if="!remote"
              type="button"
              class="fact-check-toggle"
              :class="{ 'is-active': isMultiBook || showBookPicker }"
              :aria-pressed="isMultiBook || showBookPicker"
              :title="otherBooks.length ? `选择多本书一起问（书库共 ${books.length} 本）` : '导入更多书后可选择多本书联合提问'"
              @click="showBookPicker = !showBookPicker"
            >
              <Layers aria-hidden="true" />
              <span>{{ isMultiBook ? `多书(${validSelectedBookIds.length})` : '多书' }}</span>
            </button>
          </div>
          <div class="composer-bottom-bar">
            <button
              v-if="activeEngineSummary"
              type="button"
              class="composer-model-caption"
              :title="`当前模型：${activeEngineSummary}（点击切换 AI 引擎）`"
              @click="emit('openEngines')"
            >
              <span class="composer-model-dot" aria-hidden="true" />
              <span class="composer-engine-name">{{ activeEngineSummary }}</span>
            </button>
            <button
              v-else
              type="button"
              class="composer-model-caption is-warn"
              @click="emit('openEngines')"
            >
              <AlertCircle aria-hidden="true" />
              <span>未配置 AI 引擎</span>
            </button>
            <button
              class="btn btn-sm btn-primary composer-submit-btn"
              type="submit"
              :disabled="!question.trim() || (!isMultiBook && loadingSessions) || (running && isMultiBook) || replyingQuestion"
            >
              <Loader2 v-if="running && isMultiBook" class="spin" aria-hidden="true" />
              <Send v-else aria-hidden="true" />
              {{
                running && pendingQuestion
                    ? '回复并继续'
                    : running && !isMultiBook
                      ? '补充线索'
                      : running
                        ? '研究中…'
                        : (isMultiBook ? '多书研究' : '开始研究')
              }}
            </button>
          </div>
        </div>
      </form>
      </template>
    </template>

    <Teleport to="body">
      <div
        v-if="activeCitePopover"
        class="inline-cite-popover"
        :class="`is-${activeCitePopover.placement}`"
        role="dialog"
        aria-label="此处引用原文出处"
        :style="{
          top: `${activeCitePopover.top}px`,
          left: `${activeCitePopover.left}px`,
          width: `${activeCitePopover.width}px`,
        }"
      >
        <div class="inline-cite-popover-head">
          <span>此处引用（{{ activeCitePopover.items.length }} 处）</span>
          <button
            type="button"
            class="inline-cite-popover-close"
            aria-label="关闭引文列表"
            @click="closeCitePopover"
          >
            <X aria-hidden="true" />
          </button>
        </div>
        <div class="inline-cite-popover-list">
          <button
            v-for="item in activeCitePopover.items"
            :key="item.id"
            type="button"
            class="inline-cite-popover-item"
            @click="activateInlineCitationItem(item, activeCitePopover.turnId, activeCitePopover.documentId)"
          >
            <span class="inline-cite-popover-num" :class="{ 'is-web': item.kind === 'web' }">
              {{ item.displayLabel }}
            </span>
            <span class="inline-cite-popover-body">
              <span class="inline-cite-popover-meta">
                <template v-if="item.kind === 'point'">
                  <strong>{{ item.point.chapter || '正文' }}</strong>
                  <span class="inline-cite-popover-tag">{{ CLAIM_TYPE_LABELS[item.point.claim_type] }}</span>
                </template>
                <template v-else>
                  <strong>{{ item.source.source_label || item.source.domain }}</strong>
                  <span class="inline-cite-popover-tag is-web">{{ item.source.tier_label || '外部考据' }}</span>
                </template>
              </span>
              <span class="inline-cite-popover-quote">
                {{ item.kind === 'point' ? `「${item.point.quote}」` : item.source.title }}
              </span>
            </span>
          </button>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.rs-subtabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-rail);
  flex-shrink: 0;
}

.rs-subtab-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 28px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--ink-secondary);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}

.rs-subtab-btn:hover {
  background: var(--bg-hover);
  color: var(--ink);
}

.rs-subtab-btn[aria-selected="true"] {
  background: var(--bg-surface);
  color: var(--accent);
  border-color: var(--border-strong);
  box-shadow: var(--shadow-xs);
}

.rs-subtab-btn svg {
  width: 13px;
  height: 13px;
}

.rs-subtab-count {
  font-size: 10.5px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
}

.rs-maps-pane {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.rs-maps-canvas-host {
  flex: 1 1 auto;
  min-height: 0;
  padding: 8px 10px 10px;
  display: flex;
  flex-direction: column;
}

.rs-maps-empty {
  flex: 1 1 auto;
  padding: 28px 18px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  gap: 10px;
  color: var(--ink-secondary);
}

.rs-maps-empty-icon {
  width: 28px;
  height: 28px;
  color: var(--accent);
  opacity: 0.85;
}

.rs-maps-empty strong {
  font-size: 14px;
  color: var(--ink);
}

.rs-maps-empty p {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink-muted);
}

.chat-diagrams-strip {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 8px 0 4px;
}
.chat-flow-stream {
  gap: 18px;
  padding: 14px 14px 18px;
}

.chat-turn {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chat-user-row {
  display: flex;
  justify-content: flex-end;
}

.chat-user-bubble {
  max-width: 88%;
  padding: 9px 13px;
  border-radius: 14px 14px 4px 14px;
  background: var(--bg-rail);
  border: 1px solid var(--border);
  color: var(--ink-primary);
  font-size: 13.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.chat-assistant-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.turn-process-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  align-self: flex-start;
  padding: 3px 8px 3px 6px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--ink-muted);
  font-size: 12px;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.turn-process-toggle:hover,
.turn-process-toggle.is-live {
  background: var(--bg-rail);
  color: var(--ink-secondary);
}

.turn-process-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.turn-process-sub {
  opacity: 0.78;
}

.turn-process-chevron {
  width: 13px;
  height: 13px;
  opacity: 0.75;
}

.turn-process-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 9px 11px;
  border-left: 2px solid var(--border);
  margin-left: 6px;
  background: color-mix(in srgb, var(--bg-rail) 55%, transparent);
  border-radius: 0 var(--radius-md) var(--radius-md) 0;
}

.turn-process-panel.is-live {
  border-left-color: var(--accent);
}

.wiki-precompile-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  margin: 6px 10px 0;
  border-radius: var(--radius-sm);
  border: 1px solid color-mix(in srgb, var(--accent) 20%, var(--border));
  background: color-mix(in srgb, var(--accent) 5%, var(--bg-surface));
  color: var(--ink-secondary);
  font-size: 11.5px;
  line-height: 1.4;
  flex-shrink: 0;
}

.wiki-precompile-text {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wiki-precompile-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.wiki-precompile-btn {
  height: 22px;
  padding: 0 8px;
  font-size: 11px;
}

.rs-notice-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 6px 10px;
  margin: 6px 10px 0;
  border-radius: var(--radius-sm);
  font-size: 11.5px;
  line-height: 1.45;
  flex-shrink: 0;
}

.rs-notice-bar.is-success {
  background: color-mix(in srgb, var(--success, #2d7a46) 10%, var(--bg-surface));
  border: 1px solid color-mix(in srgb, var(--success, #2d7a46) 28%, var(--border));
  color: var(--success, #236538);
}

.rs-notice-bar.is-danger {
  background: color-mix(in srgb, var(--danger, #c43b3b) 10%, var(--bg-surface));
  border: 1px solid color-mix(in srgb, var(--danger, #c43b3b) 28%, var(--border));
  color: var(--danger, #b42c2c);
}

.rs-notice-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rs-notice-close {
  width: 20px;
  height: 20px;
  flex-shrink: 0;
  color: inherit;
  opacity: 0.72;
}

.rs-notice-close:hover {
  opacity: 1;
}

.rs-notice-close svg {
  width: 12px;
  height: 12px;
}

.composer-footer-stack {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
}

.composer-engine-bar {
  flex-wrap: wrap;
  gap: 5px;
}

.composer-bottom-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  padding-top: 6px;
  border-top: 1px solid color-mix(in srgb, var(--border) 65%, transparent);
}

.inline-cite-ref {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  vertical-align: 0.36em;
  min-width: 15px;
  height: 15px;
  padding: 0 3.5px;
  margin: 0 1px 0 2px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: color-mix(in srgb, var(--accent) 9%, transparent);
  color: color-mix(in srgb, var(--accent) 88%, var(--ink));
  font-family: var(--font-ui);
  font-size: 10px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  user-select: none;
  -webkit-user-select: none;
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.inline-cite-ref::after {
  content: attr(data-cite-label);
}

.inline-cite-ref.is-cluster {
  padding: 0 5px;
  border-radius: 4px;
  border-color: color-mix(in srgb, var(--accent) 18%, transparent);
  background: color-mix(in srgb, var(--accent) 8%, var(--bg-surface));
  letter-spacing: 0.01em;
}

.inline-cite-ref:hover,
.inline-cite-ref.is-open {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}

.inline-cite-ref.is-web {
  border-style: dashed;
  border-color: color-mix(in srgb, var(--accent) 30%, transparent);
}

.chat-cite-id {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  min-width: 18px;
  height: 18px;
  margin-top: 1px;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 10%, var(--bg-surface));
  color: var(--accent);
  font-family: var(--font-ui);
  font-size: 10.5px;
  font-weight: 600;
}

.chat-cite-id.is-web {
  margin-top: 0;
  margin-right: 4px;
  border: 1px dashed color-mix(in srgb, var(--accent) 30%, transparent);
}

.chat-cite-more-btn {
  align-self: flex-start;
  padding: 2px 6px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--accent);
  font-size: 11.5px;
  cursor: pointer;
}

.chat-cite-more-btn:hover {
  background: var(--accent-soft);
}

.research-agenda {
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
}
.research-agenda strong { margin-right: 6px; color: var(--accent); }
.research-agenda ol { margin: 5px 0 0; padding-left: 1.5em; }
.research-agenda li + li { margin-top: 4px; }

.turn-process-steps {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 220px;
  overflow-y: auto;
}

.turn-process-subblock {
  padding-top: 6px;
  border-top: 1px dashed var(--border);
}

.chat-assistant-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chat-answer-text {
  margin: 0;
  font-size: 14px;
  line-height: 1.72;
  color: var(--ink-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

.chat-sections {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chat-section {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.chat-section-heading {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink-primary);
}

.chat-cite-strip {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 2px;
}

.chat-cite-chip {
  display: inline-flex;
  align-items: flex-start;
  gap: 6px;
  width: 100%;
  padding: 6px 9px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: color-mix(in srgb, var(--bg-rail) 65%, transparent);
  color: var(--ink-secondary);
  font-size: 12px;
  line-height: 1.48;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.chat-cite-chip:hover {
  border-color: var(--accent);
  background: var(--bg-surface);
  color: var(--ink-primary);
}

.chat-cite-chip svg {
  width: 13px;
  height: 13px;
  margin-top: 2px;
  flex-shrink: 0;
  color: var(--accent);
}

.chat-cite-text {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.fact-check-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8px;
  flex-shrink: 0;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--ink-secondary);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease, color 0.15s ease;
}

.fact-check-toggle:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--ink-primary);
}

.fact-check-toggle.is-active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 13%, var(--bg-surface));
  color: var(--accent);
}

.fact-check-toggle:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.fact-check-toggle svg {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
}

.chat-web-strip {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 2px;
}

.chat-web-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.chat-web-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 5px 9px;
  border-radius: var(--radius-sm);
  border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border));
  background: color-mix(in srgb, var(--accent) 5%, var(--bg-surface));
  color: var(--ink-secondary);
  font-size: 11.5px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.chat-web-chip:hover {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 10%, var(--bg-surface));
  color: var(--ink-primary);
}

.chat-web-chip svg {
  width: 12.5px;
  height: 12.5px;
  flex-shrink: 0;
  color: var(--accent);
}

.chat-web-chip-main {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.chat-web-tier {
  flex-shrink: 0;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 12%, transparent);
  color: var(--accent);
  font-size: 10px;
  font-weight: 600;
}

.chat-web-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-web-snapshot {
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-rail);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
}

.chat-web-snapshot-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.chat-web-open-btn {
  margin-left: auto;
  height: 22px;
  padding: 0 6px;
  font-size: 11px;
  color: var(--accent);
}

.chat-web-note {
  margin: 0;
  color: var(--ink-primary);
  line-height: 1.5;
}

.chat-web-quote {
  margin: 0;
  padding: 5px 8px;
  border-left: 2px solid var(--accent);
  background: var(--bg-surface);
  color: var(--ink-secondary);
  font-size: 11.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.chat-followups {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 2px;
}

.chat-followup-chip {
  padding: 4px 9px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--ink-secondary);
  font-size: 11.5px;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}

.chat-followup-chip:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.chat-tail-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  margin-top: -2px;
  opacity: 0.35;
  transition: opacity 0.15s ease;
}

.chat-turn.is-latest .chat-tail-actions,
.chat-turn:hover .chat-tail-actions {
  opacity: 1;
}

.clarify-options-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}

.clarify-option-btn {
  width: 100%;
  height: auto !important;
  min-height: 28px;
  padding: 6px 10px !important;
  font-size: 12px;
  line-height: 1.45;
  white-space: normal !important;
  text-align: left !important;
  justify-content: flex-start !important;
  word-break: break-word;
}

.clarify-custom-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
}

.clarify-custom-input {
  flex: 1 1 0;
  min-width: 0;
  height: 29px;
  padding: 0 9px;
  font-size: 12px;
}

.draw-intent-banner {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 9px 11px;
  margin-bottom: 6px;
  border-radius: 10px;
  background: var(--accent-soft);
  border: 1px solid var(--accent-border);
}

.draw-intent-text {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink);
  font-weight: 500;
}

.draw-intent-text svg {
  width: 14px;
  height: 14px;
  color: var(--accent);
  flex-shrink: 0;
  margin-top: 2px;
}

.draw-intent-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
</style>

<style>
.inline-cite-popover {
  position: fixed;
  z-index: 1200;
  display: flex;
  flex-direction: column;
  max-height: min(320px, calc(100vh - 28px));
  border-radius: var(--radius-md, 12px);
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  color: var(--ink);
  box-shadow: var(--shadow-md);
  overflow: hidden;
}

.inline-cite-popover.is-top {
  transform: translateY(-100%);
}

.inline-cite-popover-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-rail);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-secondary);
}

.inline-cite-popover-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--ink-muted);
  cursor: pointer;
}

.inline-cite-popover-close:hover {
  background: var(--bg-hover);
  color: var(--ink);
}

.inline-cite-popover-close svg {
  width: 13px;
  height: 13px;
}

.inline-cite-popover-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
  overflow-y: auto;
}

.inline-cite-popover-item {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  width: 100%;
  padding: 6px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm, 8px);
  background: transparent;
  color: var(--ink);
  text-align: left;
  cursor: pointer;
  transition: background 0.14s ease, border-color 0.14s ease;
}

.inline-cite-popover-item:hover {
  background: var(--bg-hover);
  border-color: var(--accent-border);
}

.inline-cite-popover-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  min-width: 18px;
  height: 18px;
  margin-top: 1px;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 12%, var(--bg-surface));
  color: var(--accent);
  font-size: 10.5px;
  font-weight: 600;
}

.inline-cite-popover-num.is-web {
  border: 1px dashed color-mix(in srgb, var(--accent) 32%, transparent);
}

.inline-cite-popover-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}

.inline-cite-popover-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--ink-secondary);
}

.inline-cite-popover-meta strong {
  font-weight: 600;
  color: var(--ink);
}

.inline-cite-popover-tag {
  padding: 0 5px;
  border-radius: 4px;
  background: var(--bg-subtle);
  color: var(--ink-muted);
  font-size: 10px;
  line-height: 1.5;
}

.inline-cite-popover-quote {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 12px;
  line-height: 1.48;
  color: var(--ink-secondary);
}
</style>
