<script setup lang="ts">
import {
  Bookmark as BookmarkIcon, BookOpen, Check, ChevronDown, ChevronLeft, ChevronRight, Copy, CornerUpLeft,
  Globe, Highlighter, Image as ImageIcon, ListTree, Loader2, Maximize2, MessageSquarePlus, Minimize2,
  MoreHorizontal, Sparkles, Trash2, Type, X,
} from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { mediaDisplayTitle, type EpubMediaItem } from '../epubMedia'
import {
  chapterAt, documentMeta, formatCharCount, removeReadingAnnotation, saveReadingAnnotation,
  type AnnotationColor, type AnnotationStyle, type Book, type Bookmark, type Catalog, type Chapter, type Match, type Page, type QuotedRange, type ReadingAnnotation, type TextRange,
} from '../library'
import { MAX_PASSAGE_SELECTION } from '../passage'
import {
  MAX_QUICK_LOOKUP_SELECTION,
  type LocalQuoteMatch, type ReferenceLink,
} from '../quickLookup'
import type { ReadingPreferences } from '../readingPreferences'
import type { PageTextStyles, StyleBlockSpan, StyleContainerKind } from '../textStyles'
import { PagedWheelGesture } from '../utils/wheelPaging'
import MarkStylePicker from './MarkStylePicker.vue'
import ReaderAnnotationPopover from './ReaderAnnotationPopover.vue'
import ReaderInlineParts, { type ReaderTextPart } from './ReaderInlineParts.vue'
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
  pageStyles?: PageTextStyles | null
  pageMedia?: EpubMediaItem[]
  totalMediaCount?: number
  mediaBlobUrls?: Record<string, string>
  mediaLoadingIds?: Record<string, boolean>
  showReturnBanner: boolean
  loading: boolean
  error: string
  progressError: string
  preferences: ReadingPreferences
}>()

const emit = defineEmits<{
  turnPage: [offset: number, resumeAt?: number, endBefore?: number]
  jumpChapter: [offset: number]
  jumpToOffset: [offset: number]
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
  activeChapterChange: [chapterIndex: number | null]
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
const selectionRange = shallowRef<QuotedRange | null>(null)
const selectionAnchor = shallowRef<PopoverAnchorBox | null>(null)
const popoverTarget = shallowRef<LookupPopoverTarget | null>(null)
const annotationPopoverTarget = shallowRef<{
  selection: QuotedRange
  existing: ReadingAnnotation | null
  anchor: PopoverAnchorBox
  initialColor?: AnnotationColor
  initialStyle?: AnnotationStyle
} | null>(null)
const quickHighlightBusy = ref(false)
const selectionMarkApplied = ref(false)
const currentSelectionAnnotation = computed(() => {
  const sel = selectionRange.value
  if (!sel) return null
  return props.annotations.find(
    a => a.start_offset === sel.start_offset && a.end_offset === sel.end_offset,
  ) ?? null
})
const MARK_STYLE_KEY = 'subtext.mark.style.v1'
const MARK_COLOR_KEY = 'subtext.mark.color.v1'

function loadSavedMarkStyle(): AnnotationStyle {
  try {
    const raw = localStorage.getItem(MARK_STYLE_KEY)
    if (raw === 'highlight' || raw === 'underline' || raw === 'wave') return raw
  } catch { /* ignore */ }
  return 'highlight'
}

function loadSavedMarkColor(): AnnotationColor {
  try {
    const raw = localStorage.getItem(MARK_COLOR_KEY)
    if (raw === 'rose' || raw === 'amber' || raw === 'jade' || raw === 'azure' || raw === 'violet') return raw
  } catch { /* ignore */ }
  return 'jade'
}

const activeMarkStyle = ref<AnnotationStyle>(loadSavedMarkStyle())
const activeMarkColor = ref<AnnotationColor>(loadSavedMarkColor())

function setActiveMarkStyle(style: AnnotationStyle) {
  activeMarkStyle.value = style
  try { localStorage.setItem(MARK_STYLE_KEY, style) } catch { /* ignore */ }
}

function setActiveMarkColor(color: AnnotationColor) {
  activeMarkColor.value = color
  try { localStorage.setItem(MARK_COLOR_KEY, color) } catch { /* ignore */ }
}
const copiedSelection = ref(false)
let copyFeedbackTimer: number | undefined
const showMoreActions = ref(false)
const isPointerSelecting = ref(false)
const isTouchSelecting = ref(false)
let touchSelectionIdleTimer: number | undefined
let touchSelectionReadTimerA: number | undefined
let touchSelectionReadTimerB: number | undefined
let mobileLongPressTimer: number | undefined
let mobileLongPressActive = false
let mobileLongPressAnchor: { start: number; end: number } | null = null
let pendingTapClearSelection = false
let lastMobileSelectionClearedAt = -Infinity
const draggingHandle = ref<'start' | 'end' | null>(null)
const mobileSelectionHandles = ref<{
  start: { x: number; y: number; h: number }
  end: { x: number; y: number; h: number }
} | null>(null)
const subbarDimmed = ref(false)
let lastScrollTop = 0
let popoverScrollOrigin = 0
const showToc = ref(false)
const tocToggle = ref<HTMLButtonElement | null>(null)
const tocPanel = ref<HTMLElement | null>(null)
const mobileTocOpen = computed(() => props.mobile && showToc.value && Boolean(props.catalog?.chapters.length))
type SwipeHistoryEntry = {
  pageStart: number
  offset: number
}

const scrollVisibleOffset = ref<number | null>(null)
const swipeHint = ref<{ dir: 'prev' | 'next'; label: string; progress: number; blocked: boolean } | null>(null)
const swipeBackStack = ref<SwipeHistoryEntry[]>([])
const swipeForwardStack = ref<SwipeHistoryEntry[]>([])
let controlledScrollTop: number | undefined
let swipeAccumX = 0
let swipeLocked = false
let swipeCooldownUntil = 0
let swipeResetTimer: number | undefined
let swipeUnlockTimer: number | undefined
let swipeHintClearTimer: number | undefined
let toolbarInteracting = false
let toolbarInteractTimer: number | undefined

let touchStartX = 0
let touchStartY = 0
let touchStartTime = 0
let touchLastDx = 0
let touchSwipeMode: 'idle' | 'pending' | 'horizontal' | 'vertical' = 'idle'
const touchDragX = ref(0)
const touchDragging = ref(false)
const scrollPageFading = ref(false)
let scrollFadeTimer: number | undefined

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

// ---------- Koodo 风格仿真分页引擎（单页 / 双页，纯前端 CSS 多栏，零侵入后端坐标） ----------
const isPaged = computed(() => props.preferences.reading_mode === 'paged-single' || props.preferences.reading_mode === 'paged-double')
const requestedColumns = computed(() => (props.preferences.reading_mode === 'paged-double' ? 2 : 1))
const pagedHostWidth = ref(0)
const pagedHostHeight = ref(0)
const currentSpread = ref(0)
const totalPagedColumns = ref(1)
const totalPagedSpreads = ref(1)
const pagedAnimate = ref(false)
let pagedResizeObserver: ResizeObserver | null = null
let scrollResizeObserver: ResizeObserver | null = null
let pagedMeasureRaf: number | undefined
let scrollRestoreRaf: number | undefined
let pendingPagedRestoreOffset: number | null = null
let resizeAnchorOffset: number | null = null
let suppressScrollCaptureUntil = 0
let lastScrollViewportWidth = 0
const layoutSettleTimers = new Set<number>()
const pagedWheel = new PagedWheelGesture()

const pagedGeometry = computed(() => {
  const hostW = pagedHostWidth.value
  const hostH = pagedHostHeight.value
  const sideReserve = hostW >= 680 ? 84 : props.mobile ? 48 : 24
  const availW = Math.max(1, Math.floor((hostW || 760) - sideReserve))
  const availH = Math.max(1, Math.floor((hostH || 540) - 8))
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
    colWidth = Math.min(maxSingleW, availW)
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
  const drag = isPaged.value ? touchDragX.value : 0
  return {
    width: `${g.frameWidth}px`,
    height: `${g.frameHeight}px`,
    columnCount: String(g.effectiveColumns),
    // WebKit can lay out column-count: 1 with an automatic width as one vertical flow.
    columnWidth: `${g.colWidth}px`,
    columnGap: `${g.colGap}px`,
    columnFill: 'auto' as const,
    transform: `translate3d(${Math.round(-currentSpread.value * g.spreadStride + drag)}px, 0, 0)`,
  }
})

const scrollTrackStyle = computed(() => {
  if (isPaged.value) return undefined
  if (!scrollPageFading.value) return undefined
  return {
    opacity: '0.68',
    transition: 'opacity 140ms ease-out',
  }
})

const pagedLeftPageNumber = computed(() => currentSpread.value * pagedGeometry.value.effectiveColumns + 1)
const pagedRightPageNumber = computed(() =>
  pagedGeometry.value.effectiveColumns === 2 && pagedLeftPageNumber.value < totalPagedColumns.value
    ? pagedLeftPageNumber.value + 1 : null,
)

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

function measurePagedColumns() {
  if (!isPaged.value || !pagedTrack.value || !props.page || !prose.value) return
  const g = pagedGeometry.value
  const trackLeft = pagedTrack.value.getBoundingClientRect().left
  const lastCharacter = Array.from(props.page.text.trimEnd()).length - 1
  const lastText = measureCharacters()?.(lastCharacter)
  const figures = prose.value.querySelectorAll('.reader-media-figure')
  const lastFigure = figures.item(figures.length - 1)
  const rightmost = Math.max(trackLeft, lastText?.left ?? trackLeft,
    ...Array.from(lastFigure?.getClientRects() ?? [], rect => rect.left))
  const cols = Math.max(1, Math.floor((rightmost - trackLeft + 2) / g.colStride) + 1)
  const spreads = Math.max(1, Math.ceil(cols / g.effectiveColumns))
  totalPagedColumns.value = cols
  totalPagedSpreads.value = spreads
}

function setPagedSpread(target: number, animate = true, knownOffset?: number) {
  const prevSpread = currentSpread.value
  const clamped = Math.max(0, Math.min(Math.max(0, totalPagedSpreads.value - 1), target))
  pagedAnimate.value = animate
  currentSpread.value = clamped
  resetViewportNativeScroll()
  if (knownOffset !== undefined) {
    scrollVisibleOffset.value = knownOffset
  } else if (props.page) {
    scrollVisibleOffset.value = visibleOffset() ?? props.page.start_offset
  }
}

function turnVisualPage(dir: 'prev' | 'next') {
  if (props.loading || !props.page || !isPaged.value || pendingPagedRestoreOffset !== null) return
  resizeAnchorOffset = null
  clearSelectionAndPopover()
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
      emit('turnPage', props.page.previous_offset, targetBefore, props.page.start_offset)
    }
  }
}

function schedulePagedMeasure(preserveOffset?: number | null) {
  const page = props.page
  if (!isPaged.value || !page) return
  if (preserveOffset !== undefined && preserveOffset !== null) {
    pendingPagedRestoreOffset = preserveOffset
  }
  if (pagedMeasureRaf !== undefined) window.cancelAnimationFrame(pagedMeasureRaf)
  const frame = window.requestAnimationFrame(async () => {
    const host = pagedCanvasHost.value
    if (host && host.clientWidth > 0 && host.clientHeight > 0) {
      pagedHostWidth.value = host.clientWidth
      pagedHostHeight.value = host.clientHeight
    }
    await nextTick() // 用已应用到分栏 DOM 的尺寸测量正文。
    if (pagedMeasureRaf !== frame) return
    pagedMeasureRaf = undefined
    if (!isPaged.value || props.page !== page || !host?.clientWidth || !host.clientHeight) return
    measurePagedColumns()
    const restore = pendingPagedRestoreOffset
    pendingPagedRestoreOffset = null
    if (restore !== null && restore >= page.start_offset && restore < page.end_offset) {
      const g = pagedGeometry.value
      const start = pagedTrack.value?.getBoundingClientRect().left ?? 0
      const bounds = measureCharacters()?.(restore - page.start_offset)
      const column = bounds ? Math.max(0, Math.floor((bounds.left - start + 2) / g.colStride)) : 0
      setPagedSpread(Math.floor(column / g.effectiveColumns), false, restore)
    } else if (currentSpread.value >= totalPagedSpreads.value) {
      setPagedSpread(Math.max(0, totalPagedSpreads.value - 1), false)
    } else {
      scrollVisibleOffset.value = visibleOffset() ?? page.start_offset
    }
  })
  pagedMeasureRaf = frame
}

function clearLayoutSettleTimers() {
  if (scrollRestoreRaf !== undefined) {
    window.cancelAnimationFrame(scrollRestoreRaf)
    scrollRestoreRaf = undefined
  }
  for (const id of layoutSettleTimers) window.clearTimeout(id)
  layoutSettleTimers.clear()
}

function captureResizeAnchor(): number | null {
  const page = props.page
  if (!page) return null
  if (resizeAnchorOffset !== null && resizeAnchorOffset >= page.start_offset && resizeAnchorOffset < page.end_offset) {
    return resizeAnchorOffset
  }
  const candidate = pendingPagedRestoreOffset ?? scrollVisibleOffset.value ?? visibleOffset() ?? page.start_offset
  const clamped = Math.min(Math.max(page.start_offset, candidate), Math.max(page.start_offset, page.end_offset - 1))
  resizeAnchorOffset = clamped
  return clamped
}

function restoreScrollAnchor(anchor: number) {
  const region = scrollRegion.value
  const page = props.page
  if (!region || !page || isPaged.value) return
  if (anchor <= page.start_offset) {
    region.scrollTop = 0
    controlledScrollTop = region.scrollTop
    scrollVisibleOffset.value = page.start_offset
    return
  }
  const bounds = measureCharacters()?.(anchor - page.start_offset)
  if (!bounds) return
  const targetTop = Math.max(0, Math.round(region.scrollTop + bounds.top - region.getBoundingClientRect().top))
  region.scrollTop = targetTop
  controlledScrollTop = region.scrollTop
  scrollVisibleOffset.value = anchor
}

function scheduleScrollAnchorRestore(withSettle = false) {
  const page = props.page
  if (isPaged.value || !page) return
  const anchor = captureResizeAnchor()
  if (anchor === null) return
  suppressScrollCaptureUntil = Math.max(suppressScrollCaptureUntil, performance.now() + (withSettle ? 650 : 420))
  clearLayoutSettleTimers()
  const apply = () => {
    if (isPaged.value || props.page !== page || resizeAnchorOffset === null) return
    const region = scrollRegion.value
    if (region) {
      lastScrollViewportWidth = region.clientWidth
    }
    restoreScrollAnchor(resizeAnchorOffset)
  }
  scrollRestoreRaf = window.requestAnimationFrame(() => {
    scrollRestoreRaf = undefined
    apply()
  })
  if (withSettle) {
    for (const delay of [140, 340]) {
      const id = window.setTimeout(() => {
        layoutSettleTimers.delete(id)
        apply()
      }, delay)
      layoutSettleTimers.add(id)
    }
  }
}

function setupScrollObserver() {
  scrollResizeObserver?.disconnect()
  scrollResizeObserver = null
  if (isPaged.value || typeof ResizeObserver === 'undefined') return
  const region = scrollRegion.value
  if (!region) return
  lastScrollViewportWidth = region.clientWidth
  scrollResizeObserver = new ResizeObserver(() => {
    if (isPaged.value) return
    const w = region.clientWidth
    const h = region.clientHeight
    if (w <= 0 || h <= 0) return
    const prevW = lastScrollViewportWidth
    lastScrollViewportWidth = w
    // 仅宽度变化会导致正文换行重排（如手机横竖屏切换 / 侧栏显隐）；
    // 纯高度微调（如 Safari 滑动时地址栏伸缩）不触发强行回弹，避免与用户手势抢滚动。
    if (prevW > 0 && Math.abs(w - prevW) >= 4) {
      scheduleScrollAnchorRestore(true)
    }
  })
  scrollResizeObserver.observe(region)
}

function setupPagedObserver() {
  pagedResizeObserver?.disconnect()
  pagedResizeObserver = null
  if (!isPaged.value || typeof ResizeObserver === 'undefined') return
  const host = pagedCanvasHost.value
  if (!host) return
  pagedResizeObserver = new ResizeObserver(entries => {
    const entry = entries[0]
    if (!entry) return
    const w = Math.round(entry.contentRect.width)
    const h = Math.round(entry.contentRect.height)
    if (w <= 0 || h <= 0) return
    if (w === pagedHostWidth.value && h === pagedHostHeight.value) return
    captureResizeAnchor()
    preservePagedLayout()
  })
  pagedResizeObserver.observe(host)
}

function preservePagedLayout() {
  schedulePagedMeasure(resizeAnchorOffset ?? pendingPagedRestoreOffset ?? scrollVisibleOffset.value ?? props.page?.start_offset)
}

function handleOrientationRelayout() {
  const page = props.page
  if (!page) return
  captureResizeAnchor()
  if (isPaged.value) {
    clearLayoutSettleTimers()
    preservePagedLayout()
    for (const delay of [140, 340]) {
      const id = window.setTimeout(() => {
        layoutSettleTimers.delete(id)
        if (isPaged.value && props.page === page) preservePagedLayout()
      }, delay)
      layoutSettleTimers.add(id)
    }
    return
  }
  scheduleScrollAnchorRestore(true)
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
  if (props.mobile) return Boolean(selectionRange.value)
  const anchor = selectionAnchor.value
  if (!anchor) return false
  return anchor.bottom >= 46 && anchor.top <= anchor.containerHeight - 8
})

function markToolbarInteraction() {
  toolbarInteracting = true
  if (toolbarInteractTimer !== undefined) window.clearTimeout(toolbarInteractTimer)
  toolbarInteractTimer = window.setTimeout(() => {
    toolbarInteractTimer = undefined
    toolbarInteracting = false
  }, 220)
}

function fallbackAnchorBox(): PopoverAnchorBox | null {
  const wrap = readerMainWrap.value
  if (!wrap) return null
  const rect = wrap.getBoundingClientRect()
  return {
    top: Math.max(60, rect.height * 0.45),
    bottom: Math.max(84, rect.height * 0.45 + 24),
    left: rect.width * 0.25,
    right: rect.width * 0.75,
    containerWidth: rect.width,
    containerHeight: rect.height,
  }
}

const selectionToolbarStyle = computed(() => {
  const anchor = selectionAnchor.value
  if (!anchor) return {}
  const barWidth = canQuickLookupSelection.value ? 344 : 300
  const centerX = (anchor.left + anchor.right) / 2
  const left = Math.max(12, Math.min(centerX - barWidth / 2, anchor.containerWidth - barWidth - 12))
  const preferAbove = anchor.top >= 116
  if (preferAbove) {
    return {
      left: `${Math.round(left)}px`,
      top: `${Math.round(Math.max(48, Math.min(anchor.containerHeight - 88, anchor.top - 84)))}px`,
    }
  }
  return {
    left: `${Math.round(left)}px`,
    top: `${Math.round(Math.max(48, Math.min(anchor.containerHeight - 88, anchor.bottom + 10)))}px`,
  }
})

const readingOffset = computed(() => props.selectedMatch?.start_offset ?? scrollVisibleOffset.value ?? props.page?.start_offset ?? 0) // 目录和导读共用当前阅读码点。
const currentChapter = computed(() => chapterAt(props.catalog, readingOffset.value)) // 用阅读位置高亮对应目录条目。
const tocChapters = computed(() => props.catalog?.navigation ?? props.catalog?.chapters ?? []) // 显示 EPUB 原书目录的顺序与分组。

watch(() => props.page, () => { // 换书和换页时重算目录高亮位置。
  scrollVisibleOffset.value = null
  pendingPagedRestoreOffset = null
  resizeAnchorOffset = null
  clearLayoutSettleTimers()
  currentSpread.value = 0
  pagedAnimate.value = false
  touchDragging.value = false
  touchDragX.value = 0
  if (!isPaged.value && scrollPageFading.value) {
    if (scrollFadeTimer !== undefined) window.clearTimeout(scrollFadeTimer)
    window.requestAnimationFrame(() => {
      scrollPageFading.value = false
    })
  }
})

type RenderSepUnit = {
  kind: 'sep'
  key: string
  text: string
}

type RenderPlainUnit = {
  kind: 'plain'
  key: string
  parts: ReaderTextPart[]
}

type RenderBlockUnit = {
  kind: 'block'
  key: string
  block: StyleBlockSpan
  sceneBreakBefore: boolean
  mediaBefore: EpubMediaItem[]
  parts: ReaderTextPart[]
}

type RenderContainerItem =
  | RenderSepUnit
  | {
    kind: 'block'
    key: string
    block: StyleBlockSpan
    mediaBefore: EpubMediaItem[]
    parts: ReaderTextPart[]
  }

type RenderContainerUnit = {
  kind: 'container'
  key: string
  containerKind: StyleContainerKind
  sceneBreakBefore: boolean
  mediaBefore: EpubMediaItem[]
  items: RenderContainerItem[]
}

type RenderUnit = RenderSepUnit | RenderPlainUnit | RenderBlockUnit | RenderContainerUnit

function styleBlockClasses(block: StyleBlockSpan, insideContainer: boolean): string[] {
  const classes = ['corpus-block']
  if (block.kind === 'body') {
    classes.push(insideContainer ? 'is-container-body' : 'is-body-para')
  } else {
    classes.push(`is-${block.kind}`)
  }
  if (block.kind === 'heading' && block.level > 0) {
    classes.push(`is-h${Math.min(4, Math.max(1, block.level))}`)
  }
  if (block.align === 'center') classes.push('is-align-center')
  else if (block.align === 'right') classes.push('is-align-right')
  return classes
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

const renderUnits = computed<RenderUnit[]>(() => {
  const page = props.page
  if (!page) return []
  const pageStart = page.start_offset
  const pageEnd = page.end_offset
  const points = Array.from(page.text)

  const match = props.selectedMatch
  const active = match && match.start_offset >= pageStart && match.end_offset <= pageEnd
    ? { start: match.start_offset, end: match.end_offset } : null
  const customSel = props.mobile && selectionRange.value && !selectionMarkApplied.value
    ? {
      start: Math.max(selectionRange.value.start_offset, pageStart),
      end: Math.min(selectionRange.value.end_offset, pageEnd),
    }
    : null
  const mobileCustomSel = customSel && customSel.start < customSel.end ? customSel : null
  const visibleAnnotations = props.annotations.flatMap(note => {
    const start = Math.max(note.start_offset, pageStart)
    const end = Math.min(note.end_offset, pageEnd)
    return note.quote !== null && start < end ? [{ start, end, note }] : []
  })
  const visibleRefs = props.pageReferences.flatMap(link => {
    const start = Math.max(link.source_start, pageStart)
    const end = Math.min(link.source_end, pageEnd)
    return start < end ? [{ start, end, link }] : []
  })

  const stylesForDoc = props.pageStyles && props.pageStyles.document_id === props.book?.document_id
    ? props.pageStyles
    : null
  const visibleInlines = (stylesForDoc?.inlines ?? []).flatMap(span => {
    const start = Math.max(span.start_offset, pageStart)
    const end = Math.min(span.end_offset, pageEnd)
    const tokens = span.styles.split(',').filter(Boolean)
    return start < end && tokens.length ? [{ start, end, tokens }] : []
  })
  const visibleBlocks: StyleBlockSpan[] = []
  let prevBlockEnd = pageStart
  for (const rawBlock of stylesForDoc?.blocks ?? []) {
    const start = Math.max(rawBlock.start_offset, pageStart, prevBlockEnd)
    const end = Math.min(rawBlock.end_offset, pageEnd)
    if (start >= end) continue
    visibleBlocks.push({ ...rawBlock, start_offset: start, end_offset: end })
    prevBlockEnd = end
  }

  const inlineMediaOffsets = Array.from(pageMediaByOffset.value.keys()).filter(
    off => off >= pageStart && off < pageEnd,
  )
  const paraGapEnabled = (props.preferences.paragraph_spacing ?? 0) > 0.001
  const paraLeadOffsets = new Set<number>()
  if (paraGapEnabled) {
    for (let i = 1; i < points.length; i += 1) {
      if (points[i - 1] === '\n' && points[i] !== '\n') {
        paraLeadOffsets.add(pageStart + i)
      }
    }
  }

  const sliceParts = (
    segStart: number,
    segEnd: number,
    options: { allowParaLead: boolean; skipLeadingMedia: boolean },
  ): ReaderTextPart[] => {
    if (segEnd <= segStart) return []
    const cutSet = new Set<number>([segStart, segEnd])
    if (active && active.end > segStart && active.start < segEnd) {
      cutSet.add(Math.max(active.start, segStart))
      cutSet.add(Math.min(active.end, segEnd))
    }
    if (mobileCustomSel && mobileCustomSel.end > segStart && mobileCustomSel.start < segEnd) {
      cutSet.add(Math.max(mobileCustomSel.start, segStart))
      cutSet.add(Math.min(mobileCustomSel.end, segEnd))
    }
    for (const r of visibleAnnotations) {
      if (r.end > segStart && r.start < segEnd) {
        cutSet.add(Math.max(r.start, segStart))
        cutSet.add(Math.min(r.end, segEnd))
      }
    }
    for (const r of visibleRefs) {
      if (r.end > segStart && r.start < segEnd) {
        cutSet.add(Math.max(r.start, segStart))
        cutSet.add(Math.min(r.end, segEnd))
      }
    }
    for (const inl of visibleInlines) {
      if (inl.end > segStart && inl.start < segEnd) {
        cutSet.add(Math.max(inl.start, segStart))
        cutSet.add(Math.min(inl.end, segEnd))
      }
    }
    for (const off of inlineMediaOffsets) {
      if (off >= segStart && off < segEnd && !(options.skipLeadingMedia && off === segStart)) {
        cutSet.add(off)
      }
    }
    if (options.allowParaLead) {
      for (const off of paraLeadOffsets) {
        if (off > segStart && off < segEnd) cutSet.add(off)
      }
    }

    const cuts = Array.from(cutSet).sort((a, b) => a - b)
    const parts: ReaderTextPart[] = []
    for (let i = 0; i + 1 < cuts.length; i += 1) {
      const s = cuts[i]!
      const e = cuts[i + 1]!
      if (e <= s) continue
      const isAct = Boolean(active && s >= active.start && e <= active.end)
      const isCustomSel = Boolean(mobileCustomSel && s >= mobileCustomSel.start && e <= mobileCustomSel.end)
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
      const mediaBefore = options.skipLeadingMedia && s === segStart
        ? []
        : (pageMediaByOffset.value.get(s) ?? [])
      const styleSet = new Set<string>()
      for (const inl of visibleInlines) {
        if (s >= inl.start && e <= inl.end) {
          for (const tok of inl.tokens) {
            // 文内脚注角标已有专属徽章样式，避免与行内 badge 双重加框
            if (tok === 'badge' && refHit) continue
            styleSet.add(`is-s-${tok}`)
          }
        }
      }
      parts.push({
        start: s,
        end: e,
        text: points.slice(s - pageStart, e - pageStart).join(''),
        active: isAct,
        customSelected: isCustomSel,
        annotation: chosenAnn,
        refLink: refHit,
        mediaBefore,
        paraLeadBefore: options.allowParaLead && s > segStart && paraLeadOffsets.has(s) && mediaBefore.length === 0,
        inlineClasses: Array.from(styleSet),
      })
    }
    return parts
  }

  // 无块级样式时直接走轻量纯文本路径（仍保留全部行内样式、批注、脚注与插图）
  if (!visibleBlocks.length) {
    return [{
      kind: 'plain',
      key: `plain-${pageStart}`,
      parts: sliceParts(pageStart, pageEnd, { allowParaLead: true, skipLeadingMedia: false }),
    }]
  }

  const units: RenderUnit[] = []
  const isNewlineOnly = (s: number, e: number): boolean => {
    for (let off = s; off < e; off += 1) {
      const ch = points[off - pageStart]
      if (ch !== '\n' && ch !== '\r') return false
    }
    return true
  }

  const pushGap = (gapStart: number, gapEnd: number, afterBlock: boolean, beforeBlock: boolean) => {
    if (gapEnd <= gapStart) return
    let cur = gapStart
    if (afterBlock) {
      let leadEnd = cur
      while (leadEnd < gapEnd && points[leadEnd - pageStart] === '\n' && !pageMediaByOffset.value.has(leadEnd)) {
        leadEnd += 1
      }
      if (leadEnd > cur) {
        units.push({
          kind: 'sep',
          key: `sep-${cur}`,
          text: points.slice(cur - pageStart, leadEnd - pageStart).join(''),
        })
        cur = leadEnd
      }
    }
    if (cur >= gapEnd) return

    let trailStart = gapEnd
    if (beforeBlock) {
      while (trailStart > cur && points[trailStart - 1 - pageStart] === '\n' && !pageMediaByOffset.value.has(trailStart - 1)) {
        trailStart -= 1
      }
    }
    if (trailStart > cur) {
      units.push({
        kind: 'plain',
        key: `plain-${cur}`,
        parts: sliceParts(cur, trailStart, { allowParaLead: true, skipLeadingMedia: false }),
      })
    }
    if (gapEnd > trailStart) {
      units.push({
        kind: 'sep',
        key: `sep-${trailStart}`,
        text: points.slice(trailStart - pageStart, gapEnd - pageStart).join(''),
      })
    }
  }

  let cursor = pageStart
  for (let i = 0; i < visibleBlocks.length; i += 1) {
    const blk = visibleBlocks[i]!
    pushGap(cursor, blk.start_offset, i > 0, true)

    if (blk.container_kind && blk.container_group > 0) {
      let lastIdx = i
      while (lastIdx + 1 < visibleBlocks.length) {
        const nextBlk = visibleBlocks[lastIdx + 1]!
        if (
          nextBlk.container_kind !== blk.container_kind
          || nextBlk.container_group !== blk.container_group
          || !isNewlineOnly(visibleBlocks[lastIdx]!.end_offset, nextBlk.start_offset)
        ) {
          break
        }
        lastIdx += 1
      }

      const items: RenderContainerItem[] = []
      const containerMediaBefore = pageMediaByOffset.value.get(blk.start_offset) ?? []
      for (let m = i; m <= lastIdx; m += 1) {
        const member = visibleBlocks[m]!
        if (m > i) {
          const prevEnd = visibleBlocks[m - 1]!.end_offset
          if (member.start_offset > prevEnd) {
            items.push({
              kind: 'sep',
              key: `csep-${prevEnd}`,
              text: points.slice(prevEnd - pageStart, member.start_offset - pageStart).join(''),
            })
          }
        }
        const memberMediaBefore = m === i ? [] : (pageMediaByOffset.value.get(member.start_offset) ?? [])
        items.push({
          kind: 'block',
          key: `cblk-${member.start_offset}`,
          block: member,
          mediaBefore: memberMediaBefore,
          parts: sliceParts(member.start_offset, member.end_offset, { allowParaLead: false, skipLeadingMedia: true }),
        })
      }

      units.push({
        kind: 'container',
        key: `ctn-${blk.start_offset}-${blk.container_group}`,
        containerKind: blk.container_kind,
        sceneBreakBefore: Boolean(blk.scene_break_before),
        mediaBefore: containerMediaBefore,
        items,
      })
      cursor = visibleBlocks[lastIdx]!.end_offset
      i = lastIdx
    } else {
      const mediaBefore = pageMediaByOffset.value.get(blk.start_offset) ?? []
      units.push({
        kind: 'block',
        key: `blk-${blk.start_offset}`,
        block: blk,
        sceneBreakBefore: Boolean(blk.scene_break_before),
        mediaBefore,
        parts: sliceParts(blk.start_offset, blk.end_offset, { allowParaLead: false, skipLeadingMedia: true }),
      })
      cursor = blk.end_offset
    }
  }

  pushGap(cursor, pageEnd, true, false)
  return units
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
  if (props.mobile) return
  if (props.loading) {
    selectionRange.value = null
    selectionAnchor.value = null
    showMoreActions.value = false
    return
  }
  const next = getSelectionRange()
  if (!next && toolbarInteracting && selectionRange.value) {
    return
  }
  if (
    !next
    || next.start_offset !== selectionRange.value?.start_offset
    || next.end_offset !== selectionRange.value?.end_offset
  ) {
    showMoreActions.value = false
  }
  selectionRange.value = next
  selectionAnchor.value = next ? (readSelectionAnchor() ?? fallbackAnchorBox()) : null
}

function caretOffsetAtPoint(clientX: number, clientY: number, strict = false): number | null {
  const page = props.page
  const root = prose.value
  if (!page || !root) return null

  const corpusNodes = collectCorpusTextNodes(root)
  if (!corpusNodes.length) return null

  const doc = document as Document & {
    caretRangeFromPoint?: (x: number, y: number) => Range | null
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null
  }
  let targetNode: Node | null = null
  let localOffset = 0
  if (typeof doc.caretRangeFromPoint === 'function') {
    const r = doc.caretRangeFromPoint(clientX, clientY)
    if (r) {
      targetNode = r.startContainer
      localOffset = r.startOffset
    }
  } else if (typeof doc.caretPositionFromPoint === 'function') {
    const pos = doc.caretPositionFromPoint(clientX, clientY)
    if (pos) {
      targetNode = pos.offsetNode
      localOffset = pos.offset
    }
  }
  if (targetNode && root.contains(targetNode) && !isInsideNonCorpus(targetNode)) {
    if (targetNode.nodeType !== Node.TEXT_NODE) {
      const child = targetNode.childNodes[Math.min(localOffset, Math.max(0, targetNode.childNodes.length - 1))]
      if (child && child.nodeType === Node.TEXT_NODE) {
        targetNode = child
        localOffset = 0
      } else {
        targetNode = null
      }
    }
    if (targetNode && targetNode.nodeType === Node.TEXT_NODE) {
      let cpBefore = 0
      for (const item of corpusNodes) {
        if (item.node === targetNode) {
          const clampedLocal = Math.max(0, Math.min(item.node.data.length, localOffset))
          const insideCp = Array.from(item.node.data.slice(0, clampedLocal)).length
          return Math.max(page.start_offset, Math.min(page.end_offset, page.start_offset + cpBefore + insideCp))
        }
        cpBefore += Array.from(item.node.data).length
      }
    }
  }

  // 几何兜底：iOS Safari 在 -webkit-user-select: none 下 caretRangeFromPoint 可能返回 null，
  // 直接基于 Range.getBoundingClientRect() 精确命中离手指最近的语料字符，不受系统选区限制。
  const range = document.createRange()
  const measurePass = (padY: number): number | null => {
    let bestOffset: number | null = null
    let bestScore = Infinity
    let bestDy = Infinity
    let bestDx = Infinity
    let cpBefore = 0

    for (const item of corpusNodes) {
      const data = item.node.data
      const nodeCpLen = Array.from(data).length
      if (!data.length) continue
      range.selectNodeContents(item.node)
      const nodeRect = range.getBoundingClientRect()
      if (nodeRect.height <= 0 || clientY < nodeRect.top - padY || clientY > nodeRect.bottom + padY) {
        cpBefore += nodeCpLen
        continue
      }

      let utf16 = 0
      let cpIdx = 0
      for (const ch of data) {
        const chUtf16Len = ch.length
        if (ch !== '\n' && ch !== '\r') {
          range.setStart(item.node, utf16)
          range.setEnd(item.node, utf16 + chUtf16Len)
          const r = range.getBoundingClientRect()
          if (r.width > 0 || r.height > 0) {
            const dy = clientY < r.top ? r.top - clientY : clientY > r.bottom ? clientY - r.bottom : 0
            const dx = clientX < r.left ? r.left - clientX : clientX > r.right ? clientX - r.right : 0
            const score = dy * 8 + dx
            const absChar = page.start_offset + cpBefore + cpIdx
            const resolved = !strict && clientX >= r.left + r.width * 0.5 ? absChar + 1 : absChar
            if (dy === 0 && dx === 0) {
              return Math.max(page.start_offset, Math.min(page.end_offset, resolved))
            }
            if (score < bestScore) {
              bestScore = score
              bestDy = dy
              bestDx = dx
              bestOffset = resolved
            }
          }
        }
        utf16 += chUtf16Len
        cpIdx += 1
      }
      cpBefore += nodeCpLen
    }

    if (bestOffset === null) return null
    if (strict && (bestDy > 14 || bestDx > 24)) return null
    return Math.max(page.start_offset, Math.min(page.end_offset, bestOffset))
  }

  return measurePass(strict ? 16 : 36) ?? (strict ? null : measurePass(120))
}

function updateMobileSelectionHandles() {
  if (!props.mobile || !props.page || !selectionRange.value || !readerMainWrap.value || popoverTarget.value || annotationPopoverTarget.value) {
    mobileSelectionHandles.value = null
    return
  }
  const page = props.page
  const sel = selectionRange.value
  const points = Array.from(page.text)
  let relStart = Math.max(0, sel.start_offset - page.start_offset)
  let relEnd = Math.min(points.length, sel.end_offset - page.start_offset)
  while (relStart < relEnd && (points[relStart] === '\n' || points[relStart] === '\r')) relStart += 1
  while (relEnd > relStart && (points[relEnd - 1] === '\n' || points[relEnd - 1] === '\r')) relEnd -= 1
  if (relEnd <= relStart) {
    mobileSelectionHandles.value = null
    return
  }
  const measure = measureCharacters()
  if (!measure) {
    mobileSelectionHandles.value = null
    return
  }
  const startRect = measure(relStart)
  const endRect = measure(relEnd - 1)
  if (!startRect || !endRect) {
    mobileSelectionHandles.value = null
    return
  }
  const wrapRect = readerMainWrap.value.getBoundingClientRect()
  const sx = startRect.left - wrapRect.left
  const sy = startRect.top - wrapRect.top
  const sh = Math.max(18, startRect.height)
  const ex = endRect.right - wrapRect.left
  const ey = endRect.top - wrapRect.top
  const eh = Math.max(18, endRect.height)
  if (ey + eh < 0 || sy > wrapRect.height) {
    mobileSelectionHandles.value = null
    return
  }
  mobileSelectionHandles.value = {
    start: { x: Math.max(6, Math.min(wrapRect.width - 6, sx)), y: sy, h: sh },
    end: { x: Math.max(6, Math.min(wrapRect.width - 6, ex)), y: ey, h: eh },
  }
}

function setMobileSelection(rawStart: number, rawEnd: number) {
  const page = props.page
  if (!page) return
  const points = Array.from(page.text)
  let relStart = Math.max(0, Math.min(points.length, Math.min(rawStart, rawEnd) - page.start_offset))
  let relEnd = Math.max(0, Math.min(points.length, Math.max(rawStart, rawEnd) - page.start_offset))
  while (relStart < relEnd && (points[relStart] === '\n' || points[relStart] === '\r')) relStart += 1
  while (relEnd > relStart && (points[relEnd - 1] === '\n' || points[relEnd - 1] === '\r')) relEnd -= 1
  if (relEnd <= relStart) return
  const quote = points.slice(relStart, relEnd).join('')
  if (!quote.trim()) return
  const startOffset = page.start_offset + relStart
  const endOffset = page.start_offset + relEnd
  if (selectionRange.value?.start_offset === startOffset && selectionRange.value?.end_offset === endOffset) return
  showMoreActions.value = false
  copiedSelection.value = false
  selectionMarkApplied.value = false
  selectionRange.value = { start_offset: startOffset, end_offset: endOffset, quote }
  selectionAnchor.value = fallbackAnchorBox()
  void nextTick(updateMobileSelectionHandles)
}

function selectWordAtOffset(absOffset: number): { start: number; end: number } | null {
  const page = props.page
  if (!page) return null
  const points = Array.from(page.text)
  if (!points.length) return null
  let rel = Math.max(0, Math.min(points.length - 1, absOffset - page.start_offset))
  if (points[rel] === '\n' && rel > 0) rel -= 1
  if (points[rel] === '\n' && rel + 1 < points.length) rel += 1
  if (points[rel] === '\n') return null

  let paraStart = rel
  while (paraStart > 0 && points[paraStart - 1] !== '\n') paraStart -= 1
  let paraEnd = rel + 1
  while (paraEnd < points.length && points[paraEnd] !== '\n') paraEnd += 1

  const paraText = points.slice(paraStart, paraEnd).join('')
  const targetCpInPara = rel - paraStart
  let pickStart = rel
  let pickEnd = Math.min(paraEnd, rel + 1)

  const SegmenterCtor = (Intl as unknown as {
    Segmenter?: new (loc: string, opt: { granularity: string }) => {
      segment: (s: string) => Iterable<{ segment: string; index: number; isWordLike?: boolean }>
    }
  }).Segmenter
  if (SegmenterCtor) {
    try {
      const seg = new SegmenterCtor('zh-CN', { granularity: 'word' })
      let cpCursor = 0
      for (const part of seg.segment(paraText)) {
        const partLen = Array.from(part.segment).length
        const partEnd = cpCursor + partLen
        if (targetCpInPara >= cpCursor && targetCpInPara < partEnd) {
          if (part.isWordLike || part.segment.trim()) {
            pickStart = paraStart + cpCursor
            pickEnd = paraStart + partEnd
          }
          break
        }
        cpCursor = partEnd
      }
    } catch {
      // 忽略分词器异常，退回单字
    }
  }

  const startAbs = page.start_offset + pickStart
  const endAbs = page.start_offset + pickEnd
  setMobileSelection(startAbs, endAbs)
  return { start: startAbs, end: endAbs }
}

function startHandleDrag(which: 'start' | 'end', event: TouchEvent) {
  if (!props.mobile || !selectionRange.value) return
  if (event.touches.length !== 1) return
  draggingHandle.value = which
  isTouchSelecting.value = true
  showMoreActions.value = false
  clearTouchSwipe()
}

function moveHandleDrag(event: TouchEvent) {
  const which = draggingHandle.value
  const sel = selectionRange.value
  if (!which || !sel || event.touches.length !== 1) return
  const touch = event.touches[0]!
  const sampleY = which === 'end' ? touch.clientY - 16 : touch.clientY + 6
  const off = caretOffsetAtPoint(touch.clientX, sampleY)
  if (off === null) return

  if (which === 'start') {
    if (off < sel.end_offset) {
      setMobileSelection(off, sel.end_offset)
    } else if (off > sel.end_offset) {
      draggingHandle.value = 'end'
      setMobileSelection(sel.end_offset, off)
    }
  } else {
    if (off > sel.start_offset) {
      setMobileSelection(sel.start_offset, off)
    } else if (off < sel.start_offset) {
      draggingHandle.value = 'start'
      setMobileSelection(off, sel.start_offset)
    }
  }
}

function endHandleDrag() {
  if (!draggingHandle.value) return
  draggingHandle.value = null
  isTouchSelecting.value = false
  void nextTick(updateMobileSelectionHandles)
}

async function copySelection() {
  const selection = getSelectionRange() ?? selectionRange.value
  if (!selection?.quote) return
  let ok = false
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(selection.quote)
      ok = true
    }
  } catch {
    // 非 HTTPS 局域网环境自动走 execCommand 兜底
  }
  if (!ok) {
    try {
      const area = document.createElement('textarea')
      area.value = selection.quote
      area.setAttribute('readonly', 'true')
      area.style.position = 'fixed'
      area.style.opacity = '0'
      area.style.left = '-9999px'
      document.body.appendChild(area)
      area.select()
      area.setSelectionRange(0, area.value.length)
      ok = document.execCommand('copy')
      document.body.removeChild(area)
    } catch {
      ok = false
    }
  }
  if (ok) {
    copiedSelection.value = true
    if (copyFeedbackTimer !== undefined) window.clearTimeout(copyFeedbackTimer)
    copyFeedbackTimer = window.setTimeout(() => {
      copyFeedbackTimer = undefined
      copiedSelection.value = false
    }, 1200)
  }
}

function handleProsePointerDown(event: PointerEvent) {
  if (event.button !== 0) return
  showMoreActions.value = false
  if (selectionMarkApplied.value) {
    clearSelectionAndPopover()
  }
  if (event.pointerType === 'touch' || props.mobile) return
  isPointerSelecting.value = true
}

function handleGlobalTouchStart(event: TouchEvent) {
  if (!props.mobile) return
  const target = event.target instanceof Element ? event.target : null
  if (!target?.closest('.selection-toolbar')) {
    toolbarInteracting = false
    if (toolbarInteractTimer !== undefined) {
      window.clearTimeout(toolbarInteractTimer)
      toolbarInteractTimer = undefined
    }
  }
}

function handleGlobalTouchEnd() {
  // 手机端选词统一由自定义长按与拖拽手柄驱动
}

function handleGlobalPointerUp() {
  if (!isPointerSelecting.value) return
  isPointerSelecting.value = false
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
  const anchor = readSelectionAnchor() ?? selectionAnchor.value ?? fallbackAnchorBox()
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
  if (selectionRange.value) lastMobileSelectionClearedAt = performance.now()
  window.getSelection()?.removeAllRanges()
  selectionRange.value = null
  selectionAnchor.value = null
  mobileSelectionHandles.value = null
  draggingHandle.value = null
  mobileLongPressActive = false
  mobileLongPressAnchor = null
  isTouchSelecting.value = false
  popoverTarget.value = null
  annotationPopoverTarget.value = null
  showMoreActions.value = false
  copiedSelection.value = false
  selectionMarkApplied.value = false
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

async function quickHighlightSelection(color: AnnotationColor, style: AnnotationStyle = activeMarkStyle.value) {
  if (props.loading || quickHighlightBusy.value || !props.book) return
  setActiveMarkColor(color)
  setActiveMarkStyle(style)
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
      style,
    )
    emit('annotationsChanged', updated)
    // 立即在正文中展现刚划好的高亮/直线/波浪线（隐藏蓝色选区遮罩），同时保留底部操作栏方便继续切样式或换色
    selectionRange.value = selection
    selectionMarkApplied.value = true
    mobileSelectionHandles.value = null
    window.getSelection()?.removeAllRanges()
  } finally {
    quickHighlightBusy.value = false
  }
}

async function removeSelectionMark() {
  if (props.loading || quickHighlightBusy.value || !props.book || !selectionRange.value) return
  quickHighlightBusy.value = true
  try {
    const updated = await removeReadingAnnotation(props.book.document_id, selectionRange.value)
    emit('annotationsChanged', updated)
    clearSelectionAndPopover()
  } finally {
    quickHighlightBusy.value = false
  }
}

function handleToolbarSelectStyle(style: AnnotationStyle) {
  const color = currentSelectionAnnotation.value?.color ?? activeMarkColor.value
  void quickHighlightSelection(color, style)
}

function handleToolbarSelectColor(color: AnnotationColor) {
  const style = currentSelectionAnnotation.value?.style ?? activeMarkStyle.value
  void quickHighlightSelection(color, style)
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
  const anchor = readSelectionAnchor() ?? selectionAnchor.value ?? fallbackAnchorBox()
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
      initialColor: existing?.color ?? activeMarkColor.value,
      initialStyle: existing?.style ?? activeMarkStyle.value,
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
  document.fonts?.addEventListener('loadingdone', preservePagedLayout)
  document.addEventListener('selectionchange', readSelection)
  window.addEventListener('pointerup', handleGlobalPointerUp)
  window.addEventListener('pointercancel', handleGlobalPointerUp)
  window.addEventListener('touchstart', handleGlobalTouchStart, { passive: true })
  window.addEventListener('touchend', handleGlobalTouchEnd, { passive: true })
  window.addEventListener('touchcancel', handleGlobalTouchEnd, { passive: true })
  window.addEventListener('keydown', handleReaderKeydown)
  window.addEventListener('orientationchange', handleOrientationRelayout)
  screen.orientation?.addEventListener?.('change', handleOrientationRelayout)
  void nextTick(() => {
    if (isPaged.value) {
      setupPagedObserver()
      schedulePagedMeasure(props.page?.start_offset ?? null)
    } else {
      setupScrollObserver()
    }
  })
})
onBeforeUnmount(() => {
  document.fonts?.removeEventListener('loadingdone', preservePagedLayout)
  document.removeEventListener('selectionchange', readSelection)
  window.removeEventListener('pointerup', handleGlobalPointerUp)
  window.removeEventListener('pointercancel', handleGlobalPointerUp)
  window.removeEventListener('touchstart', handleGlobalTouchStart)
  window.removeEventListener('touchend', handleGlobalTouchEnd)
  window.removeEventListener('touchcancel', handleGlobalTouchEnd)
  window.removeEventListener('keydown', handleReaderKeydown)
  window.removeEventListener('orientationchange', handleOrientationRelayout)
  screen.orientation?.removeEventListener?.('change', handleOrientationRelayout)
  pagedResizeObserver?.disconnect()
  pagedResizeObserver = null
  scrollResizeObserver?.disconnect()
  scrollResizeObserver = null
  clearLayoutSettleTimers()
  if (pagedMeasureRaf !== undefined) window.cancelAnimationFrame(pagedMeasureRaf)
  pagedWheel.reset()
  if (swipeResetTimer !== undefined) window.clearTimeout(swipeResetTimer)
  if (swipeUnlockTimer !== undefined) window.clearTimeout(swipeUnlockTimer)
  if (swipeHintClearTimer !== undefined) window.clearTimeout(swipeHintClearTimer)
  if (toolbarInteractTimer !== undefined) window.clearTimeout(toolbarInteractTimer)
  if (scrollFadeTimer !== undefined) window.clearTimeout(scrollFadeTimer)
  if (touchSelectionIdleTimer !== undefined) window.clearTimeout(touchSelectionIdleTimer)
  if (touchSelectionReadTimerA !== undefined) window.clearTimeout(touchSelectionReadTimerA)
  if (touchSelectionReadTimerB !== undefined) window.clearTimeout(touchSelectionReadTimerB)
  if (mobileLongPressTimer !== undefined) window.clearTimeout(mobileLongPressTimer)
  if (copyFeedbackTimer !== undefined) window.clearTimeout(copyFeedbackTimer)
})
watch([() => props.page, () => props.loading, () => props.book?.document_id], () => {
  selectionRange.value = null
  selectionAnchor.value = null
  mobileSelectionHandles.value = null
  draggingHandle.value = null
  mobileLongPressActive = false
  mobileLongPressAnchor = null
  if (mobileLongPressTimer !== undefined) {
    window.clearTimeout(mobileLongPressTimer)
    mobileLongPressTimer = undefined
  }
  popoverTarget.value = null
  annotationPopoverTarget.value = null
  showMoreActions.value = false
  isPointerSelecting.value = false
  isTouchSelecting.value = false
  subbarDimmed.value = false
  lastScrollTop = 0
  swipeAccumX = 0
  pagedWheel.clearAccumulation()
})
watch([popoverTarget, annotationPopoverTarget, currentSpread], () => {
  void nextTick(updateMobileSelectionHandles)
})

watch(() => props.book?.document_id, () => {
  if (props.mobile) showToc.value = false
  currentSpread.value = 0
  totalPagedColumns.value = 1
  totalPagedSpreads.value = 1
  swipeBackStack.value = []
  swipeForwardStack.value = []
  pagedWheel.reset()
})

watch([isPaged, pagedCanvasHost, scrollRegion], ([paged]) => {
  if (paged) {
    scrollResizeObserver?.disconnect()
    scrollResizeObserver = null
    subbarDimmed.value = false
    void nextTick(() => {
      setupPagedObserver()
      schedulePagedMeasure(resizeAnchorOffset ?? pendingPagedRestoreOffset ?? scrollVisibleOffset.value ?? props.page?.start_offset ?? null)
    })
  } else {
    pagedResizeObserver?.disconnect()
    pagedResizeObserver = null
    currentSpread.value = 0
    pagedAnimate.value = false
    pendingPagedRestoreOffset = null
    void nextTick(() => {
      setupScrollObserver()
    })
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
    () => props.mediaBlobUrls,
    () => props.pageStyles,
  ],
  preservePagedLayout,
  { deep: false },
)

function setScroll(top: number) {
  if (isPaged.value) {
    pagedAnimate.value = false
    currentSpread.value = 0
    resetViewportNativeScroll()
    scrollVisibleOffset.value = props.page?.start_offset ?? null
    schedulePagedMeasure(scrollVisibleOffset.value)
    return
  }
  if (!scrollRegion.value) return
  scrollRegion.value.scrollTop = top
  controlledScrollTop = scrollRegion.value.scrollTop
  if (controlledScrollTop === 0) scrollVisibleOffset.value = props.page?.start_offset ?? null
}

function reportScroll() {
  const region = scrollRegion.value
  if (!region) return
  if (region.scrollTop === controlledScrollTop) return
  controlledScrollTop = undefined
  const curW = region.clientWidth
  // 横竖屏切换或容器宽度突变导致的浏览器自动截断滚动：先于 ResizeObserver 到达时直接拦截，
  // 保留旋转前锚点码点并按原字词位置恢复，避免进度跳走并被误保存。
  if (!isPaged.value && lastScrollViewportWidth > 0 && Math.abs(curW - lastScrollViewportWidth) >= 4) {
    captureResizeAnchor()
    lastScrollViewportWidth = curW
    scheduleScrollAnchorRestore(true)
    return
  }
  lastScrollViewportWidth = curW
  if (!isPaged.value && performance.now() < suppressScrollCaptureUntil) {
    return
  }
  resizeAnchorOffset = null
  toolbarInteracting = false
  showMoreActions.value = false
  const curTop = region.scrollTop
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
    if (props.mobile) updateMobileSelectionHandles()
    else selectionAnchor.value = readSelectionAnchor()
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
    if (pendingPagedRestoreOffset !== null) return pendingPagedRestoreOffset
    if (resizeAnchorOffset !== null) return resizeAnchorOffset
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
  if (!isPaged.value && resizeAnchorOffset !== null && performance.now() < suppressScrollCaptureUntil) {
    return resizeAnchorOffset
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
  resizeAnchorOffset = null
  clearLayoutSettleTimers()
  if (isPaged.value) {
    const clampedRel = Math.min(
      Math.max(0, offset - props.page.start_offset),
      Math.max(0, props.page.end_offset - props.page.start_offset - 1),
    )
    const clampedAbs = props.page.start_offset + clampedRel
    scrollVisibleOffset.value = clampedAbs
    schedulePagedMeasure(clampedAbs)
    return true
  }
  if (offset === props.page.start_offset) {
    setScroll(0)
    return true
  }
  scrollVisibleOffset.value = offset // 概览打开期间阅读页可能隐藏，仍要记录已加载的续读码点。
  const bounds = measureCharacters()?.(offset - props.page.start_offset)
  if (!bounds) return false
  setScroll(Math.max(0, Math.round(region.scrollTop + bounds.top - region.getBoundingClientRect().top)))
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
  const cur = currentSwipeSnapshot()
  if (cur) pushSwipeEntry(swipeBackStack.value, cur)
  swipeForwardStack.value = []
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
const scrubPercentNum = computed(() => {
  if (!props.book || props.book.char_count <= 1) return 0
  return Math.max(0, Math.min(100, (readingOffset.value / maxBookOffset.value) * 100))
})
const scrubPercentText = computed(() => {
  const v = scrubPercentNum.value
  if (v <= 0) return '0.0%'
  if (v >= 99.95) return '100%'
  return `${v.toFixed(1)}%`
})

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
  if (swipeUnlockTimer !== undefined) {
    window.clearTimeout(swipeUnlockTimer)
    swipeUnlockTimer = undefined
  }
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

const SWIPE_HISTORY_LIMIT = 30

function currentSwipeSnapshot(): SwipeHistoryEntry | null {
  if (!props.page) return null
  const rawOff = visibleOffset() ?? scrollVisibleOffset.value ?? props.page.start_offset
  const clamped = Math.max(props.page.start_offset, Math.min(Math.max(props.page.start_offset, props.page.end_offset - 1), rawOff))
  return { pageStart: props.page.start_offset, offset: clamped }
}

function pushSwipeEntry(stack: SwipeHistoryEntry[], entry: SwipeHistoryEntry) {
  const last = stack[stack.length - 1]
  if (last && last.pageStart === entry.pageStart && Math.abs(last.offset - entry.offset) < 8) return
  stack.push(entry)
  if (stack.length > SWIPE_HISTORY_LIMIT) stack.shift()
}

function isSameReadingSpot(a: SwipeHistoryEntry, b: SwipeHistoryEntry): boolean {
  return a.pageStart === b.pageStart && Math.abs(a.offset - b.offset) < 120
}

function peekDifferentSwipeEntry(stack: SwipeHistoryEntry[], cur: SwipeHistoryEntry | null): SwipeHistoryEntry | null {
  for (let i = stack.length - 1; i >= 0; i -= 1) {
    const item = stack[i]!
    if (!cur || !isSameReadingSpot(item, cur)) return item
  }
  return null
}

function popDifferentSwipeEntry(stack: SwipeHistoryEntry[], cur: SwipeHistoryEntry | null): SwipeHistoryEntry | null {
  while (stack.length > 0) {
    const item = stack.pop()!
    if (!cur || !isSameReadingSpot(item, cur)) return item
  }
  return null
}

function resolveScrollSwipePlan(dir: 'prev' | 'next', preferSegment = false): { canGo: boolean; label: string; run: () => void } {
  const page = props.page
  if (!page) return { canGo: false, label: '', run: () => {} }
  const curSnap = currentSwipeSnapshot()

  if (dir === 'next') {
    const remembered = peekDifferentSwipeEntry(swipeForwardStack.value, curSnap)
    if (remembered) {
      return {
        canGo: true,
        label: '回到上次阅读位置',
        run: () => {
          const cur = currentSwipeSnapshot()
          const target = popDifferentSwipeEntry(swipeForwardStack.value, cur)
          if (cur) pushSwipeEntry(swipeBackStack.value, cur)
          if (target) emit('turnPage', target.pageStart, target.offset)
        },
      }
    }
    if (preferSegment && page.next_offset !== null) {
      const nextOffset = page.next_offset
      return {
        canGo: true,
        label: '下一段',
        run: () => {
          const cur = currentSwipeSnapshot()
          if (cur) pushSwipeEntry(swipeBackStack.value, cur)
          emit('turnPage', nextOffset)
        },
      }
    }
    // 章节较长（超过单段 6000 字）时先走下一段，避免误跳过当前章剩余内容
    if (hasChapters.value && nextChapter.value) {
      const stayInLongChapter = nextChapter.value.start_offset > page.end_offset && page.next_offset !== null
      const targetOffset = stayInLongChapter ? page.next_offset! : nextChapter.value.start_offset
      const label = stayInLongChapter ? '下一段' : `下一章 · ${nextChapter.value.title}`
      return {
        canGo: true,
        label,
        run: () => {
          const cur = currentSwipeSnapshot()
          if (cur) pushSwipeEntry(swipeBackStack.value, cur)
          emit('turnPage', targetOffset)
        },
      }
    }
    if (page.next_offset !== null) {
      const nextOffset = page.next_offset
      return {
        canGo: true,
        label: '下一段',
        run: () => {
          const cur = currentSwipeSnapshot()
          if (cur) pushSwipeEntry(swipeBackStack.value, cur)
          emit('turnPage', nextOffset)
        },
      }
    }
    return { canGo: false, label: hasChapters.value ? '已是最后一章' : '已是最后一段', run: () => {} }
  }

  // dir === 'prev'
  const remembered = peekDifferentSwipeEntry(swipeBackStack.value, curSnap)
  if (remembered) {
    return {
      canGo: true,
      label: '回到上次阅读位置',
      run: () => {
        const cur = currentSwipeSnapshot()
        const target = popDifferentSwipeEntry(swipeBackStack.value, cur)
        if (cur) pushSwipeEntry(swipeForwardStack.value, cur)
        if (target) emit('turnPage', target.pageStart, target.offset)
      },
    }
  }
  if (preferSegment && page.previous_offset !== null) {
    const prevOffset = page.previous_offset
    return {
      canGo: true,
      label: '上一段',
      run: () => {
        const cur = currentSwipeSnapshot()
        if (cur) pushSwipeEntry(swipeForwardStack.value, cur)
        emit('turnPage', prevOffset)
      },
    }
  }
  if (hasChapters.value) {
    const stayInLongChapter = Boolean(
      currentChapter.value && currentChapter.value.start_offset < page.start_offset && page.previous_offset !== null,
    )
    if (stayInLongChapter) {
      const prevOffset = page.previous_offset!
      return {
        canGo: true,
        label: '上一段',
        run: () => {
          const cur = currentSwipeSnapshot()
          if (cur) pushSwipeEntry(swipeForwardStack.value, cur)
          emit('turnPage', prevOffset)
        },
      }
    }
    if (prevChapter.value) {
      const prevChapStart = prevChapter.value.start_offset
      return {
        canGo: true,
        label: `上一章 · ${prevChapter.value.title}`,
        run: () => {
          const cur = currentSwipeSnapshot()
          if (cur) pushSwipeEntry(swipeForwardStack.value, cur)
          emit('turnPage', prevChapStart)
        },
      }
    }
  }
  if (page.previous_offset !== null) {
    const prevOffset = page.previous_offset
    return {
      canGo: true,
      label: '上一段',
      run: () => {
        const cur = currentSwipeSnapshot()
        if (cur) pushSwipeEntry(swipeForwardStack.value, cur)
        emit('turnPage', prevOffset)
      },
    }
  }
  return { canGo: false, label: hasChapters.value ? '已是第一章' : '已是第一段', run: () => {} }
}

const TOUCH_LEFT_EDGE_GUARD_PX = 16
const TOUCH_RIGHT_EDGE_GUARD_PX = 4
const TOUCH_LOCK_X_PX = 14
const TOUCH_LOCK_Y_PX = 18
const TOUCH_LONG_PRESS_GUARD_MS = 280
const TOUCH_SWIPE_TRIGGER_PX = 44
const TOUCH_FLICK_TRIGGER_PX = 28
const TOUCH_FLICK_MAX_MS = 240

function clearTouchSwipe() {
  touchSwipeMode = 'idle'
  touchLastDx = 0
  touchDragging.value = false
  touchDragX.value = 0
  if (swipeHintClearTimer === undefined) swipeHint.value = null
}

function hasLiveTextSelection(): boolean {
  const sel = window.getSelection()
  return Boolean(sel && !sel.isCollapsed && sel.toString().trim().length > 0)
}

function cancelMobileLongPress() {
  if (mobileLongPressTimer !== undefined) {
    window.clearTimeout(mobileLongPressTimer)
    mobileLongPressTimer = undefined
  }
}

function handleReaderTouchStart(event: TouchEvent) {
  if (!props.book || !props.page) return
  cancelMobileLongPress()
  pendingTapClearSelection = false
  if (event.touches.length !== 1) {
    clearTouchSwipe()
    return
  }
  if (draggingHandle.value) return
  if (popoverTarget.value || annotationPopoverTarget.value || mobileTocOpen.value) return
  if (document.querySelector('[role="dialog"][aria-modal="true"]')) return

  const target = event.target instanceof HTMLElement ? event.target : null
  if (target?.closest('.mobile-sel-handle, .selection-toolbar, .lookup-popover, .ann-inline-popover, button, a, input, textarea')) {
    return
  }

  const touch = event.touches[0]!
  touchStartX = touch.clientX
  touchStartY = touch.clientY
  touchStartTime = performance.now()
  touchLastDx = 0

  // 手机端已有自定义选区时：短点空白处取消选区，不触发横滑切页
  if (props.mobile && selectionRange.value) {
    pendingTapClearSelection = true
    return
  }

  // 手机端在正文区长按 340ms 触发 Subtext 自定义选词（彻底告别 iOS 系统黑条）
  if (props.mobile && prose.value && target && prose.value.contains(target) && !target.closest('[data-non-corpus], .corpus-ref-link')) {
    const startX = touch.clientX
    const startY = touch.clientY
    mobileLongPressTimer = window.setTimeout(() => {
      mobileLongPressTimer = undefined
      clearTouchSwipe()
      const off = caretOffsetAtPoint(startX, startY, true)
      if (off === null) return
      const picked = selectWordAtOffset(off)
      if (!picked) return
      mobileLongPressActive = true
      mobileLongPressAnchor = picked
      isTouchSelecting.value = true
      try { navigator.vibrate?.(12) } catch { /* 忽略不支持震动的浏览器 */ }
    }, 340)
  }

  if (!props.mobile && hasLiveTextSelection()) return
  if (isHorizontallyScrollableTarget(event.target)) return

  // 左侧留 16px 给 iOS Safari 边缘返回手势；右侧仅留 4px，避免右手拇指从屏幕右缘起手往左滑被拦截
  if (touch.clientX < TOUCH_LEFT_EDGE_GUARD_PX || touch.clientX > window.innerWidth - TOUCH_RIGHT_EDGE_GUARD_PX) {
    return
  }
  touchSwipeMode = 'pending'
}

function handleReaderTouchMove(event: TouchEvent) {
  if (draggingHandle.value) return
  if (event.touches.length !== 1) {
    cancelMobileLongPress()
    clearTouchSwipe()
    return
  }
  const touch = event.touches[0]!
  const dx = touch.clientX - touchStartX
  const dy = touch.clientY - touchStartY
  const absX = Math.abs(dx)
  const absY = Math.abs(dy)

  // 长按已进入选词态：手指继续滑即可实时拖选字词，锁死页面绝不晃动
  if (mobileLongPressActive && mobileLongPressAnchor) {
    if (event.cancelable) event.preventDefault()
    const off = caretOffsetAtPoint(touch.clientX, touch.clientY - 12)
    if (off !== null) {
      if (off < mobileLongPressAnchor.start) {
        setMobileSelection(off, mobileLongPressAnchor.end)
      } else if (off > mobileLongPressAnchor.end) {
        setMobileSelection(mobileLongPressAnchor.start, off)
      } else {
        setMobileSelection(mobileLongPressAnchor.start, mobileLongPressAnchor.end)
      }
    }
    return
  }

  if (absX >= 10 || absY >= 10) {
    cancelMobileLongPress()
    pendingTapClearSelection = false
  }

  if (touchSwipeMode === 'idle' || touchSwipeMode === 'vertical') return
  if (!props.mobile && hasLiveTextSelection()) {
    clearTouchSwipe()
    return
  }

  if (touchSwipeMode === 'pending') {
    if (performance.now() - touchStartTime >= TOUCH_LONG_PRESS_GUARD_MS) {
      touchSwipeMode = 'vertical'
      return
    }
    if (absY >= TOUCH_LOCK_Y_PX && absY > absX * 1.15) {
      touchSwipeMode = 'vertical'
      return
    }
    if (absX >= TOUCH_LOCK_X_PX && absX > absY * 1.2) {
      touchSwipeMode = 'horizontal'
      if (isPaged.value) touchDragging.value = true
    } else {
      return
    }
  }

  if (event.cancelable) event.preventDefault()
  touchLastDx = dx
  if (isPaged.value) {
    const dir: 'prev' | 'next' = dx < 0 ? 'next' : 'prev'
    const canGo = dir === 'next' ? canTurnNextVisual.value : canTurnPrevVisual.value
    const maxDrag = Math.max(120, pagedGeometry.value.frameWidth * 0.85)
    const damped = canGo ? dx : dx * 0.25
    touchDragX.value = Math.max(-maxDrag, Math.min(maxDrag, damped))
  }
}

function handleReaderTouchEnd() {
  cancelMobileLongPress()
  if (mobileLongPressActive) {
    mobileLongPressActive = false
    mobileLongPressAnchor = null
    isTouchSelecting.value = false
    void nextTick(updateMobileSelectionHandles)
    return
  }
  if (pendingTapClearSelection) {
    pendingTapClearSelection = false
    clearSelectionAndPopover()
    return
  }
  if (touchSwipeMode !== 'horizontal') {
    clearTouchSwipe()
    return
  }
  const dx = touchLastDx
  const absX = Math.abs(dx)
  const elapsed = performance.now() - touchStartTime
  touchSwipeMode = 'idle'
  touchLastDx = 0
  touchDragging.value = false

  if (!props.mobile && hasLiveTextSelection()) {
    touchDragX.value = 0
    return
  }

  const triggered = absX >= TOUCH_SWIPE_TRIGGER_PX || (absX >= TOUCH_FLICK_TRIGGER_PX && elapsed <= TOUCH_FLICK_MAX_MS)
  if (!triggered || !props.page) {
    if (isPaged.value) pagedAnimate.value = true
    touchDragX.value = 0
    return
  }

  if (isPaged.value) {
    const dir: 'prev' | 'next' = dx < 0 ? 'next' : 'prev'
    const canGo = dir === 'next' ? canTurnNextVisual.value : canTurnPrevVisual.value
    pagedAnimate.value = true
    touchDragX.value = 0
    if (canGo) turnVisualPage(dir)
  } else {
    // 滚动模式：手指从右往左滑（←，dx < 0）前往下一段，从左往右滑（→，dx > 0）回到上次读的位置或上一段（与翻页模式一致）
    const dir: 'prev' | 'next' = dx < 0 ? 'next' : 'prev'
    const plan = resolveScrollSwipePlan(dir, true)
    if (plan.canGo) {
      scrollPageFading.value = true
      if (scrollFadeTimer !== undefined) window.clearTimeout(scrollFadeTimer)
      scrollFadeTimer = window.setTimeout(() => {
        scrollFadeTimer = undefined
        scrollPageFading.value = false
      }, 180)
      plan.run()
    }
  }
}

function handleReaderTouchCancel() {
  cancelMobileLongPress()
  mobileLongPressActive = false
  mobileLongPressAnchor = null
  pendingTapClearSelection = false
  isTouchSelecting.value = false
  clearTouchSwipe()
}

function handleReaderWheel(event: WheelEvent) {
  if (!props.book) return
  if (popoverTarget.value || annotationPopoverTarget.value) return
  if (event.ctrlKey || event.metaKey || event.altKey) return
  if (document.querySelector('[role="dialog"][aria-modal="true"]')) return

  const rawDx = event.deltaMode === 1 ? event.deltaX * 24 : event.deltaX
  const rawDy = event.deltaMode === 1 ? event.deltaY * 24 : event.deltaY
  const absX = Math.abs(rawDx)
  const absY = Math.abs(rawDy)
  const blocked = !props.page || props.loading || pendingPagedRestoreOffset !== null

  if (isPaged.value) {
    if (absX < 0.5 && absY < 0.5) return
    event.preventDefault()
    const dir = pagedWheel.onWheel({
      dx: rawDx,
      dy: rawDy,
      now: Date.now(),
      disabled: blocked,
    })
    if (dir) {
      turnVisualPage(dir)
    }
    return
  }

  // 滚动模式下若仍处于一次横滑惯性锁定期，持续吸收残余水平惯性（含加载中与斜向漂移）
  if (swipeLocked && absX >= 1) {
    if (absX > absY * 0.75 && !isHorizontallyScrollableTarget(event.target)) {
      event.preventDefault()
    }
    scheduleSwipeReset()
    return
  }
  if (blocked) return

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

  // macOS 自然滚动下双指左滑 deltaX > 0 → 下一章/段或返回上次阅读位置；右滑 deltaX < 0 → 上一章/段或返回上次阅读位置
  const dir: 'prev' | 'next' = swipeAccumX > 0 ? 'next' : 'prev'
  const plan = resolveScrollSwipePlan(dir)
  const canGo = plan.canGo
  const label = plan.label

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
      plan.run()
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
  recentlyHadSelection: () => Boolean(selectionRange.value) || performance.now() - lastMobileSelectionClearedAt < 420,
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
        @touchstart.passive="handleReaderTouchStart"
        @touchmove="handleReaderTouchMove"
        @touchend="handleReaderTouchEnd"
        @touchcancel="handleReaderTouchCancel"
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

          <p v-if="loading && !page" class="reader-loading-state" role="status">
            <Loader2 aria-hidden="true" class="spin-icon" /><span>正在加载正文与插图…</span>
          </p>
          <div v-else-if="loading && page" class="reader-loading-pill" role="status" data-non-corpus="true">
            <Loader2 aria-hidden="true" class="spin-icon" /><span>正在加载…</span>
          </div>
          <div v-if="progressError" class="callout callout-warn" style="margin-bottom: 14px;" role="status">
            {{ progressError }}
          </div>
          <div v-if="error" class="callout callout-danger" style="margin-bottom: 14px;" role="alert">
            <div class="callout-body">{{ error }}</div>
            <button v-if="!page" class="btn btn-sm btn-secondary" type="button" @click="emit('turnPage', 0)">重试</button>
          </div>

          <template v-if="page">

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
                  :class="[isPaged ? 'reader-paged-track' : 'reader-scroll-track', { 'is-animating': isPaged && pagedAnimate && !touchDragging }]"
                  :style="isPaged ? pagedTrackStyle : scrollTrackStyle"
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
                    <div class="reading-text"><template v-for="unit in renderUnits" :key="unit.key"><span v-if="unit.kind === 'sep'" class="corpus-block-sep">{{ unit.text }}</span><ReaderInlineParts v-else-if="unit.kind === 'plain'" :parts="unit.parts" :media-blob-urls="mediaBlobUrls" @open-media-lightbox="emit('openMediaLightbox', $event)" @open-reference-popover="openReferencePopover" @open-annotation-popover="openAnnotationPopoverFromMark" /><template v-else-if="unit.kind === 'block'"><span v-for="media in unit.mediaBefore" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span><span v-if="unit.sceneBreakBefore" class="corpus-scene-break" data-non-corpus="true" aria-hidden="true">· · ·</span><div :class="styleBlockClasses(unit.block, false)"><ReaderInlineParts :parts="unit.parts" :media-blob-urls="mediaBlobUrls" @open-media-lightbox="emit('openMediaLightbox', $event)" @open-reference-popover="openReferencePopover" @open-annotation-popover="openAnnotationPopoverFromMark" /></div></template><template v-else-if="unit.kind === 'container'"><span v-for="media in unit.mediaBefore" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span><span v-if="unit.sceneBreakBefore" class="corpus-scene-break" data-non-corpus="true" aria-hidden="true">· · ·</span><div class="corpus-container" :class="`is-${unit.containerKind}`"><template v-for="item in unit.items" :key="item.key"><span v-if="item.kind === 'sep'" class="corpus-block-sep">{{ item.text }}</span><template v-else><span v-for="media in item.mediaBefore" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span><div :class="styleBlockClasses(item.block, true)"><ReaderInlineParts :parts="item.parts" :media-blob-urls="mediaBlobUrls" @open-media-lightbox="emit('openMediaLightbox', $event)" @open-reference-popover="openReferencePopover" @open-annotation-popover="openAnnotationPopoverFromMark" /></div></template></template></div></template></template><span v-for="media in trailingPageMedia" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span></div>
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
                  :title="`第 ${currentSegment} 段 · 本段共 ${totalPagedColumns} 页`"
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
                  :title="`第 ${currentSegment} / ${totalSegments} 段 · 全书进度 ${scrubPercentText}`"
                >
                  本段 {{ pagedLeftPageNumber }} / {{ totalPagedColumns }} 页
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

      <!-- 触控板双指左滑/右滑切章反馈胶囊（仅桌面端显示） -->
      <div
        v-if="swipeHint && !mobile"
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

      <!-- 手机端自定义选区起止水滴手柄（完全绕开 iOS 系统拷贝/查询/翻译黑条） -->
      <template v-if="mobile && mobileSelectionHandles && selectionRange && !selectionMarkApplied && !popoverTarget && !annotationPopoverTarget">
        <div
          class="mobile-sel-handle is-start"
          :class="{ 'is-dragging': draggingHandle === 'start' }"
          :style="{
            left: `${mobileSelectionHandles.start.x}px`,
            top: `${mobileSelectionHandles.start.y}px`,
            '--handle-line-h': `${mobileSelectionHandles.start.h}px`,
          }"
          data-non-corpus="true"
          role="slider"
          aria-label="调整选中起点"
          @touchstart.stop.prevent="startHandleDrag('start', $event)"
          @touchmove.stop.prevent="moveHandleDrag($event)"
          @touchend.stop="endHandleDrag"
          @touchcancel.stop="endHandleDrag"
        >
          <span class="mobile-sel-dot" />
          <span class="mobile-sel-stem" />
        </div>
        <div
          class="mobile-sel-handle is-end"
          :class="{ 'is-dragging': draggingHandle === 'end' }"
          :style="{
            left: `${mobileSelectionHandles.end.x}px`,
            top: `${mobileSelectionHandles.end.y}px`,
            '--handle-line-h': `${mobileSelectionHandles.end.h}px`,
          }"
          data-non-corpus="true"
          role="slider"
          aria-label="调整选中终点"
          @touchstart.stop.prevent="startHandleDrag('end', $event)"
          @touchmove.stop.prevent="moveHandleDrag($event)"
          @touchend.stop="endHandleDrag"
          @touchcancel.stop="endHandleDrag"
        >
          <span class="mobile-sel-stem" />
          <span class="mobile-sel-dot" />
        </div>
      </template>

      <!-- 唯一统一选区浮动操作栏（双层整洁卡片：上排功能按钮整齐对齐，下排提供直线/波浪线切换与 5 色高亮/划线） -->
      <div
        v-if="selectionRange && selectionAnchorVisible && !popoverTarget && !annotationPopoverTarget && !isPointerSelecting && !isTouchSelecting"
        class="selection-toolbar"
        :style="mobile ? undefined : selectionToolbarStyle"
        role="toolbar"
        aria-label="所选正文操作"
        data-non-corpus="true"
        @touchstart.stop="markToolbarInteraction"
        @pointerdown.stop="markToolbarInteraction"
      >
        <div class="sel-tool-actions" :class="{ 'is-long': !canQuickLookupSelection }">
          <button
            type="button"
            class="sel-tool-btn"
            :class="{ 'is-primary': copiedSelection }"
            title="复制选中原文"
            @pointerdown.prevent
            @click="copySelection"
          >
            <Check v-if="copiedSelection" aria-hidden="true" />
            <Copy v-else aria-hidden="true" />
            <span>{{ copiedSelection ? '已复制' : '复制' }}</span>
          </button>

          <template v-if="canQuickLookupSelection">
            <button
              type="button"
              class="sel-tool-btn is-primary"
              title="查询本机离线中文词典（整词优先，Cmd/Ctrl + D）"
              @pointerdown.prevent
              @click="openSelectionPopover('dict')"
            >
              <BookOpen aria-hidden="true" /><span>查词</span>
            </button>
            <button
              type="button"
              class="sel-tool-btn"
              title="查免 Key 权威百科摘要、本书设定与原典（零 Token，Cmd/Ctrl + Shift + D）"
              @pointerdown.prevent
              @click="openSelectionPopover('wiki')"
            >
              <Globe aria-hidden="true" /><span>百科</span>
            </button>
            <button
              type="button"
              class="sel-tool-btn"
              title="结合当前段落前后语境进行 AI 凝练点拨"
              @pointerdown.prevent
              @click="openSelectionPopover('ai')"
            >
              <Sparkles aria-hidden="true" /><span>AI 语境</span>
            </button>
            <button
              type="button"
              class="sel-tool-btn"
              title="就地打开气泡添加划线或个人批注"
              @pointerdown.prevent
              @click="annotateSelection"
            >
              <Highlighter aria-hidden="true" /><span>批注</span>
            </button>
            <div class="sel-tool-more-wrap">
              <button
                type="button"
                class="sel-tool-btn"
                :class="{ active: showMoreActions }"
                :aria-expanded="showMoreActions"
                title="更多操作（片段解读、带入研究）"
                aria-label="更多操作"
                @pointerdown.prevent
                @click="showMoreActions = !showMoreActions"
              >
                <MoreHorizontal aria-hidden="true" /><span>更多</span>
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
              <MessageSquarePlus aria-hidden="true" /><span>带入研究</span>
            </button>
            <button
              type="button"
              class="sel-tool-btn"
              title="就地打开气泡添加划线或个人批注"
              @pointerdown.prevent
              @click="annotateSelection"
            >
              <Highlighter aria-hidden="true" /><span>批注</span>
            </button>
            <button
              type="button"
              class="sel-tool-btn"
              :disabled="selectionTooLong"
              :title="selectionTooLong ? `单段精细解读上限为 ${MAX_PASSAGE_SELECTION} 字` : '打开独立片段解读与证据复核弹窗'"
              @pointerdown.prevent
              @click="analyzeSelection"
            >
              <Sparkles aria-hidden="true" /><span>{{ selectionTooLong ? `超 ${MAX_PASSAGE_SELECTION} 字` : '片段解读' }}</span>
            </button>
          </template>
        </div>

        <div class="sel-tool-mark-row">
          <MarkStylePicker
            compact
            :color="currentSelectionAnnotation?.color ?? activeMarkColor"
            :style-mode="currentSelectionAnnotation?.style ?? activeMarkStyle"
            :disabled="quickHighlightBusy"
            @select-style="handleToolbarSelectStyle"
            @select-color="handleToolbarSelectColor"
          />
          <div style="display: inline-flex; align-items: center; gap: 2px; flex-shrink: 0;">
            <button
              v-if="currentSelectionAnnotation"
              type="button"
              class="sel-tool-remove-btn"
              title="移除此划线"
              aria-label="移除此划线"
              :disabled="quickHighlightBusy"
              @pointerdown.prevent
              @click="removeSelectionMark"
            >
              <Trash2 aria-hidden="true" />
            </button>
            <button
              type="button"
              class="sel-tool-close-btn"
              title="关闭并取消选中"
              aria-label="关闭划词操作栏"
              @pointerdown.prevent
              @click="clearSelectionAndPopover"
            >
              <X aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>

      <!-- 行内半透明批注与划线气泡（位于正文容器之外，严守 INV-02 零码点偏移） -->
      <ReaderAnnotationPopover
        v-if="book && annotationPopoverTarget"
        :document-id="book.document_id"
        :selection="annotationPopoverTarget.selection"
        :existing="annotationPopoverTarget.existing"
        :anchor="annotationPopoverTarget.anchor"
        :initial-color="annotationPopoverTarget.initialColor"
        :initial-style="annotationPopoverTarget.initialStyle"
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
