<script setup lang="ts">
import {
  AlertTriangle, BookMarked, Bookmark as BookmarkIcon, Download,
  Highlighter, Layers, RefreshCw, RotateCcw, ShieldCheck, Trash2,
} from '@lucide/vue'
import { computed, onMounted, ref, watch } from 'vue'
import {
  ANNOTATION_COLORS, annotationColorMeta, chapterAt, errorMessage, exportReadingAnnotations, listBookmarks,
  removeReadingAnnotation, saveReadingAnnotation, setBookmark,
  type AnnotationColor, type Book, type Bookmark, type Catalog, type QuotedRange, type ReadingAnnotation,
} from '../library'
import {
  exportPassageStudy, getPassageStudy, listPassageStudies, setPassageStudyRemoved,
  type PassagePoint, type SavedStudy, type StudySummary,
} from '../passage'
import {
  activeLlmWikiCompile, cancelLlmWikiCompile, exportLlmWikiNotebook, exportWikiCard,
  generateWikiCard, getLlmWikiIndex, getLlmWikiPage, getWikiCard,
  listWikiCards, llmWikiCompileStatus, startLlmWikiCompile,
  type LlmWikiCompileProgress, type LlmWikiIndex, type LlmWikiPageDetail, type LlmWikiPageType,
  type WikiCardDetail, type WikiCardSummary,
} from '../wiki'
import PassagePoints from './PassagePoints.vue'
import StudyEvidence from './StudyEvidence.vue'

const props = defineProps<{
  book: Book
  catalog: Catalog | null
  annotations: ReadingAnnotation[]
  annotationsLoading: boolean
  annotationsError: string
  currentOffset: number
  initialStudyId?: string
  initialWikiTarget?: { id: number; slug?: string } | null
}>()

const emit = defineEmits<{
  cite: [point: PassagePoint, documentId: string]
  recheck: [studyId: string, documentId: string]
  jumpAnnotation: [annotation: QuotedRange]
  jumpBookmark: [bookmark: Bookmark]
  annotationsChanged: [annotations: ReadingAnnotation[]]
  reloadAnnotations: []
  studiesCountChanged: [count: number]
}>()

const isNovel = computed(() => (props.book.primary_genre || 'fiction_narrative') === 'fiction_narrative')
const tab = ref<'llm_wiki' | 'studies' | 'annotations' | 'bookmarks'>(
  (props.book.primary_genre || 'fiction_narrative') === 'fiction_narrative' ? 'studies' : 'llm_wiki',
)

// --- Compounding LLM-Wiki state (Harness v2.0 / FR-11 / INV-15) ---
const llmWikiIndex = ref<LlmWikiIndex | null>(null)
const activeLlmPage = ref<LlmWikiPageDetail | null>(null)
const llmWikiFilterType = ref<'all' | LlmWikiPageType>('all')
const llmWikiSearch = ref('')
const llmWikiError = ref('')
const llmWikiNotice = ref('')
const llmWikiCompiling = ref(false)
const llmWikiCompileJobId = ref<number>()
const llmWikiProgress = ref<LlmWikiCompileProgress | null>(null)
let llmWikiTimer: ReturnType<typeof setTimeout> | undefined

const filteredLlmPages = computed(() => {
  const pages = llmWikiIndex.value?.pages ?? []
  const q = llmWikiSearch.value.trim().toLowerCase()
  return pages.filter(p => {
    if (llmWikiFilterType.value !== 'all' && p.page_type !== llmWikiFilterType.value) return false
    if (q && !p.title.toLowerCase().includes(q) && !p.summary.toLowerCase().includes(q) && !p.slug.toLowerCase().includes(q)) {
      return false
    }
    return true
  })
})

async function loadLlmWiki() {
  llmWikiError.value = ''
  try {
    const idx = await getLlmWikiIndex(props.book.document_id)
    llmWikiIndex.value = idx
    if (!activeLlmPage.value && idx.pages.length) {
      await openLlmWikiPage(idx.pages[0]!.slug)
    }
    const active = await activeLlmWikiCompile(props.book.document_id)
    if (active) {
      llmWikiCompileJobId.value = active.job_id
      llmWikiCompiling.value = true
      llmWikiProgress.value = active.progress ?? null
      void pollLlmWikiCompile(active.job_id)
    }
  } catch (err) {
    llmWikiError.value = errorMessage(err)
  }
}

async function openLlmWikiPage(slug: string) {
  llmWikiError.value = ''
  llmWikiNotice.value = ''
  try {
    activeLlmPage.value = await getLlmWikiPage(props.book.document_id, slug)
  } catch (err) {
    llmWikiError.value = errorMessage(err)
  }
}

async function runLlmWikiCompile() {
  if (llmWikiCompiling.value) return
  llmWikiError.value = ''
  llmWikiNotice.value = ''
  llmWikiCompiling.value = true
  llmWikiProgress.value = { phase: 'starting', completed: 0, total: 0 }
  try {
    const jobId = await startLlmWikiCompile({ documentId: props.book.document_id, authorized: true })
    llmWikiCompileJobId.value = jobId
    void pollLlmWikiCompile(jobId)
  } catch (err) {
    llmWikiCompiling.value = false
    llmWikiError.value = errorMessage(err)
  }
}

async function pollLlmWikiCompile(jobId: number) {
  try {
    const st = await llmWikiCompileStatus(jobId)
    if (st.state === 'running' || st.state === 'cancelling') {
      llmWikiProgress.value = st.progress ?? null
      llmWikiTimer = setTimeout(() => { void pollLlmWikiCompile(jobId) }, 450)
      return
    }
    llmWikiCompiling.value = false
    llmWikiCompileJobId.value = undefined
    llmWikiProgress.value = null
    if (st.state === 'finished') {
      llmWikiNotice.value = `已完成 ${st.data.compiled_chapters} 个章回的 LLM-Wiki 骨架编译。`
      await loadLlmWiki()
    } else if (st.state === 'failed') {
      llmWikiError.value = st.error
    } else if (st.state === 'cancelled') {
      llmWikiNotice.value = '已取消编译，已完成的章节页面已保留。'
      await loadLlmWiki()
    }
  } catch (err) {
    llmWikiCompiling.value = false
    llmWikiCompileJobId.value = undefined
    llmWikiError.value = errorMessage(err)
  }
}

async function stopLlmWikiCompile() {
  if (llmWikiTimer !== undefined) clearTimeout(llmWikiTimer)
  if (llmWikiCompileJobId.value !== undefined) {
    await cancelLlmWikiCompile(llmWikiCompileJobId.value).catch(() => {})
  }
}

async function exportBookLlmWiki() {
  llmWikiError.value = ''
  try {
    const res = await exportLlmWikiNotebook(props.book.document_id)
    if (res) llmWikiNotice.value = `已导出整书 LLM-Wiki 复利笔记至 ${res.filename}`
  } catch (err) {
    llmWikiError.value = errorMessage(err)
  }
}

// --- Saved Snapshot Wiki Cards (merged cleanly into 本书 Wiki) ---
const wikiCards = ref<WikiCardSummary[]>([])
const activeWikiCard = ref<WikiCardDetail | null>(null)
const wikiBusy = ref(false)
const wikiError = ref('')
const wikiNotice = ref('')

const filteredWikiCards = computed(() => {
  const q = llmWikiSearch.value.trim().toLowerCase()
  return wikiCards.value.filter(c => !q || c.title.toLowerCase().includes(q))
})

const totalWikiCount = computed(() => (llmWikiIndex.value?.total_pages ?? 0) + wikiCards.value.length)

async function loadWikiCards() {
  wikiError.value = ''
  try {
    wikiCards.value = await listWikiCards(props.book.document_id)
  } catch (err) {
    wikiError.value = errorMessage(err)
  }
}

async function openWikiCard(cardId: string) {
  wikiError.value = ''
  wikiNotice.value = ''
  activeLlmPage.value = null
  try {
    activeWikiCard.value = await getWikiCard(props.book.document_id, cardId)
  } catch (err) {
    wikiError.value = errorMessage(err)
  }
}

async function refreshWikiCardVersion(kind: WikiCardSummary['card_kind'], subjectId: string) {
  if (wikiBusy.value) return
  wikiBusy.value = true
  wikiError.value = ''
  wikiNotice.value = ''
  try {
    activeWikiCard.value = await generateWikiCard(props.book.document_id, kind, subjectId)
    wikiNotice.value = `已生成新版本 v${activeWikiCard.value.version}，旧快照保留在版本历史中。`
    await loadWikiCards()
  } catch (err) {
    wikiError.value = errorMessage(err)
  } finally {
    wikiBusy.value = false
  }
}

async function exportActiveWikiCard() {
  if (!activeWikiCard.value) return
  try {
    const res = await exportWikiCard(props.book.document_id, activeWikiCard.value.card_id)
    if (res) wikiNotice.value = `已导出知识卡至 ${res.filename}`
  } catch (err) {
    wikiError.value = errorMessage(err)
  }
}

// --- Studies state ---
const studies = ref<StudySummary[]>([])
const selectedStudyId = ref<string | null>(null)
const studyDetail = ref<SavedStudy | null>(null)
const showRemoved = ref(false)
const studyFilter = ref('')
const studiesLoading = ref(false)
const studiesError = ref('')
const studyAction = ref<'export' | 'move' | null>(null)
const studyNotice = ref('')
const studyActionError = ref('')
const evidenceIndex = ref<number | null>(null)
const evidenceBusy = ref(false)
const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })

const filteredStudies = computed(() => {
  const kw = studyFilter.value.trim().toLocaleLowerCase()
  return studies.value.filter(item => item.question.toLocaleLowerCase().includes(kw))
})

async function loadStudies() {
  studiesLoading.value = true
  studiesError.value = ''
  try {
    const list = await listPassageStudies(props.book.document_id, showRemoved.value)
    studies.value = list
    if (!showRemoved.value) emit('studiesCountChanged', list.length)
  } catch (err) {
    studiesError.value = errorMessage(err)
  } finally {
    studiesLoading.value = false
  }
}

async function openStudy(studyId: string) {
  selectedStudyId.value = studyId
  evidenceIndex.value = null
  studyActionError.value = ''
  studyNotice.value = ''
  try {
    studyDetail.value = await getPassageStudy(props.book.document_id, studyId)
  } catch (err) {
    studyActionError.value = errorMessage(err)
  }
}

async function toggleRemoved() {
  const s = studyDetail.value
  if (!s || studyAction.value) return
  studyAction.value = 'move'
  studyActionError.value = ''
  studyNotice.value = ''
  try {
    const updated = await setPassageStudyRemoved(props.book.document_id, s.study_id, !s.removed_at)
    studyDetail.value = { ...s, removed_at: updated.removed_at }
    studyNotice.value = updated.removed_at ? '已移出收藏，可在「已移除」中恢复。' : '已恢复到收藏。'
    await loadStudies()
  } catch (err) {
    studyActionError.value = errorMessage(err)
  } finally {
    studyAction.value = null
  }
}

async function exportStudy() {
  const s = studyDetail.value
  if (!s || studyAction.value) return
  studyAction.value = 'export'
  studyActionError.value = ''
  studyNotice.value = ''
  try {
    const result = await exportPassageStudy(props.book.document_id, s.study_id)
    if (result) studyNotice.value = `已导出至 ${result.filename}`
  } catch (err) {
    studyActionError.value = errorMessage(err)
  } finally {
    studyAction.value = null
  }
}

// --- Annotations state ---
const annotationFilter = ref('')
const includeQuotes = ref(true)
const annotationBusy = ref(false)
const annotationError = ref('')
const annotationStatus = ref('')
const editingAnnotation = ref<QuotedRange | null>(null)
const editingBody = ref('')
const editingColor = ref<AnnotationColor>('jade')
const pendingRemoveAnnotation = ref<ReadingAnnotation | null>(null)

const filteredAnnotations = computed(() => {
  const kw = annotationFilter.value.trim().toLowerCase()
  return props.annotations.filter(
    item => !kw || item.body.toLowerCase().includes(kw) || item.quote?.toLowerCase().includes(kw),
  )
})

function startEditAnnotation(item: ReadingAnnotation) {
  if (item.quote === null) return
  editingAnnotation.value = { start_offset: item.start_offset, end_offset: item.end_offset, quote: item.quote }
  editingBody.value = item.body
  editingColor.value = item.color || 'jade'
  annotationError.value = ''
  annotationStatus.value = ''
}

async function saveEditedAnnotation() {
  if (!editingAnnotation.value || annotationBusy.value) return
  annotationBusy.value = true
  annotationError.value = ''
  try {
    const next = await saveReadingAnnotation(
      props.book.document_id,
      editingAnnotation.value,
      editingBody.value.trim(),
      editingColor.value,
    )
    emit('annotationsChanged', next)
    editingAnnotation.value = null
    annotationStatus.value = '批注已更新。'
  } catch (err) {
    annotationError.value = errorMessage(err)
  } finally {
    annotationBusy.value = false
  }
}

async function confirmRemoveAnnotation() {
  if (!pendingRemoveAnnotation.value || annotationBusy.value) return
  annotationBusy.value = true
  annotationError.value = ''
  try {
    const next = await removeReadingAnnotation(props.book.document_id, pendingRemoveAnnotation.value)
    emit('annotationsChanged', next)
    pendingRemoveAnnotation.value = null
    annotationStatus.value = '批注与高亮已移除。'
  } catch (err) {
    annotationError.value = errorMessage(err)
  } finally {
    annotationBusy.value = false
  }
}

async function exportAnnotations() {
  if (annotationBusy.value || !props.annotations.length) return
  annotationBusy.value = true
  annotationError.value = ''
  annotationStatus.value = ''
  try {
    const result = await exportReadingAnnotations(props.book.document_id, includeQuotes.value)
    if (result) annotationStatus.value = `已导出至 ${result.filename}`
  } catch (err) {
    annotationError.value = errorMessage(err)
  } finally {
    annotationBusy.value = false
  }
}

// --- Bookmarks state ---
const bookmarks = ref<Bookmark[]>([])
const bookmarksLoading = ref(false)
const bookmarksBusy = ref(false)
const bookmarksError = ref('')

async function loadBookmarks() {
  bookmarksLoading.value = true
  bookmarksError.value = ''
  try {
    bookmarks.value = await listBookmarks(props.book.document_id)
  } catch (err) {
    bookmarksError.value = errorMessage(err)
  } finally {
    bookmarksLoading.value = false
  }
}

async function changeBookmark(offset: number, present: boolean) {
  bookmarksBusy.value = true
  bookmarksError.value = ''
  try {
    await setBookmark(props.book.document_id, offset, present)
    bookmarks.value = await listBookmarks(props.book.document_id)
  } catch (err) {
    bookmarksError.value = errorMessage(err)
  } finally {
    bookmarksBusy.value = false
  }
}

watch(() => props.book.document_id, () => {
  selectedStudyId.value = null
  studyDetail.value = null
  evidenceIndex.value = null
  activeWikiCard.value = null
  activeLlmPage.value = null
  llmWikiIndex.value = null
  if (isNovel.value && tab.value === 'llm_wiki') {
    tab.value = 'studies'
  } else if (!isNovel.value && tab.value === 'studies') {
    tab.value = 'llm_wiki'
  }
  void loadStudies()
  void loadBookmarks()
  if (!isNovel.value) void loadLlmWiki()
  void loadWikiCards()
})

watch(() => props.initialStudyId, id => {
  if (id) {
    tab.value = 'studies'
    void openStudy(id)
  }
})

watch(() => props.initialWikiTarget, async target => {
  if (!target) return
  tab.value = 'llm_wiki'
  await loadLlmWiki()
  if (target.slug) await openLlmWikiPage(target.slug)
}, { immediate: true })

onMounted(() => {
  void loadStudies()
  void loadBookmarks()
  void loadLlmWiki()
  void loadWikiCards()
  if (props.initialStudyId) {
    tab.value = 'studies'
    void openStudy(props.initialStudyId)
  }
})
</script>

<template>
  <div class="page-scroll">
    <div class="page-container" style="max-width: 960px;">
      <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;">
        <div>
          <h1 class="serif" style="font-size: 24px; font-weight: 700;">我的研究资产</h1>
          <p class="field-help">{{ book.title }} · 当前快照（本地隔离存储，不自动写入正式知识）</p>
        </div>

        <div class="segmented" role="tablist" aria-label="研究资产分类">
          <button
            v-if="!isNovel || wikiCards.length > 0"
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="tab === 'llm_wiki'"
            @click="tab = 'llm_wiki'; if (!isNovel) void loadLlmWiki(); void loadWikiCards(); if (isNovel && wikiCards[0] && !activeWikiCard) void openWikiCard(wikiCards[0].card_id)"
          >
            <Layers aria-hidden="true" />{{ isNovel ? `知识卡（${wikiCards.length}）` : `本书 Wiki（${totalWikiCount}）` }}
          </button>
          <button type="button" class="segmented-btn" role="tab" :aria-selected="tab === 'studies'" @click="tab = 'studies'">
            <BookMarked aria-hidden="true" />收藏解读
          </button>
          <button type="button" class="segmented-btn" role="tab" :aria-selected="tab === 'annotations'" @click="tab = 'annotations'">
            <Highlighter aria-hidden="true" />批注（{{ annotations.length }}）
          </button>
          <button type="button" class="segmented-btn" role="tab" :aria-selected="tab === 'bookmarks'" @click="tab = 'bookmarks'">
            <BookmarkIcon aria-hidden="true" />书签（{{ bookmarks.length }}）
          </button>
        </div>
      </div>

      <!-- TAB 1: Saved Studies -->
      <section v-if="tab === 'studies'" class="research-hub-grid" aria-label="收藏的片段解读">
        <div class="hub-list-card">
          <div class="segmented" style="width: 100%;" role="group" aria-label="收藏状态筛选">
            <button
              type="button"
              class="segmented-btn"
              style="flex: 1; justify-content: center;"
              :aria-pressed="!showRemoved"
              @click="showRemoved = false; selectedStudyId = null; studyDetail = null; void loadStudies()"
            >
              已收藏
            </button>
            <button
              type="button"
              class="segmented-btn"
              style="flex: 1; justify-content: center;"
              :aria-pressed="showRemoved"
              @click="showRemoved = true; selectedStudyId = null; studyDetail = null; void loadStudies()"
            >
              已移除
            </button>
          </div>
          <input
            v-model="studyFilter"
            class="input"
            type="search"
            placeholder="按原问题筛选…"
            aria-label="按原问题筛选收藏"
          />

          <p v-if="studiesLoading" class="field-help" role="status">正在读取本地收藏…</p>
          <div v-else-if="studiesError" class="callout callout-danger">{{ studiesError }}</div>
          <p v-else-if="!filteredStudies.length" class="rail-empty" style="margin: 0;">
            {{ showRemoved ? '暂无已移除的收藏。' : '当前版本还没有收藏的片段解读。' }}
          </p>
          <div v-else style="display: flex; flex-direction: column; gap: 4px; max-height: 540px; overflow-y: auto;">
            <button
              v-for="entry in filteredStudies"
              :key="entry.study_id"
              type="button"
              class="hub-item-btn"
              :class="{ active: selectedStudyId === entry.study_id }"
              @click="openStudy(entry.study_id)"
            >
              <span class="hub-item-title">{{ entry.question }}</span>
              <span class="field-help">
                <span v-if="entry.recheck_of" class="badge badge-info" style="margin-right: 4px;">核查版</span>
                {{ entry.provider === 'codex' ? 'Codex' : 'WorkBuddy' }} · {{ dateFormatter.format(new Date(entry.removed_at ?? entry.saved_at)) }}
              </span>
            </button>
          </div>
        </div>

        <div class="hub-detail-card">
          <StudyEvidence
            v-if="studyDetail && evidenceIndex !== null"
            v-model:busy="evidenceBusy"
            :document-id="studyDetail.document_id"
            :study-id="studyDetail.study_id"
            :point-index="evidenceIndex"
            @back="evidenceIndex = null"
            @cite="emit('cite', $event, studyDetail.document_id)"
          />

          <template v-else-if="studyDetail">
            <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap;">
              <div>
                <span v-if="studyDetail.recheck_of" class="badge badge-info" style="margin-bottom: 6px;">独立核查版本</span>
                <h2 class="serif" style="font-size: 20px; font-weight: 700;">{{ studyDetail.question }}</h2>
                <p class="field-help" style="margin-top: 4px;">
                  {{ studyDetail.provider === 'codex' ? 'Codex' : 'WorkBuddy' }} · {{ studyDetail.model || '引擎默认模型' }}
                  <template v-if="studyDetail.effort"> · {{ studyDetail.effort }}</template>
                  · {{ dateFormatter.format(new Date(studyDetail.saved_at)) }}
                </p>
              </div>
              <div style="display: flex; flex-wrap: wrap; gap: 6px;">
                <button
                  class="btn btn-sm btn-soft"
                  type="button"
                  :disabled="studyAction !== null"
                  @click="emit('recheck', studyDetail.study_id, studyDetail.document_id)"
                >
                  <RefreshCw aria-hidden="true" />重新核查
                </button>
                <button class="btn btn-sm btn-secondary" type="button" :disabled="studyAction !== null" @click="exportStudy">
                  <Download aria-hidden="true" />{{ studyAction === 'export' ? '导出中…' : '导出 Markdown' }}
                </button>
                <button class="btn btn-sm btn-ghost" type="button" :disabled="studyAction !== null" @click="toggleRemoved">
                  <RotateCcw v-if="studyDetail.removed_at" aria-hidden="true" />
                  <Trash2 v-else aria-hidden="true" />
                  {{ studyDetail.removed_at ? '恢复收藏' : '移出' }}
                </button>
              </div>
            </div>

            <div v-if="studyActionError" class="callout callout-danger" role="alert">{{ studyActionError }}</div>
            <div v-if="studyNotice" class="callout callout-success" role="status">{{ studyNotice }}</div>

            <p v-if="!studyDetail.points.length" class="callout callout-warn">
              本次核查暂未找到有充分原文支持的观点。
            </p>
            <PassagePoints
              v-else
              :points="studyDetail.points"
              @cite="emit('cite', $event, studyDetail.document_id)"
            >
              <template #actions="{ index }">
                <div>
                  <button
                    class="btn btn-sm btn-secondary"
                    type="button"
                    :disabled="studyAction !== null"
                    @click="evidenceIndex = index"
                  >
                    <ShieldCheck aria-hidden="true" />证据详情与本地反馈
                  </button>
                </div>
              </template>
            </PassagePoints>

            <p v-if="studyDetail.omitted && studyDetail.points.length" class="field-help">
              部分候选观点在生成复核阶段因缺少可定位或充分支持的引文已被过滤。
            </p>

            <div v-if="studyDetail.recheck_of || studyDetail.rechecks.length" style="padding-top: 12px; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 8px;">
              <h3 style="font-size: 13px; font-weight: 600;">核查版本关联</h3>
              <div style="display: flex; flex-wrap: wrap; gap: 6px;">
                <button
                  v-if="studyDetail.recheck_of"
                  class="btn btn-sm btn-secondary"
                  type="button"
                  @click="openStudy(studyDetail.recheck_of)"
                >
                  查看原收藏版本
                </button>
                <button
                  v-for="ver in studyDetail.rechecks"
                  :key="ver.study_id"
                  class="btn btn-sm btn-secondary"
                  type="button"
                  @click="openStudy(ver.study_id)"
                >
                  核查 · {{ dateFormatter.format(new Date(ver.saved_at)) }}{{ ver.removed_at ? '（已移除）' : '' }}
                </button>
              </div>
            </div>
          </template>

          <div v-else class="rail-empty" style="padding: 48px 20px;">
            从左侧选择一条收藏解读，可查看逐字原文出处、记录本地反馈或发起重新核查。
          </div>
        </div>
      </section>

      <!-- TAB: Compounding LLM-Wiki (Harness v2.0 / FR-11 / INV-15) -->
      <section v-else-if="tab === 'llm_wiki'" class="research-hub-grid" aria-label="本书复利 LLM-Wiki">
        <div class="hub-list-card">
          <template v-if="!isNovel">
            <p class="field-help" style="margin: 0;">
              按当前快照隔离的双向互链知识网（概念、论证链、人物弧光、章回提要）。每次问答通过独立复核后自动沉淀回写，不替代原著正文（INV-15）。
            </p>
            <div style="display: flex; gap: 6px; flex-wrap: wrap;">
              <button
                v-if="llmWikiCompiling"
                class="btn btn-sm btn-danger"
                type="button"
                @click="stopLlmWikiCompile"
              >
                停止预编译（{{ llmWikiProgress?.completed ?? 0 }}/{{ llmWikiProgress?.total ?? 0 }}）
              </button>
              <button
                v-else
                class="btn btn-sm btn-primary"
                type="button"
                @click="runLlmWikiCompile"
              >
                <RefreshCw aria-hidden="true" />预编译全书骨架
              </button>
              <button
                v-if="(llmWikiIndex?.total_pages ?? 0) > 0"
                class="btn btn-sm btn-secondary"
                type="button"
                @click="exportBookLlmWiki"
              >
                <Download aria-hidden="true" />导出整书笔记
              </button>
            </div>
            <p v-if="llmWikiIndex" class="field-help" style="margin: 0;">
              共 {{ llmWikiIndex.total_pages }} 页 · 已编章回 {{ llmWikiIndex.compiled_chapters }}/{{ llmWikiIndex.total_chapters }} · 互链 {{ llmWikiIndex.link_count }} 条
            </p>
          </template>
          <p v-else class="field-help" style="margin: 0;">
            从「人物与关系」手动生成的个人人物知识卡（小说的动态人物关系已统一沉淀在「人物与关系」中）。
          </p>
          <input
            v-model="llmWikiSearch"
            class="input"
            type="search"
            :placeholder="isNovel ? '筛选已保存的人物卡或事件卡…' : '筛选概念、论证、人物或章回…'"
            aria-label="筛选知识卡页面"
          />
          <div v-if="!isNovel" style="display: flex; flex-wrap: wrap; gap: 4px;">
            <button
              v-for="opt in [
                { k: 'all', l: '全部' },
                { k: 'concept', l: '概念' },
                { k: 'argument_chain', l: '论证链' },
                { k: 'person_arc', l: '人物弧光' },
                { k: 'motif_thread', l: '母题' },
                { k: 'chapter_digest', l: '章回' },
              ]"
              :key="opt.k"
              type="button"
              class="btn btn-sm"
              :class="llmWikiFilterType === opt.k ? 'btn-soft' : 'btn-ghost'"
              style="height: 22px; padding: 0 7px; font-size: 11px;"
              @click="llmWikiFilterType = opt.k as any"
            >
              {{ opt.l }}
            </button>
          </div>
          <p v-if="(!isNovel && !filteredLlmPages.length && !filteredWikiCards.length) || (isNovel && !filteredWikiCards.length)" class="rail-empty" style="margin: 0;">
            {{ isNovel ? '暂无匹配的快照卡。' : '暂无匹配的 Wiki 词条。点击上方「预编译全书骨架」或在右侧提问（独立复核通过后将自动沉淀）。' }}
          </p>
          <div v-else style="display: flex; flex-direction: column; gap: 4px; max-height: 460px; overflow-y: auto;">
            <template v-if="!isNovel">
              <button
                v-for="pg in filteredLlmPages"
                :key="pg.page_id"
                type="button"
                class="hub-item-btn"
                :class="{ active: activeLlmPage?.slug === pg.slug && !activeWikiCard }"
                @click="activeWikiCard = null; openLlmWikiPage(pg.slug)"
              >
                <span class="hub-item-title serif">{{ pg.title }}</span>
                <span style="display: flex; align-items: center; gap: 4px; flex-wrap: wrap;">
                  <span class="badge badge-neutral">{{ pg.page_type_label }}</span>
                  <span
                    class="badge"
                    :class="pg.verification_tier === 'verified' ? 'badge-success' : pg.verification_tier === 'mixed' ? 'badge-info' : 'badge-warn'"
                  >
                    {{ pg.verification_tier === 'verified' ? '已复核' : pg.verification_tier === 'mixed' ? '混合' : '导航骨架' }}
                  </span>
                  <span class="field-help" style="margin: 0;">v{{ pg.version }} · {{ pg.anchor_count }}锚</span>
                </span>
              </button>
            </template>

            <template v-if="filteredWikiCards.length">
              <div class="field-help" style="margin: 8px 2px 2px; font-weight: 600;">
                已存快照卡（{{ filteredWikiCards.length }}）
              </div>
              <button
                v-for="card in filteredWikiCards"
                :key="card.card_id"
                type="button"
                class="hub-item-btn"
                :class="{ active: activeWikiCard?.card_id === card.card_id }"
                @click="openWikiCard(card.card_id)"
              >
                <span class="hub-item-title serif">{{ card.title }}</span>
                <span style="display: flex; align-items: center; gap: 5px; flex-wrap: wrap;">
                  <span class="badge badge-neutral">快照卡 v{{ card.version }}</span>
                  <span v-if="card.drift_status === 'needs_review'" class="badge badge-warn">依据已修订</span>
                  <span v-else-if="card.drift_status === 'source_missing'" class="badge badge-danger">快照失效</span>
                </span>
              </button>
            </template>
          </div>
        </div>

        <div class="hub-detail-card">
          <div v-if="llmWikiError || wikiError" class="callout callout-danger">{{ llmWikiError || wikiError }}</div>
          <div v-if="llmWikiNotice || wikiNotice" class="callout callout-success">{{ llmWikiNotice || wikiNotice }}</div>

          <template v-if="activeWikiCard">
            <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap;">
              <div>
                <h2 class="serif" style="font-size: 20px; font-weight: 700;">
                  {{ activeWikiCard.title }}（v{{ activeWikiCard.version }}）
                </h2>
                <p class="field-help">范围：{{ activeWikiCard.scope_label }} · 生成于 {{ dateFormatter.format(new Date(activeWikiCard.created_at)) }}</p>
              </div>
              <div style="display: flex; gap: 6px; flex-wrap: wrap;">
                <button
                  class="btn btn-sm btn-primary"
                  type="button"
                  :disabled="wikiBusy"
                  @click="refreshWikiCardVersion(activeWikiCard.card_kind, activeWikiCard.subject_id)"
                >
                  <RefreshCw aria-hidden="true" />刷新为新版本
                </button>
                <button class="btn btn-sm btn-secondary" type="button" @click="exportActiveWikiCard">
                  <Download aria-hidden="true" />导出 Markdown
                </button>
              </div>
            </div>

            <div v-if="activeWikiCard.drift_status === 'needs_review'" class="callout callout-warn">
              <AlertTriangle aria-hidden="true" />
              <div class="callout-body">
                <strong>底层知识依据已发生修订：</strong>{{ activeWikiCard.drift_reasons.join('；') }}。
                您可以点击上方「刷新为新版本」生成更新快照，旧版 v{{ activeWikiCard.version }} 仍会被完整保留。
              </div>
            </div>

            <p class="field-help">{{ activeWikiCard.content.notice }}</p>

            <div v-if="activeWikiCard.versions.length > 1" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span class="field-help">历史快照版本：</span>
              <button
                v-for="v in activeWikiCard.versions"
                :key="v.card_id"
                type="button"
                class="btn btn-sm"
                :class="v.card_id === activeWikiCard.card_id ? 'btn-soft' : 'btn-ghost'"
                @click="openWikiCard(v.card_id)"
              >
                v{{ v.version }}
              </button>
            </div>

            <div v-for="(sec, sIdx) in activeWikiCard.content.sections" :key="sIdx" class="field">
              <h3 style="font-size: 14px; font-weight: 650;">{{ sec.heading }}</h3>
              <p v-if="sec.summary" class="secondary">{{ sec.summary }}</p>
              <div v-if="sec.aliases?.length" style="display: flex; gap: 5px; flex-wrap: wrap;">
                <span v-for="al in sec.aliases" :key="al" class="badge badge-neutral">{{ al }}</span>
              </div>
              <div v-for="(en, eIdx) in sec.entries" :key="eIdx" class="point-card">
                <p class="point-interpretation">{{ en.content }}</p>
                <button
                  v-for="(lk, li) in en.evidence"
                  :key="li"
                  type="button"
                  class="quote-pill-btn"
                  :disabled="lk.quote === null"
                  @click="lk.quote && emit('cite', { start_offset: lk.start_offset, end_offset: lk.end_offset, quote: lk.quote, interpretation: en.content }, activeWikiCard.document_id)"
                >
                  <BookMarked aria-hidden="true" />
                  <span>{{ lk.quote ? `「${lk.quote}」` : '原快照引文不可用' }}</span>
                </button>
              </div>
            </div>
          </template>

          <template v-else-if="activeLlmPage">
            <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap;">
              <div>
                <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px;">
                  <span class="badge badge-accent">{{ activeLlmPage.page_type_label }}</span>
                  <span
                    class="badge"
                    :class="activeLlmPage.verification_tier === 'verified' ? 'badge-success' : 'badge-warn'"
                  >
                    {{ activeLlmPage.verification_tier_label }}
                  </span>
                  <span class="badge badge-neutral mono">v{{ activeLlmPage.version }}</span>
                </div>
                <h2 class="serif" style="font-size: 20px; font-weight: 700;">{{ activeLlmPage.title }}</h2>
                <p class="field-help mono" style="margin-top: 2px;">{{ activeLlmPage.slug }}</p>
              </div>
            </div>

            <div
              v-if="activeLlmPage.outgoing_links.length || activeLlmPage.backlinks.length"
              style="display: flex; flex-wrap: wrap; gap: 6px; padding: 8px 10px; border-radius: var(--radius-md); background: var(--bg-rail);"
            >
              <span v-if="activeLlmPage.outgoing_links.length" class="field-help" style="margin: 0;">关联去链：</span>
              <button
                v-for="lnk in activeLlmPage.outgoing_links"
                :key="'out:' + lnk.to_slug"
                type="button"
                class="btn btn-sm btn-soft"
                style="height: 22px; font-size: 11px;"
                @click="openLlmWikiPage(lnk.to_slug)"
              >
                [[{{ lnk.relation_label || lnk.to_slug }}]]
              </button>
              <span v-if="activeLlmPage.backlinks.length" class="field-help" style="margin: 0 0 0 6px;">反向引用：</span>
              <button
                v-for="bl in activeLlmPage.backlinks"
                :key="'in:' + bl.from_slug"
                type="button"
                class="btn btn-sm btn-ghost"
                style="height: 22px; font-size: 11px;"
                @click="openLlmWikiPage(bl.from_slug)"
              >
                ← {{ bl.from_slug }}
              </button>
            </div>

            <div class="deliverable-section-body" style="white-space: pre-wrap; line-height: 1.75;">
              {{ activeLlmPage.markdown_body }}
            </div>

            <div v-if="activeLlmPage.anchors.length" class="field">
              <h3 style="font-size: 14px; font-weight: 650;">绑定原著锚点（实时快照核验 · {{ activeLlmPage.anchors.length }} 条）</h3>
              <div style="display: flex; flex-direction: column; gap: 8px;">
                <div v-for="(anc, aIdx) in activeLlmPage.anchors" :key="aIdx" class="point-card">
                  <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px;">
                    <span class="badge badge-neutral">{{ anc.chapter || '正文' }} · [{{ anc.start_offset }}, {{ anc.end_offset }})</span>
                    <span
                      class="badge"
                      :class="anc.verified_against_snapshot ? 'badge-success' : 'badge-danger'"
                    >
                      {{ anc.verified_against_snapshot ? '原文哈希校验通过' : '快照不匹配' }}
                    </span>
                  </div>
                  <p v-if="anc.proposition" class="point-interpretation">{{ anc.proposition }}</p>
                  <button
                    v-if="anc.verified_against_snapshot && anc.quote"
                    type="button"
                    class="quote-pill-btn"
                    @click="emit('cite', {
                      interpretation: anc.proposition || activeLlmPage.title,
                      start_offset: anc.start_offset,
                      end_offset: anc.end_offset,
                      quote_hash: anc.quote_hash,
                      quote: anc.quote,
                    }, book.document_id)"
                  >
                    <BookMarked aria-hidden="true" />
                    <span>「{{ anc.quote }}」</span>
                  </button>
                </div>
              </div>
            </div>

            <div v-if="activeLlmPage.revisions.length" class="field" style="padding-top: 8px; border-top: 1px solid var(--border);">
              <h3 style="font-size: 13px; font-weight: 600;">修订演化记录</h3>
              <div v-for="rev in activeLlmPage.revisions" :key="rev.version" class="field-help" style="margin: 2px 0;">
                v{{ rev.version }} · {{ rev.change_note }} · {{ dateFormatter.format(new Date(rev.created_at)) }}
              </div>
            </div>
          </template>

          <div v-else class="rail-empty" style="padding: 48px 20px;">
            从左侧选择词条，或点击「预编译全书骨架」建立本书的概念词典、论证链与人物脉络。
          </div>
        </div>
      </section>

      <!-- TAB 2: Annotations -->
      <section v-else-if="tab === 'annotations'" class="hub-detail-card" aria-label="原文高亮与批注">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
            <button class="btn btn-sm btn-secondary" type="button" :disabled="annotationBusy || !annotations.length" @click="exportAnnotations">
              <Download aria-hidden="true" />{{ annotationBusy ? '导出中…' : '导出全部批注为 Markdown' }}
            </button>
            <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer;">
              <input v-model="includeQuotes" type="checkbox" class="toggle-input" style="margin: 0;" :disabled="annotationBusy" />
              包含原文引文
            </label>
          </div>
          <input
            v-model="annotationFilter"
            class="input"
            style="width: min(260px, 100%);"
            type="search"
            placeholder="搜索批注或引文…"
            aria-label="搜索批注或引文"
          />
        </div>

        <div v-if="annotationsError" class="callout callout-danger">
          <div class="callout-body">{{ annotationsError }}</div>
          <button class="btn btn-sm btn-secondary" type="button" @click="emit('reloadAnnotations')">重试</button>
        </div>
        <div v-if="annotationError" class="callout callout-danger" role="alert">{{ annotationError }}</div>
        <div v-if="annotationStatus" class="callout callout-success" role="status">{{ annotationStatus }}</div>

        <form v-if="editingAnnotation" class="form-grid" style="padding: 14px; border-radius: var(--radius-md); background: var(--bg-rail);" @submit.prevent="saveEditedAnnotation">
          <blockquote class="source-blockquote" :data-ann-color="editingColor">{{ editingAnnotation.quote }}</blockquote>
          <div class="ann-color-picker-row" role="radiogroup" aria-label="选择语义高亮颜色">
            <button
              v-for="opt in ANNOTATION_COLORS"
              :key="opt.value"
              type="button"
              role="radio"
              class="ann-color-chip"
              :class="{ active: editingColor === opt.value }"
              :data-ann-color="opt.value"
              :aria-checked="editingColor === opt.value"
              :disabled="annotationBusy"
              @click="editingColor = opt.value"
            >
              <span class="ann-color-dot" :data-ann-color="opt.value" />
              <span>{{ opt.shortLabel }}</span>
            </button>
          </div>
          <textarea v-model="editingBody" class="textarea" rows="3" maxlength="4000" placeholder="留空仅保留高亮" />
          <div class="dialog-actions">
            <button class="btn btn-sm btn-ghost" type="button" @click="editingAnnotation = null">取消</button>
            <button class="btn btn-sm btn-primary" type="submit" :disabled="annotationBusy">保存修改</button>
          </div>
        </form>

        <div v-if="pendingRemoveAnnotation" class="callout callout-warn">
          <div class="callout-body">确认移除所选批注及其原文高亮？</div>
          <div class="callout-actions">
            <button class="btn btn-sm btn-ghost" type="button" @click="pendingRemoveAnnotation = null">取消</button>
            <button class="btn btn-sm btn-danger" type="button" :disabled="annotationBusy" @click="confirmRemoveAnnotation">确认移除</button>
          </div>
        </div>

        <p v-if="annotationsLoading" class="field-help" role="status">正在读取批注…</p>
        <p v-else-if="!filteredAnnotations.length" class="rail-empty">
          {{ annotations.length ? '没有匹配的批注。' : '在「原文精读」中划选任意正文，即可添加高亮与个人批注。' }}
        </p>
        <div v-else style="display: flex; flex-direction: column; gap: 10px;">
          <div v-for="item in filteredAnnotations" :key="`${item.start_offset}-${item.end_offset}`" class="point-card">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
              <span class="ann-tag-badge" :data-ann-color="item.color || 'jade'">
                <span class="ann-color-dot" :data-ann-color="item.color || 'jade'" />
                {{ annotationColorMeta(item.color).shortLabel }}
              </span>
              <span class="badge badge-neutral">{{ chapterAt(catalog, item.start_offset)?.title || '正文' }}</span>
              <span class="mono muted" style="font-size: 11px;">[{{ item.start_offset }}, {{ item.end_offset }})</span>
            </div>
            <p class="point-interpretation" style="white-space: pre-wrap;">{{ item.body || '仅保存原文高亮' }}</p>
            <button
              v-if="item.quote !== null"
              type="button"
              class="quote-pill-btn"
              @click="emit('jumpAnnotation', { start_offset: item.start_offset, end_offset: item.end_offset, quote: item.quote })"
            >
              <BookMarked aria-hidden="true" />
              <span>「{{ item.quote.length > 120 ? item.quote.slice(0, 120) + '…' : item.quote }}」</span>
            </button>
            <span v-else class="field-help">原文暂无法在当前快照中校验。</span>
            <div style="display: flex; gap: 6px; justify-content: flex-end;">
              <button v-if="item.quote !== null" class="btn btn-sm btn-ghost" type="button" @click="startEditAnnotation(item)">编辑</button>
              <button class="btn btn-sm btn-ghost" type="button" @click="pendingRemoveAnnotation = item">移除</button>
            </div>
          </div>
        </div>
      </section>

      <!-- TAB 3: Bookmarks -->
      <section v-else class="hub-detail-card" aria-label="阅读书签">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px;">
          <span class="field-help">书签绑定原文快照的 Unicode 码点坐标，点击可临时跳转并保留续读位置。</span>
          <button
            class="btn btn-sm btn-primary"
            type="button"
            :disabled="bookmarksLoading || bookmarksBusy || bookmarks.some(b => b.start_offset === currentOffset)"
            @click="changeBookmark(currentOffset, true)"
          >
            <BookmarkIcon aria-hidden="true" />
            {{ bookmarks.some(b => b.start_offset === currentOffset) ? '当前阅读位置已加书签' : '收藏当前阅读位置' }}
          </button>
        </div>

        <div v-if="bookmarksError" class="callout callout-danger">{{ bookmarksError }}</div>
        <p v-if="bookmarksLoading" class="field-help">正在读取书签…</p>
        <p v-else-if="!bookmarks.length" class="rail-empty">当前版本还没有书签。</p>
        <div v-else style="display: flex; flex-direction: column; gap: 8px;">
          <div v-for="bm in bookmarks" :key="bm.start_offset" class="point-card" style="flex-direction: row; align-items: center; justify-content: space-between;">
            <button type="button" style="flex: 1; text-align: left; display: flex; flex-direction: column; gap: 4px;" @click="emit('jumpBookmark', bm)">
              <span class="serif" style="font-size: 14.5px; color: var(--ink);">{{ bm.quote.trim() || '空行' }}</span>
              <span class="field-help">
                {{ chapterAt(catalog, bm.start_offset)?.title || '正文' }} · 码点 {{ bm.start_offset }} · {{ new Date(bm.created_at).toLocaleDateString('zh-CN') }}
              </span>
            </button>
            <button class="btn btn-sm btn-ghost" type="button" :disabled="bookmarksBusy" @click="changeBookmark(bm.start_offset, false)">
              <Trash2 aria-hidden="true" />移除
            </button>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
