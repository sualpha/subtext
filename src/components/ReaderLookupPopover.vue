<script setup lang="ts">
import {
  ArrowUpRight, BookMarked, BookOpen, ChevronDown, ChevronRight, CornerDownRight, ExternalLink,
  Globe, Highlighter, Loader2, MessageSquarePlus, RefreshCw, ShieldAlert, Sparkles, X,
} from '@lucide/vue'
import { listen, type UnlistenFn } from '../utils/transport'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { openExternalUrl } from '../integrations'
import { errorMessage, type QuotedRange } from '../library'
import {
  cancelContextualLookup, getQuickLookupState, lookupLocalTerm,
  startContextualLookup,
  type BookEntityQuickCard, type ContextualLookupResult, type CustomLexiconEntry,
  type EncyclopediaCard, type LexiconResult, type LocalQuoteMatch,
  type QuickLookupState, type ReferenceLink, type ReferenceTargetCandidate,
} from '../quickLookup'

export interface PopoverAnchorBox {
  top: number
  bottom: number
  left: number
  right: number
  containerWidth: number
  containerHeight: number
}

export type LookupTabMode = 'dict' | 'wiki' | 'ai'

export type LookupPopoverTarget =
  | { kind: 'reference'; link: ReferenceLink; anchor: PopoverAnchorBox }
  | {
    kind: 'selection'
    selection: QuotedRange
    chapterIndex: number
    initialTab: LookupTabMode
    contextBefore: string
    contextAfter: string
    anchor: PopoverAnchorBox
  }

const props = defineProps<{
  documentId: string
  target: LookupPopoverTarget
}>()

const emit = defineEmits<{
  close: []
  jumpReference: [link: ReferenceLink]
  saveAnnotation: [payload: { selection: QuotedRange; draftBody: string }]
  deepResearch: [payload: { selection: QuotedRange; prompt: string }]
  openWorldEntity: [entityId: string]
  jumpBookQuote: [match: LocalQuoteMatch]
  openEngines: []
  usageChanged: []
}>()

const popoverEl = ref<HTMLElement | null>(null)
const activeTab = ref<LookupTabMode>('dict')
const showCharFallback = ref(false)

const localLoading = ref(false)
const lexicon = ref<LexiconResult | null>(null)
const customEntry = ref<CustomLexiconEntry | null>(null)
const isQuoteMode = ref(false)
const bookEntities = ref<BookEntityQuickCard[]>([])
const localQuoteMatches = ref<LocalQuoteMatch[]>([])
const activeRefCandidateIndex = ref(0)

const encyclopediaCards = ref<EncyclopediaCard[]>([])
const encyclopediaLoading = ref(false)
const encyclopediaError = ref('')
const encyclopediaQueried = ref(false)

const aiSummary = ref('')
const aiStreaming = ref(false)
const aiError = ref('')
const aiModelLabel = ref('')

const lookupState = ref<QuickLookupState | null>(null)
const pendingConfirmKind = ref<'encyclopedia' | 'ai' | null>(null)
interface LookupFinished {
  job_id: number
  document_id?: string
  state: 'finished' | 'cancelled' | 'failed'
  data?: ContextualLookupResult
  error?: string
}

const activeJobId = ref<number | null>(null)
const actionError = ref('')

let unlistenStream: UnlistenFn | null = null
let unlistenFinished: UnlistenFn | null = null
let loadSeq = 0
let startingLookup = false
let earlyResults: LookupFinished[] = []

const popoverStyle = computed(() => {
  const { anchor } = props.target
  const width = Math.min(404, Math.max(280, anchor.containerWidth - 24))
  const centerX = (anchor.left + anchor.right) / 2
  const left = Math.max(12, Math.min(centerX - width / 2, anchor.containerWidth - width - 12))
  const preferAbove = anchor.top >= 250
  if (preferAbove) {
    const bottom = Math.max(12, anchor.containerHeight - anchor.top + 10)
    return {
      width: `${width}px`,
      left: `${Math.round(left)}px`,
      bottom: `${Math.round(bottom)}px`,
    }
  }
  const top = Math.min(Math.max(12, anchor.bottom + 10), Math.max(12, anchor.containerHeight - 160))
  return {
    width: `${width}px`,
    left: `${Math.round(left)}px`,
    top: `${Math.round(top)}px`,
  }
})

const isSingleCharQuery = computed(() => {
  const q = lexicon.value?.normalized || lexicon.value?.query || ''
  return Array.from(q).length === 1
})

const hasWholeWordResult = computed(() => {
  const lex = lexicon.value
  if (!lex || !lex.available) return false
  return Boolean(
    customEntry.value
    || lex.exact_idiom
    || lex.exact_word
    || lex.context_words.length
    || lex.segments.length,
  )
})

const referenceCandidates = computed<ReferenceTargetCandidate[]>(() => {
  if (props.target.kind !== 'reference') return []
  const link = props.target.link
  return [
    {
      target_start: link.target_start,
      target_end: link.target_end,
      target_label: link.target_label,
      preview_text: link.preview_text,
    },
    ...(link.alt_targets || []),
  ]
})

const activeRefCandidate = computed<ReferenceTargetCandidate | null>(() => {
  const list = referenceCandidates.value
  if (!list.length) return null
  return list[activeRefCandidateIndex.value % list.length] ?? list[0] ?? null
})

function cycleRefCandidate() {
  const len = referenceCandidates.value.length
  if (len <= 1) return
  activeRefCandidateIndex.value = (activeRefCandidateIndex.value + 1) % len
}

function jumpActiveReference() {
  if (props.target.kind !== 'reference') return
  const cand = activeRefCandidate.value
  if (!cand) {
    emit('jumpReference', props.target.link)
    return
  }
  emit('jumpReference', {
    ...props.target.link,
    target_start: cand.target_start,
    target_end: cand.target_end,
    target_label: cand.target_label,
    preview_text: cand.preview_text,
  })
}

const lexiconHintForAi = computed(() => {
  const parts: string[] = []
  if (customEntry.value) {
    parts.push(`个人词表「${customEntry.value.word}」：${customEntry.value.explanation}`)
  }
  const lex = lexicon.value
  if (lex && lex.available) {
    if (lex.exact_idiom) {
      parts.push(`${lex.exact_idiom.word}（${lex.exact_idiom.pinyin}）：${lex.exact_idiom.explanation}${lex.exact_idiom.derivation ? `；出处：${lex.exact_idiom.derivation}` : ''}`)
    } else if (lex.exact_word) {
      parts.push(`${lex.exact_word.word}：${lex.exact_word.explanation}`)
    } else if (lex.context_words.length) {
      parts.push(lex.context_words.map(s => `${s.word}：${s.explanation}`).join('；'))
    } else if (lex.segments.length) {
      parts.push(lex.segments.map(s => `${s.word}：${s.explanation}`).join('；'))
    }
  }
  return parts.join('；')
})

function resetSelectionState() {
  lexicon.value = null
  customEntry.value = null
  isQuoteMode.value = false
  bookEntities.value = []
  localQuoteMatches.value = []
  activeRefCandidateIndex.value = 0
  showCharFallback.value = false
  encyclopediaCards.value = []
  encyclopediaLoading.value = false
  encyclopediaError.value = ''
  encyclopediaQueried.value = false
  aiSummary.value = ''
  aiStreaming.value = false
  aiError.value = ''
  aiModelLabel.value = ''
  pendingConfirmKind.value = null
  actionError.value = ''
}

async function stopActiveJob() {
  const jid = activeJobId.value
  activeJobId.value = null
  encyclopediaLoading.value = false
  aiStreaming.value = false
  if (jid !== null) {
    await cancelContextualLookup(jid).catch(() => {})
  }
}

async function ensureStateLoaded(): Promise<QuickLookupState | null> {
  if (lookupState.value && lookupState.value.document_id === props.documentId) {
    return lookupState.value
  }
  try {
    const st = await getQuickLookupState(props.documentId)
    lookupState.value = st
    return st
  } catch (err) {
    actionError.value = errorMessage(err)
    return null
  }
}

function switchTab(next: LookupTabMode) {
  activeTab.value = next
  pendingConfirmKind.value = null
  actionError.value = ''
  if (next === 'wiki' && !encyclopediaCards.value.length && !encyclopediaLoading.value && !encyclopediaQueried.value) {
    void requestSingleChannel('encyclopedia', false)
  } else if (next === 'ai' && !aiSummary.value && !aiStreaming.value) {
    void requestSingleChannel('ai', false)
  }
}

async function loadTarget() {
  const seq = ++loadSeq
  await stopActiveJob()
  resetSelectionState()

  if (props.target.kind === 'reference') {
    return
  }

  const { selection, chapterIndex, initialTab, contextBefore, contextAfter } = props.target
  activeTab.value = initialTab
  localLoading.value = true
  try {
    const local = await lookupLocalTerm({
      documentId: props.documentId,
      term: selection.quote,
      startOffset: selection.start_offset,
      endOffset: selection.end_offset,
      currentChapterIndex: chapterIndex,
      contextBefore,
      contextAfter,
    })
    if (seq !== loadSeq) return
    lexicon.value = local.lexicon
    customEntry.value = local.custom_entry || null
    isQuoteMode.value = local.is_quote_mode
    bookEntities.value = local.book_entities || []
    localQuoteMatches.value = local.local_quote_matches || []
    if (local.cache) {
      encyclopediaCards.value = local.cache.encyclopedia || []
      if (encyclopediaCards.value.length) encyclopediaQueried.value = true
      aiSummary.value = local.cache.ai_summary || ''
      aiModelLabel.value = [local.cache.provider, local.cache.model].filter(Boolean).join(' · ')
    }
    localLoading.value = false

    if (initialTab === 'wiki' && !encyclopediaCards.value.length) {
      await requestSingleChannel('encyclopedia', false)
    } else if (initialTab === 'ai' && !aiSummary.value) {
      const state = await getQuickLookupState(props.documentId).catch(() => null)
      if (seq !== loadSeq) return
      lookupState.value = state
      await requestSingleChannel('ai', false)
    }
  } catch (err) {
    if (seq === loadSeq) {
      localLoading.value = false
      actionError.value = errorMessage(err)
    }
  }
}

async function requestSingleChannel(kind: 'encyclopedia' | 'ai', forceRefresh = false) {
  if (props.target.kind !== 'selection') return
  actionError.value = ''

  if (kind === 'encyclopedia') {
    // 用户显式点击「百科」按钮即代表本轮授权联网查询免 Key 公开百科，直接检索，不再二次弹窗打断
    await launchContextual({
      fetchEncyclopedia: true,
      runAiSummary: false,
      forceRefresh,
      confirmEncyclopedia: true,
      confirmAi: false,
    })
    return
  }

  const st = await ensureStateLoaded()
  if (!st) return

  // AI 语境分析完全独立于百科，按自身模型配置与端点授权校验
  if (!st.engine.ready) {
    aiError.value = st.engine.error || '请先在「AI 引擎」完成模型配置。'
    return
  }
  if (!st.settings.allow_ai_summary || st.needs_reconfirm) {
    pendingConfirmKind.value = 'ai'
    return
  }
  await launchContextual({
    fetchEncyclopedia: false,
    runAiSummary: true,
    forceRefresh,
    confirmEncyclopedia: false,
    confirmAi: false,
  })
}

async function confirmAndRun() {
  const kind = pendingConfirmKind.value
  if (!kind || props.target.kind !== 'selection') return
  pendingConfirmKind.value = null
  const wantEnc = kind === 'encyclopedia'
  const wantAi = kind === 'ai'
  if (lookupState.value) {
    lookupState.value = {
      ...lookupState.value,
      settings: {
        ...lookupState.value.settings,
        allow_encyclopedia: wantEnc ? true : lookupState.value.settings.allow_encyclopedia,
        allow_ai_summary: wantAi ? true : lookupState.value.settings.allow_ai_summary,
      },
      needs_reconfirm: wantAi ? false : lookupState.value.needs_reconfirm,
    }
  }
  await launchContextual({
    fetchEncyclopedia: wantEnc,
    runAiSummary: wantAi,
    forceRefresh: false,
    confirmEncyclopedia: wantEnc,
    confirmAi: wantAi,
  })
}

async function launchContextual(opts: {
  fetchEncyclopedia: boolean
  runAiSummary: boolean
  forceRefresh: boolean
  confirmEncyclopedia: boolean
  confirmAi: boolean
}) {
  if (props.target.kind !== 'selection' || startingLookup) return
  startingLookup = true
  earlyResults = []
  await stopActiveJob()
  actionError.value = ''
  if (opts.fetchEncyclopedia) {
    encyclopediaLoading.value = true
    encyclopediaError.value = ''
    encyclopediaQueried.value = true
  }
  if (opts.runAiSummary) {
    aiStreaming.value = true
    aiError.value = ''
    if (opts.forceRefresh) aiSummary.value = ''
  }

  try {
    const jobId = await startContextualLookup({
      documentId: props.documentId,
      startOffset: props.target.selection.start_offset,
      endOffset: props.target.selection.end_offset,
      fetchEncyclopedia: opts.fetchEncyclopedia,
      runAiSummary: opts.runAiSummary,
      forceRefresh: opts.forceRefresh,
      confirmEncyclopedia: opts.confirmEncyclopedia,
      confirmAi: opts.confirmAi,
      lexiconHint: lexiconHintForAi.value,
    })
    activeJobId.value = jobId
    const early = earlyResults.find(result => result.job_id === jobId)
    if (early) applyLookupResult(early)
  } catch (err) {
    encyclopediaLoading.value = false
    aiStreaming.value = false
    actionError.value = errorMessage(err)
  } finally {
    startingLookup = false
    earlyResults = []
  }
}

function handleSaveAnnotation() {
  if (props.target.kind !== 'selection') return
  const parts: string[] = []
  if (customEntry.value) {
    parts.push(`【个人词表】${customEntry.value.word}${customEntry.value.pinyin ? `（${customEntry.value.pinyin}）` : ''}：${customEntry.value.explanation}`)
  }
  const lex = lexicon.value
  if (lex?.available) {
    if (lex.exact_idiom) {
      parts.push(`【词典】${lex.exact_idiom.word}（${lex.exact_idiom.pinyin}）：${lex.exact_idiom.explanation}`)
      if (lex.exact_idiom.derivation) parts.push(`【出处】${lex.exact_idiom.derivation}`)
    } else if (lex.exact_word) {
      parts.push(`【词典】${lex.exact_word.word}${lex.pinyin ? `（${lex.pinyin}）` : ''}：${lex.exact_word.explanation}`)
    } else if (lex.context_words.length) {
      const top = lex.context_words[0]!
      parts.push(`【词典】${top.word}：${top.explanation}`)
    } else if (lex.segments.length) {
      parts.push(`【词典】${lex.segments.map(s => `${s.word}：${s.explanation}`).join('；')}`)
    } else if (isSingleCharQuery.value && lex.char_entries.length) {
      const first = lex.char_entries[0]!
      parts.push(`【字义】${first.ch}（${first.pinyin}）：${first.explanation.slice(0, 120)}`)
    }
  }
  if (encyclopediaCards.value.length) {
    const top = encyclopediaCards.value[0]!
    parts.push(`【${top.source_label}】${top.title}：${top.summary}`)
  }
  if (aiSummary.value) {
    parts.push(`【AI 语境分析】${aiSummary.value}`)
  }
  emit('saveAnnotation', {
    selection: props.target.selection,
    draftBody: parts.join('\n'),
  })
}

function handleDeepResearch() {
  if (props.target.kind !== 'selection') return
  const quote = props.target.selection.quote.trim()
  const prompt = isQuoteMode.value
    ? `请结合全书语境，分析此处引文“${quote.slice(0, 48)}”的出处、化用意图与在当前情节中的作用。`
    : `请结合全书脉络，深入解析此处“${quote}”的含义、用典背景以及在文本中的前后呼应。`
  emit('deepResearch', { selection: props.target.selection, prompt })
}

async function openCardUrl(url: string) {
  try {
    await openExternalUrl(url)
  } catch (err) {
    actionError.value = errorMessage(err)
  }
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.stopPropagation()
    emit('close')
  }
}

function handleOutsidePointerDown(e: PointerEvent) {
  const el = popoverEl.value
  if (!el) return
  if (el.contains(e.target as Node)) return
  const targetEl = e.target as HTMLElement | null
  if (targetEl?.closest('.selection-toolbar') || targetEl?.closest('.corpus-ref-link')) return
  emit('close')
}

function applyLookupResult(result: LookupFinished) {
  const { state, data, error } = result
  activeJobId.value = null
  encyclopediaLoading.value = false
  aiStreaming.value = false
  if (state === 'failed') {
    actionError.value = error || '伴读查询未完成。'
    return
  }
  if (state === 'finished' && data) {
    if (data.local_quote_matches?.length) localQuoteMatches.value = data.local_quote_matches
    if (data.encyclopedia) encyclopediaCards.value = data.encyclopedia
    if (data.encyclopedia_error) encyclopediaError.value = data.encyclopedia_error
    if (data.ai_summary) {
      aiSummary.value = data.ai_summary
      aiModelLabel.value = [data.provider, data.model].filter(Boolean).join(' · ')
      emit('usageChanged')
    }
    if (data.ai_error) aiError.value = data.ai_error
    if (data.needs_encyclopedia_confirm) pendingConfirmKind.value = 'encyclopedia'
    else if (data.needs_ai_confirm) pendingConfirmKind.value = 'ai'
    else {
      // 后台任务落盘完成后再刷新授权状态，避免在 Python 尚未写入时读回旧的未授权缓存
      void getQuickLookupState(props.documentId).then(st => { lookupState.value = st }).catch(() => {})
    }
  }
}

onMounted(async () => {
  window.addEventListener('keydown', handleKeydown)
  window.addEventListener('pointerdown', handleOutsidePointerDown, true)

  unlistenStream = await listen<{ job_id: number; progress: Record<string, unknown> }>(
    'quick-lookup-stream',
    event => {
      const { job_id, progress } = event.payload
      if (job_id !== activeJobId.value || !progress) return
      const phase = String(progress.phase || '')
      if (Array.isArray(progress.local_quote_matches)) {
        localQuoteMatches.value = progress.local_quote_matches as LocalQuoteMatch[]
      }
      if (phase === 'encyclopedia_done') {
        encyclopediaLoading.value = false
        encyclopediaCards.value = (progress.cards as EncyclopediaCard[]) || []
        encyclopediaError.value = String(progress.encyclopedia_error || '')
      } else if (phase === 'ai_streaming') {
        aiStreaming.value = true
        const partial = String(progress.ai_summary || '')
        if (partial) aiSummary.value = partial
      }
    },
  )

  unlistenFinished = await listen<LookupFinished>('quick-lookup-finished', ({ payload }) => {
    if (payload.document_id && payload.document_id !== props.documentId) return
    if (payload.job_id === activeJobId.value) applyLookupResult(payload)
    else if (startingLookup) earlyResults = [...earlyResults.slice(-3), payload]
  })

  void loadTarget()
})

watch(
  () => [
    props.documentId,
    props.target.kind,
    props.target.kind === 'reference'
      ? props.target.link.ref_id
      : `${props.target.selection.start_offset}:${props.target.selection.end_offset}:${props.target.initialTab}`,
  ],
  () => { void loadTarget() },
)

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('pointerdown', handleOutsidePointerDown, true)
  unlistenStream?.()
  unlistenFinished?.()
  void stopActiveJob()
})
</script>

<template>
  <section
    ref="popoverEl"
    class="lookup-popover"
    :style="popoverStyle"
    role="dialog"
    aria-modal="false"
    aria-label="原文伴读速览"
    data-non-corpus="true"
  >
    <!-- 形态 A：文内注释 / 章回互引预览 -->
    <template v-if="target.kind === 'reference'">
      <header class="lookup-popover-head">
        <div class="lookup-title-row">
          <span class="lookup-kind-pill" :class="target.link.ref_kind === 'footnote' ? 'is-note' : 'is-chapter'">
            {{ target.link.ref_kind === 'footnote' ? '原文注释' : '章回互引' }}
          </span>
          <strong class="lookup-ref-label">{{ activeRefCandidate?.target_label || target.link.target_label }}</strong>
        </div>
        <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭预览" @click="emit('close')">
          <X aria-hidden="true" />
        </button>
      </header>
      <div class="lookup-popover-body">
        <p class="lookup-ref-preview">{{ activeRefCandidate?.preview_text || target.link.preview_text }}</p>
      </div>
      <footer class="lookup-popover-foot">
        <button
          v-if="referenceCandidates.length > 1"
          class="btn btn-xs btn-secondary"
          type="button"
          title="同一角标在本章注释与全书尾注均有对应项，点击切换预览"
          @click="cycleRefCandidate"
        >
          <RefreshCw aria-hidden="true" />
          切换候选（{{ (activeRefCandidateIndex % referenceCandidates.length) + 1 }}/{{ referenceCandidates.length }}）
        </button>
        <span v-else class="muted" style="font-size: 11px;">跳转后可一键返回当前阅读位置</span>
        <button class="btn btn-sm btn-primary" type="button" @click="jumpActiveReference">
          <CornerDownRight aria-hidden="true" />跳至此处
        </button>
      </footer>
    </template>

    <!-- 形态 B：划词三页签气泡（词典 ｜ 百科 ｜ AI 语境 彻底独立） -->
    <template v-else>
      <header class="lookup-popover-head">
        <div class="lookup-title-wrap">
          <div class="lookup-title-row">
            <strong class="lookup-headword">
              {{ lexicon?.query || target.selection.quote.slice(0, 20) }}{{ target.selection.quote.length > 20 ? '…' : '' }}
            </strong>
            <span v-if="activeTab === 'dict' && lexicon?.pinyin && !isQuoteMode" class="lookup-pinyin">
              {{ lexicon.pinyin }}
            </span>
          </div>
          <span
            v-if="activeTab === 'dict' && lexicon && lexicon.normalized && lexicon.normalized !== lexicon.query && !isQuoteMode"
            class="lookup-variant-note"
          >
            简体对应：{{ lexicon.normalized }}
          </span>
        </div>

        <div class="lookup-head-actions">
          <div class="lookup-mode-tabs" role="tablist" aria-label="伴读模式">
            <button
              type="button"
              role="tab"
              class="lookup-mode-tab"
              :class="{ active: activeTab === 'dict' }"
              :aria-selected="activeTab === 'dict'"
              @click="switchTab('dict')"
            >
              词典
            </button>
            <button
              type="button"
              role="tab"
              class="lookup-mode-tab"
              :class="{ active: activeTab === 'wiki' }"
              :aria-selected="activeTab === 'wiki'"
              @click="switchTab('wiki')"
            >
              百科
            </button>
            <button
              type="button"
              role="tab"
              class="lookup-mode-tab"
              :class="{ active: activeTab === 'ai' }"
              :aria-selected="activeTab === 'ai'"
              @click="switchTab('ai')"
            >
              AI 语境
            </button>
          </div>
          <button
            class="btn btn-icon-sm btn-ghost"
            type="button"
            title="将当前内容存为个人批注"
            aria-label="存为批注"
            @click="handleSaveAnnotation"
          >
            <Highlighter aria-hidden="true" />
          </button>
          <button
            class="btn btn-icon-sm btn-ghost"
            type="button"
            title="带入右侧 AI 研究深度分析"
            aria-label="带入深研"
            @click="handleDeepResearch"
          >
            <MessageSquarePlus aria-hidden="true" />
          </button>
          <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭气泡" @click="emit('close')">
            <X aria-hidden="true" />
          </button>
        </div>
      </header>

      <div class="lookup-popover-body">
        <div v-if="localLoading" class="lookup-loading-row">
          <Loader2 class="spin-icon" aria-hidden="true" />正在查询…
        </div>

        <!-- ==================== 页签 1：纯离线中文词典（整词优先） ==================== -->
        <template v-else-if="activeTab === 'dict'">
          <section v-if="customEntry" class="lookup-section">
            <div class="lookup-section-head">
              <span class="lookup-badge is-custom"><BookMarked aria-hidden="true" />个人词表</span>
              <span v-if="customEntry.pinyin" class="lookup-pinyin-sm">{{ customEntry.pinyin }}</span>
              <span v-if="customEntry.source_name" class="muted" style="font-size: 10.5px;">{{ customEntry.source_name }}</span>
            </div>
            <div class="lookup-dict-card">
              <p class="lookup-dict-text">{{ customEntry.explanation }}</p>
            </div>
          </section>

          <template v-if="lexicon && lexicon.available">
            <section v-if="lexicon.exact_idiom" class="lookup-section">
              <div class="lookup-section-head">
                <span class="lookup-badge is-dict"><BookOpen aria-hidden="true" />成语释义</span>
              </div>
              <div class="lookup-dict-card">
                <p class="lookup-dict-text">{{ lexicon.exact_idiom.explanation }}</p>
                <p v-if="lexicon.exact_idiom.derivation" class="lookup-dict-meta">
                  <strong>出处：</strong>{{ lexicon.exact_idiom.derivation }}
                </p>
                <p v-if="lexicon.exact_idiom.example" class="lookup-dict-meta">
                  <strong>例句：</strong>{{ lexicon.exact_idiom.example }}
                </p>
              </div>
            </section>

            <section v-else-if="lexicon.exact_word" class="lookup-section">
              <div class="lookup-section-head">
                <span class="lookup-badge is-dict"><BookOpen aria-hidden="true" />整词释义</span>
              </div>
              <div class="lookup-dict-card">
                <p class="lookup-dict-text">{{ lexicon.exact_word.explanation }}</p>
              </div>
            </section>

            <section v-if="lexicon.context_words.length" class="lookup-section">
              <div class="lookup-section-head">
                <span class="lookup-badge is-dict"><BookOpen aria-hidden="true" />上下文整词</span>
                <span class="muted" style="font-size: 10.5px;">已按完整词语自动识别</span>
              </div>
              <div class="lookup-segment-list">
                <div v-for="cw in lexicon.context_words" :key="cw.word" class="lookup-segment-item">
                  <div class="lookup-segment-head">
                    <strong>{{ cw.word }}</strong>
                    <span v-if="cw.pinyin" class="lookup-pinyin-sm">{{ cw.pinyin }}</span>
                  </div>
                  <p class="lookup-dict-text">{{ cw.explanation }}</p>
                  <p v-if="cw.derivation" class="lookup-dict-meta"><strong>出处：</strong>{{ cw.derivation }}</p>
                </div>
              </div>
            </section>

            <section v-if="lexicon.segments.length" class="lookup-section">
              <div class="lookup-section-head">
                <span class="lookup-badge is-dict"><BookOpen aria-hidden="true" />词组整词释义</span>
              </div>
              <div class="lookup-segment-list">
                <div v-for="seg in lexicon.segments" :key="seg.word" class="lookup-segment-item">
                  <div class="lookup-segment-head">
                    <strong>{{ seg.word }}</strong>
                    <span v-if="seg.pinyin" class="lookup-pinyin-sm">{{ seg.pinyin }}</span>
                  </div>
                  <p class="lookup-dict-text">{{ seg.explanation }}</p>
                  <p v-if="seg.derivation" class="lookup-dict-meta"><strong>出处：</strong>{{ seg.derivation }}</p>
                </div>
              </div>
            </section>

            <section v-if="isSingleCharQuery && lexicon.char_entries.length" class="lookup-section">
              <div class="lookup-section-head">
                <span class="lookup-badge is-dict"><BookOpen aria-hidden="true" />汉字释义</span>
              </div>
              <div class="lookup-char-list">
                <div v-for="ch in lexicon.char_entries" :key="ch.ch" class="lookup-char-item">
                  <div class="lookup-char-head">
                    <strong class="lookup-char-glyph">{{ ch.ch }}</strong>
                    <span class="lookup-pinyin-sm">{{ ch.pinyin }}</span>
                    <span v-if="ch.radical" class="lookup-char-tag">部首 {{ ch.radical }}</span>
                    <span v-if="ch.strokes" class="lookup-char-tag">{{ ch.strokes }} 画</span>
                    <span v-if="ch.oldword" class="lookup-char-tag">繁 {{ ch.oldword }}</span>
                  </div>
                  <p class="lookup-dict-text">{{ ch.explanation }}</p>
                </div>
              </div>
            </section>

            <section v-if="!isSingleCharQuery && !hasWholeWordResult" class="lookup-section">
              <p class="lookup-empty-note">
                本机离线词典暂未收录「{{ lexicon.query }}」的整词释义。
              </p>
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                <button class="btn btn-xs btn-primary" type="button" @click="switchTab('wiki')">
                  <Globe aria-hidden="true" />查百科词条
                </button>
                <button class="btn btn-xs btn-soft" type="button" @click="switchTab('ai')">
                  <Sparkles aria-hidden="true" />AI 语境分析
                </button>
                <button
                  v-if="lexicon.char_entries.length"
                  class="btn btn-xs btn-ghost"
                  type="button"
                  @click="showCharFallback = !showCharFallback"
                >
                  <ChevronDown v-if="showCharFallback" aria-hidden="true" />
                  <ChevronRight v-else aria-hidden="true" />
                  {{ showCharFallback ? '收起逐字' : `逐字释义（${lexicon.char_entries.length}）` }}
                </button>
              </div>
              <div v-if="showCharFallback && lexicon.char_entries.length" class="lookup-char-list" style="margin-top: 6px;">
                <div v-for="ch in lexicon.char_entries" :key="ch.ch" class="lookup-char-item">
                  <div class="lookup-char-head">
                    <strong class="lookup-char-glyph">{{ ch.ch }}</strong>
                    <span class="lookup-pinyin-sm">{{ ch.pinyin }}</span>
                    <span v-if="ch.radical" class="lookup-char-tag">部首 {{ ch.radical }}</span>
                  </div>
                  <p class="lookup-dict-text">{{ ch.explanation }}</p>
                </div>
              </div>
            </section>
          </template>

          <section v-else-if="lexicon && !lexicon.available" class="lookup-section">
            <p class="muted" style="font-size: 12px; margin: 0;">
              本机离线词典尚未准备（运行 <code>npm run prepare:lexicon</code> 后可离线秒查生词注音）。
            </p>
          </section>
        </template>

        <!-- ==================== 页签 2：纯净权威百科（0 模型 Token） ==================== -->
        <template v-else-if="activeTab === 'wiki'">
          <section v-if="bookEntities.length" class="lookup-section">
            <div class="lookup-section-head">
              <span class="lookup-badge is-book"><BookMarked aria-hidden="true" />本书设定</span>
              <span class="muted" style="font-size: 10.5px;">按当前章节防剧透裁剪</span>
            </div>
            <div v-for="ent in bookEntities" :key="ent.entity_id" class="lookup-entity-card">
              <div class="lookup-entity-top">
                <strong>{{ ent.display_name }}</strong>
                <span class="lookup-entity-kind">{{ ent.kind_label }}</span>
                <button type="button" class="lookup-link-btn" @click="emit('openWorldEntity', ent.entity_id)">
                  主题导图<ArrowUpRight aria-hidden="true" />
                </button>
              </div>
              <p v-if="ent.summary" class="lookup-dict-text">{{ ent.summary }}</p>
            </div>
          </section>

          <section v-if="localQuoteMatches.length" class="lookup-section">
            <div class="lookup-section-head">
              <span class="lookup-badge is-book"><BookOpen aria-hidden="true" />本机书库命中原典</span>
            </div>
            <div v-for="m in localQuoteMatches" :key="`${m.document_id}-${m.start_offset}`" class="lookup-entity-card">
              <div class="lookup-entity-top">
                <strong>《{{ m.title }}》</strong>
                <button type="button" class="lookup-link-btn" @click="emit('jumpBookQuote', m)">
                  跳至该书原文<ArrowUpRight aria-hidden="true" />
                </button>
              </div>
              <p class="lookup-dict-text">{{ m.excerpt }}</p>
            </div>
          </section>

          <section v-if="pendingConfirmKind === 'encyclopedia'" class="lookup-confirm-box" role="region" aria-label="百科联网确认">
            <div class="lookup-confirm-title">
              <ShieldAlert aria-hidden="true" />
              <span>首次联网查询百科确认</span>
            </div>
            <p class="lookup-confirm-desc">
              仅将所选词条发往免 Key 公开百科源（百度百科 / 中文维基百科 / 维基文库 / CBDB），<strong>不调用大模型、不消耗 Token</strong>。
            </p>
            <div class="lookup-confirm-actions">
              <button class="btn btn-xs btn-ghost" type="button" @click="pendingConfirmKind = null">取消</button>
              <button class="btn btn-xs btn-primary" type="button" @click="confirmAndRun">确认并记住本书偏好</button>
            </div>
          </section>

          <section v-if="encyclopediaLoading || encyclopediaCards.length || encyclopediaError" class="lookup-section">
            <div class="lookup-section-head">
              <span class="lookup-badge is-wiki"><Globe aria-hidden="true" />权威百科 / 原典</span>
              <span class="muted" style="font-size: 10.5px;">非原著事实，仅供参考</span>
              <button
                v-if="!encyclopediaLoading && encyclopediaCards.length"
                type="button"
                class="lookup-link-btn"
                style="margin-left: auto;"
                title="重新联网检索百科"
                @click="requestSingleChannel('encyclopedia', true)"
              >
                <RefreshCw aria-hidden="true" />重查
              </button>
            </div>
            <div v-if="encyclopediaLoading" class="lookup-loading-row">
              <Loader2 class="spin-icon" aria-hidden="true" />正在检索百度百科、维基百科与古籍库…
            </div>
            <p v-if="encyclopediaError" class="lookup-warn-text">{{ encyclopediaError }}</p>
            <div v-for="card in encyclopediaCards" :key="card.url" class="lookup-wiki-card">
              <div class="lookup-wiki-top">
                <strong class="lookup-wiki-title">{{ card.title }}</strong>
                <span class="lookup-wiki-src">{{ card.source_label }}</span>
                <button
                  type="button"
                  class="lookup-link-btn"
                  title="在系统浏览器打开原词条"
                  @click="openCardUrl(card.url)"
                >
                  原链<ExternalLink aria-hidden="true" />
                </button>
              </div>
              <p class="lookup-dict-text">{{ card.summary }}</p>
            </div>
          </section>

          <p
            v-if="!encyclopediaLoading && !encyclopediaCards.length && !encyclopediaError && pendingConfirmKind !== 'encyclopedia' && !actionError"
            class="lookup-empty-note"
          >
            {{ encyclopediaQueried ? '百科源暂未命中精确词条，可切换「AI 语境」结合当前段落直接分析。' : '点击下方按钮查询免 Key 权威百科摘要。' }}
          </p>
          <p v-if="actionError" class="lookup-warn-text">{{ actionError }}</p>
        </template>

        <!-- ==================== 页签 3：独立 AI 语境分析（结合局部 ±150 字流式点拨） ==================== -->
        <template v-else>
          <section v-if="pendingConfirmKind === 'ai' && lookupState" class="lookup-confirm-box" role="region" aria-label="AI 语境分析确认">
            <div class="lookup-confirm-title">
              <ShieldAlert aria-hidden="true" />
              <span>{{ lookupState.needs_reconfirm ? '检测到新模型端点，请重新确认' : '首次使用「AI 语境分析」确认' }}</span>
            </div>
            <p class="lookup-confirm-desc">
              将把所选文本及前后 ±150 字局部正文发往
              <strong>{{ lookupState.engine.provider_label }}</strong>
              <template v-if="lookupState.engine.model">（{{ lookupState.engine.model }}）</template>
              生成 2–3 句语境点拨（Token 计入本书版本用量，结果本机缓存）。
            </p>
            <div class="lookup-confirm-actions">
              <button class="btn btn-xs btn-ghost" type="button" @click="pendingConfirmKind = null">取消</button>
              <button class="btn btn-xs btn-primary" type="button" @click="confirmAndRun">确认并记住本书偏好</button>
            </div>
          </section>

          <section v-if="aiStreaming || aiSummary || aiError" class="lookup-section">
            <div class="lookup-section-head">
              <span class="lookup-badge is-ai"><Sparkles aria-hidden="true" />AI 语境分析</span>
              <span v-if="aiModelLabel" class="muted mono" style="font-size: 10px;">{{ aiModelLabel }}</span>
              <button
                v-if="aiSummary && !aiStreaming"
                type="button"
                class="lookup-link-btn"
                style="margin-left: auto;"
                title="重新生成当前段落语境分析"
                @click="requestSingleChannel('ai', true)"
              >
                <RefreshCw aria-hidden="true" />重析
              </button>
            </div>
            <div v-if="aiStreaming && !aiSummary" class="lookup-loading-row">
              <Loader2 class="spin-icon" aria-hidden="true" />正在结合当前段落上下文流式分析…
            </div>
            <p v-if="aiSummary" class="lookup-ai-text">
              {{ aiSummary }}<span v-if="aiStreaming" class="lookup-cursor" aria-hidden="true" />
            </p>
            <div v-if="aiError" class="lookup-warn-row">
              <span class="lookup-warn-text">{{ aiError }}</span>
              <button
                v-if="lookupState && !lookupState.engine.ready"
                type="button"
                class="lookup-link-btn"
                @click="emit('openEngines')"
              >
                配置引擎
              </button>
            </div>
          </section>

          <p
            v-if="!aiStreaming && !aiSummary && !aiError && pendingConfirmKind !== 'ai' && !actionError"
            class="lookup-empty-note"
          >
            结合当前段落前后 ±150 字语境（及已查词典/百科信息），生成 2–3 句凝练点拨。
          </p>
          <p v-if="actionError" class="lookup-warn-text">{{ actionError }}</p>
        </template>
      </div>

      <footer class="lookup-popover-foot">
        <template v-if="activeTab === 'dict'">
          <span class="muted" style="font-size: 11px;">纯本机离线中文词典 · 零网络</span>
          <div class="lookup-foot-btns">
            <button class="btn btn-xs btn-ghost" type="button" @click="switchTab('wiki')">
              <Globe aria-hidden="true" />百科
            </button>
            <button class="btn btn-xs btn-soft" type="button" @click="switchTab('ai')">
              <Sparkles aria-hidden="true" />AI 语境
            </button>
          </div>
        </template>

        <template v-else-if="activeTab === 'wiki'">
          <div class="lookup-foot-btns">
            <button
              v-if="encyclopediaLoading"
              class="btn btn-xs btn-ghost"
              type="button"
              @click="stopActiveJob"
            >
              停止查询
            </button>
            <button
              v-else-if="!encyclopediaCards.length"
              class="btn btn-xs btn-primary"
              type="button"
              @click="requestSingleChannel('encyclopedia', true)"
            >
              <Globe aria-hidden="true" />查询百科
            </button>
            <span v-else class="muted" style="font-size: 11px;">免 Key 百科 · 零 Token</span>
          </div>
          <button class="btn btn-xs btn-soft" type="button" @click="switchTab('ai')">
            <Sparkles aria-hidden="true" />AI 语境分析
          </button>
        </template>

        <template v-else>
          <div class="lookup-foot-btns">
            <button
              v-if="aiStreaming"
              class="btn btn-xs btn-ghost"
              type="button"
              @click="stopActiveJob"
            >
              停止生成
            </button>
            <button
              v-else-if="!aiSummary"
              class="btn btn-xs btn-primary"
              type="button"
              @click="requestSingleChannel('ai', false)"
            >
              <Sparkles aria-hidden="true" />开始语境分析
            </button>
            <span v-else class="muted" style="font-size: 11px;">已缓存至本机快照</span>
          </div>
          <button class="btn btn-xs btn-ghost" type="button" @click="switchTab('wiki')">
            <Globe aria-hidden="true" />查百科
          </button>
        </template>
      </footer>
    </template>
  </section>
</template>
