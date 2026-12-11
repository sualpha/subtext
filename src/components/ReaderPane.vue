<script setup lang="ts">
import {
  Bookmark as BookmarkIcon, BookOpen, ChevronDown, ChevronLeft, ChevronRight, CornerUpLeft,
  Globe, Highlighter, Image as ImageIcon, ListTree, Loader2, Maximize2, MessageSquarePlus, Minimize2,
  MoreHorizontal, SkipBack, SkipForward, Sparkles, Type, X,
} from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import {
  type ChapterGuideState, // 读取绑定当前正文页的缓存和设置。
  type GuideWatchAnchor, type PartialChapterGuide,
} from '../chapterGuide'
import { mediaDisplayTitle, type EpubMediaItem } from '../epubMedia'
import {
  ANNOTATION_COLORS, chapterAt, documentMeta, formatCharCount, saveReadingAnnotation,
  type AnnotationColor, type Book, type Bookmark, type Catalog, type Chapter, type Match, type Page, type QuotedRange, type ReadingAnnotation, type TextRange,
} from '../library'
import { MAX_PASSAGE_SELECTION } from '../passage'
import {
  MAX_QUICK_LOOKUP_SELECTION,
  type LocalQuoteMatch, type ReferenceLink,
} from '../quickLookup'
import { readingModes, type ReadingModeValue, type ReadingPreferences } from '../readingPreferences'
import ChapterGuideCard from './ChapterGuideCard.vue'
import ReaderAnnotationPopover from './ReaderAnnotationPopover.vue'
import ReaderLookupPopover, {
  type LookupPopoverTarget, type LookupTabMode, type PopoverAnchorBox,
} from './ReaderLookupPopover.vue'

const props = defineProps<{
  book: Book | null
  page: Page | null
  catalog: Catalog | null
  mobile?: boolean
  mobileFocused?: boolean
  selectedMatch: Match | null
  annotations: ReadingAnnotation[]
  bookmarks?: Bookmark[]
  bookmarkBusy?: boolean
  bookmarkToast?: string
  readingSettingsOpen?: boolean
  pageReferences: ReferenceLink[]
  pageMedia?: EpubMediaItem[]
  totalMediaCount?: number
  mediaBlobUrls?: Record<string, string>
  mediaLoadingIds?: Record<string, boolean>
  showReturnBanner: boolean
  loading: boolean
  error: string
  progressError: string
  preferences: ReadingPreferences
  guideState: ChapterGuideState | null
  guideLoading: boolean // 当前页是否正在生成导览。
  guidePartial: PartialChapterGuide | null // 当前页的流式预览。
  guideError: string // 当前阅读页的设置、读取或生成错误。
}>()

const emit = defineEmits<{
  turnPage: [offset: number, resumeAt?: number]
  jumpChapter: [offset: number]
  jumpToOffset: [offset: number]
  updateReadingMode: [mode: ReadingModeValue]
  returnToReading: []
  dismissReturnBanner: []
  openBookmarks: []
  toggleQuickBookmark: [offset: number]
  openAnnotations: [selection: QuotedRange | null]
  annotationsChanged: [annotations: ReadingAnnotation[]]
  openReadingSettings: []
  readingScroll: []
  analyzeSelection: [range: TextRange]
  attachToResearch: [selection: QuotedRange]
  toggleGuideEnabled: []
  regenerateGuide: [] // 重试始终针对卡片所在的当前正文页。
  toggleGuideCollapsed: [collapsed: boolean]
  locateGuideQuote: [anchor: GuideWatchAnchor]
  reconfirmGuideEndpoint: []
  activeChapterChange: [chapterIndex: number | null] // 在目录条目之外时清除当前导读目标。
  jumpReference: [link: ReferenceLink]
  saveLookupAnnotation: [payload: { selection: QuotedRange; draftBody: string }]
  deepResearchLookup: [payload: { selection: QuotedRange; prompt: string }]
  openWorldEntity: [entityId: string]
  jumpBookQuote: [match: LocalQuoteMatch]
  openEngines: []
  openFastModelConfig: []
  lookupUsageChanged: []
  openMediaLightbox: [payload: { mediaId?: string; gallery?: boolean }]
  requestMediaLoad: [mediaIds: string[]]
  subbarHover: [hovering: boolean]
  toggleMobileFocus: []
}>()

const readerMainWrap = ref<HTMLElement | null>(null)
const scrollRegion = ref<HTMLElement | null>(null)
const prose = ref<HTMLElement | null>(null)
const pagedCanvasHost = ref<HTMLElement | null>(null)
const pagedViewport = ref<HTMLElement | null>(null)
const pagedTrack = ref<HTMLElement | null>(null)
const pagedEndSentinel = ref<HTMLElement | null>(null)
const guideCardRef = ref<{ collapse: () => void } | null>(null)
const selectionRange = shallowRef<QuotedRange | null>(null)
const selectionAnchor = shallowRef<PopoverAnchorBox | null>(null)
const popoverTarget = shallowRef<LookupPopoverTarget | null>(null)
const annotationPopoverTarget = shallowRef<{
  selection: QuotedRange
  existing: ReadingAnnotation | null
  anchor: PopoverAnchorBox
  initialColor?: AnnotationColor
} | null>(null)
const quickHighlightBusy = ref(false)
const showMoreActions = ref(false)
const isPointerSelecting = ref(false)
const subbarDimmed = ref(false)
let lastScrollTop = 0
let popoverScrollOrigin = 0
const showToc = ref(false)
const tocToggle = ref<HTMLButtonElement | null>(null)
const tocPanel = ref<HTMLElement | null>(null)
const mobileTocOpen = computed(() => props.mobile && showToc.value && Boolean(props.catalog?.chapters.length))
const scrollVisibleOffset = ref<number | null>(null)
const isScrubbing = ref(false)
const scrubOffset = ref(0)
const swipeHint = ref<{ dir: 'prev' | 'next'; label: string; progress: number; blocked: boolean } | null>(null)
let controlledScrollTop: number | undefined
let swipeAccumX = 0
let swipeLocked = false
let swipeCooldownUntil = 0
let swipeResetTimer: number | undefined
let swipeUnlockTimer: number | undefined
let swipeHintClearTimer: number | undefined

const readerTypographyStyle = computed(() => ({
  '--reader-font-size': `${props.preferences.font_size_px}px`,
  '--reader-line-height': String(props.preferences.line_height),
  '--reader-para-gap': `${props.preferences.paragraph_spacing}em`,
  '--reader-letter-spacing': `${props.preferences.letter_spacing}em`,
}))

const PAGE_SEGMENT_SIZE = 6000
const currentSegment = computed(() => (props.page ? Math.floor(props.page.start_offset / PAGE_SEGMENT_SIZE) + 1 : 1))
const totalSegments = computed(() => (props.book && props.book.char_count > 0
  ? Math.max(1, Math.ceil(props.book.char_count / PAGE_SEGMENT_SIZE))
  : 1))

// ---------- Koodo 风格仿真分页引擎（单页 / 双页，纯前端 CSS 多栏，零侵入后端坐标与 AI 导览） ----------
const isPaged = computed(() => props.preferences.reading_mode === 'paged-single' || props.preferences.reading_mode === 'paged-double')
const requestedColumns = computed(() => (props.preferences.reading_mode === 'paged-double' ? 2 : 1))
const pagedHostWidth = ref(0)
const pagedHostHeight = ref(0)
const currentSpread = ref(0)
const totalPagedColumns = ref(1)
const totalPagedSpreads = ref(1)
const pagedAnimate = ref(false)
const smoothedCharsPerPage = ref(0)
let pagedResizeObserver: ResizeObserver | null = null
let pagedMeasureRaf: number | undefined
let pendingPagedRestoreOffset: number | null = null
let pagedWheelAccum = 0
let pagedWheelCooldownUntil = 0
let pagedWheelResetTimer: number | undefined

const pagedGeometry = computed(() => {
  const hostW = pagedHostWidth.value
  const hostH = pagedHostHeight.value
  const sideReserve = hostW >= 680 ? 84 : 24
  const availW = Math.max(260, Math.floor((hostW || 760) - sideReserve))
  const availH = Math.max(220, Math.floor((hostH || 540) - 8))
  const effectiveColumns: 1 | 2 = requestedColumns.value === 2 && availW >= 720 ? 2 : 1
  const widthPref = props.preferences.page_width || 'standard'
  let colGap = 48
  let colWidth = 620
  let frameWidth = 620
  if (effectiveColumns === 2) {
    const maxSpreadW = widthPref === 'narrow' ? 980 : widthPref === 'wide' ? 1320 : 1140
    colGap = availW >= 960 ? 64 : 48
    const targetW = Math.min(maxSpreadW, availW)
    colWidth = Math.max(260, Math.floor((targetW - colGap) / 2))
    frameWidth = colWidth * 2 + colGap
  } else {
    const maxSingleW = widthPref === 'narrow' ? 620 : widthPref === 'wide' ? 860 : 720
    colGap = 48
    colWidth = Math.max(260, Math.floor(Math.min(maxSingleW, availW)))
    frameWidth = colWidth
  }
  const colStride = colWidth + colGap
  const spreadStride = colStride * effectiveColumns
  return {
    effectiveColumns,
    colWidth,
    colGap,
    frameWidth,
    frameHeight: availH,
    colStride,
    spreadStride,
  }
})

const pagedViewportStyle = computed(() => {
  const g = pagedGeometry.value
  return {
    width: `${g.frameWidth}px`,
    height: `${g.frameHeight}px`,
    '--paged-height': `${g.frameHeight}px`,
    '--paged-col-width': `${g.colWidth}px`,
    '--paged-col-gap': `${g.colGap}px`,
  }
})

const pagedTrackStyle = computed(() => {
  const g = pagedGeometry.value
  return {
    width: `${g.frameWidth}px`,
    height: `${g.frameHeight}px`,
    columnCount: String(g.effectiveColumns),
    columnWidth: 'auto',
    columnGap: `${g.colGap}px`,
    columnFill: 'auto' as const,
    transform: `translate3d(${-currentSpread.value * g.spreadStride}px, 0, 0)`,
  }
})

const effectiveCharsPerPage = computed(() => {
  if (smoothedCharsPerPage.value > 0) return smoothedCharsPerPage.value
  const pageChars = props.page ? Math.max(1, props.page.end_offset - props.page.start_offset) : 6000
  return Math.max(150, Math.round(pageChars / Math.max(1, totalPagedColumns.value)))
})

const estimatedTotalBookPages = computed(() => {
  const totalChars = props.book?.char_count ?? 0
  if (totalChars <= 0) return 1
  return Math.max(totalPagedColumns.value, Math.ceil(totalChars / effectiveCharsPerPage.value))
})

const pagedLeftPageNumber = computed(() => {
  if (!props.page) return 1
  const g = pagedGeometry.value
  const base = Math.floor(props.page.start_offset / effectiveCharsPerPage.value)
  const raw = base + currentSpread.value * g.effectiveColumns + 1
  if (props.page.next_offset === null && currentSpread.value >= totalPagedSpreads.value - 1) {
    const hasRight = g.effectiveColumns === 2 && currentSpread.value * 2 + 1 < totalPagedColumns.value
    return Math.max(1, hasRight ? estimatedTotalBookPages.value - 1 : estimatedTotalBookPages.value)
  }
  return Math.max(1, Math.min(estimatedTotalBookPages.value, raw))
})

const pagedRightPageNumber = computed<number | null>(() => {
  const g = pagedGeometry.value
  if (g.effectiveColumns < 2) return null
  if (currentSpread.value * 2 + 1 >= totalPagedColumns.value) return null
  if (props.page?.next_offset === null && currentSpread.value >= totalPagedSpreads.value - 1) {
    return estimatedTotalBookPages.value
  }
  return Math.min(estimatedTotalBookPages.value, pagedLeftPageNumber.value + 1)
})

const pagedPageRangeLabel = computed(() => {
  const left = pagedLeftPageNumber.value
  const right = pagedRightPageNumber.value
  if (right !== null && right > left) return `${left}–${right}`
  return String(left)
})

const canTurnPrevVisual = computed(() => {
  if (!props.page) return false
  return currentSpread.value > 0 || props.page.previous_offset !== null
})

const canTurnNextVisual = computed(() => {
  if (!props.page) return false
  return currentSpread.value + 1 < totalPagedSpreads.value || props.page.next_offset !== null
})

function resetViewportNativeScroll() {
  if (!isPaged.value || !pagedViewport.value) return
  if (pagedViewport.value.scrollLeft !== 0) pagedViewport.value.scrollLeft = 0
  if (pagedViewport.value.scrollTop !== 0) pagedViewport.value.scrollTop = 0
}

function measurePagedColumns(): { columns: number; spreads: number } {
  if (!isPaged.value || !pagedTrack.value) return { columns: 1, spreads: 1 }
  const g = pagedGeometry.value
  if (g.colStride <= 0) return { columns: 1, spreads: 1 }
  const track = pagedTrack.value
  const trackRect = track.getBoundingClientRect()
  let cols = 1
  if (pagedEndSentinel.value) {
    const sRect = pagedEndSentinel.value.getBoundingClientRect()
    if (Number.isFinite(sRect.left) && (sRect.height > 0 || sRect.left >= trackRect.left - 1)) {
      const relLeft = sRect.left - trackRect.left
      cols = Math.max(1, Math.floor((relLeft + 2) / g.colStride) + 1)
    }
  } else if (track.scrollWidth > g.frameWidth + 4) {
    cols = Math.max(1, Math.round((track.scrollWidth + g.colGap) / g.colStride))
  }
  const spreads = Math.max(1, Math.ceil(cols / g.effectiveColumns))
  totalPagedColumns.value = cols
  totalPagedSpreads.value = spreads
  const pageChars = props.page ? props.page.end_offset - props.page.start_offset : 0
  if (pageChars >= 3000 && cols >= 1) {
    smoothedCharsPerPage.value = Math.max(120, Math.round(pageChars / cols))
  } else if (smoothedCharsPerPage.value <= 0 && pageChars > 0) {
    smoothedCharsPerPage.value = Math.max(120, Math.round(pageChars / Math.max(1, cols)))
  }
  return { columns: cols, spreads }
}

function setPagedSpread(target: number, animate = true, knownOffset?: number) {
  const prevSpread = currentSpread.value
  const clamped = Math.max(0, Math.min(Math.max(0, totalPagedSpreads.value - 1), target))
  pagedAnimate.value = animate
  currentSpread.value = clamped
  resetViewportNativeScroll()
  if (clamped !== prevSpread || animate) {
    guideCardRef.value?.collapse()
  }
  if (knownOffset !== undefined) {
    scrollVisibleOffset.value = knownOffset
  } else if (props.page) {
    scrollVisibleOffset.value = visibleOffset() ?? props.page.start_offset
  }
}

function turnVisualPage(dir: 'prev' | 'next') {
  if (props.loading || !props.page || !isPaged.value) return
  clearSelectionAndPopover()
  guideCardRef.value?.collapse()
  measurePagedColumns()
  if (dir === 'next') {
    if (currentSpread.value + 1 < totalPagedSpreads.value) {
      setPagedSpread(currentSpread.value + 1, true)
      emit('readingScroll')
    } else if (props.page.next_offset !== null) {
      emit('turnPage', props.page.next_offset)
    }
  } else {
    if (currentSpread.value > 0) {
      setPagedSpread(currentSpread.value - 1, true)
      emit('readingScroll')
    } else if (props.page.previous_offset !== null) {
      // 跨段向前翻页时精准落到前一段紧邻当前起点的最后一屏，避免跳回前段第一页
      const targetBefore = Math.max(props.page.previous_offset, props.page.start_offset - 1)
      emit('turnPage', props.page.previous_offset, targetBefore)
    }
  }
}

function schedulePagedMeasure(preserveOffset?: number | null) {
  if (!isPaged.value) return
  if (preserveOffset !== undefined && preserveOffset !== null) {
    pendingPagedRestoreOffset = preserveOffset
  }
  if (pagedMeasureRaf !== undefined) window.cancelAnimationFrame(pagedMeasureRaf)
  pagedMeasureRaf = window.requestAnimationFrame(() => {
    pagedMeasureRaf = undefined
    if (!isPaged.value || !props.page) return
    const host = pagedCanvasHost.value
    if (host && host.clientWidth > 0 && host.clientHeight > 0) {
      pagedHostWidth.value = host.clientWidth
      pagedHostHeight.value = host.clientHeight
    }
    measurePagedColumns()
    const restore = pendingPagedRestoreOffset
    pendingPagedRestoreOffset = null
    if (restore !== null && restore >= props.page.start_offset && restore < props.page.end_offset) {
      scrollToOffset(restore)
    } else if (currentSpread.value >= totalPagedSpreads.value) {
      setPagedSpread(Math.max(0, totalPagedSpreads.value - 1), false)
    } else {
      scrollVisibleOffset.value = visibleOffset() ?? props.page.start_offset
    }
  })
}

function setupPagedObserver() {
  pagedResizeObserver?.disconnect()
  pagedResizeObserver = null
  if (!isPaged.value || typeof ResizeObserver === 'undefined') return
  const host = pagedCanvasHost.value
  if (!host) return
  pagedHostWidth.value = host.clientWidth
  pagedHostHeight.value = host.clientHeight
  pagedResizeObserver = new ResizeObserver(entries => {
    const entry = entries[0]
    if (!entry) return
    const w = Math.round(entry.contentRect.width)
    const h = Math.round(entry.contentRect.height)
    if (w <= 0 || h <= 0) return
    if (w === pagedHostWidth.value && h === pagedHostHeight.value) return
    const anchor = pendingPagedRestoreOffset ?? visibleOffset() ?? props.page?.start_offset ?? null
    pagedHostWidth.value = w
    pagedHostHeight.value = h
    schedulePagedMeasure(anchor)
  })
  pagedResizeObserver.observe(host)
}

const selectionLength = computed(() => {
  const sel = selectionRange.value
  return sel ? sel.end_offset - sel.start_offset : 0
})

const selectionTooLong = computed(() => selectionLength.value > MAX_PASSAGE_SELECTION)
const canQuickLookupSelection = computed(() => {
  const len = selectionLength.value
  return len >= 1 && len <= MAX_QUICK_LOOKUP_SELECTION
})

const selectionAnchorVisible = computed(() => {
  const anchor = selectionAnchor.value
  if (!anchor) return false
  return anchor.bottom >= 46 && anchor.top <= anchor.containerHeight - 8
})

const selectionToolbarStyle = computed(() => {
  const anchor = selectionAnchor.value
  if (!anchor) return {}
  const barWidth = canQuickLookupSelection.value ? 336 : 292
  const centerX = (anchor.left + anchor.right) / 2
  const left = Math.max(12, Math.min(centerX - barWidth / 2, anchor.containerWidth - barWidth - 12))
  const preferAbove = anchor.top >= 92
  if (preferAbove) {
    return {
      left: `${Math.round(left)}px`,
      top: `${Math.round(Math.max(48, Math.min(anchor.containerHeight - 48, anchor.top - 44)))}px`,
    }
  }
  return {
    left: `${Math.round(left)}px`,
    top: `${Math.round(Math.max(48, Math.min(anchor.containerHeight - 48, anchor.bottom + 10)))}px`,
  }
})

const readingOffset = computed(() => props.selectedMatch?.start_offset ?? scrollVisibleOffset.value ?? props.page?.start_offset ?? 0) // 目录和导读共用当前阅读码点。
const currentChapter = computed(() => chapterAt(props.catalog, readingOffset.value)) // 用阅读位置高亮对应目录条目。
const tocChapters = computed(() => props.catalog?.navigation ?? props.catalog?.chapters ?? []) // 显示 EPUB 原书目录的顺序与分组。

watch(() => props.page, () => { // 换书和换页时重算目录高亮位置。
  scrollVisibleOffset.value = null // 旧页滚动位置不带入新页。
})

const guideEnabled = computed(() => Boolean(props.guideState?.settings.enabled))
const guideDefaultCollapsed = computed(() => Boolean(props.guideState?.settings.default_collapsed))
const guideNeedsReconfirm = computed(() => Boolean(props.guideState?.needs_reconfirm))
const pageGuide = computed(() => { // 已缓存的导览只在完全相同的页范围显示。
  const guide = props.guideState?.guide // 一页只读取一张所选模式的卡。
  if (!guide || guide.document_id !== props.book?.document_id || guide.start_offset !== props.page?.start_offset
    || guide.end_offset !== props.page?.end_offset) return null // 旧页结果不在翻页后的卡片显示。
  return guide // 同页缓存可离线查看。
})
const showPageGuide = computed(() => Boolean(props.page?.text.trim() && (guideEnabled.value || pageGuide.value))) // 跳过无可读正文的空白页。

type TextPart = {
  start: number
  end: number
  text: string
  active: boolean
  annotation: ReadingAnnotation | null
  refLink: ReferenceLink | null
  mediaBefore: EpubMediaItem[]
  paraLeadBefore: boolean
}

const pageMediaByOffset = computed(() => {
  const map = new Map<number, EpubMediaItem[]>()
  const page = props.page
  const list = props.pageMedia ?? []
  if (!page || !list.length) return map
  for (const item of list) {
    const off = Math.max(page.start_offset, Math.min(page.end_offset, item.anchor_offset))
    const bucket = map.get(off)
    if (bucket) bucket.push(item)
    else map.set(off, [item])
  }
  return map
})

const trailingPageMedia = computed<EpubMediaItem[]>(() => {
  const page = props.page
  if (!page) return []
  return pageMediaByOffset.value.get(page.end_offset) ?? []
})

watch(() => props.pageMedia, list => {
  if (!list?.length) return
  const urls = props.mediaBlobUrls ?? {}
  const loading = props.mediaLoadingIds ?? {}
  const missing = list
    .filter(item => !urls[item.media_id] && !loading[item.media_id])
    .map(item => item.media_id)
  if (missing.length) emit('requestMediaLoad', missing)
}, { immediate: true })

const textParts = computed<TextPart[]>(() => {
  const page = props.page
  if (!page) return []
  const match = props.selectedMatch
  const active = match && match.start_offset >= page.start_offset && match.end_offset <= page.end_offset
    ? { start: match.start_offset, end: match.end_offset } : null
  const visibleAnnotations = props.annotations.flatMap(note => {
    const start = Math.max(note.start_offset, page.start_offset)
    const end = Math.min(note.end_offset, page.end_offset)
    return note.quote !== null && start < end ? [{ start, end, note }] : []
  })
  const visibleRefs = props.pageReferences.flatMap(link => {
    const start = Math.max(link.source_start, page.start_offset)
    const end = Math.min(link.source_end, page.end_offset)
    return start < end ? [{ start, end, link }] : []
  })
  const inlineMediaOffsets = Array.from(pageMediaByOffset.value.keys()).filter(
    off => off >= page.start_offset && off < page.end_offset,
  )
  const paraGapEnabled = (props.preferences.paragraph_spacing ?? 0) > 0.001
  const points = Array.from(page.text)
  const pageStart = page.start_offset
  const paraLeadOffsets = new Set<number>()
  if (paraGapEnabled) {
    for (let i = 1; i < points.length; i += 1) {
      if (points[i - 1] === '\n' && points[i] !== '\n') {
        paraLeadOffsets.add(pageStart + i)
      }
    }
  }
  if (!visibleAnnotations.length && !active && !visibleRefs.length && !inlineMediaOffsets.length && !paraLeadOffsets.size) {
    return [{
      start: page.start_offset,
      end: page.end_offset,
      text: page.text,
      active: false,
      annotation: null,
      refLink: null,
      mediaBefore: [],
      paraLeadBefore: false,
    }]
  }

  // 统一边界点正交切分：确保任意重叠的批注/命中高亮/文内引用/插图锚点/段距撑杆零字符增删（INV-02）
  const cutSet = new Set<number>([page.start_offset, page.end_offset])
  if (active) {
    cutSet.add(active.start)
    cutSet.add(active.end)
  }
  for (const r of visibleAnnotations) {
    cutSet.add(r.start)
    cutSet.add(r.end)
  }
  for (const r of visibleRefs) {
    cutSet.add(r.start)
    cutSet.add(r.end)
  }
  for (const off of inlineMediaOffsets) {
    cutSet.add(off)
  }
  for (const off of paraLeadOffsets) {
    cutSet.add(off)
  }
  const cuts = Array.from(cutSet).sort((a, b) => a - b)

  const parts: TextPart[] = []
  for (let i = 0; i + 1 < cuts.length; i += 1) {
    const s = cuts[i]!
    const e = cuts[i + 1]!
    if (e <= s) continue
    const isAct = Boolean(active && s >= active.start && e <= active.end)
    const matchingAnns = visibleAnnotations.filter(a => s >= a.start && e <= a.end)
    let chosenAnn: ReadingAnnotation | null = null
    if (matchingAnns.length === 1) {
      chosenAnn = matchingAnns[0]!.note
    } else if (matchingAnns.length > 1) {
      matchingAnns.sort((a, b) => {
        const spanDiff = (a.note.end_offset - a.note.start_offset) - (b.note.end_offset - b.note.start_offset)
        if (spanDiff !== 0) return spanDiff
        return b.note.updated_at.localeCompare(a.note.updated_at)
      })
      chosenAnn = matchingAnns[0]!.note
    }
    const refHit = visibleRefs.find(r => s >= r.start && e <= r.end)?.link ?? null
    const mediaBefore = pageMediaByOffset.value.get(s) ?? []
    parts.push({
      start: s,
      end: e,
      text: points.slice(s - pageStart, e - pageStart).join(''),
      active: isAct,
      annotation: chosenAnn,
      refLink: refHit,
      mediaBefore,
      paraLeadBefore: paraLeadOffsets.has(s) && mediaBefore.length === 0,
    })
  }
  return parts
})

function isInsideNonCorpus(node: Node | null): boolean {
  let cur: Node | null = node
  while (cur) {
    if (cur.nodeType === Node.ELEMENT_NODE && (cur as HTMLElement).hasAttribute('data-non-corpus')) {
      return true
    }
    cur = cur.parentNode
  }
  return false
}

// 严格跳过 [data-non-corpus]（内嵌导读卡），保证所有原文文本节点拼接 100% 恒等于 page.text（INV-02）
function collectCorpusTextNodes(root: HTMLElement): { node: Text; start: number; end: number }[] {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        return (node as HTMLElement).hasAttribute('data-non-corpus')
          ? NodeFilter.FILTER_REJECT
          : NodeFilter.FILTER_SKIP
      }
      return NodeFilter.FILTER_ACCEPT
    },
  })
  const nodes: { node: Text; start: number; end: number }[] = []
  let end = 0
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const textNode = node as Text
    const length = textNode.data.length
    if (!length) continue
    nodes.push({ node: textNode, start: end, end: end + length })
    end += length
  }
  return nodes
}

function getSelectionRange(): QuotedRange | null {
  const page = props.page
  const element = prose.value
  const selection = window.getSelection()
  if (!page || !element || !selection || selection.isCollapsed || selection.rangeCount !== 1) return null
  const range = selection.getRangeAt(0)
  if (!element.contains(range.startContainer) || !element.contains(range.endContainer)) return null
  if (isInsideNonCorpus(range.startContainer) || isInsideNonCorpus(range.endContainer)) return null

  const corpusNodes = collectCorpusTextNodes(element)
  if (!corpusNodes.length) return null

  let started = false
  let beforeCodePoints = 0
  let selectedText = ''
  const nodeRange = document.createRange()

  for (const { node } of corpusNodes) {
    nodeRange.selectNodeContents(node)
    // 选区起点在文本节点终点或之后，跳过该节点并累计原文码点。
    if (range.compareBoundaryPoints(Range.END_TO_START, nodeRange) >= 0) { // 比较选区起点与节点终点。
      if (!started) beforeCodePoints += Array.from(node.data).length
      continue
    }
    // 选区终点在文本节点起点或之前，后续节点也不在选区内。
    if (range.compareBoundaryPoints(Range.START_TO_END, nodeRange) <= 0) { // 比较选区终点与节点起点。
      break
    }
    const localStart = node === range.startContainer ? range.startOffset : 0
    const localEnd = node === range.endContainer ? range.endOffset : node.data.length
    if (!started) {
      beforeCodePoints += Array.from(node.data.slice(0, localStart)).length
      started = true
    }
    if (localEnd > localStart) {
      selectedText += node.data.slice(localStart, localEnd)
    }
  }

  if (!selectedText.trim()) return null
  const endCodePoints = beforeCodePoints + Array.from(selectedText).length
  if (Array.from(page.text).slice(beforeCodePoints, endCodePoints).join('') !== selectedText) return null
  return {
    start_offset: page.start_offset + beforeCodePoints,
    end_offset: page.start_offset + endCodePoints,
    quote: selectedText,
  }
}

function rectToAnchorBox(rect: DOMRect): PopoverAnchorBox | null {
  const wrap = readerMainWrap.value
  if (!wrap) return null
  const container = wrap.getBoundingClientRect()
  return {
    top: rect.top - container.top,
    bottom: rect.bottom - container.top,
    left: rect.left - container.left,
    right: rect.right - container.left,
    containerWidth: container.width,
    containerHeight: container.height,
  }
}

function readSelectionAnchor(): PopoverAnchorBox | null {
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || sel.rangeCount !== 1) return null
  const range = sel.getRangeAt(0)
  const rect = range.getBoundingClientRect()
  if (rect.width === 0 && rect.height === 0) return null
  // 双栏分页下跨栏选区的外接矩形会横跨中缝，优先贴近选区起点所在行，避免操作栏悬在中缝
  if (isPaged.value && pagedGeometry.value.effectiveColumns === 2 && rect.width > pagedGeometry.value.colWidth + 16) {
    const rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0)
    if (rects.length) return rectToAnchorBox(rects[0]!)
  }
  return rectToAnchorBox(rect)
}

function readSelection() {
  if (props.loading) {
    selectionRange.value = null
    selectionAnchor.value = null
    showMoreActions.value = false
    return
  }
  const next = getSelectionRange()
  if (
    !next
    || next.start_offset !== selectionRange.value?.start_offset
    || next.end_offset !== selectionRange.value?.end_offset
  ) {
    showMoreActions.value = false
  }
  selectionRange.value = next
  selectionAnchor.value = next ? readSelectionAnchor() : null
}

function handleProsePointerDown(event: PointerEvent) {
  if (event.button !== 0) return
  isPointerSelecting.value = true
  showMoreActions.value = false
}

function handleGlobalPointerUp() {
  if (!isPointerSelecting.value) return
  isPointerSelecting.value = false
  // 等浏览器完成选区更新后再稳定计算坐标，杜绝边拖边弹打断阅读聚焦
  window.requestAnimationFrame(() => readSelection())
}

// 双击正文汉字时按中文词界智能选中完整词语（不改动 DOM 字符，严守 INV-02）
function handleProseDblClick() {
  const sel = window.getSelection()
  if (!sel || sel.rangeCount !== 1) return
  const range = sel.getRangeAt(0)
  if (range.startContainer !== range.endContainer || range.startContainer.nodeType !== Node.TEXT_NODE) return
  if (isInsideNonCorpus(range.startContainer)) return
  const textNode = range.startContainer as Text
  const text = textNode.data
  const clickIdx = range.startOffset
  const curSelected = range.toString()
  // 仅当浏览器默认选中单个汉字或整句过长片段（> 8 字）时，用 Intl.Segmenter 规整为完整中文词
  const curLen = Array.from(curSelected).length
  if (curLen >= 2 && curLen <= 6) return
  const SegmenterCtor = (Intl as unknown as { Segmenter?: new (loc: string, opt: { granularity: string }) => { segment: (s: string) => Iterable<{ segment: string; index: number; isWordLike?: boolean }> } }).Segmenter
  if (!SegmenterCtor) return
  try {
    const seg = new SegmenterCtor('zh-CN', { granularity: 'word' })
    for (const part of seg.segment(text)) {
      const start = part.index
      const end = start + part.segment.length
      if (clickIdx >= start && clickIdx < end && part.isWordLike) {
        const nextRange = document.createRange()
        nextRange.setStart(textNode, start)
        nextRange.setEnd(textNode, end)
        sel.removeAllRanges()
        sel.addRange(nextRange)
        readSelection()
        break
      }
    }
  } catch {
    // 忽略不支持分词器的运行环境
  }
}

function openSelectionPopover(initialTab: LookupTabMode) {
  if (props.loading) return
  const selection = getSelectionRange() ?? selectionRange.value
  if (!selection) return
  const len = selection.end_offset - selection.start_offset
  if (len < 1 || len > MAX_QUICK_LOOKUP_SELECTION) return
  const anchor = readSelectionAnchor() ?? selectionAnchor.value
  if (!anchor) return

  let contextBefore = ''
  let contextAfter = ''
  const page = props.page
  if (page && selection.start_offset >= page.start_offset && selection.end_offset <= page.end_offset) {
    const points = Array.from(page.text)
    const relStart = selection.start_offset - page.start_offset
    const relEnd = selection.end_offset - page.start_offset
    contextBefore = points.slice(Math.max(0, relStart - 8), relStart).join('')
    contextAfter = points.slice(relEnd, Math.min(points.length, relEnd + 8)).join('')
  }

  showMoreActions.value = false
  const scopeChapter = chapterAt(props.catalog, selection.start_offset) // 伴读语境仍用选中文字所在目录项限制历史线索。
  const chapterIndex = scopeChapter && props.catalog ? props.catalog.chapters.indexOf(scopeChapter) + 1 : 1 // 与导览开关和分页无关。
  popoverScrollOrigin = scrollRegion.value?.scrollTop ?? 0
  popoverTarget.value = {
    kind: 'selection',
    selection,
    chapterIndex,
    initialTab,
    contextBefore,
    contextAfter,
    anchor,
  }
}

function openReferencePopover(link: ReferenceLink, event: Event) {
  if (props.loading) return
  // 若用户正在划选包含角标在内的一整句话，不误触发注释气泡
  const sel = window.getSelection()
  if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return
  const el = event.currentTarget as HTMLElement | null
  if (!el) return
  const anchor = rectToAnchorBox(el.getBoundingClientRect())
  if (!anchor) return
  showMoreActions.value = false
  popoverScrollOrigin = scrollRegion.value?.scrollTop ?? 0
  popoverTarget.value = {
    kind: 'reference',
    link,
    anchor,
  }
}

function clearSelectionAndPopover() {
  window.getSelection()?.removeAllRanges()
  selectionRange.value = null
  selectionAnchor.value = null
  popoverTarget.value = null
  annotationPopoverTarget.value = null
  showMoreActions.value = false
}

function openAnnotationPopoverFromMark(note: ReadingAnnotation, event: Event) {
  if (props.loading || note.quote === null) return
  const sel = window.getSelection()
  if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return
  const el = event.currentTarget as HTMLElement | null
  if (!el) return
  const anchor = rectToAnchorBox(el.getBoundingClientRect())
  if (!anchor) return
  showMoreActions.value = false
  popoverTarget.value = null
  popoverScrollOrigin = scrollRegion.value?.scrollTop ?? 0
  annotationPopoverTarget.value = {
    selection: { start_offset: note.start_offset, end_offset: note.end_offset, quote: note.quote },
    existing: note,
    anchor,
  }
}

async function quickHighlightSelection(color: AnnotationColor) {
  if (props.loading || quickHighlightBusy.value || !props.book) return
  const selection = getSelectionRange() ?? selectionRange.value
  if (!selection) return
  const existing = props.annotations.find(
    a => a.start_offset === selection.start_offset && a.end_offset === selection.end_offset,
  )
  quickHighlightBusy.value = true
  try {
    const updated = await saveReadingAnnotation(
      props.book.document_id,
      selection,
      existing?.body ?? '',
      color,
    )
    emit('annotationsChanged', updated)
    clearSelectionAndPopover()
  } finally {
    quickHighlightBusy.value = false
  }
}

function handleLookupSaveAnnotation(payload: { selection: QuotedRange; draftBody: string }) {
  clearSelectionAndPopover()
  emit('saveLookupAnnotation', payload)
}

function handleLookupDeepResearch(payload: { selection: QuotedRange; prompt: string }) {
  clearSelectionAndPopover()
  emit('deepResearchLookup', payload)
}

function handleReaderKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    if (annotationPopoverTarget.value) {
      e.preventDefault()
      annotationPopoverTarget.value = null
      return
    }
    if (popoverTarget.value) {
      e.preventDefault()
      popoverTarget.value = null
      return
    }
    if (showMoreActions.value) {
      e.preventDefault()
      showMoreActions.value = false
      return
    }
    if (selectionRange.value) {
      clearSelectionAndPopover()
      return
    }
    if (showToc.value) {
      e.preventDefault()
      closeToc()
      return
    }
    if (props.mobileFocused && !e.defaultPrevented && !document.querySelector('[role="dialog"]')) {
      e.preventDefault()
      emit('toggleMobileFocus')
      return
    }
  }
  if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'd') {
    if (document.querySelector('[role="dialog"]')) return
    if (canQuickLookupSelection.value) {
      e.preventDefault()
      openSelectionPopover(e.shiftKey ? 'wiki' : 'dict')
    }
    return
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return
  const target = e.target as HTMLElement | null
  if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) {
    return
  }
  if (document.querySelector('[role="dialog"]')) return
  if (popoverTarget.value || annotationPopoverTarget.value || props.loading || !props.page) return
  const sel = window.getSelection()
  if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return

  if (isPaged.value) {
    if (!e.shiftKey && (e.key === 'ArrowLeft' || e.key === 'PageUp')) {
      e.preventDefault()
      turnVisualPage('prev')
      return
    }
    if (!e.shiftKey && (e.key === 'ArrowRight' || e.key === 'PageDown')) {
      e.preventDefault()
      turnVisualPage('next')
      return
    }
    if (e.key === ' ' && (!target || target.tagName !== 'BUTTON')) {
      e.preventDefault()
      turnVisualPage(e.shiftKey ? 'prev' : 'next')
      return
    }
    return
  }

  if (e.shiftKey) return
  if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
  if (e.key === 'ArrowLeft' && props.page.previous_offset !== null) {
    e.preventDefault()
    emit('turnPage', props.page.previous_offset)
  } else if (e.key === 'ArrowRight' && props.page.next_offset !== null) {
    e.preventDefault()
    emit('turnPage', props.page.next_offset)
  }
}

function analyzeSelection() {
  if (props.loading) return
  const selection = getSelectionRange() ?? selectionRange.value
  if (selection && selection.end_offset - selection.start_offset <= MAX_PASSAGE_SELECTION) {
    showMoreActions.value = false
    popoverTarget.value = null
    annotationPopoverTarget.value = null
    emit('analyzeSelection', { start_offset: selection.start_offset, end_offset: selection.end_offset })
  }
}

function annotateSelection() {
  if (props.loading) return
  const selection = getSelectionRange() ?? selectionRange.value
  const anchor = readSelectionAnchor() ?? selectionAnchor.value
  if (selection && anchor) {
    const existing = props.annotations.find(
      a => a.start_offset === selection.start_offset && a.end_offset === selection.end_offset,
    ) ?? null
    showMoreActions.value = false
    popoverTarget.value = null
    popoverScrollOrigin = scrollRegion.value?.scrollTop ?? 0
    annotationPopoverTarget.value = {
      selection,
      existing,
      anchor,
    }
    return
  }
  if (selection) {
    clearSelectionAndPopover()
    emit('openAnnotations', selection)
  }
}

function attachSelectionToResearch() {
  if (props.loading) return
  const selection = getSelectionRange() ?? selectionRange.value
  if (selection) {
    clearSelectionAndPopover()
    emit('attachToResearch', selection)
  }
}

onMounted(() => {
  document.addEventListener('selectionchange', readSelection)
  window.addEventListener('pointerup', handleGlobalPointerUp)
  window.addEventListener('pointercancel', handleGlobalPointerUp)
  window.addEventListener('keydown', handleReaderKeydown)
  if (isPaged.value) {
    void nextTick(() => {
      setupPagedObserver()
      schedulePagedMeasure(props.page?.start_offset ?? null)
    })
  }
})
onBeforeUnmount(() => {
  document.removeEventListener('selectionchange', readSelection)
  window.removeEventListener('pointerup', handleGlobalPointerUp)
  window.removeEventListener('pointercancel', handleGlobalPointerUp)
  window.removeEventListener('keydown', handleReaderKeydown)
  pagedResizeObserver?.disconnect()
  pagedResizeObserver = null
  if (pagedMeasureRaf !== undefined) window.cancelAnimationFrame(pagedMeasureRaf)
  if (pagedWheelResetTimer !== undefined) window.clearTimeout(pagedWheelResetTimer)
  if (swipeResetTimer !== undefined) window.clearTimeout(swipeResetTimer)
  if (swipeUnlockTimer !== undefined) window.clearTimeout(swipeUnlockTimer)
  if (swipeHintClearTimer !== undefined) window.clearTimeout(swipeHintClearTimer)
})
watch([() => props.page, () => props.loading, () => props.book?.document_id], () => {
  selectionRange.value = null
  selectionAnchor.value = null
  popoverTarget.value = null
  annotationPopoverTarget.value = null
  showMoreActions.value = false
  isPointerSelecting.value = false
  subbarDimmed.value = false
  lastScrollTop = 0
  swipeAccumX = 0
  pagedWheelAccum = 0
})

watch(() => props.book?.document_id, () => {
  if (props.mobile) showToc.value = false
  smoothedCharsPerPage.value = 0
  currentSpread.value = 0
  totalPagedColumns.value = 1
  totalPagedSpreads.value = 1
})

watch([isPaged, pagedCanvasHost], ([paged]) => {
  if (paged) {
    subbarDimmed.value = false
    void nextTick(() => {
      setupPagedObserver()
      schedulePagedMeasure(pendingPagedRestoreOffset ?? scrollVisibleOffset.value ?? props.page?.start_offset ?? null)
    })
  } else {
    pagedResizeObserver?.disconnect()
    pagedResizeObserver = null
    currentSpread.value = 0
    pagedAnimate.value = false
    pendingPagedRestoreOffset = null
  }
})

watch(
  [
    () => props.page,
    () => props.preferences.reading_mode,
    () => props.preferences.font_size_px,
    () => props.preferences.line_height,
    () => props.preferences.paragraph_spacing,
    () => props.preferences.letter_spacing,
    () => props.preferences.font_family,
    () => props.preferences.custom_font_name,
    () => props.preferences.page_width,
    showPageGuide,
    () => props.mediaBlobUrls,
  ],
  ([nextPage], [prevPage]) => {
    if (!isPaged.value) return
    const pageChanged = nextPage !== prevPage
    const anchor = pageChanged
      ? (pendingPagedRestoreOffset ?? nextPage?.start_offset ?? null)
      : (pendingPagedRestoreOffset ?? visibleOffset() ?? nextPage?.start_offset ?? null)
    if (!pageChanged) smoothedCharsPerPage.value = 0
    void nextTick(() => {
      setupPagedObserver()
      schedulePagedMeasure(anchor)
    })
  },
  { deep: false },
)

function setScroll(top: number) {
  if (isPaged.value) {
    pagedAnimate.value = false
    currentSpread.value = 0
    resetViewportNativeScroll()
    scrollVisibleOffset.value = props.page?.start_offset ?? null
    schedulePagedMeasure(pendingPagedRestoreOffset)
    return
  }
  if (!scrollRegion.value) return
  scrollRegion.value.scrollTop = top
  controlledScrollTop = scrollRegion.value.scrollTop
  if (controlledScrollTop === 0) scrollVisibleOffset.value = props.page?.start_offset ?? null
}

function reportScroll() {
  if (scrollRegion.value?.scrollTop === controlledScrollTop) return
  controlledScrollTop = undefined
  showMoreActions.value = false
  const curTop = scrollRegion.value?.scrollTop ?? 0
  if (curTop <= 48) {
    subbarDimmed.value = false
  } else if (curTop > lastScrollTop + 14 && curTop > 120) {
    subbarDimmed.value = true
  } else if (curTop < lastScrollTop - 10) {
    subbarDimmed.value = false
  }
  lastScrollTop = curTop
  if (popoverTarget.value && Math.abs(curTop - popoverScrollOrigin) > 48) {
    popoverTarget.value = null
  }
  if (annotationPopoverTarget.value && Math.abs(curTop - popoverScrollOrigin) > 64) {
    const activeEl = document.activeElement
    if (!activeEl || !activeEl.closest('.ann-inline-popover')) {
      annotationPopoverTarget.value = null
    }
  }
  if (selectionRange.value) {
    selectionAnchor.value = readSelectionAnchor()
  }
  const off = visibleOffset()
  if (off !== undefined) scrollVisibleOffset.value = off
  emit('readingScroll')
}

function measureCharacters() {
  if (!prose.value || !props.page) return
  const nodes = collectCorpusTextNodes(prose.value)
  const boundaries = [0]
  for (const character of props.page.text) boundaries.push(boundaries[boundaries.length - 1]! + character.length)
  const range = document.createRange()
  return (index: number) => {
    const start = boundaries[index]
    const end = boundaries[index + 1]
    if (start === undefined || end === undefined) return
    const text = nodes.find(node => node.start <= start && end <= node.end)
    if (!text) return
    range.setStart(text.node, start - text.start)
    range.setEnd(text.node, end - text.start)
    const rects = Array.from(range.getClientRects())
    return rects.find(rect => rect.width > 0) ?? rects.at(-1) ?? range.getBoundingClientRect()
  }
}

function visibleOffset() {
  const current = props.page
  const region = scrollRegion.value
  if (!current || !region || !prose.value) return
  if (isPaged.value) {
    if (!pagedTrack.value) return current.start_offset
    const g = pagedGeometry.value
    if (g.colStride <= 0 || currentSpread.value <= 0) return current.start_offset
    const targetCol = currentSpread.value * g.effectiveColumns
    const trackLeft = pagedTrack.value.getBoundingClientRect().left
    const measure = measureCharacters()
    const totalChars = current.end_offset - current.start_offset
    if (totalChars <= 0) return current.start_offset
    let first = 0
    let last = totalChars - 1
    while (first < last) {
      const middle = Math.floor((first + last) / 2)
      const bounds = measure?.(middle)
      if (!bounds) return current.start_offset
      const col = Math.max(0, Math.floor((bounds.left - trackLeft + 2) / g.colStride))
      if (col < targetCol) first = middle + 1
      else last = middle
    }
    return current.start_offset + first
  }
  const viewportTop = region.getBoundingClientRect().top
  if (prose.value.getBoundingClientRect().top >= viewportTop) return current.start_offset
  const measure = measureCharacters()
  let first = 0
  let last = current.end_offset - current.start_offset - 1
  while (first < last) {
    const middle = Math.floor((first + last) / 2)
    const bounds = measure?.(middle)
    if (!bounds) return
    if (bounds.bottom <= viewportTop) first = middle + 1
    else last = middle
  }
  return current.start_offset + first
}

function scrollToOffset(offset: number) {
  const region = scrollRegion.value
  if (!region || !props.page || offset < props.page.start_offset) return false
  if (isPaged.value) {
    const clampedRel = Math.min(
      Math.max(0, offset - props.page.start_offset),
      Math.max(0, props.page.end_offset - props.page.start_offset - 1),
    )
    const clampedAbs = props.page.start_offset + clampedRel
    if (clampedRel === 0) {
      pendingPagedRestoreOffset = null
      setPagedSpread(0, false, props.page.start_offset)
      return true
    }
    scrollVisibleOffset.value = clampedAbs
    const host = pagedCanvasHost.value
    if (host && host.clientWidth > 0 && host.clientHeight > 0) {
      pagedHostWidth.value = host.clientWidth
      pagedHostHeight.value = host.clientHeight
    }
    const track = pagedTrack.value
    const g = pagedGeometry.value
    if (!track || g.colStride <= 0 || pagedHostWidth.value <= 0) {
      pendingPagedRestoreOffset = clampedAbs
      return true
    }
    measurePagedColumns()
    const bounds = measureCharacters()?.(clampedRel)
    if (!bounds) {
      pendingPagedRestoreOffset = clampedAbs
      return false
    }
    const trackLeft = track.getBoundingClientRect().left
    const col = Math.max(0, Math.floor((bounds.left - trackLeft + 2) / g.colStride))
    const targetSpread = Math.min(
      Math.max(0, totalPagedSpreads.value - 1),
      Math.floor(col / g.effectiveColumns),
    )
    pendingPagedRestoreOffset = null
    setPagedSpread(targetSpread, false, clampedAbs)
    return true
  }
  if (offset === props.page.start_offset) {
    setScroll(0)
    return true
  }
  scrollVisibleOffset.value = offset // 概览打开期间阅读页可能隐藏，仍要记录已加载的续读码点。
  const bounds = measureCharacters()?.(offset - props.page.start_offset)
  if (!bounds) return false
  setScroll(region.scrollTop + bounds.top - region.getBoundingClientRect().top)
  return true
}

const progressPercent = computed(() => {
  if (!props.book || !props.page || !props.book.char_count) return 0
  return Math.min(100, Math.round((props.page.end_offset / props.book.char_count) * 100))
})

const currentViewportBookmark = computed<Bookmark | null>(() => {
  if (!props.page) return null
  const offset = scrollVisibleOffset.value ?? props.page.start_offset
  return props.bookmarks?.find(bookmark => bookmark.start_offset === offset) ?? null
})

function handleMainWrapClick(event: MouseEvent) {
  if (!showToc.value) return
  const target = event.target as HTMLElement | null
  if (target?.closest('[data-toc-toggle="true"]')) return
  const sel = window.getSelection()
  if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return
  showToc.value = false
}

function closeToc(restoreFocus = props.mobile) {
  showToc.value = false
  if (restoreFocus) void nextTick(() => tocToggle.value?.focus({ preventScroll: true }))
}

async function toggleToc() {
  if (showToc.value) {
    closeToc()
    return
  }
  showToc.value = true
  if (!props.mobile) return
  clearSelectionAndPopover()
  await nextTick()
  tocPanel.value?.querySelector<HTMLElement>('.toc-item.active')?.scrollIntoView({ block: 'nearest' })
  tocPanel.value?.querySelector<HTMLElement>('.toc-header button')?.focus({ preventScroll: true })
}

function jumpFromToc(offset: number) {
  if (props.mobile) {
    closeToc(false)
    void nextTick(() => scrollRegion.value?.focus({ preventScroll: true }))
  }
  emit('jumpChapter', offset)
}

function handleQuickBookmarkClick() {
  if (!props.page || props.loading || props.bookmarkBusy) return
  const offset = visibleOffset() ?? props.page.start_offset
  scrollVisibleOffset.value = offset
  emit('toggleQuickBookmark', offset)
}

const orderedChapters = computed<Chapter[]>(() => {
  const raw = props.catalog?.chapters ?? []
  if (!raw.length) return []
  const seen = new Set<number>()
  const list: Chapter[] = []
  for (const ch of raw) {
    if (!seen.has(ch.start_offset)) {
      seen.add(ch.start_offset)
      list.push(ch)
    }
  }
  return list.sort((a, b) => a.start_offset - b.start_offset)
})

const activeChapterIndex = computed(() => {
  const list = orderedChapters.value
  if (!list.length) return -1
  const off = readingOffset.value
  let idx = -1
  for (let i = 0; i < list.length; i += 1) {
    if (list[i]!.start_offset <= off) idx = i
    else break
  }
  return idx
})

const prevChapter = computed<Chapter | null>(() => {
  const idx = activeChapterIndex.value
  if (idx > 0) return orderedChapters.value[idx - 1] ?? null
  return null
})

const nextChapter = computed<Chapter | null>(() => {
  const list = orderedChapters.value
  if (!list.length) return null
  const idx = activeChapterIndex.value
  return idx + 1 < list.length ? list[idx + 1] ?? null : null
})

const hasChapters = computed(() => orderedChapters.value.length > 0)
const canJumpPrev = computed(() =>
  hasChapters.value ? prevChapter.value !== null : props.page?.previous_offset !== null && props.page?.previous_offset !== undefined,
)
const canJumpNext = computed(() =>
  hasChapters.value ? nextChapter.value !== null : props.page?.next_offset !== null && props.page?.next_offset !== undefined,
)

function jumpPrevStep() {
  if (props.loading || !props.page) return
  if (hasChapters.value && prevChapter.value) {
    emit('jumpChapter', prevChapter.value.start_offset)
  } else if (!hasChapters.value && props.page.previous_offset !== null) {
    emit('turnPage', props.page.previous_offset)
  }
}

function jumpNextStep() {
  if (props.loading || !props.page) return
  if (hasChapters.value && nextChapter.value) {
    emit('jumpChapter', nextChapter.value.start_offset)
  } else if (!hasChapters.value && props.page.next_offset !== null) {
    emit('turnPage', props.page.next_offset)
  }
}

const maxBookOffset = computed(() => Math.max(1, (props.book?.char_count ?? 1) - 1))
const displayedOffset = computed(() => (isScrubbing.value ? scrubOffset.value : readingOffset.value))
const scrubPercentNum = computed(() => {
  if (!props.book || props.book.char_count <= 1) return 0
  return Math.max(0, Math.min(100, (displayedOffset.value / maxBookOffset.value) * 100))
})
const scrubPercentText = computed(() => {
  const v = scrubPercentNum.value
  if (v <= 0) return '0.0%'
  if (v >= 99.95) return '100%'
  return `${v.toFixed(1)}%`
})
const scrubPreviewChapter = computed(() => {
  const ch = chapterAt(props.catalog, scrubOffset.value)
  if (ch) return ch.title
  return scrubOffset.value === 0 ? '书籍开头' : '正文'
})
const scrubPreviewSegment = computed(() => Math.floor(scrubOffset.value / PAGE_SEGMENT_SIZE) + 1)
const scrubPreviewBookPage = computed(() => Math.min(
  estimatedTotalBookPages.value,
  Math.max(1, Math.floor(scrubOffset.value / effectiveCharsPerPage.value) + 1),
))

function onScrubInput(event: Event) {
  const val = Number((event.target as HTMLInputElement).value)
  if (!Number.isFinite(val)) return
  isScrubbing.value = true
  scrubOffset.value = Math.max(0, Math.min(maxBookOffset.value, Math.round(val)))
}

function onScrubChange(event: Event) {
  const val = Number((event.target as HTMLInputElement).value)
  isScrubbing.value = false
  if (!Number.isFinite(val) || !props.book) return
  const clamped = Math.max(0, Math.min(maxBookOffset.value, Math.round(val)))
  emit('jumpToOffset', clamped)
}

const SWIPE_TRIGGER_PX = 95
const SWIPE_HINT_DEADZONE = 18
const SWIPE_IDLE_RESET_MS = 180
const SWIPE_MIN_COOLDOWN_MS = 480

function isHorizontallyScrollableTarget(target: EventTarget | null): boolean {
  let el = target instanceof HTMLElement ? target : null
  const boundary = scrollRegion.value
  while (el && el !== boundary) {
    if (el.scrollWidth > el.clientWidth + 2) {
      const overflowX = window.getComputedStyle(el).overflowX
      if (overflowX === 'auto' || overflowX === 'scroll') return true
    }
    el = el.parentElement
  }
  return false
}

function scheduleSwipeReset() {
  if (swipeResetTimer !== undefined) window.clearTimeout(swipeResetTimer)
  swipeResetTimer = window.setTimeout(() => {
    swipeResetTimer = undefined
    swipeAccumX = 0
    if (swipeHintClearTimer === undefined) swipeHint.value = null
    const remaining = swipeCooldownUntil - Date.now()
    if (remaining <= 0) {
      swipeLocked = false
    } else {
      if (swipeUnlockTimer !== undefined) window.clearTimeout(swipeUnlockTimer)
      swipeUnlockTimer = window.setTimeout(() => {
        swipeUnlockTimer = undefined
        swipeLocked = false
      }, remaining)
    }
  }, SWIPE_IDLE_RESET_MS)
}

function handleReaderWheel(event: WheelEvent) {
  if (!props.book || !props.page || props.loading) return
  if (popoverTarget.value || annotationPopoverTarget.value || isScrubbing.value) return
  if (event.ctrlKey || event.metaKey || event.altKey) return
  if (document.querySelector('[role="dialog"][aria-modal="true"]')) return

  const rawDx = event.deltaMode === 1 ? event.deltaX * 24 : event.deltaX
  const rawDy = event.deltaMode === 1 ? event.deltaY * 24 : event.deltaY
  const absX = Math.abs(rawDx)
  const absY = Math.abs(rawDy)

  if (isPaged.value) {
    // 若指针位于可滚动的导览浮层详情内，允许其正常纵滚不触发翻页
    const targetEl = event.target instanceof HTMLElement ? event.target : null
    if (targetEl?.closest('.chapter-guide-body')) return
    if (absX < 1 && absY < 1) return
    event.preventDefault()
    if (pagedWheelResetTimer !== undefined) window.clearTimeout(pagedWheelResetTimer)
    pagedWheelResetTimer = window.setTimeout(() => {
      pagedWheelResetTimer = undefined
      pagedWheelAccum = 0
    }, 180)
    if (Date.now() < pagedWheelCooldownUntil) return
    const delta = absX > absY * 1.15 ? rawDx : rawDy
    if (pagedWheelAccum !== 0 && Math.sign(delta) !== Math.sign(pagedWheelAccum)) {
      pagedWheelAccum = 0
    }
    pagedWheelAccum += delta
    if (Math.abs(pagedWheelAccum) >= 40) {
      const dir: 'prev' | 'next' = pagedWheelAccum > 0 ? 'next' : 'prev'
      pagedWheelAccum = 0
      pagedWheelCooldownUntil = Date.now() + 300
      turnVisualPage(dir)
    }
    return
  }

  // 仅响应明显的双指水平滑动，严防纵向滚屏误触
  if (absX < 2 || absX <= absY * 1.5) return
  if (isHorizontallyScrollableTarget(event.target)) return

  event.preventDefault()
  scheduleSwipeReset()
  if (swipeLocked) return

  if (swipeAccumX !== 0 && Math.sign(rawDx) !== Math.sign(swipeAccumX)) {
    swipeAccumX = 0
  }
  swipeAccumX += rawDx

  // macOS 自然滚动下双指左滑 deltaX > 0 → 下一章；右滑 deltaX < 0 → 上一章
  const dir: 'prev' | 'next' = swipeAccumX > 0 ? 'next' : 'prev'
  const canGo = dir === 'next' ? canJumpNext.value : canJumpPrev.value
  const label = dir === 'next'
    ? (hasChapters.value
      ? (nextChapter.value ? `下一章 · ${nextChapter.value.title}` : '已是最后一章')
      : (canGo ? '下一段' : '已是最后一段'))
    : (hasChapters.value
      ? (prevChapter.value ? `上一章 · ${prevChapter.value.title}` : '已是第一章')
      : (canGo ? '上一段' : '已是第一段'))

  const absAccum = Math.abs(swipeAccumX)
  if (absAccum >= SWIPE_HINT_DEADZONE) {
    if (swipeHintClearTimer !== undefined) {
      window.clearTimeout(swipeHintClearTimer)
      swipeHintClearTimer = undefined
    }
    swipeHint.value = {
      dir,
      label,
      progress: Math.min(1, absAccum / SWIPE_TRIGGER_PX),
      blocked: !canGo,
    }
  }

  if (absAccum >= SWIPE_TRIGGER_PX) {
    swipeLocked = true
    swipeCooldownUntil = Date.now() + SWIPE_MIN_COOLDOWN_MS
    swipeAccumX = 0
    if (swipeHintClearTimer !== undefined) window.clearTimeout(swipeHintClearTimer)
    swipeHintClearTimer = window.setTimeout(() => {
      swipeHintClearTimer = undefined
      swipeHint.value = null
    }, canGo ? 260 : 480)
    if (canGo) {
      if (dir === 'next') jumpNextStep()
      else jumpPrevStep()
    }
  }
}

defineExpose({
  getScroll: () => scrollRegion.value?.scrollTop ?? 0,
  setScroll,
  visibleOffset,
  scrollToOffset,
  getSelectionRange,
  hasSelection: () => Boolean(selectionRange.value),
  runSelectionAction(action: 'dict' | 'annotate' | 'research') {
    if (action === 'dict') openSelectionPopover('dict')
    else if (action === 'annotate') annotateSelection()
    else if (action === 'research') attachSelectionToResearch()
  },
  focusMatch() {
    const mark = prose.value?.querySelector<HTMLElement>('.active-passage')
    if (isPaged.value) {
      if (props.selectedMatch) {
        scrollToOffset(props.selectedMatch.start_offset)
      } else if (mark && pagedTrack.value && pagedGeometry.value.colStride > 0) {
        measurePagedColumns()
        const trackLeft = pagedTrack.value.getBoundingClientRect().left
        const col = Math.max(0, Math.floor((mark.getBoundingClientRect().left - trackLeft + 2) / pagedGeometry.value.colStride))
        setPagedSpread(Math.floor(col / pagedGeometry.value.effectiveColumns), true)
      }
      mark?.focus({ preventScroll: true })
      return
    }
    mark?.focus({ preventScroll: true })
    mark?.scrollIntoView({ block: 'center', inline: 'nearest' })
  },
  restoreReading(top: number, offset?: number) {
    scrollRegion.value?.focus({ preventScroll: true })
    if (offset === undefined || !scrollToOffset(offset)) setScroll(top)
  },
})
</script>

<template>
  <div class="reader-layout">
    <button v-if="mobileTocOpen" class="mobile-toc-shade" type="button" aria-label="关闭章节目录" tabindex="-1" @click="closeToc()" />
    <aside v-if="showToc && catalog?.chapters.length" id="reader-chapter-toc" ref="tocPanel" class="toc-drawer" aria-label="章节目录">
      <div class="toc-header">
        <!-- 目录计数包括原书的分组标签。 -->
        <span>目录（{{ tocChapters.length }}{{ catalog.truncated ? '+' : '' }}）</span>
        <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="收起目录" @click="closeToc()">
          <X aria-hidden="true" />
        </button>
      </div>
      <div class="toc-list">
        <button
          v-if="catalog.chapters[0]?.start_offset !== 0"
          type="button"
          class="toc-item"
          :class="{ active: !currentChapter }"
          :disabled="loading"
          @click="jumpFromToc(0)"
        >
          书籍开头
        </button>
        <!-- 同一个原文位置可以出现在父目录和子文章中。 -->
        <button
          v-for="(chapter, index) in tocChapters"
          :key="`${chapter.start_offset}:${index}`"
          type="button"
          class="toc-item"
          :class="{ active: currentChapter?.start_offset === chapter.start_offset && currentChapter?.title === chapter.title && currentChapter?.level === chapter.level }"
          :style="{ paddingLeft: `${10 + Math.min(chapter.level - 1, 5) * 12}px` }"
          :disabled="loading"
          @click="jumpFromToc(chapter.start_offset)"
        >
          {{ chapter.title }}
        </button>
      </div>
    </aside>

    <div ref="readerMainWrap" class="reader-main-wrap" :inert="mobileTocOpen" @click="handleMainWrapClick">
      <div
        v-if="book"
        data-tour="reader-subbar"
        class="reader-subbar"
        :class="{ 'is-dimmed': subbarDimmed }"
        @mouseenter="emit('subbarHover', true)"
        @mouseleave="emit('subbarHover', false)"
        @focusin="emit('subbarHover', true)"
        @focusout="emit('subbarHover', false)"
      >
        <div class="reader-subbar-left">
          <button
            v-if="catalog?.chapters.length"
            ref="tocToggle"
            class="btn btn-sm btn-ghost"
            data-toc-toggle="true"
            :aria-expanded="showToc"
            :aria-controls="showToc ? 'reader-chapter-toc' : undefined"
            type="button"
            @click="toggleToc"
          >
            <ListTree aria-hidden="true" />目录
          </button>
          <span class="reader-chapter-label">
            {{ currentChapter?.title || (page?.start_offset === 0 ? '书籍开头' : '正文') }}
          </span>
          <button
            class="btn btn-sm guide-toggle-btn"
            :class="guideEnabled ? 'btn-soft is-active' : 'btn-ghost'"
            :aria-pressed="guideEnabled"
            type="button"
            :aria-label="guideEnabled ? '关闭 AI 本页导览' : '开启 AI 本页导览'"
            :title="guideEnabled ? '已为本书开启 AI 本页导览，点击可关闭' : '为本书开启 AI 本页导览'"
            @click="emit('toggleGuideEnabled')"
          >
            <Sparkles aria-hidden="true" /><span class="guide-toggle-text">{{ guideEnabled ? 'AI 导览 · 开' : 'AI 导览' }}</span>
          </button>
          <span v-if="page" class="muted tabular" style="font-size: 11.5px;">
            {{ scrubPercentText }}
          </span>
        </div>

        <div class="reader-subbar-right">
          <span v-if="bookmarkToast" class="subbar-bookmark-toast" role="status">{{ bookmarkToast }}</span>
          <div class="subbar-split-btn">
            <button
              class="btn btn-sm btn-ghost subbar-split-main"
              :class="{ 'is-bookmarked': Boolean(currentViewportBookmark) }"
              :aria-pressed="Boolean(currentViewportBookmark)"
              type="button"
              :disabled="!page || loading || bookmarkBusy"
              :aria-label="currentViewportBookmark ? '移除当前位置书签' : '添加书签'"
              :title="currentViewportBookmark ? '当前位置已落签，点击移除此书签' : '一键给当前阅读位置加书签'"
              @click="handleQuickBookmarkClick"
            >
              <BookmarkIcon aria-hidden="true" /><span class="subbar-btn-text">{{ currentViewportBookmark ? '已落签' : '书签' }}</span>
            </button>
            <button
              class="subbar-split-more"
              type="button"
              :disabled="!page || loading"
              :title="`查看本书全部书签（共 ${bookmarks?.length ?? 0} 条）`"
              aria-label="打开全部书签列表"
              @click="emit('openBookmarks')"
            >
              <span v-if="bookmarks?.length" class="tabular">{{ bookmarks.length }}</span>
              <ChevronDown aria-hidden="true" />
            </button>
          </div>
          <button
            v-if="(totalMediaCount ?? 0) > 0"
            class="btn btn-sm btn-ghost subbar-media-btn"
            type="button"
            :aria-label="`图录（共 ${totalMediaCount} 张）`"
            title="浏览全书原书插图与地图图录（支持跨章对照与高倍缩放）"
            @click="emit('openMediaLightbox', { gallery: true })"
          >
            <ImageIcon aria-hidden="true" /><span class="subbar-btn-text">图录</span><span class="subbar-media-count tabular">({{ totalMediaCount }})</span>
          </button>
          <button
            class="btn btn-sm btn-ghost"
            type="button"
            :disabled="!page || loading"
            aria-label="批注列表"
            title="查看或新建批注"
            @pointerdown.prevent
            @click="emit('openAnnotations', getSelectionRange())"
          >
            <Highlighter aria-hidden="true" /><span class="subbar-btn-text">批注</span>
          </button>
          <div class="reader-mode-seg" role="radiogroup" aria-label="翻页模式">
            <button
              v-for="mode in readingModes"
              :key="mode.value"
              type="button"
              role="radio"
              class="reader-mode-seg-btn"
              :class="{ active: preferences.reading_mode === mode.value }"
              :aria-checked="preferences.reading_mode === mode.value"
              :title="`${mode.label} · ${mode.hint}`"
              @click="emit('updateReadingMode', mode.value)"
            >
              {{ mode.shortLabel }}
            </button>
          </div>
          <button
            class="btn btn-sm btn-ghost"
            :class="{ 'is-active': readingSettingsOpen }"
            :aria-pressed="Boolean(readingSettingsOpen)"
            data-prefs-trigger="true"
            type="button"
            aria-label="阅读排版设置"
            title="打开右侧实时预览排版抽屉"
            @click="emit('openReadingSettings')"
          >
            <Type aria-hidden="true" /><span class="subbar-btn-text">排版</span>
          </button>
          <button
            v-if="mobile && page"
            class="btn btn-sm btn-ghost mobile-reader-focus-btn"
            type="button"
            :aria-label="mobileFocused ? '退出全屏阅读' : '全屏阅读'"
            :aria-pressed="Boolean(mobileFocused)"
            :title="mobileFocused ? '退出全屏阅读' : '全屏阅读'"
            @click="emit('toggleMobileFocus')"
          >
            <Minimize2 v-if="mobileFocused" aria-hidden="true" />
            <Maximize2 v-else aria-hidden="true" />
          </button>
        </div>
      </div>

      <div v-if="showReturnBanner" class="return-banner">
        <span role="status">当前正在查看跳转定位，已保留您先前的续读位置。</span>
        <div class="return-banner-actions">
          <button class="btn btn-sm btn-primary" type="button" :disabled="loading" @click="emit('returnToReading')">
            <CornerUpLeft aria-hidden="true" />返回原阅读位置
          </button>
          <button
            class="btn btn-icon-sm btn-ghost"
            type="button"
            aria-label="关闭跳转提示"
            title="关闭跳转提示"
            :disabled="loading"
            @click.stop="emit('dismissReturnBanner'); scrollRegion?.focus({ preventScroll: true })"
          >
            <X aria-hidden="true" />
          </button>
        </div>
      </div>

      <main
        ref="scrollRegion"
        class="reader-pane"
        :class="{ 'is-paged': isPaged }"
        tabindex="-1"
        aria-labelledby="reader-heading"
        :data-reader-font="preferences.font_size"
        :data-reader-spacing="preferences.line_spacing"
        :data-reader-width="preferences.page_width || 'standard'"
        :data-reader-mode="preferences.reading_mode || 'scroll'"
        :style="readerTypographyStyle"
        @scroll.passive="reportScroll"
        @wheel="handleReaderWheel"
      >
        <div v-if="!book" class="welcome-stage">
          <div class="welcome-card">
            <span class="welcome-mark"><BookOpen aria-hidden="true" /></span>
            <h1 id="reader-heading" class="welcome-title">打开一部作品开始精读</h1>
            <p class="welcome-desc">导入 TXT、无 DRM EPUB 或 Markdown，即可阅读原文、精确搜索并开展有出处的文学研究。</p>
          </div>
        </div>

        <article v-else class="reader-article" :class="{ 'is-continuation': page && page.start_offset > 0, 'is-paged': isPaged }">
          <header v-if="!isPaged && (!page || page.start_offset === 0)" class="reader-article-head">
            <h1 id="reader-heading">{{ book.title }}</h1>
            <div class="reader-article-meta">
              <span>{{ documentMeta(book) }}</span>
              <span>·</span>
              <span class="tabular">{{ formatCharCount(book.char_count) }}</span>
            </div>
          </header>
          <h1 v-else-if="!isPaged || !page || page.start_offset > 0" id="reader-heading" class="sr-only">{{ book.title }}</h1>

          <p v-if="loading && !page" class="muted" role="status">正在读取正文…</p>
          <div v-if="progressError" class="callout callout-warn" style="margin-bottom: 14px;" role="status">
            {{ progressError }}
          </div>
          <div v-if="error" class="callout callout-danger" style="margin-bottom: 14px;" role="alert">
            <div class="callout-body">{{ error }}</div>
            <button v-if="!page" class="btn btn-sm btn-secondary" type="button" @click="emit('turnPage', 0)">重试</button>
          </div>

          <!-- 导览设置读取失败时仍在正文上方给出反馈。 -->
          <p v-if="guideError && !showPageGuide" class="callout callout-danger" role="alert">{{ guideError }}</p>

          <template v-if="page">
            <!-- 恒高单行微导览条放在原文容器之前；分页模式下固定在书页视口上方并以浮层展开，绝不挤压书页高度或触发重排。 -->
            <div
              v-if="showPageGuide"
              class="reader-guide-slot"
              :style="isPaged ? { width: `${pagedGeometry.frameWidth}px` } : undefined"
            >
              <ChapterGuideCard
                ref="guideCardRef"
                :key="page.start_offset + ':' + page.end_offset"
                :guide="pageGuide"
                :streaming-guide="guidePartial"
                :local-cast="guideState?.local_cast ?? []"
                :genre-label="guideState?.genre_label"
                :genre-lens-label="guideState?.genre_lens_label"
                :route-role="guideState?.engine.route_role ?? 'primary'"
                :default-collapsed="guideDefaultCollapsed"
                :loading="guideLoading"
                :enabled="guideEnabled"
                :needs-reconfirm="guideNeedsReconfirm"
                :error="guideError"
                :paged-mode="isPaged"
                @regenerate="emit('regenerateGuide')"
                @toggle-default-collapsed="emit('toggleGuideCollapsed', $event)"
                @locate-quote="emit('locateGuideQuote', $event)"
                @reconfirm-endpoint="emit('reconfirmGuideEndpoint')"
                @configure-fast-model="emit('openFastModelConfig')"
              />
            </div>

            <div
              ref="pagedCanvasHost"
              :class="isPaged ? 'reader-paged-canvas-row' : 'reader-scroll-body'"
            >
              <button
                v-if="isPaged"
                type="button"
                class="reader-paged-nav-zone is-prev"
                :disabled="loading || !canTurnPrevVisual"
                title="上一页（键盘 ← / 滚轮上翻）"
                aria-label="上一页"
                data-non-corpus="true"
                @click="turnVisualPage('prev')"
              >
                <ChevronLeft aria-hidden="true" />
              </button>

              <div
                ref="pagedViewport"
                :class="[isPaged ? 'reader-paged-viewport' : 'reader-scroll-viewport', { 'is-double': isPaged && pagedGeometry.effectiveColumns === 2 }]"
                :style="isPaged ? pagedViewportStyle : undefined"
                @scroll="resetViewportNativeScroll"
              >
                <div
                  v-if="isPaged && pagedGeometry.effectiveColumns === 2"
                  class="reader-paged-spine"
                  data-non-corpus="true"
                  aria-hidden="true"
                />
                <div
                  ref="pagedTrack"
                  :class="[isPaged ? 'reader-paged-track' : 'reader-scroll-track', { 'is-animating': isPaged && pagedAnimate }]"
                  :style="isPaged ? pagedTrackStyle : undefined"
                >
                  <header v-if="isPaged && page.start_offset === 0" class="reader-article-head is-paged-head" data-non-corpus="true">
                    <h1 id="reader-heading">{{ book.title }}</h1>
                    <div class="reader-article-meta">
                      <span>{{ documentMeta(book) }}</span>
                      <span>·</span>
                      <span class="tabular">{{ formatCharCount(book.char_count) }}</span>
                    </div>
                  </header>

                  <div
                    ref="prose"
                    class="reading-prose-container"
                    @pointerdown="handleProsePointerDown"
                    @dblclick="handleProseDblClick"
                  >
                    <p class="reading-text"><template v-for="part in textParts" :key="part.start"><span v-for="media in part.mediaBefore" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span><span v-if="part.paraLeadBefore" class="corpus-para-lead" data-non-corpus="true" aria-hidden="true"></span><span v-if="part.refLink" class="corpus-ref-link" :class="[part.refLink.ref_kind === 'footnote' ? 'is-footnote' : 'is-chapter-ref', { 'active-passage': part.active, 'annotation-highlight': Boolean(part.annotation) && !part.active, 'has-note': Boolean(part.annotation?.body) }]" :data-ann-color="part.annotation?.color || undefined" role="button" tabindex="0" :data-ref-id="part.refLink.ref_id" :title="part.refLink.target_label" @click="openReferencePopover(part.refLink, $event)" @keydown.enter.prevent="openReferencePopover(part.refLink, $event)" @keydown.space.prevent="openReferencePopover(part.refLink, $event)">{{ part.text }}</span><mark v-else-if="part.active" class="active-passage" :class="{ 'annotation-highlight': Boolean(part.annotation), 'has-note': Boolean(part.annotation?.body) }" :data-ann-color="part.annotation?.color || undefined" tabindex="-1" @click="part.annotation && openAnnotationPopoverFromMark(part.annotation, $event)">{{ part.text }}</mark><mark v-else-if="part.annotation" class="annotation-highlight is-interactive" :class="{ 'has-note': Boolean(part.annotation.body) }" :data-ann-color="part.annotation.color || 'jade'" :title="part.annotation.body ? `个人批注：${part.annotation.body.slice(0, 60)}` : '点击查看或编辑高亮与批注'" @click="openAnnotationPopoverFromMark(part.annotation, $event)">{{ part.text }}</mark><span v-else>{{ part.text }}</span></template><span v-for="media in trailingPageMedia" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span><span v-if="isPaged" ref="pagedEndSentinel" class="paged-end-sentinel" data-non-corpus="true" aria-hidden="true" /></p>
                  </div>
                </div>
              </div>

              <button
                v-if="isPaged"
                type="button"
                class="reader-paged-nav-zone is-next"
                :disabled="loading || !canTurnNextVisual"
                title="下一页（键盘 → / 空格 / 滚轮下翻）"
                aria-label="下一页"
                data-non-corpus="true"
                @click="turnVisualPage('next')"
              >
                <ChevronRight aria-hidden="true" />
              </button>
            </div>

            <div
              v-if="isPaged"
              class="reader-paged-footer"
              :class="{ 'is-double': pagedGeometry.effectiveColumns === 2 }"
              :style="{ width: `${pagedGeometry.frameWidth}px` }"
              data-non-corpus="true"
            >
              <template v-if="pagedGeometry.effectiveColumns === 2">
                <span class="paged-folio-side is-left tabular">第 {{ pagedLeftPageNumber }} 页</span>
                <span
                  class="paged-folio-center muted tabular"
                  :title="`当前屏 ${currentSpread + 1}/${totalPagedSpreads} · 全书估算约 ${estimatedTotalBookPages} 页`"
                >
                  {{ scrubPercentText }}
                </span>
                <span class="paged-folio-side is-right tabular">
                  <template v-if="pagedRightPageNumber !== null">第 {{ pagedRightPageNumber }} 页</template>
                </span>
              </template>
              <template v-else>
                <span class="paged-folio-chapter">{{ currentChapter?.title || book.title }}</span>
                <span
                  class="paged-folio-single tabular"
                  :title="`当前屏 ${currentSpread + 1}/${totalPagedSpreads} · 全书估算约 ${estimatedTotalBookPages} 页`"
                >
                  第 {{ pagedLeftPageNumber }} / {{ estimatedTotalBookPages }} 页
                </span>
              </template>
            </div>

            <nav v-else class="reader-pager" aria-label="分段翻页">
              <button
                class="btn btn-secondary"
                type="button"
                title="上一段（键盘 ←）"
                :disabled="loading || page.previous_offset === null"
                @click="page.previous_offset !== null && emit('turnPage', page.previous_offset)"
              >
                <ChevronLeft aria-hidden="true" />上一段
              </button>
              <span
                class="muted tabular"
                style="font-size: 12px;"
                :title="`原文 Unicode 码点 [${page.start_offset}, ${page.end_offset}) / ${book.char_count}`"
              >
                第 {{ currentSegment }} / {{ totalSegments }} 段 · {{ progressPercent }}%
              </span>
              <button
                class="btn btn-secondary"
                type="button"
                title="下一段（键盘 →）"
                :disabled="loading || page.next_offset === null"
                @click="page.next_offset !== null && emit('turnPage', page.next_offset)"
              >
                下一段<ChevronRight aria-hidden="true" />
              </button>
            </nav>
          </template>
        </article>
      </main>

      <!-- 触控板双指左滑/右滑切章反馈胶囊 -->
      <div
        v-if="swipeHint"
        class="reader-swipe-hint"
        :class="[`is-${swipeHint.dir}`, { 'is-ready': swipeHint.progress >= 1 && !swipeHint.blocked, 'is-blocked': swipeHint.blocked }]"
        :style="{ opacity: Math.max(0.45, swipeHint.progress) }"
        role="status"
        data-non-corpus="true"
      >
        <ChevronLeft v-if="swipeHint.dir === 'prev'" aria-hidden="true" />
        <span class="reader-swipe-hint-label">{{ swipeHint.label }}</span>
        <ChevronRight v-if="swipeHint.dir === 'next'" aria-hidden="true" />
      </div>

      <!-- 底部章节进度跳转条（支持上一章/下一章直跳、拖拽实时预览章节名并保留原位置返回） -->
      <footer
        v-if="book && page"
        class="reader-progress-dock"
        :class="{ 'is-dimmed': subbarDimmed && !isScrubbing, 'is-scrubbing': isScrubbing }"
        aria-label="章节进度跳转栏"
        data-non-corpus="true"
      >
        <button
          class="progress-chap-btn"
          type="button"
          :disabled="loading || !canJumpPrev"
          :title="hasChapters ? (prevChapter ? `上一章：${prevChapter.title}` : '已是第一章') : '上一段'"
          :aria-label="hasChapters ? '上一章' : '上一段'"
          @click="jumpPrevStep"
        >
          <SkipBack aria-hidden="true" /><span>{{ hasChapters ? '上一章' : '上一段' }}</span>
        </button>

        <div class="progress-scrubber-wrap">
          <div
            v-if="isScrubbing"
            class="progress-scrub-tooltip"
            :style="{ '--scrub-pct': `${scrubPercentNum.toFixed(1)}%` }"
            role="status"
          >
            <span class="progress-scrub-chapter">{{ scrubPreviewChapter }}</span>
            <span class="progress-scrub-meta tabular">
              <template v-if="isPaged">{{ scrubPercentText }} · 约第 {{ scrubPreviewBookPage }} / {{ estimatedTotalBookPages }} 页</template>
              <template v-else>{{ scrubPercentText }} · 第 {{ scrubPreviewSegment }} / {{ totalSegments }} 段</template>
            </span>
          </div>
          <input
            class="progress-scrubber"
            type="range"
            :min="0"
            :max="maxBookOffset"
            :value="displayedOffset"
            :disabled="loading || book.char_count <= 1"
            :style="{ '--scrub-pct': `${scrubPercentNum.toFixed(1)}%` }"
            aria-label="拖动跳转全书阅读进度"
            @input="onScrubInput"
            @change="onScrubChange"
          />
        </div>

        <button
          class="progress-chap-btn"
          type="button"
          :disabled="loading || !canJumpNext"
          :title="hasChapters ? (nextChapter ? `下一章：${nextChapter.title}` : '已是最后一章') : '下一段'"
          :aria-label="hasChapters ? '下一章' : '下一段'"
          @click="jumpNextStep"
        >
          <span>{{ hasChapters ? '下一章' : '下一段' }}</span><SkipForward aria-hidden="true" />
        </button>

        <span
          class="progress-dock-readout tabular"
          :title="isPaged
            ? `约第 ${pagedPageRangeLabel} / ${estimatedTotalBookPages} 页（按当前窗口与字号实时排版） · 进度 ${scrubPercentText}`
            : `第 ${currentSegment} / ${totalSegments} 段 · 当前进度 ${scrubPercentText}`"
        >
          <template v-if="isPaged">第 {{ pagedPageRangeLabel }}/{{ estimatedTotalBookPages }} 页 · {{ scrubPercentText }}</template>
          <template v-else>{{ currentSegment }}/{{ totalSegments }} 段 · {{ scrubPercentText }}</template>
        </span>
      </footer>

      <!-- 唯一统一选区浮动操作栏（松手后浮现；短选区高频外露查词/百科/AI语境/批注，长选区优先无遮罩带入右侧研究） -->
      <div
        v-if="selectionRange && selectionAnchorVisible && !popoverTarget && !annotationPopoverTarget && !isPointerSelecting"
        class="selection-toolbar"
        :style="selectionToolbarStyle"
        role="toolbar"
        aria-label="所选正文操作"
        data-non-corpus="true"
      >
        <template v-if="canQuickLookupSelection">
          <button
            type="button"
            class="sel-tool-btn is-primary"
            title="查询本机离线中文词典（整词优先，Cmd/Ctrl + D）"
            @pointerdown.prevent
            @click="openSelectionPopover('dict')"
          >
            <BookOpen aria-hidden="true" />查词
          </button>
          <span class="sel-tool-sep" aria-hidden="true" />
          <button
            type="button"
            class="sel-tool-btn"
            title="查免 Key 权威百科摘要、本书设定与原典（零 Token，Cmd/Ctrl + Shift + D）"
            @pointerdown.prevent
            @click="openSelectionPopover('wiki')"
          >
            <Globe aria-hidden="true" />百科
          </button>
          <span class="sel-tool-sep" aria-hidden="true" />
          <button
            type="button"
            class="sel-tool-btn"
            title="结合当前段落前后语境进行 AI 凝练点拨"
            @pointerdown.prevent
            @click="openSelectionPopover('ai')"
          >
            <Sparkles aria-hidden="true" />AI 语境
          </button>
          <span class="sel-tool-sep" aria-hidden="true" />
          <div class="sel-color-dots" role="group" aria-label="一键语义高亮">
            <button
              v-for="opt in ANNOTATION_COLORS"
              :key="opt.value"
              type="button"
              class="sel-color-dot-btn"
              :data-ann-color="opt.value"
              :title="`一键高亮 · ${opt.label}`"
              :aria-label="`一键高亮 · ${opt.label}`"
              :disabled="quickHighlightBusy"
              @pointerdown.prevent
              @click="quickHighlightSelection(opt.value)"
            />
          </div>
          <button
            type="button"
            class="sel-tool-btn"
            title="就地打开气泡添加高亮或个人批注"
            @pointerdown.prevent
            @click="annotateSelection"
          >
            <Highlighter aria-hidden="true" />批注
          </button>
          <span class="sel-tool-sep" aria-hidden="true" />
          <div class="sel-tool-more-wrap">
            <button
              type="button"
              class="sel-tool-btn is-icon"
              :class="{ active: showMoreActions }"
              :aria-expanded="showMoreActions"
              title="更多操作（片段解读、带入研究）"
              aria-label="更多操作"
              @pointerdown.prevent
              @click="showMoreActions = !showMoreActions"
            >
              <MoreHorizontal aria-hidden="true" />
            </button>
            <div v-if="showMoreActions" class="sel-more-menu" role="menu">
              <div class="sel-more-meta tabular">已选 {{ selectionLength }} 字</div>
              <button
                type="button"
                class="sel-more-item"
                role="menuitem"
                :disabled="selectionTooLong"
                @pointerdown.prevent
                @click="analyzeSelection"
              >
                <Sparkles aria-hidden="true" />片段解读
              </button>
              <button
                type="button"
                class="sel-more-item"
                role="menuitem"
                @pointerdown.prevent
                @click="attachSelectionToResearch"
              >
                <MessageSquarePlus aria-hidden="true" />带入研究
              </button>
            </div>
          </div>
        </template>

        <template v-else>
          <button
            type="button"
            class="sel-tool-btn is-primary"
            title="无遮罩送入右侧 AI 研究侧栏附带提问，不离开当前正文"
            @pointerdown.prevent
            @click="attachSelectionToResearch"
          >
            <MessageSquarePlus aria-hidden="true" />带入研究
          </button>
          <span class="sel-tool-sep" aria-hidden="true" />
          <div class="sel-color-dots" role="group" aria-label="一键语义高亮">
            <button
              v-for="opt in ANNOTATION_COLORS"
              :key="opt.value"
              type="button"
              class="sel-color-dot-btn"
              :data-ann-color="opt.value"
              :title="`一键高亮 · ${opt.label}`"
              :aria-label="`一键高亮 · ${opt.label}`"
              :disabled="quickHighlightBusy"
              @pointerdown.prevent
              @click="quickHighlightSelection(opt.value)"
            />
          </div>
          <button
            type="button"
            class="sel-tool-btn"
            title="就地打开气泡添加高亮或个人批注"
            @pointerdown.prevent
            @click="annotateSelection"
          >
            <Highlighter aria-hidden="true" />批注
          </button>
          <span class="sel-tool-sep" aria-hidden="true" />
          <div class="sel-tool-more-wrap">
            <button
              type="button"
              class="sel-tool-btn is-icon"
              :class="{ active: showMoreActions }"
              :aria-expanded="showMoreActions"
              title="更多操作（独立片段解读卡）"
              aria-label="更多操作"
              @pointerdown.prevent
              @click="showMoreActions = !showMoreActions"
            >
              <MoreHorizontal aria-hidden="true" />
            </button>
            <div v-if="showMoreActions" class="sel-more-menu" role="menu">
              <div class="sel-more-meta tabular">已选 {{ selectionLength }} 字</div>
              <button
                type="button"
                class="sel-more-item"
                role="menuitem"
                :disabled="selectionTooLong"
                :title="selectionTooLong ? `单段精细解读上限为 ${MAX_PASSAGE_SELECTION} 字` : '打开独立片段解读与证据复核弹窗'"
                @pointerdown.prevent
                @click="analyzeSelection"
              >
                <Sparkles aria-hidden="true" />{{ selectionTooLong ? `超 ${MAX_PASSAGE_SELECTION} 字` : '独立片段解读' }}
              </button>
            </div>
          </div>
          <span class="sel-tool-count tabular">{{ selectionLength }} 字</span>
        </template>
      </div>

      <!-- 行内半透明批注与语义高亮气泡（位于正文容器之外，严守 INV-02 零码点偏移） -->
      <ReaderAnnotationPopover
        v-if="book && annotationPopoverTarget"
        :document-id="book.document_id"
        :selection="annotationPopoverTarget.selection"
        :existing="annotationPopoverTarget.existing"
        :anchor="annotationPopoverTarget.anchor"
        :initial-color="annotationPopoverTarget.initialColor"
        :chapter-title="chapterAt(catalog, annotationPopoverTarget.selection.start_offset)?.title"
        @close="annotationPopoverTarget = null"
        @changed="list => emit('annotationsChanged', list)"
        @attach-to-research="payload => { annotationPopoverTarget = null; emit('deepResearchLookup', payload) }"
      />

      <!-- 统一半透明伴读气泡（位于正文容器之外，严守 INV-02 零码点偏移） -->
      <ReaderLookupPopover
        v-if="book && popoverTarget"
        :document-id="book.document_id"
        :target="popoverTarget"
        @close="popoverTarget = null"
        @jump-reference="link => { popoverTarget = null; emit('jumpReference', link) }"
        @save-annotation="handleLookupSaveAnnotation"
        @deep-research="handleLookupDeepResearch"
        @open-world-entity="id => { popoverTarget = null; emit('openWorldEntity', id) }"
        @jump-book-quote="m => { popoverTarget = null; emit('jumpBookQuote', m) }"
        @open-engines="popoverTarget = null; emit('openEngines')"
        @usage-changed="emit('lookupUsageChanged')"
      />
    </div>
  </div>
</template>
