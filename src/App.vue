<script setup lang="ts">
import {
  ArrowLeft, BookMarked, BookOpen, Compass, Cpu, FolderPlus, Globe, HelpCircle, LayoutDashboard,
  Library, Maximize2, Minimize2, PanelLeft, PanelRight, Search, ShieldCheck, Sparkles, X,
} from '@lucide/vue'
import {
  acceptCompanionPosition, companionAccessRequired, companionConflicts, companionOnline, companionSyncError,
  fetchCompanionPosition, hasPendingPositionWrite, isCompanionConnectionError, isKnownCompanionPosition,
  isTauriDesktop, listen, prefetchReadingPages, refreshCompanionConnection, resolveCompanionPosition,
  syncCompanionWrites, type UnlistenFn,
} from './utils/transport'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { startBookSync } from './bookSources'
import { useBookSync } from './composables/useBookSync'
import { useWikiCompile } from './composables/useWikiCompile'
import {
  cancelBookChapterGuide, getChapterGuideState, guideBoundsKey, saveChapterGuideSettings, // 使用正文页的实际码点范围。
  startChapterGuideJob, type ChapterGuideFinishedEvent, type ChapterGuideState, // 每项任务只处理一页。
  type ChapterGuideUpdateEvent, type GuideWatchAnchor, type PartialChapterGuide,
} from './chapterGuide'
import {
  ensureAndListPageReferences, type LocalQuoteMatch, type ReferenceLink,
} from './quickLookup'
import { ensureAndListPageStyles, type PageTextStyles } from './textStyles'
import {
  agentAckSuggestion, agentCancelTask, agentDeleteTask, agentListSuggestions, agentListTasks, agentResumeTask, // 接入任务中心的删除命令。
  agentRouterEnabled, agentTaskLabels, type AgentResume, type AgentSuggestion, type AgentTask,
} from './agentTasks'
import { previewLlmWikiCompile } from './wiki'
import DialogFrame from './components/DialogFrame.vue'
import TaskCenter from './components/TaskCenter.vue'
import BookDiscovery from './components/BookDiscovery.vue'
import BookshelfPane from './components/BookshelfPane.vue'
import CompanionGateway from './components/CompanionGateway.vue'
import CommandPalette from './components/CommandPalette.vue'
import DocumentImport from './components/DocumentImport.vue'
import EnginePreferences from './components/EnginePreferences.vue'
import LibraryPane, { type TaskDockSummary } from './components/LibraryPane.vue'
import MobileCompanionGuide from './components/MobileCompanionGuide.vue'
import MyResearchPane from './components/MyResearchPane.vue'
import OnboardingGuide from './components/OnboardingGuide.vue'
import OverviewPane from './components/OverviewPane.vue'
import PassageAnalysis from './components/PassageAnalysis.vue'
import ReaderMediaLightbox from './components/ReaderMediaLightbox.vue'
import ReaderPane from './components/ReaderPane.vue'
import ReadingAnnotations from './components/ReadingAnnotations.vue'
import ReadingBookmarks from './components/ReadingBookmarks.vue'
import ReadingPreferencesDialog from './components/ReadingPreferences.vue'
import ResearchSidebar from './components/ResearchSidebar.vue'
import SearchPane from './components/SearchPane.vue'
import WorkspaceBackup from './components/WorkspaceBackup.vue'
import {
  loadCompatConfig, loadEngineSettings, loadTaskRouting, retryLocalSemanticIndex, type EngineSettings,
} from './integrations'
import {
  chapterAt, errorMessage, formatCharCount, listBookmarks, listDocuments, listReadingAnnotations,
  loadReadingPosition, readDocument, saveReadingPosition, searchDocument, setBookmark,
  type Book, type Bookmark, type Catalog, type DocumentImportResult, type Match,
  type Page, type QuotedRange, type ReadingAnnotation, type ReadingPosition,
  type SearchResult, type TextRange,
} from './library'
import {
  loadPinnedBookIds, loadRecentBookMap, savePinnedBookIds, saveRecentBookMap,
  splitBookTitle, type BookTaskBadge,
} from './libraryShelf'
import { listPassageStudies, type PassagePoint, type PassageTarget } from './passage'
import {
  loadBookCovers, payloadToCoverEntry, pickAndSetBookCover, resetBookCover,
  type BookCoverEntry,
} from './bookCovers'
import {
  base64ToObjectUrl, ensureAndListEpubMedia, readEpubMediaBatch, type EpubMediaItem,
} from './epubMedia'
import {
  defaultReadingPreferences, isDarkTheme, loadReadingPreferences, normalizeReadingPreferences,
  readingThemes, resolveReaderFontStack, saveReadingPreferences, toggleWindowFullscreen,
  type ReadingPreferences,
} from './readingPreferences'
import { getBookProfile, type BookProfile, type ResearchDepth } from './research'

type WorkspaceTab = 'overview' | 'reader' | 'research'
type CompanionMode = 'ai' | 'maps' | 'search'

const books = ref<Book[]>([])
const book = ref<Book | null>(null)
const page = ref<Page | null>(null)
const catalog = ref<Catalog | null>(null)
const result = ref<SearchResult | null>(null)
const selectedMatch = ref<Match | null>(null)
const reader = ref<InstanceType<typeof ReaderPane> | null>(null)
const researchSidebar = ref<InstanceType<typeof ResearchSidebar> | null>(null)
const searchPane = ref<InstanceType<typeof SearchPane> | null>(null)
const commandPaletteOpen = ref(false)
const returnPosition = ref<{ page: Page; scrollTop: number; offset?: number; typographyRevision: number } | null>(null)
const returnBannerDismissed = ref(false)

const companionWeb = !isTauriDesktop()
const mobilePortraitQuery = window.matchMedia('(max-width: 767px)')
const mobileLandscapeQuery = window.matchMedia('(max-height: 540px) and (orientation: landscape)')
const webOverlayQuery = window.matchMedia('(max-width: 880px)')
const webMediumQuery = window.matchMedia('(max-width: 1120px)')
const landscapeCompanion = ref(companionWeb && mobileLandscapeQuery.matches)
const compactCompanion = ref(companionWeb && (mobilePortraitQuery.matches || mobileLandscapeQuery.matches))
const overlayWeb = ref(webOverlayQuery.matches)
const mobileDrawer = ref<'library' | 'research' | null>(null)
const mobileNavRevealed = ref(false)
const mobileFocus = ref(false)
const incomingPosition = ref<ReadingPosition | null>(null)
const syncConflict = computed(() => Boolean(book.value && book.value.document_id in companionConflicts.value))
const activeTab = ref<WorkspaceTab>(companionWeb ? 'reader' : 'overview')

function markCompanionOffline() {
  companionOnline.value = false
}

function updateMobileLayout() {
  landscapeCompanion.value = companionWeb && mobileLandscapeQuery.matches
  compactCompanion.value = companionWeb && (mobilePortraitQuery.matches || mobileLandscapeQuery.matches)
  overlayWeb.value = webOverlayQuery.matches
  if (!compactCompanion.value) {
    mobileDrawer.value = null
    if (companionWeb && webOverlayQuery.matches) {
      railCollapsed.value = true
      companionCollapsed.value = true
    }
  }
}

function isEditableElement(el: Element | null): boolean {
  if (!(el instanceof HTMLElement)) return false
  const tag = el.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable
}

function sizeCompanionViewport() {
  const viewport = window.visualViewport
  if (!viewport) return
  const rawDelta = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop)
  // 仅当输入框处于聚焦态且高度差达到真实软键盘阈值（>=120px）时才补偿键盘高度，
  // 防止 iOS Safari 地址栏伸缩/回弹导致底部 fixed 导航栏出现视觉与点击热区错位。
  const keyboard = isEditableElement(document.activeElement) && rawDelta >= 120 ? Math.round(rawDelta) : 0
  document.documentElement.style.setProperty('--companion-keyboard', `${keyboard}px`)
}

function resetCompanionKeyboard() {
  window.setTimeout(sizeCompanionViewport, 60)
}

function toggleMobileDrawer(drawer: 'library' | 'research') {
  mobileDrawer.value = mobileDrawer.value === drawer ? null : drawer
}

function showMobileReader() {
  mobileDrawer.value = null
  mobileNavRevealed.value = false
  shelfOpen.value = false
  activeTab.value = 'reader'
}

const shelfOpen = ref(false)
const canFocusMobileReader = computed(() =>
  compactCompanion.value && activeTab.value === 'reader' && !shelfOpen.value && Boolean(page.value) && !mobileDrawer.value,
)
const mobileReaderFocused = computed(() => mobileFocus.value && canFocusMobileReader.value)
const mobileChromeAuto = computed(() =>
  compactCompanion.value && activeTab.value === 'reader' && !shelfOpen.value && Boolean(page.value),
)
const mobileChromeOpen = computed(() =>
  !mobileChromeAuto.value || mobileNavRevealed.value || mobileDrawer.value !== null,
)
const mobileNavVisible = computed(() => compactCompanion.value && !mobileReaderFocused.value
  && (mobileNavRevealed.value || mobileDrawer.value !== null))

const MOBILE_CHROME_IDLE_MS = 4500
let mobileChromeHideTimer: number | undefined

function clearMobileChromeTimer() {
  if (mobileChromeHideTimer !== undefined) {
    window.clearTimeout(mobileChromeHideTimer)
    mobileChromeHideTimer = undefined
  }
}

function scheduleMobileChromeAutoHide() {
  clearMobileChromeTimer()
  if (!mobileChromeAuto.value || !mobileNavRevealed.value || mobileDrawer.value !== null || dialog.value !== null || mobileGuideOpen.value) {
    return
  }
  mobileChromeHideTimer = window.setTimeout(() => {
    mobileChromeHideTimer = undefined
    if (mobileChromeAuto.value && mobileNavRevealed.value && mobileDrawer.value === null && dialog.value === null && !mobileGuideOpen.value) {
      // 若目录抽屉正打开则顺延一次，避免打断用户选章
      if (document.querySelector('#reader-chapter-toc')) {
        scheduleMobileChromeAutoHide()
        return
      }
      mobileNavRevealed.value = false
    }
  }, MOBILE_CHROME_IDLE_MS)
}

function bumpMobileChromeTimer() {
  if (mobileNavRevealed.value && mobileChromeAuto.value) {
    scheduleMobileChromeAutoHide()
  }
}

watch([compactCompanion, activeTab, shelfOpen, () => book.value?.document_id], () => {
  mobileFocus.value = false
  clearMobileChromeTimer()
})
watch([compactCompanion, mobileReaderFocused, mobileDrawer], ([compact, focused, drawer]) => {
  if (!compact || focused || !drawer) {
    mobileNavRevealed.value = false
    clearMobileChromeTimer()
  } else {
    clearMobileChromeTimer()
  }
})

let navDrag: PointerEvent | undefined
let navDraggedAt = -Infinity

function startMobileNavDrag(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0) return
  navDrag = event
  try {
    ;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
  } catch {
    // 某些触摸浏览器不支持重复捕获时忽略
  }
}

function endMobileNavDrag(event: PointerEvent) {
  const start = navDrag
  navDrag = undefined
  if (!start || start.pointerId !== event.pointerId) return
  const dx = event.clientX - start.clientX
  const dy = event.clientY - start.clientY
  const dist = Math.hypot(dx, dy)
  const elapsed = event.timeStamp - start.timeStamp
  // 1) 上滑展开 / 下滑收起
  if (Math.abs(dy) >= 20 && Math.abs(dy) > Math.abs(dx)) {
    navDraggedAt = performance.now()
    setMobileNav(dy < 0)
    return
  }
  // 2) 单击短横条直接切换展开/收起（不依赖 iOS Safari 在 setPointerCapture 后的 click 合成）
  if (dist < 18 && elapsed <= 360) {
    navDraggedAt = performance.now()
    setMobileNav(!mobileNavVisible.value)
  }
}

function setMobileNav(open: boolean) {
  if (open && mobileFocus.value) mobileFocus.value = false
  mobileNavRevealed.value = open
  if (!open) {
    mobileDrawer.value = null
    clearMobileChromeTimer()
  } else {
    scheduleMobileChromeAutoHide()
  }
}

function toggleMobileNav(event: MouseEvent) {
  if (event.detail === 0 || performance.now() - navDraggedAt > 400) setMobileNav(!mobileNavVisible.value)
}
const companionMode = ref<CompanionMode>('ai')
const topicMapCount = ref(0)
const railCollapsed = ref(companionWeb && !compactCompanion.value && webMediumQuery.matches)
const companionCollapsed = ref(companionWeb && !compactCompanion.value && webOverlayQuery.matches)
const companionWide = ref(false)
const bothSidebarsCollapsed = computed(() => railCollapsed.value && companionCollapsed.value)
const immersiveReading = computed(() =>
  !compactCompanion.value && bothSidebarsCollapsed.value && !shelfOpen.value && Boolean(book.value) && activeTab.value === 'reader',
)
const immersiveChapterLabel = computed(() => {
  if (!page.value) return ''
  return chapterAt(catalog.value, page.value.start_offset)?.title || (page.value.start_offset === 0 ? '书籍开头' : '')
})
const immersiveChromeRevealed = ref(false)
let immersiveHideTimer: number | undefined

function clearImmersiveHideTimer() {
  if (immersiveHideTimer !== undefined) {
    window.clearTimeout(immersiveHideTimer)
    immersiveHideTimer = undefined
  }
}

function revealImmersiveChrome() {
  clearImmersiveHideTimer()
  if (immersiveReading.value) immersiveChromeRevealed.value = true
}

function scheduleHideImmersiveChrome() {
  clearImmersiveHideTimer()
  if (!immersiveReading.value) {
    immersiveChromeRevealed.value = false
    return
  }
  immersiveHideTimer = window.setTimeout(() => {
    immersiveChromeRevealed.value = false
    immersiveHideTimer = undefined
  }, 240)
}

watch(immersiveReading, active => {
  clearImmersiveHideTimer()
  if (!active) immersiveChromeRevealed.value = false
})

function toggleBothSidebars() {
  const collapseAll = !bothSidebarsCollapsed.value
  railCollapsed.value = collapseAll
  companionCollapsed.value = collapseAll
  immersiveChromeRevealed.value = false
  clearImmersiveHideTimer()
  typographyRevision += 1
}

function handleWorkspaceDblClick(event: MouseEvent) {
  if (event.button !== 0 || dialog.value || commandPaletteOpen.value || mediaLightbox.value.open) return
  const target = event.target as HTMLElement | null
  if (!target) return

  // 排除所有交互控件、浮动选区栏、行内气泡、排版抽屉、底栏与目录抽屉
  if (target.closest(
    'button, a, input, textarea, select, label, summary, details, [contenteditable="true"], '
    + '[role="button"], [role="tab"], [role="menuitem"], [role="toolbar"], [role="dialog"], '
    + '.selection-toolbar, .ann-inline-popover, .lookup-popover, .toc-drawer, '
    + '.reading-prefs-drawer',
  )) {
    return
  }

  // 1) 双击中间顶部标题栏、阅读副工具栏或沉浸页眉（非按钮区域）→ 同时收起 / 展开左右侧栏
  if (target.closest('.workspace-topbar, .reader-subbar, .immersive-peek-bar')) {
    window.getSelection()?.removeAllRanges()
    toggleBothSidebars()
    return
  }

  // 2) 正文与卡片文字区保留原有双击选词查词体验；双击阅读页左右留白或画布空白边距 → 切换双侧栏
  if (target.closest(
    '.reading-prose-container, .chapter-guide-card, .return-banner, .banner-strip, .callout, '
    + '.point-card, .pillar-card, .shelf-card, .shelf-row, .wiki-page-body, '
    + 'p, li, h1, h2, h3, h4, h5, h6, code, pre, blockquote, mark, table, img, svg',
  )) {
    return
  }

  window.getSelection()?.removeAllRanges()
  toggleBothSidebars()
}

function toggleMobileReaderFocus() {
  if (!canFocusMobileReader.value) return
  if (mobileChromeAuto.value) {
    setMobileNav(!mobileNavRevealed.value)
    return
  }
  mobileFocus.value = !mobileFocus.value
}

function isMobileFocusTarget(target: EventTarget | null) {
  if (!canFocusMobileReader.value || dialog.value || commandPaletteOpen.value || mediaLightbox.value.open) return false
  if (!(target instanceof Element) || !target.closest('.workspace-topbar, .reader-subbar, .reader-pane')) return false
  return !target.closest(
    'button, a, input, select, textarea, label, [contenteditable], [role="button"], [role="dialog"], '
    + '.reading-prose-container, .selection-toolbar, .ann-inline-popover, .lookup-popover, '
    + '.chapter-guide-card, .callout, .return-banner, p, li, h1, h2, h3, h4, h5, h6, img, svg',
  ) && (window.getSelection()?.isCollapsed ?? true)
}

let mobilePress: PointerEvent | undefined
let lastMobileTap: PointerEvent | undefined
let lastTouchToggle = -Infinity
let mobileScreenTapPress: { event: PointerEvent; wasOpen: boolean } | undefined
let mobileScrollTouchStartY: number | null = null
let lastTextSelectionAt = -Infinity

function trackTextSelectionForMobileTap() {
  const sel = window.getSelection()
  if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) {
    lastTextSelectionAt = performance.now()
  }
}

function isMobileScreenTapTarget(target: EventTarget | null): boolean {
  if (!mobileChromeAuto.value || mobileDrawer.value || dialog.value || commandPaletteOpen.value || mediaLightbox.value.open || mobileGuideOpen.value) {
    return false
  }
  if (!(target instanceof Element) || !target.closest('.reader-pane')) return false
  if (target.closest(
    'button, a, input, select, textarea, label, mark, [contenteditable], [role="button"], [role="dialog"], '
    + '.corpus-ref-link, .reader-media-figure, .chapter-guide-card, .selection-toolbar, .mobile-sel-handle, '
    + '.ann-inline-popover, .lookup-popover, .toc-drawer, .mobile-toc-shade, .return-banner, .reader-pager, '
    + '.reader-paged-nav-zone, .reader-paged-footer',
  )) {
    return false
  }
  // 刚点击正文取消文字选中（含手机端自定义划词）时，不误触发上下工具栏显隐
  if (performance.now() - lastTextSelectionAt < 420) return false
  if (reader.value?.recentlyHadSelection?.()) return false
  return window.getSelection()?.isCollapsed ?? true
}

function clearMobileTaps() {
  mobilePress = lastMobileTap = undefined
  mobileScreenTapPress = undefined
  mobileScrollTouchStartY = null
}

function handleMobilePointerDown(event: PointerEvent) {
  const target = event.target instanceof Element ? event.target : null
  // 点击上下工具栏内部时顺延自动隐藏倒计时，不立即关闭
  if (target?.closest('.workspace-topbar, .reader-subbar, .mobile-companion-nav')) {
    bumpMobileChromeTimer()
    clearMobileTaps()
    return
  }
  if (target?.closest('.mobile-sel-handle, .selection-toolbar')) {
    clearMobileTaps()
    return
  }
  if (event.pointerType !== 'touch') {
    if (mobileNavVisible.value && !mobileDrawer.value) setMobileNav(false)
    return
  }
  if (!event.isPrimary) {
    clearMobileTaps()
    return
  }
  mobileScrollTouchStartY = event.clientY
  if (isMobileScreenTapTarget(event.target)) {
    mobileScreenTapPress = { event, wasOpen: mobileChromeOpen.value }
  } else {
    mobileScreenTapPress = undefined
  }
  if (!mobileChromeAuto.value && isMobileFocusTarget(event.target)) {
    mobilePress = event
  } else {
    mobilePress = lastMobileTap = undefined
  }
}

function handleMobilePointerMove(event: PointerEvent) {
  if (event.pointerType !== 'touch' || !event.isPrimary) return
  if (mobileScrollTouchStartY !== null && Math.abs(event.clientY - mobileScrollTouchStartY) >= 12) {
    mobileScreenTapPress = undefined
    if (mobileChromeAuto.value && mobileNavRevealed.value && !mobileDrawer.value) {
      setMobileNav(false)
    }
  }
}

function nearbyTaps(a: PointerEvent, b: PointerEvent, distance: number) {
  return Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) <= distance
}

function handleMobilePointerUp(event: PointerEvent) {
  if (event.pointerType !== 'touch') return
  const tap = mobileScreenTapPress
  mobileScreenTapPress = undefined
  mobileScrollTouchStartY = null
  const press = mobilePress
  mobilePress = undefined

  if (press && press.pointerId === event.pointerId && event.timeStamp - press.timeStamp <= 260 && nearbyTaps(press, event, 12)) {
    if (lastMobileTap && event.timeStamp - lastMobileTap.timeStamp <= 330 && nearbyTaps(lastMobileTap, event, 28)) {
      lastMobileTap = undefined
      if (!isMobileFocusTarget(event.target)) return
      lastTouchToggle = performance.now()
      toggleMobileReaderFocus()
      return
    }
    lastMobileTap = event
  } else {
    lastMobileTap = undefined
  }

  // 手机阅读态：轻点屏幕一下同步显隐顶部书名/工具栏与底部三项导航栏
  if (
    tap
    && tap.event.pointerId === event.pointerId
    && event.timeStamp - tap.event.timeStamp <= 280
    && nearbyTaps(tap.event, event, 12)
    && isMobileScreenTapTarget(event.target)
  ) {
    setMobileNav(!tap.wasOpen)
  }
}

function handleReaderDoubleClick(event: MouseEvent) {
  if (!compactCompanion.value) {
    handleWorkspaceDblClick(event)
  } else if (event.button === 0 && performance.now() - lastTouchToggle > 450 && isMobileFocusTarget(event.target)) {
    toggleMobileReaderFocus()
  }
}
const pinnedBookIds = ref<string[]>(loadPinnedBookIds())
const recentBookMap = ref<Record<string, number>>(loadRecentBookMap())

const loadingLibrary = ref(true)
const reading = ref(false)
const searching = ref(false)
const libraryError = ref('')
const notice = ref('')
const readerError = ref('')
const progressError = ref('')
const searchError = ref('')

const dialog = ref<'import' | 'discovery' | 'engines' | 'backup' | 'tasks' | 'passage' | 'bookmarks' | 'annotations' | 'reading-settings' | 'onboarding' | 'companion-gateway' | null>(null)
const ONBOARDING_SEEN_KEY = 'subtext.onboarding.v1.seen'
const MOBILE_GUIDE_SEEN_KEY = 'subtext.mobile.guide.v1.seen'
let onboardingAutoChecked = false
const mobileGuideOpen = ref(false)

watch([mobileNavRevealed, mobileChromeAuto, dialog, mobileGuideOpen], ([revealed, auto, dlg, guideOpen]) => {
  if (!revealed || !auto || dlg !== null || guideOpen || mobileDrawer.value !== null) {
    clearMobileChromeTimer()
    return
  }
  scheduleMobileChromeAutoHide()
})

function openMobileGuide() {
  dialog.value = null
  mobileDrawer.value = null
  mobileGuideOpen.value = true
}

function dismissMobileGuide() {
  mobileGuideOpen.value = false
  try {
    localStorage.setItem(MOBILE_GUIDE_SEEN_KEY, '1')
  } catch {
    // 忽略受限环境 localStorage 异常
  }
}

function handleOnboardingStepPrepare(stepId: string) {
  if (stepId === 'import' || stepId === 'shelf' || stepId === 'settings') {
    railCollapsed.value = false
  } else if (stepId === 'workspace') {
    if (book.value) shelfOpen.value = false
  } else if (stepId === 'reader-toolbar') {
    if (book.value) {
      shelfOpen.value = false
      activeTab.value = 'reader'
    }
  } else if (stepId === 'companion' || stepId === 'research-scope' || stepId === 'composer-modes') {
    companionCollapsed.value = false
    companionMode.value = 'ai'
    if (stepId === 'research-scope' || stepId === 'composer-modes') {
      researchSidebar.value?.openChatTab()
    }
  }
}

function dismissOnboarding() {
  if (dialog.value === 'onboarding') dialog.value = null
  try {
    localStorage.setItem(ONBOARDING_SEEN_KEY, '1')
  } catch {
    // 忽略受限环境 localStorage 异常
  }
}

const onboardingEngineConfigured = computed(() => {
  const s = engineSettings.value
  return Boolean(s?.active)
})

const onboardingEngineLabel = computed(() => {
  const s = engineSettings.value
  if (!s?.active) return ''
  const model = s.profiles?.[s.active]?.model
  const names: Record<string, string> = {
    openai_compat: 'OpenAI 兼容 / 本机模型',
    codex: 'Codex',
    workbuddy: 'WorkBuddy',
  }
  const base = names[s.active] || s.active
  return model ? `${base} · ${model}` : base
})
const engineInitialTab = ref<'engine' | 'routing' | 'usage'>('engine')

function openEnginesDialog(initialTab: 'engine' | 'routing' | 'usage' = 'engine') {
  if (companionWeb) {
    notice.value = '请在桌面端打开「AI 引擎」修改模型设置。'
    return
  }
  engineInitialTab.value = initialTab
  dialog.value = 'engines'
}
const focusedStudy = ref<string>()
const focusedWikiTarget = ref<{ id: number; slug?: string } | null>(null)
let wikiTargetCounter = 0
const passageTarget = ref<PassageTarget | null>(null)
const passageInitialQuestion = ref('')
const passageResumeTaskId = ref<string>()
const resumeRecheckAfterSettings = ref(false)
const bookmarkOffset = ref(0)
const bookmarks = ref<Bookmark[]>([])
const bookmarkBusy = ref(false)
const bookmarkToast = ref('')
const windowFullscreen = ref(false)
let bookmarksRequest = 0
let bookmarkToastTimer: number | undefined

const annotations = ref<ReadingAnnotation[]>([])
const annotationsLoading = ref(false)
const annotationsError = ref('')
const annotationSelection = ref<QuotedRange | null>(null)
const annotationInitialBody = ref('')
const pageReferences = ref<ReferenceLink[]>([])
let pageRefSeq = 0
const pageStyles = ref<PageTextStyles | null>(null)
let pageStyleSeq = 0
const pageMedia = ref<EpubMediaItem[]>([])
const allBookMedia = ref<EpubMediaItem[]>([])
const totalMediaCount = ref(0)
const mediaBlobUrls = ref<Record<string, string>>({})
const mediaLoadingIds = ref<Record<string, boolean>>({})
const mediaLightbox = ref<{ open: boolean; mediaId: string | null; gallery: boolean }>({
  open: false,
  mediaId: null,
  gallery: false,
})
const bookCovers = ref<Record<string, BookCoverEntry>>({})
const bookProgress = ref<Record<string, number>>({})
const coverBusyId = ref<string | null>(null)
let bookCoverSeq = 0
let pageMediaSeq = 0
let mediaOwnerDocId = ''
const studyCount = ref(0)
const sessionCount = ref(0)
const bookUsageRevision = ref(0)
const semanticRevision = ref(0)
let stopIndexUpdates: UnlistenFn | undefined
let unmounting = false

const attachedResearchSelection = ref<QuotedRange | null>(null)
const pendingResearchPrompt = ref<{ id: number; title: string; question: string; depth: ResearchDepth; prefillOnly?: boolean } | null>(null)
const activeBookProfile = ref<BookProfile | null>(null)
let promptCounter = 0

// 本页导览按当前正文页与模式绑定加载、生成和取消状态。
const guideState = ref<ChapterGuideState | null>(null) // 记录作品设置和本页缓存。
const guidePartial = ref<PartialChapterGuide | null>(null) // 保存当前页的流式预览。
const guideError = ref('') // 页面切换时清除上一页的错误。
const guideJob = ref<{ requestId: number; docId: string; pageKey: string } | null>(null) // 同书只运行当前页或它的下一页任务。
const guideConfirmOpen = ref(false)
const guideConfirmBusy = ref(false)
const guideConfirmError = ref('')
const guideConfirmIsReconfirm = ref(false)
const guideSaving = ref(false) // 保存模式与授权时暂停自动生成。
const guidePageKey = computed(() => page.value ? guideBoundsKey(page.value.start_offset, page.value.end_offset) : null) // 页范围采用读取结果。
const guideLoading = computed(() => !!guideJob.value && guideJob.value.pageKey === guidePageKey.value) // 后台预备不改变当前页的卡片。
let guideLoadedPageKey: string | null = null // 未读取本页缓存前不发送请求。
let guidePrewarmAttempt: string | null = null // 停留同页时不反复重试失败或空白的下一页。
let guideLoadSeq = 0 // 区分并发的页状态查询。
let guideRequestId = crypto.getRandomValues(new Uint32Array(1))[0]! * 1_000_000 // 区分同页重试与已经离开的请求。
let guideTimer: number | undefined // 翻页防抖，避免快速浏览时重复请求。
let stopGuideUpdate: UnlistenFn | undefined
let stopGuideFinished: UnlistenFn | undefined

function clearGuideTimer() { // 清除尚未开始的本页任务。
  if (guideTimer !== undefined) window.clearTimeout(guideTimer) // 取消等待中的回调。
  guideTimer = undefined // 下一页按新范围调度。
}

function stopPageGuide() { // 取消离开页面的导览生成。
  clearGuideTimer() // 同时取消尚未发起的请求。
  const job = guideJob.value // 只取消目前跟踪的请求。
  guideJob.value = null // 立即停止显示旧页进度。
  guidePartial.value = null // 不把流式内容带到后续页。
  if (job) void cancelBookChapterGuide(job.docId, job.requestId).catch(() => {}) // 只影响这次请求。
}

function launchPageGuide(force = false, prewarm = false) { // 同一套请求既生成当前页，也可预备相邻页。
  clearGuideTimer() // 手动重试接管已安排的自动请求。
  if (companionWeb && !companionOnline.value) {
    if (force) guideError.value = '连接桌面端后可生成本页导览。'
    return
  }
  const docId = book.value?.document_id // 将请求绑定到正在阅读的快照。
  const state = guideState.value // 检查用户已确认的配置。
  const current = page.value // 绑定实际正在阅读的页。
  const range = prewarm ? state?.next_page : current // 背景任务只使用后端返回的相邻页。
  if (!docId || !state || state.document_id !== docId || !current?.text.trim() || !range || !state.settings.enabled
    || guideLoadedPageKey !== guidePageKey.value || guideSaving.value || guideConfirmBusy.value || guideJob.value) return // 等待本页数据与设置就绪。
  if (state.needs_reconfirm) { // 未确认新的模型端点时暂停发送正文。
    if (force) void openGuideConfirmDialog(true) // 手动操作可以打开确认入口。
    return // 自动请求保持暂停。
  }
  if (!state.engine.ready) { // 已缓存导览在模型不可用时仍可查看。
    if (force) guideError.value = state.engine.error || '请先配置 AI 引擎。' // 手动生成时显示具体状态。
    return // 等待模型可用。
  }
  if (!force && (guideError.value || returnPosition.value || activeTab.value !== 'reader' || reading.value)) return // 临时跳转不自动请求正文。
  const pageKey = guideBoundsKey(range.start_offset, range.end_offset) // 给结果和取消操作绑定目标页。
  if (prewarm) { // 当前页准备好后，才安排下一页。
    if (!state.guide || state.next_page?.cached || guidePrewarmAttempt === pageKey) return // 复用现有作品授权，缓存命中时无需预备。
    guidePrewarmAttempt = pageKey // 在当前页停留期间最多预备一次。
  } else if (!force && state.guide) return // 同页同模式已命中缓存。
  const requestId = ++guideRequestId // 每次生成分配唯一的界面请求标识。
  guideError.value = '' // 新请求清理当前页的错误。
  guideJob.value = { docId, requestId, pageKey } // 标记在途请求的实际目标页。
  void startChapterGuideJob({ documentId: docId, range, requestId, guideMode: 'inquiry',
    forceRegenerate: force, prewarmFrom: prewarm ? current.start_offset : undefined }).then(() => { // 预备时让后端核对前后两页相邻。
    if (guideJob.value?.requestId !== requestId) void cancelBookChapterGuide(docId, requestId).catch(() => {}) // 覆盖任务登记前已切页的情况。
  }).catch(err => {
    if (guideJob.value?.requestId !== requestId) return // 忽略已经离开页面的启动结果。
    stopPageGuide() // 清空失败请求的等待状态。
    if (pageKey === guidePageKey.value) guideError.value = errorMessage(err) // 背景失败不打断正在阅读的页。
  })
}

function schedulePageGuide() { // 当前页优先，闲下来立刻预备紧邻下一页。
  clearGuideTimer() // 只保留最后一次打开页面的请求。
  if (activeTab.value !== 'reader' || !page.value || reading.value || returnPosition.value || guideJob.value) return // 正常阅读时才自动排队。
  if (guideLoadedPageKey !== guidePageKey.value) return // 等当前页状态读取完成。
  const prewarm = Boolean(guideState.value?.guide) // 当前页命中缓存或已生成，即可预备紧邻下一页。
  guideTimer = window.setTimeout(() => launchPageGuide(false, prewarm), prewarm ? 80 : 120) // 极短防抖跳过连续快速翻页，减少盲等。
}

async function refreshChapterGuideState(docId: string, autoKick = true) { // 加载精确页的已有导览与独立开关。
  const seq = ++guideLoadSeq // 页变化后丢弃旧查询。
  const range = page.value // 发送实际打开的页范围。
  const key = guidePageKey.value // 用于确认异步结果属于当前页。
  try {
    const state = await getChapterGuideState(docId, range) // 命中缓存时只做本地读取。
    if (unmounting || seq !== guideLoadSeq || book.value?.document_id !== docId || key !== guidePageKey.value) return // 不覆盖其他页的状态。
    const completed = guideState.value?.guide // 翻页读取缓存时，在途的下一页导览可能刚好完成。
    if (!state.guide && completed?.document_id === docId && completed.guide_mode === state.active_mode
      && guideBoundsKey(completed.start_offset, completed.end_offset) === key) state.guide = completed // 保留已经到达的本页结果。
    guideLoadedPageKey = key // 现在可以根据本页缓存决定是否生成。
    guideState.value = state // 更新当前页及已确认的设置。
    if (autoKick) schedulePageGuide() // 阅读状态允许时自动生成。
  } catch (err) {
    if (isCompanionConnectionError(err)) return
    if (seq === guideLoadSeq && book.value?.document_id === docId) guideError.value = errorMessage(err) // 在当前阅读页提示读取失败。
  }
}

watch([() => book.value?.document_id, guidePageKey], ([docId, pageKey], [previousDoc]) => { // 目录跳转和翻页统一通过正文页变化触发。
  guideLoadSeq += 1 // 旧页未完成的状态查询失效。
  guideLoadedPageKey = null // 等本页缓存读取完成才开始生成。
  const running = guideJob.value // 翻到正在预备的页时保留原任务及已到达的流式内容。
  clearGuideTimer() // 丢弃原阅读页尚未开始的定时请求。
  if (running && (running.docId !== docId || running.pageKey !== pageKey)) stopPageGuide() // 跳过目标页时才取消。
  guidePrewarmAttempt = null // 新页可以预备它自己的下一页。
  guideError.value = '' // 清除上一页的加载或生成错误。
  if (docId !== previousDoc) { // 换书时重新加载独立的授权。
    guideState.value = null // 不复用另一作品的缓存。
    guideConfirmOpen.value = false // 旧书的确认弹窗不能用于新书。
  } // 同书翻页保留开关与显示偏好。
  if (docId && page.value) void refreshChapterGuideState(docId) // 打开一页时读取其缓存。
})

watch([activeTab, reading, returnPosition], () => { // 等正常阅读视图可见且页定位完成后调度。
  if (activeTab.value !== 'reader' || returnPosition.value) { // 离开阅读页或临时跳转时停止旧任务。
    if (guideJob.value && !guideLoading.value) guidePrewarmAttempt = null // 返回同一页时允许继续尚未完成的预备。
    stopPageGuide() // 暂停当前阅读之外的请求。
  }
  schedulePageGuide() // 进入正文或返回原阅读位置时继续。
})

async function updateGuideSettings(input: { enabled?: boolean; confirmEndpoint?: boolean }) { // 应用按书保存的开关与端点授权。
  const documentId = book.value?.document_id // 将设置绑定到当前作品。
  if (!documentId || guideSaving.value) return // 避免并发覆盖同一书的设置。
  guideSaving.value = true // 保存过程中暂停新模型调用。
  guideLoadSeq += 1 // 不采用保存前发出的旧设置查询。
  stopPageGuide() // 正在运行的请求使用的是旧设置。
  guidePrewarmAttempt = null // 重新允许预备紧邻下一页。
  guideError.value = '' // 清除旧配置下的报错。
  try {
    const key = guidePageKey.value // 记录本次设置请求发起的页。
    const updated = await saveChapterGuideSettings({ documentId, range: page.value, ...input }) // 保存并读取本页缓存。
    if (book.value?.document_id !== documentId) return // 不把设置应用到已切换的书。
    if (key === guidePageKey.value) { // 只直接采用当前页的缓存结果。
      guideLoadSeq += 1 // 让更早发出的状态读取失效。
      guideLoadedPageKey = key // 当前页的缓存已经随设置返回。
      guideState.value = updated // 更新导览开关状态。
    } else {
      await refreshChapterGuideState(documentId, false) // 设置保存过程中翻页时重新读取新页。
    }
  } finally {
    guideSaving.value = false // 本书的新设置可以用于后续导览。
    schedulePageGuide() // 成功后自动补齐当前页导览。
  }
}

async function handleToggleGuideEnabled() { // 为当前书打开确认或关闭自动导览。
  if (guideState.value?.settings.enabled) {
    try {
      await updateGuideSettings({ enabled: false }) // 保留离线缓存并停止模型调用。
    } catch (err) {
      guideError.value = errorMessage(err) // 在阅读页提示关闭失败。
    }
    return
  }
  const docId = book.value?.document_id
  if (docId) {
    try {
      const fresh = await getChapterGuideState(docId, page.value)
      if (book.value?.document_id === docId) {
        guideState.value = fresh
        guideLoadedPageKey = guidePageKey.value
        if (fresh.engine.ready && fresh.endpoint_already_granted) {
          // 同书已在「AI 语境」确认过同一端点，或为本机模型：一键直开免重复打断弹窗
          await updateGuideSettings({ enabled: true, confirmEndpoint: true })
          return
        }
      }
    } catch {
      // 读取失败则回退到常规确认窗提示
    }
  }
  await openGuideConfirmDialog(false) // 首次外部端点开启前显示页范围与模型端点。
}

async function openGuideConfirmDialog(isReconfirm: boolean) {
  const docId = book.value?.document_id
  if (!docId) return
  guideConfirmError.value = ''
  guideConfirmIsReconfirm.value = isReconfirm
  try {
    const key = guidePageKey.value // 将设置预览绑定到发起时的页。
    const fresh = await getChapterGuideState(docId, page.value) // 显示最新模型与本页范围。
    if (book.value?.document_id !== docId || guidePageKey.value !== key) return // 不弹出已离开页面的确认。
    guideLoadedPageKey = key // 同时更新当前页的缓存状态。
    guideState.value = fresh
    if (!fresh.engine.ready) {
      guideConfirmError.value = fresh.engine.error || '请先在「AI 引擎」完成模型配置。'
    }
    guideConfirmOpen.value = true
  } catch (err) {
    if (book.value?.document_id === docId) guideError.value = errorMessage(err) // 只在当前作品提示配置读取错误。
  }
}

async function confirmEnableGuide() {
  if (!book.value || guideConfirmBusy.value) return // 防止重复提交授权。
  guideConfirmBusy.value = true
  guideConfirmError.value = ''
  try {
    await updateGuideSettings({ enabled: true, confirmEndpoint: true }) // 明确确认页范围及目标引擎。
    guideConfirmOpen.value = false
  } catch (err) {
    guideConfirmError.value = errorMessage(err)
  } finally {
    guideConfirmBusy.value = false
    schedulePageGuide() // 确认结束后生成当前实际打开的一页。
  }
}

async function handleToggleGuideCollapsed(collapsed: boolean) {
  const docId = book.value?.document_id
  if (!docId || !guideState.value) return
  guideState.value = {
    ...guideState.value,
    settings: { ...guideState.value.settings, default_collapsed: collapsed },
  }
  await saveChapterGuideSettings({ documentId: docId, defaultCollapsed: collapsed }).catch(() => {})
}

function handleRegenerateGuide() { // 卡片只允许重试或重生成其所在的一页。
  if (guideJob.value && !guideLoading.value) { // 用户手动操作优先于背景请求。
    stopPageGuide() // 先取消正在预备的下一页。
    guidePrewarmAttempt = null // 重新生成当前页后可继续预备。
  } // 正在生成本页时不会重复提交。
  launchPageGuide(true) // 跳过该页当前模式的已有缓存。
}

function handleLocateGuideQuote(anchor: GuideWatchAnchor) {
  if (!book.value || !anchor.quote) return
  void goToMatch({
    start_offset: anchor.start_offset,
    end_offset: anchor.end_offset,
    match: anchor.quote,
    before: '',
    after: '',
  })
}

function handleCatalogRebuilt(nextCatalog: Catalog) {
  catalog.value = nextCatalog
  const docId = book.value?.document_id // 目录重建只刷新与目录相关的引用。
  if (docId && page.value) void refreshPageReferences(docId, page.value.start_offset, page.value.end_offset, true) // 当前页导览继续按已打开的正文范围展示。
}

watch(() => book.value?.document_id, async docId => {
  if (!docId) {
    activeBookProfile.value = null
    return
  }
  try {
    const prof = await getBookProfile(docId)
    if (book.value?.document_id === docId) activeBookProfile.value = prof
  } catch {
    if (book.value?.document_id === docId) activeBookProfile.value = null
  }
}, { immediate: true })

function openTopicMapsSidebar() {
  if (compactCompanion.value) mobileDrawer.value = 'research'
  companionMode.value = 'maps'
  companionCollapsed.value = false
  researchSidebar.value?.openTopicMaps()
}

function handleBookGenreChanged(updated: Book) {
  books.value = books.value.map(b => (b.document_id === updated.document_id ? updated : b))
  if (book.value?.document_id === updated.document_id) {
    book.value = updated
    void getBookProfile(updated.document_id).then(prof => {
      if (book.value?.document_id === updated.document_id) activeBookProfile.value = prof
    }).catch(() => {})
  }
  notice.value = `已将《${updated.title}》的书籍类型更新为「${updated.primary_genre_label || updated.short_genre_label}」。`
}

const readingPreferences = ref<ReadingPreferences>({ ...defaultReadingPreferences })
const readingPreferencesLoadFailed = ref(false)
const engineSettings = ref<EngineSettings>({ active: null, profiles: {} })

let typographyRevision = 0
let readRequest = 0
let searchRequest = 0
let annotationsRequest = 0
let positionTimer: number | undefined
let positionDirty = false
let knownPosition: ReadingPosition | null = null
let positionWrites = Promise.resolve()

watch(() => readingPreferences.value.theme, theme => {
  document.documentElement.dataset.readingTheme = theme
  document.documentElement.dataset.readingTone = isDarkTheme(theme) ? 'dark' : 'light'
}, { immediate: true })

watch(
  () => [
    readingPreferences.value.font_family,
    readingPreferences.value.custom_font_name,
    readingPreferences.value.font_size_px,
    readingPreferences.value.line_height,
    readingPreferences.value.paragraph_spacing,
    readingPreferences.value.letter_spacing,
  ] as const,
  () => {
    const prefs = readingPreferences.value
    const rootStyle = document.documentElement.style
    rootStyle.setProperty('--reader-font-family', resolveReaderFontStack(prefs))
    rootStyle.setProperty('--reader-font-size', `${prefs.font_size_px}px`)
    rootStyle.setProperty('--reader-line-height', String(prefs.line_height))
    rootStyle.setProperty('--reader-para-gap', `${prefs.paragraph_spacing}em`)
    rootStyle.setProperty('--reader-letter-spacing', `${prefs.letter_spacing}em`)
  },
  { immediate: true },
)

const currentChapterOffset = computed(() => {
  const offset = selectedMatch.value?.start_offset ?? page.value?.start_offset ?? 0
  return chapterAt(catalog.value, offset)?.start_offset ?? null
})

function storeReadingPosition() {
  window.clearTimeout(positionTimer)
  positionTimer = undefined
  if (!positionDirty || !book.value || !page.value || reading.value || returnPosition.value) return
  const offset = reader.value?.visibleOffset()
  if (offset === undefined) return
  positionDirty = false
  const position = { page_start: page.value.start_offset, offset }
  if (knownPosition?.page_start === position.page_start && knownPosition.offset === offset) return
  const documentId = book.value.document_id
  knownPosition = position
  positionWrites = positionWrites.then(async () => {
    try {
      await saveReadingPosition(documentId, position)
      if (knownPosition === position) progressError.value = ''
    } catch {
      if (knownPosition === position) {
        knownPosition = null
        positionDirty = true
        progressError.value = '未能保存阅读位置。'
      }
    }
  })
}

function handleReaderScroll() {
  if (mobileChromeAuto.value && mobileNavRevealed.value && !mobileDrawer.value) {
    setMobileNav(false)
  }
  scheduleReadingPosition()
}

function scheduleReadingPosition() {
  if (reading.value || returnPosition.value) return
  positionDirty = true
  if (positionTimer === undefined) positionTimer = window.setTimeout(storeReadingPosition, 250)
}

function saveWhenHidden() {
  if (document.hidden) storeReadingPosition()
  else if (companionWeb) refreshCompanionConnection()
}

function offerReadingPosition(documentId: string, position: ReadingPosition | null) {
  const current = page.value
  if (!position || book.value?.document_id !== documentId || !current) return
  if (knownPosition?.offset === position.offset || (current.start_offset <= position.offset && position.offset < current.end_offset)) return
  incomingPosition.value = position
}

async function refreshCompanionLibrary() {
  if (loadingLibrary.value) return
  try {
    const documents = await listDocuments()
    if (book.value && documents.some(item => item.document_id === book.value?.document_id)) {
      books.value = documents
    } else if (documents.length || book.value) {
      await loadLibrary()
    }
  } catch { /* 保留当前阅读内容。 */ }
}

async function refreshCompanionReading() {
  void refreshCompanionLibrary()
  const id = book.value?.document_id
  if (!id) return
  void refreshAnnotations()
  void refreshBookmarks()
  void refreshChapterGuideState(id, false)
  // 先把手机本地尚未落盘或队列中的阅读位置推完，再检查桌面端是否真的有新进度，
  // 避免刚切页/亮屏重连时把本机未同步前的旧服务端位置误报成「桌面端已读至新位置」
  if (positionDirty) storeReadingPosition()
  await positionWrites
  await syncCompanionWrites()
  if (book.value?.document_id !== id || positionDirty || id in companionConflicts.value) return
  if (await hasPendingPositionWrite(id)) return
  try {
    const remote = await fetchCompanionPosition(id)
    if (book.value?.document_id !== id || positionDirty || id in companionConflicts.value) return
    if (isKnownCompanionPosition(id, remote)) return
    offerReadingPosition(id, remote)
  } catch { /* 缓存正文仍可使用。 */ }
}

async function followIncomingPosition(position: ReadingPosition | null = incomingPosition.value) {
  if (!position) return
  window.clearTimeout(positionTimer)
  positionTimer = undefined
  positionDirty = false
  showMobileReader()
  returnPosition.value = null
  selectedMatch.value = null
  if (await openPage(position.page_start, position.offset)) {
    knownPosition = position
    if (companionWeb && book.value) void acceptCompanionPosition(book.value.document_id, position)
    incomingPosition.value = null
  }
}

async function handlePositionConflict(keepPhone: boolean) {
  const id = book.value?.document_id
  if (!id) return
  try {
    const position = await resolveCompanionPosition(id, keepPhone)
    if (!keepPhone && book.value?.document_id === id) {
      incomingPosition.value = null
      await followIncomingPosition(position ?? { page_start: 0, offset: 0 })
    }
  } catch (error) {
    progressError.value = errorMessage(error)
  }
}

function handleAnnotationSync(event: Event) {
  if ((event as CustomEvent<string>).detail === book.value?.document_id) void refreshAnnotations()
}

function handleWorkspaceReadingEvent({ payload }: { payload: { document_id: string; position: ReadingPosition; source?: 'desktop' | 'companion' } }) {
  // 忽略本端自己刚刚写回后经事件总线回显的旧进度，避免误报「桌面端/伴读端已读至新位置」
  if (companionWeb && payload.source === 'companion') return
  if (!companionWeb && payload.source === 'desktop') return
  offerReadingPosition(payload.document_id, payload.position)
}

function handleAnnotationEvent({ payload }: { payload: string }) {
  if (payload === book.value?.document_id) void refreshAnnotations()
}

function handleBookmarkEvent({ payload }: { payload: string }) {
  if (payload === book.value?.document_id) void refreshBookmarks()
}

async function refreshEngineMeta() {
  try {
    engineSettings.value = await loadEngineSettings()
  } catch {
    // 引擎元数据在用户打开设置时再次读取
  }
}

async function loadLibrary() {
  loadingLibrary.value = true
  libraryError.value = ''
  try {
    const documents = await listDocuments()
    try {
      readingPreferences.value = await loadReadingPreferences()
      readingPreferencesLoadFailed.value = false
    } catch {
      readingPreferencesLoadFailed.value = true
    }
    void refreshEngineMeta()
    books.value = documents
    if (books.value[0]) {
      const keepCurrent = book.value && documents.find(d => d.document_id === book.value?.document_id)
      const recent = companionWeb ? [...documents].sort((a, b) =>
        (recentBookMap.value[b.document_id] ?? 0) - (recentBookMap.value[a.document_id] ?? 0),
      )[0] : undefined
      await openBook(keepCurrent ?? recent ?? books.value[0], true)
    } else {
      book.value = null
      page.value = null
      catalog.value = null
    }
  } catch (error) {
    libraryError.value = errorMessage(error)
  } finally {
    loadingLibrary.value = false
    if (!onboardingAutoChecked) {
      onboardingAutoChecked = true
      try {
        if (!companionWeb) {
          if (!localStorage.getItem(ONBOARDING_SEEN_KEY) && !dialog.value) {
            dialog.value = 'onboarding'
          }
        } else if (compactCompanion.value) {
          if (!localStorage.getItem(MOBILE_GUIDE_SEEN_KEY) && !dialog.value) {
            mobileGuideOpen.value = true
          }
        }
      } catch {
        // 忽略受限环境 localStorage 异常
      }
    }
  }
}

async function finishImport(imported: DocumentImportResult) {
  dialog.value = null
  shelfOpen.value = false
  libraryError.value = ''
  notice.value = imported.reused ? '此文件已在书库中，已打开原有不可变快照。' : `已导入《${imported.document.title}》。`
  if (!books.value.some(item => item.document_id === imported.document.document_id)) {
    books.value = [imported.document, ...books.value]
  }
  activeTab.value = 'reader'
  await openBook(imported.document)
}

async function handleBookSourceSynced(document: Book) {
  try {
    const fresh = await listDocuments()
    books.value = fresh
    if (book.value && !fresh.some(item => item.document_id === book.value?.document_id)) {
      const target = fresh.find(item => item.document_id === document.document_id) ?? fresh[0]
      if (target) await openBook(target, true)
    }
  } catch {
    if (!books.value.some(item => item.document_id === document.document_id)) {
      books.value = [document, ...books.value]
    }
  }
  notice.value = `已将《${document.title}》同步入库为最新原文快照。`
}

function togglePinBook(documentId: string) {
  const exists = pinnedBookIds.value.includes(documentId)
  pinnedBookIds.value = exists
    ? pinnedBookIds.value.filter(id => id !== documentId)
    : [documentId, ...pinnedBookIds.value]
  savePinnedBookIds(pinnedBookIds.value)
}

function recordBookOpened(documentId: string) {
  recentBookMap.value = { ...recentBookMap.value, [documentId]: Date.now() }
  saveRecentBookMap(recentBookMap.value)
}

async function openBookFromNavigation(document: Book) {
  if (companionWeb) showMobileReader()
  shelfOpen.value = false
  await openBook(document)
}

async function openBookById(documentId: string) {
  shelfOpen.value = false
  let target = books.value.find(item => item.document_id === documentId)
  if (!target) {
    const fresh = await listDocuments().catch(() => books.value)
    books.value = fresh
    target = fresh.find(item => item.document_id === documentId)
  }
  if (target) {
    activeTab.value = 'reader'
    await openBook(target)
  }
}

async function openBook(document: Book, force = false) {
  recordBookOpened(document.document_id)
  if (!force && book.value?.document_id === document.document_id && page.value) return
  storeReadingPosition()
  const request = ++readRequest
  reading.value = true
  readerError.value = ''
  progressError.value = ''
  positionDirty = false
  knownPosition = null
  incomingPosition.value = null
  if (book.value?.document_id !== document.document_id) {
    focusedStudy.value = undefined
    focusedWikiTarget.value = null
  }
  book.value = document
  annotations.value = []
  bookmarks.value = []
  studyCount.value = 0
  attachedResearchSelection.value = null
  void refreshAnnotations()
  void refreshBookmarks()
  void listPassageStudies(document.document_id, false)
    .then(list => { if (book.value?.document_id === document.document_id) studyCount.value = list.length })
    .catch(() => {})
  page.value = null
  catalog.value = null
  result.value = null
  selectedMatch.value = null
  returnPosition.value = null
  searchError.value = ''
  searchRequest += 1
  searching.value = false
  let position: ReadingPosition | null = null
  await positionWrites
  if (request !== readRequest) return
  try {
    position = await loadReadingPosition(document.document_id)
  } catch {
    if (request === readRequest) progressError.value = '未能读取上次的阅读位置，已打开书籍开头。'
  }
  if (request !== readRequest) return
  knownPosition = position ?? { page_start: 0, offset: 0 }
  await openPage(knownPosition.page_start, knownPosition.offset)
}

let lastHydratedPageKey = ''

async function openPage(offset: number, resumeAt?: number, endBefore?: number): Promise<boolean> {
  if (!book.value) return false
  const docId = book.value.document_id
  const request = ++readRequest
  reading.value = true
  readerError.value = ''
  try {
    let nextPage = await readDocument(docId, offset, catalog.value === null)
    if (request !== readRequest || book.value?.document_id !== docId) return false
    // After a chapter jump near the start of a book, the previous read can overlap the current section.
    if (endBefore !== undefined && nextPage.start_offset < endBefore && endBefore < nextPage.end_offset) {
      nextPage = {
        ...nextPage,
        text: Array.from(nextPage.text).slice(0, endBefore - nextPage.start_offset).join(''),
        end_offset: endBefore,
        next_offset: endBefore,
      }
    }

    // 与正文原子并行拉取排版样式、插图占位元数据与文内注码（命中缓存 0ms），
    // 保证首帧即渲染完整图片 loading 占位框与样式，正文绝不会在加载后被挤下去。
    if (mediaOwnerDocId !== docId) {
      revokeAllMediaUrls()
      allBookMedia.value = []
      totalMediaCount.value = 0
      mediaLightbox.value = { open: false, mediaId: null, gallery: false }
      mediaOwnerDocId = docId
    }
    const [stylesRes, mediaRes, refsRes] = await Promise.all([
      ensureAndListPageStyles(docId, nextPage.start_offset, nextPage.end_offset, false).catch(() => null),
      ensureAndListEpubMedia(docId, nextPage.start_offset, nextPage.end_offset, false, false).catch(() => null),
      ensureAndListPageReferences(docId, nextPage.start_offset, nextPage.end_offset, false).catch(() => null),
    ])
    if (request !== readRequest || book.value?.document_id !== docId) return false

    lastHydratedPageKey = `${docId}:${nextPage.start_offset}:${nextPage.end_offset}`
    pageStyles.value = stylesRes
    pageReferences.value = refsRes?.links || []
    pageMedia.value = mediaRes?.page_media || []
    if (mediaRes) {
      totalMediaCount.value = mediaRes.total_media || 0
      if (mediaRes.all_media) allBookMedia.value = mediaRes.all_media
    }
    page.value = nextPage
    if (nextPage.catalog) catalog.value = nextPage.catalog
    if (companionWeb) {
      const chaps = catalog.value?.chapters ?? []
      const extraOffsets: number[] = []
      if (chaps.length) {
        let idx = -1
        for (let i = 0; i < chaps.length; i += 1) {
          if (chaps[i]!.start_offset <= nextPage.start_offset) idx = i
          else break
        }
        if (idx > 0) extraOffsets.push(chaps[idx - 1]!.start_offset)
        if (idx + 1 < chaps.length) extraOffsets.push(chaps[idx + 1]!.start_offset)
      }
      void prefetchReadingPages(docId, nextPage, extraOffsets)
    }
    await nextTick()
    if (request !== readRequest) return false
    reader.value?.setScroll(0)
    if (resumeAt !== undefined) reader.value?.scrollToOffset(resumeAt)
    return true
  } catch (error) {
    if (request === readRequest) readerError.value = errorMessage(error)
    return false
  } finally {
    if (request === readRequest) reading.value = false
  }
}

async function turnPage(offset: number, resumeAt?: number, endBefore?: number) {
  if (mobileChromeAuto.value && mobileNavRevealed.value && !mobileDrawer.value) {
    setMobileNav(false)
  }
  if (await openPage(offset, resumeAt, endBefore)) {
    selectedMatch.value = null
    await nextTick()
    positionDirty = true
    scheduleReadingPosition()
  }
}

async function jumpToChapter(offset: number) {
  if (!page.value || reading.value) return
  storeReadingPosition()
  const previous = returnPosition.value
  returnPosition.value ??= {
    page: page.value,
    scrollTop: reader.value?.getScroll() ?? 0,
    offset: reader.value?.visibleOffset(),
    typographyRevision,
  }
  const savedReturn = returnPosition.value
  if (!(await openPage(offset))) {
    if (!previous && returnPosition.value === savedReturn) returnPosition.value = null
    return
  }
  returnBannerDismissed.value = false
  selectedMatch.value = null
}

async function jumpToOffset(targetOffset: number) {
  const currentBook = book.value
  const previousPage = page.value
  if (!currentBook || !previousPage || reading.value) return
  const clamped = Math.max(0, Math.min(Math.max(0, currentBook.char_count - 1), Math.round(targetOffset)))
  storeReadingPosition()
  returnPosition.value ??= {
    page: previousPage,
    scrollTop: reader.value?.getScroll() ?? 0,
    offset: reader.value?.visibleOffset(),
    typographyRevision,
  }
  selectedMatch.value = null
  if (clamped >= previousPage.start_offset && clamped < previousPage.end_offset) {
    returnBannerDismissed.value = false
    reader.value?.scrollToOffset(clamped)
    positionDirty = true
    scheduleReadingPosition()
    return
  }
  const segmentStart = Math.floor(clamped / 6000) * 6000
  if (await openPage(segmentStart, clamped)) {
    returnBannerDismissed.value = false
    await nextTick()
    positionDirty = true
    storeReadingPosition()
  }
}

async function search(query: string) {
  if (!book.value || !query.trim() || searching.value) return
  const request = ++searchRequest
  searching.value = true
  searchError.value = ''
  result.value = null
  selectedMatch.value = null
  try {
    const found = await searchDocument(book.value.document_id, query)
    if (request === searchRequest) result.value = found
  } catch (error) {
    if (request === searchRequest) searchError.value = errorMessage(error)
  } finally {
    if (request === searchRequest) searching.value = false
  }
}

async function goToMatch(match: Match, contextBefore = 1500) {
  const previousPage = page.value
  const documentId = book.value?.document_id
  if (documentId === undefined || !previousPage || reading.value) return
  storeReadingPosition()
  const wasTemporary = returnPosition.value !== null
  returnPosition.value ??= {
    page: previousPage,
    scrollTop: reader.value?.getScroll() ?? 0,
    offset: reader.value?.visibleOffset(),
    typographyRevision,
  }
  shelfOpen.value = false
  activeTab.value = 'reader'
  mobileDrawer.value = null
  await nextTick()
  if (match.start_offset < previousPage.start_offset || match.end_offset > previousPage.end_offset) {
    if (!(await openPage(Math.max(0, match.start_offset - contextBefore)))) {
      if (!wasTemporary && book.value?.document_id === documentId) returnPosition.value = null
      return
    }
  }
  if (book.value?.document_id !== documentId) return
  returnBannerDismissed.value = false
  selectedMatch.value = match
  await nextTick()
  reader.value?.focusMatch()
}

async function returnToReading() {
  if (!returnPosition.value) return
  const position = returnPosition.value
  selectedMatch.value = null
  page.value = position.page
  shelfOpen.value = false
  activeTab.value = 'reader'
  await nextTick()
  if (returnPosition.value !== position) return
  const offset = (position.typographyRevision === typographyRevision && readingPreferences.value.reading_mode === 'scroll')
    ? undefined
    : position.offset
  reader.value?.restoreReading(position.scrollTop, offset)
  returnPosition.value = null
}

function citePassage(point: PassagePoint, documentId: string) {
  if (book.value?.document_id !== documentId) return
  dialog.value = null
  void goToMatch({ ...point, match: point.quote, before: '', after: '' })
}

async function citeFromSidebar(payload: { start_offset: number; end_offset: number; quote: string; documentId: string }) {
  if (book.value?.document_id !== payload.documentId) {
    const targetBook = books.value.find(b => b.document_id === payload.documentId)
    if (!targetBook) return
    await openBook(targetBook)
  }
  if (book.value?.document_id !== payload.documentId) return
  await goToMatch({
    start_offset: payload.start_offset,
    end_offset: payload.end_offset,
    match: payload.quote,
    before: '',
    after: '',
  })
}

async function handleDocumentDeleted(documentId: string) {
  const wasActive = book.value?.document_id === documentId
  books.value = books.value.filter(b => b.document_id !== documentId)
  if (pinnedBookIds.value.includes(documentId)) {
    pinnedBookIds.value = pinnedBookIds.value.filter(id => id !== documentId)
    savePinnedBookIds(pinnedBookIds.value)
  }
  notice.value = '已从本地书库移除所选原文快照。'
  if (!wasActive) return
  if (books.value[0]) {
    await openBook(books.value[0], true)
  } else {
    book.value = null
    page.value = null
    catalog.value = null
  }
}

function handleGlobalKeydown(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    commandPaletteOpen.value = !commandPaletteOpen.value
    return
  }
  if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key === '\\') {
    const target = event.target as HTMLElement | null
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) return
    event.preventDefault()
    toggleBothSidebars()
    return
  }
  if (event.key === 'F11' && !event.metaKey && !event.ctrlKey && !event.altKey) {
    event.preventDefault()
    void handleToggleWindowFullscreen()
  }
}

function syncWebFullscreenState() {
  if (!companionWeb) return
  windowFullscreen.value = Boolean(document.fullscreenElement)
}

async function handleToggleWindowFullscreen() {
  if (compactCompanion.value) {
    toggleMobileReaderFocus()
    return
  }
  if (companionWeb) {
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen()
      } else if (document.documentElement.requestFullscreen) {
        await document.documentElement.requestFullscreen()
      } else {
        toggleBothSidebars()
      }
      windowFullscreen.value = Boolean(document.fullscreenElement)
    } catch {
      toggleBothSidebars()
    }
    return
  }
  try {
    windowFullscreen.value = await toggleWindowFullscreen()
  } catch {
    // 非桌面窗口环境下静默回退至沉浸双侧栏收起模式
    toggleBothSidebars()
  }
}

function openPassage(range: TextRange, selectionOnly: boolean) {
  if (!book.value || !page.value || reading.value) return
  const { start_offset, end_offset } = range
  passageInitialQuestion.value = ''
  passageResumeTaskId.value = undefined
  passageTarget.value = { documentId: book.value.document_id, range: { start_offset, end_offset }, selectionOnly }
  dialog.value = 'passage'
  if (selectionOnly) window.getSelection()?.removeAllRanges()
}

function openSearchPassage() {
  if (selectedMatch.value) openPassage(selectedMatch.value, false)
}

function openRecheck(studyId: string, documentId: string) {
  if (book.value?.document_id !== documentId) return
  passageInitialQuestion.value = ''
  passageResumeTaskId.value = undefined
  passageTarget.value = { documentId, recheckStudyId: studyId }
  dialog.value = 'passage'
}

function closePassage() {
  const target = passageTarget.value
  dialog.value = null
  if (target && 'recheckStudyId' in target) openStudies(target.recheckStudyId)
}

function configurePassage() {
  const target = passageTarget.value
  resumeRecheckAfterSettings.value = target !== null && 'recheckStudyId' in target
  dialog.value = 'engines'
}

function closeEngineSettings() {
  dialog.value = resumeRecheckAfterSettings.value ? 'passage' : null
  resumeRecheckAfterSettings.value = false
  if (book.value?.document_id) {
    void refreshChapterGuideState(book.value.document_id, false)
  }
}

function openStudies(studyId?: string) {
  focusedStudy.value = studyId
  dialog.value = null
  shelfOpen.value = false
  activeTab.value = 'research'
}

function openLlmWiki(slug?: string) {
  wikiTargetCounter += 1
  focusedWikiTarget.value = { id: wikiTargetCounter, slug }
  dialog.value = null
  shelfOpen.value = false
  activeTab.value = 'research'
}

function openBookmarks() {
  if (!page.value || reading.value) return
  bookmarkOffset.value = reader.value?.visibleOffset() ?? page.value.start_offset
  dialog.value = 'bookmarks'
}

async function refreshBookmarks() {
  if (!book.value) {
    bookmarks.value = []
    return
  }
  const request = ++bookmarksRequest
  try {
    const items = await listBookmarks(book.value.document_id)
    if (request === bookmarksRequest) bookmarks.value = items
  } catch {
    // 书签列表打开时可再次重试加载
  }
}

function showBookmarkFeedback(message: string) {
  if (bookmarkToastTimer !== undefined) window.clearTimeout(bookmarkToastTimer)
  bookmarkToast.value = message
  bookmarkToastTimer = window.setTimeout(() => {
    bookmarkToast.value = ''
    bookmarkToastTimer = undefined
  }, 1800)
}

async function toggleQuickBookmark(targetOffset: number) {
  if (!book.value || !page.value || reading.value || bookmarkBusy.value) return
  const docId = book.value.document_id
  const clamped = Math.max(0, Math.min(Math.max(0, book.value.char_count - 1), Math.round(targetOffset)))
  const existing = bookmarks.value.some(item => item.start_offset === clamped)
  bookmarkBusy.value = true
  try {
    await setBookmark(docId, clamped, !existing)
    if (book.value?.document_id === docId) {
      await refreshBookmarks()
      showBookmarkFeedback(existing ? '已取消书签' : '已落签')
    }
  } catch (error) {
    readerError.value = errorMessage(error)
  } finally {
    bookmarkBusy.value = false
  }
}

function jumpToBookmark(bookmark: Bookmark) {
  dialog.value = null
  void goToMatch({ ...bookmark, match: bookmark.quote, before: '', after: '' })
}

async function refreshAnnotations() {
  if (!book.value) return
  const request = ++annotationsRequest
  annotationsLoading.value = true
  annotationsError.value = ''
  try {
    const items = await listReadingAnnotations(book.value.document_id)
    if (request === annotationsRequest) annotations.value = items
  } catch (error) {
    if (request === annotationsRequest) annotationsError.value = errorMessage(error)
  } finally {
    if (request === annotationsRequest) annotationsLoading.value = false
  }
}

function revokeAllCoverUrls() {
  for (const entry of Object.values(bookCovers.value)) {
    if (entry.url) URL.revokeObjectURL(entry.url)
  }
  bookCovers.value = {}
}

function setSingleCoverEntry(documentId: string, entry: BookCoverEntry) {
  const prev = bookCovers.value[documentId]
  if (prev?.url && prev.url !== entry.url) {
    URL.revokeObjectURL(prev.url)
  }
  bookCovers.value = { ...bookCovers.value, [documentId]: entry }
}

async function refreshBookCovers(docIds: string[]) {
  const uniqueIds = Array.from(new Set(docIds.filter(Boolean)))
  if (!uniqueIds.length) {
    revokeAllCoverUrls()
    bookProgress.value = {}
    return
  }
  const seq = ++bookCoverSeq
  try {
    const res = await loadBookCovers(uniqueIds)
    if (unmounting || seq !== bookCoverSeq) return
    const nextCovers: Record<string, BookCoverEntry> = {}
    const validSet = new Set(uniqueIds)
    for (const [id, existing] of Object.entries(bookCovers.value)) {
      if (!validSet.has(id) && existing.url) {
        URL.revokeObjectURL(existing.url)
      }
    }
    for (const id of uniqueIds) {
      const payload = res.covers?.[id]
      if (payload) {
        const prev = bookCovers.value[id]
        if (prev?.url) URL.revokeObjectURL(prev.url)
        nextCovers[id] = payloadToCoverEntry(payload)
      } else if (bookCovers.value[id]) {
        nextCovers[id] = bookCovers.value[id]!
      }
    }
    bookCovers.value = nextCovers
    if (res.progress) {
      bookProgress.value = { ...bookProgress.value, ...res.progress }
    }
  } catch {
    // 封面读取失败时自动回退至出版级装帧封面，不阻塞书架
  }
}

async function handleChangeBookCover(documentId: string) {
  if (coverBusyId.value) return
  coverBusyId.value = documentId
  try {
    const res = await pickAndSetBookCover(documentId)
    if (res?.cover) {
      setSingleCoverEntry(documentId, payloadToCoverEntry(res.cover))
      notice.value = '作品封面已更新并保存在本地书库。'
    }
  } catch (err) {
    libraryError.value = errorMessage(err)
  } finally {
    coverBusyId.value = null
  }
}

async function handleResetBookCover(documentId: string) {
  if (coverBusyId.value) return
  coverBusyId.value = documentId
  try {
    const res = await resetBookCover(documentId)
    setSingleCoverEntry(documentId, payloadToCoverEntry(res.cover))
    notice.value = res.cover.source_kind === 'epub'
      ? '已恢复 EPUB 原书封面。'
      : '已恢复默认出版级装帧封面。'
  } catch (err) {
    libraryError.value = errorMessage(err)
  } finally {
    coverBusyId.value = null
  }
}

watch(
  () => books.value.map(b => b.document_id).join(','),
  () => {
    void refreshBookCovers(books.value.map(b => b.document_id))
  },
  { immediate: true },
)

function revokeAllMediaUrls() {
  for (const url of Object.values(mediaBlobUrls.value)) {
    URL.revokeObjectURL(url)
  }
  mediaBlobUrls.value = {}
  mediaLoadingIds.value = {}
}

async function refreshPageMedia(documentId: string, startOffset: number, endOffset: number, includeAll = false) {
  if (mediaOwnerDocId !== documentId) {
    revokeAllMediaUrls()
    allBookMedia.value = []
    totalMediaCount.value = 0
    mediaLightbox.value = { open: false, mediaId: null, gallery: false }
    mediaOwnerDocId = documentId
  }
  const seq = ++pageMediaSeq
  try {
    const res = await ensureAndListEpubMedia(documentId, startOffset, endOffset, includeAll, false)
    if (seq !== pageMediaSeq || book.value?.document_id !== documentId) return
    pageMedia.value = res.page_media || []
    totalMediaCount.value = res.total_media || 0
    if (res.all_media) {
      allBookMedia.value = res.all_media
    }
  } catch {
    if (seq === pageMediaSeq) pageMedia.value = []
  }
}

async function loadMediaBatch(mediaIds: string[]) {
  const docId = book.value?.document_id
  if (!docId || !mediaIds.length) return
  const pending = mediaIds.filter(id => !mediaBlobUrls.value[id] && !mediaLoadingIds.value[id])
  if (!pending.length) return
  const nextLoading = { ...mediaLoadingIds.value }
  for (const id of pending) nextLoading[id] = true
  mediaLoadingIds.value = nextLoading
  try {
    const res = await readEpubMediaBatch(docId, pending)
    if (book.value?.document_id !== docId) return
    const nextUrls = { ...mediaBlobUrls.value }
    for (const [id, payload] of Object.entries(res.items || {})) {
      if (!nextUrls[id] && payload?.data_base64 && payload?.media_type) {
        nextUrls[id] = base64ToObjectUrl(payload.data_base64, payload.media_type)
      }
    }
    mediaBlobUrls.value = nextUrls
  } catch {
    // 忽略单次插图解码失败，保留占位状态
  } finally {
    const cleaned = { ...mediaLoadingIds.value }
    for (const id of pending) delete cleaned[id]
    mediaLoadingIds.value = cleaned
  }
}

async function openMediaLightbox(payload: { mediaId?: string; gallery?: boolean }) {
  const docId = book.value?.document_id
  if (!docId) return
  if (!allBookMedia.value.length && totalMediaCount.value > 0) {
    const start = page.value?.start_offset ?? 0
    const end = page.value?.end_offset ?? 0
    await refreshPageMedia(docId, start, end, true)
  }
  if (!allBookMedia.value.length && !pageMedia.value.length) return
  mediaLightbox.value = {
    open: true,
    mediaId: payload.mediaId ?? null,
    gallery: Boolean(payload.gallery && !payload.mediaId),
  }
}

async function jumpToMediaOffset(offset: number) {
  if (!book.value) return
  const current = page.value
  if (current) {
    storeReadingPosition()
    returnPosition.value ??= {
      page: current,
      scrollTop: reader.value?.getScroll() ?? 0,
      offset: reader.value?.visibleOffset(),
      typographyRevision,
    }
  }
  shelfOpen.value = false
  activeTab.value = 'reader'
  await nextTick()
  if (await openPage(Math.max(0, offset - 120), offset)) returnBannerDismissed.value = false
}

async function refreshPageReferences(documentId: string, startOffset: number, endOffset: number, forceRebuild = false) {
  const seq = ++pageRefSeq
  try {
    const res = await ensureAndListPageReferences(documentId, startOffset, endOffset, forceRebuild)
    if (seq !== pageRefSeq || book.value?.document_id !== documentId) return
    pageReferences.value = res.links || []
  } catch {
    if (seq === pageRefSeq) pageReferences.value = []
  }
}

async function refreshPageStyles(documentId: string, startOffset: number, endOffset: number, forceRebuild = false) {
  const seq = ++pageStyleSeq
  try {
    const res = await ensureAndListPageStyles(documentId, startOffset, endOffset, forceRebuild)
    if (seq !== pageStyleSeq || book.value?.document_id !== documentId) return
    pageStyles.value = res
  } catch {
    if (seq === pageStyleSeq) pageStyles.value = null
  }
}

watch(
  () => [book.value?.document_id ?? '', page.value?.start_offset ?? -1, page.value?.end_offset ?? -1] as const,
  ([docId, start, end]) => {
    if (!docId || start < 0 || end <= start) {
      lastHydratedPageKey = ''
      pageReferences.value = []
      pageStyles.value = null
      pageMedia.value = []
      return
    }
    const key = `${docId}:${start}:${end}`
    if (key === lastHydratedPageKey) return
    void refreshPageReferences(docId, start, end, false)
    void refreshPageStyles(docId, start, end, false)
    void refreshPageMedia(docId, start, end, false)
  },
  { immediate: true },
)

function openAnnotationsModal(selection: QuotedRange | null = null, draftBody = '') {
  if (!page.value || reading.value) return
  annotationSelection.value = selection
  annotationInitialBody.value = draftBody
  dialog.value = 'annotations'
}

function handleSaveLookupAnnotation(payload: { selection: QuotedRange; draftBody: string }) {
  openAnnotationsModal(payload.selection, payload.draftBody)
}

function handleJumpReference(link: ReferenceLink) {
  if (!book.value) return
  void goToMatch({
    start_offset: link.target_start,
    end_offset: link.target_end,
    match: link.preview_text.slice(0, 24),
    before: '',
    after: '',
  })
}

function handleDeepResearchLookup(payload: { selection: QuotedRange; prompt: string }) {
  attachedResearchSelection.value = payload.selection
  launchPresetResearch({
    title: payload.selection.quote.slice(0, 18),
    question: payload.prompt,
    depth: 'quick',
  })
}

async function handleJumpBookQuote(match: LocalQuoteMatch) {
  if (!match.document_id) return
  if (book.value?.document_id !== match.document_id) {
    await openBookById(match.document_id)
  }
  activeTab.value = 'reader'
  await goToMatch({
    start_offset: match.start_offset,
    end_offset: match.end_offset,
    match: match.match,
    before: '',
    after: '',
  })
}

function jumpToAnnotation(annotation: QuotedRange) {
  dialog.value = null
  void goToMatch({ ...annotation, match: annotation.quote, before: '', after: '' }, 0)
}

function attachToResearch(selection: QuotedRange) {
  attachedResearchSelection.value = selection
  if (compactCompanion.value) mobileDrawer.value = 'research'
  if (compactCompanion.value) mobileDrawer.value = 'research'
  companionCollapsed.value = false
  companionMode.value = 'ai'
}

function launchPresetResearch(payload: { title: string; question: string; depth: ResearchDepth }) {
  if (compactCompanion.value) mobileDrawer.value = 'research'
  companionCollapsed.value = false
  companionMode.value = 'ai'
  promptCounter += 1
  pendingResearchPrompt.value = { id: promptCounter, ...payload }
}

async function applyReadingPreferences(preferences: ReadingPreferences, closeDialog = true, fontStack?: string) {
  const normalized = normalizeReadingPreferences(preferences)
  const previous = readingPreferences.value
  const typographyChanged = previous.font_size !== normalized.font_size
    || previous.line_spacing !== normalized.line_spacing
    || previous.font_family !== normalized.font_family
    || previous.custom_font_name !== normalized.custom_font_name
    || previous.page_width !== normalized.page_width
    || previous.reading_mode !== normalized.reading_mode
    || previous.font_size_px !== normalized.font_size_px
    || previous.line_height !== normalized.line_height
    || previous.paragraph_spacing !== normalized.paragraph_spacing
    || previous.letter_spacing !== normalized.letter_spacing
  const currentPage = page.value
  const offset = typographyChanged ? reader.value?.visibleOffset() : undefined
  if (typographyChanged) {
    storeReadingPosition()
    typographyRevision += 1
  }
  readingPreferences.value = normalized
  if (fontStack) {
    document.documentElement.style.setProperty('--reader-font-family', fontStack)
  }
  readingPreferencesLoadFailed.value = false
  if (closeDialog) dialog.value = null
  if (offset === undefined) return
  await nextTick()
  if (page.value === currentPage) reader.value?.scrollToOffset(offset)
}

function previewReadingPreferences(preferences: ReadingPreferences, fontStack?: string) {
  void applyReadingPreferences(preferences, false, fontStack)
}

function toggleReadingSettingsDrawer() {
  dialog.value = dialog.value === 'reading-settings' ? null : 'reading-settings'
}

async function updateReadingPreferencePatch(patch: Partial<ReadingPreferences>) {
  const updated = normalizeReadingPreferences({ ...readingPreferences.value, ...patch })
  void applyReadingPreferences(updated, false)
  try {
    await saveReadingPreferences(updated)
  } catch {
    // 偏好已在界面即时生效，可在排版设置抽屉中重试保存
  }
}

function handleCommandPaletteCompanion(mode: 'ai' | 'search' | 'toggle' | 'toggle-both' | 'toggle-wide' | 'toggle-fullscreen') {
  if (mode === 'toggle-fullscreen') {
    void handleToggleWindowFullscreen()
  } else if (mode === 'toggle-both') {
    toggleBothSidebars()
  } else if (mode === 'toggle') {
    companionCollapsed.value = !companionCollapsed.value
    typographyRevision += 1
  } else if (mode === 'toggle-wide') {
    companionCollapsed.value = false
    companionWide.value = !companionWide.value
    typographyRevision += 1
  } else {
    companionCollapsed.value = false
    companionMode.value = mode
  }
}

function handleCommandPaletteJumpChapter(offset: number) {
  shelfOpen.value = false
  activeTab.value = 'reader'
  void jumpToChapter(offset)
}

function handleCommandPaletteExactSearch(q: string) {
  companionCollapsed.value = false
  companionMode.value = 'search'
  void nextTick(() => {
    searchPane.value?.runExactSearch(q)
  })
}

function handleCommandPalettePrefillResearch(q: string) {
  companionCollapsed.value = false
  companionMode.value = 'ai'
  promptCounter += 1
  pendingResearchPrompt.value = {
    id: promptCounter,
    title: '快捷提问',
    question: q,
    depth: 'quick',
    prefillOnly: true,
  }
}

function handleCommandPaletteNewSession() {
  companionCollapsed.value = false
  companionMode.value = 'ai'
  void nextTick(() => {
    researchSidebar.value?.startNewSession()
  })
}

async function cycleTheme() {
  const order = readingThemes.map(item => item.value)
  const next = order[(order.indexOf(readingPreferences.value.theme) + 1) % order.length]!
  const updated = normalizeReadingPreferences({ ...readingPreferences.value, theme: next })
  readingPreferences.value = updated
  try {
    await saveReadingPreferences(updated)
  } catch {
    // 主题已在界面生效，稍后可在排版设置中重试保存
  }
}

const { bgSync, handleBookSyncStarted, restoreBookSync, pauseBackgroundSync } = useBookSync(
  handleBookSourceSynced,
  message => { notice.value = message },
)
const {
  wikiCompile, wikiCompileOutcome, wikiCompilePreview, startCurrentWikiCompile,
  confirmWikiCompile, startWorkspaceWikiCompile, stopWorkspaceWikiCompile,
} = useWikiCompile(book, () => { bookUsageRevision.value += 1 })

const routerEnabled = ref(false)
const routerReady = ref(false)
const agentTasks = ref<AgentTask[]>([])
const agentSuggestions = ref<AgentSuggestion[]>([])
const agentNow = ref(Date.now())
const agentError = ref('')
const taskReview = ref<AgentResume | null>(null)
const resumeDraft = ref<AgentResume | null>(null)
const taskReviewEngines = ref<string[]>([])
const taskReviewBusy = ref(false)
const taskReviewError = ref('')
const taskReviewPreviewId = ref<string>()
let taskTimer: ReturnType<typeof setTimeout> | undefined
let taskRefreshRequest = 0 // 防止删除前发起的轮询覆盖删除后的任务列表。
const bookSuggestions = computed(() => agentSuggestions.value.filter(item => item.document_id === book.value?.document_id))
const taskBookNames = computed(() => {
  const ids = taskReview.value?.payload.document_ids ?? [taskReview.value?.document_id]
  return ids.filter(Boolean).map(id => books.value.find(book => book.document_id === id)?.title ?? '原作品快照').join('、')
})

const bookTaskBadges = computed<Record<string, BookTaskBadge>>(() => {
  const map: Record<string, BookTaskBadge> = {}
  const setBadge = (docId: string | null | undefined, badge: BookTaskBadge) => {
    if (!docId) return
    const existing = map[docId]
    if (existing?.state === 'running' && badge.state !== 'running') return
    map[docId] = badge
  }

  for (const task of agentTasks.value) {
    const docIds = task.document_id ? [task.document_id] : Object.keys(task.snapshots ?? {})
    if (task.state === 'running' || task.state === 'queued') {
      const label = task.state === 'running'
        ? `${agentTaskLabels[task.kind]}运行中`
        : `${agentTaskLabels[task.kind]}排队中`
      for (const id of docIds) setBadge(id, { state: 'running', label })
    } else if (['interrupted', 'partial', 'paused'].includes(task.state) && task.resumable) {
      const label = `${agentTaskLabels[task.kind]}待续跑`
      for (const id of docIds) setBadge(id, { state: 'attention', label })
    }
  }

  for (const item of agentSuggestions.value) {
    setBadge(item.document_id, { state: 'attention', label: item.title })
  }

  return map
})

const taskDockSummary = computed<TaskDockSummary>(() => {
  const runningTasks = agentTasks.value.filter(task => task.state === 'running')
  const queuedTasks = agentTasks.value.filter(task => task.state === 'queued')
  const resumableTasks = agentTasks.value.filter(
    task => ['interrupted', 'partial', 'paused'].includes(task.state) && task.resumable,
  )

  const legacySync = !routerReady.value ? bgSync.value : null
  const runningCount = runningTasks.length + (legacySync ? 1 : 0)
  const attentionCount = queuedTasks.length + resumableTasks.length + agentSuggestions.value.length

  let primaryTitle: string | undefined
  let primaryMeta: string | undefined
  let progressPct: number | null = null

  if (runningTasks[0]) {
    const task = runningTasks[0]
    const docTitle = task.document_id
      ? books.value.find(item => item.document_id === task.document_id)?.title
      : undefined
    const shortDoc = docTitle ? splitBookTitle(docTitle).main : undefined
    primaryTitle = shortDoc
      ? `${agentTaskLabels[task.kind]} · ${shortDoc}`
      : agentTaskLabels[task.kind]
    if (task.progress?.total) {
      const done = task.progress.done ?? 0
      primaryMeta = `${done}/${task.progress.total}`
      progressPct = Math.min(100, Math.round((done / task.progress.total) * 100))
    } else {
      primaryMeta = '运行中'
    }
  } else if (legacySync) {
    primaryTitle = legacySync.progress.title ? `下载 · ${legacySync.progress.title}` : '后台下载中'
    if (legacySync.progress.total) {
      primaryMeta = `${legacySync.progress.downloaded}/${legacySync.progress.total}章`
      progressPct = Math.min(100, Math.round((legacySync.progress.downloaded / legacySync.progress.total) * 100))
    } else {
      primaryMeta = '目录'
    }
  }

  return {
    visible: routerEnabled.value || !!bgSync.value,
    runningCount,
    attentionCount,
    totalCount: agentTasks.value.length + (legacySync ? 1 : 0),
    primaryTitle,
    primaryMeta,
    progressPct,
    hasError: Boolean(agentError.value),
  }
})

async function refreshAgentTasks() {
  if (!routerEnabled.value || unmounting) return
  if (taskTimer !== undefined) clearTimeout(taskTimer)
  const request = ++taskRefreshRequest // 以最后一次列表读取为准。
  try {
    const [tasks, suggestions] = await Promise.all([agentListTasks(), agentListSuggestions()])
    if (unmounting || request !== taskRefreshRequest) return // 忽略删除前或旧轮询的结果。
    routerReady.value = true
    agentTasks.value = tasks
    agentSuggestions.value = suggestions
    agentNow.value = Date.now()
  } catch (err) {
    if (request !== taskRefreshRequest) return // 旧请求失败不影响更新后的任务列表。
    routerReady.value = false
    agentError.value = errorMessage(err)
  } finally {
    if (!unmounting && request === taskRefreshRequest) taskTimer = setTimeout(() => { void refreshAgentTasks() }, 1500) // 始终只保留最新请求安排的轮询。
  }
}

async function deleteAgentTask(task: AgentTask) { // 执行用户在任务中心确认的单条删除。
  agentError.value = '' // 清理上次操作的错误提示。
  try { // 先等待后端确认再移除列表记录。
    await agentDeleteTask(task.task_id) // 由 Router 校验任务状态并持久保存删除操作。
    agentTasks.value = agentTasks.value.filter(item => item.task_id !== task.task_id) // 立即更新页签计数与书库任务提示。
    await refreshAgentTasks() // 重新读取相关建议和其余记录。
  } catch (error) { // 删除失败时保留原记录供用户重试。
    agentError.value = errorMessage(error) // 使用任务中心已有的错误区域。
  } // 删除不触碰已保存的书籍与研究资产。
} // 活动任务的删除也会由后端拒绝。

async function cancelAgentTask(task: AgentTask) {
  agentError.value = ''
  try {
    await agentCancelTask(task.task_id)
    await refreshAgentTasks()
  } catch (err) {
    agentError.value = errorMessage(err)
  }
}

async function viewAgentTask(task: AgentTask) {
  if (task.kind === 'book_sync') {
    dialog.value = 'discovery'
    return
  }
  dialog.value = null
  shelfOpen.value = false
  const docId = task.document_id ?? Object.keys(task.snapshots ?? {})[0]
  if (docId) await openBookById(docId)
  if (task.kind === 'topic_map' || task.kind === 'knowledge_build') openTopicMapsSidebar()
  else if (task.kind === 'chapter_guide') activeTab.value = 'reader'
  else if (task.kind === 'research_turn' || task.kind === 'cross_work') {
    companionMode.value = 'ai'
    companionCollapsed.value = false
  } else activeTab.value = 'overview'
}

async function reviewAgentTask(draft: AgentResume) {
  taskReviewError.value = ''
  taskReviewEngines.value = []
  taskReviewPreviewId.value = undefined
  if (draft.kind === 'wiki_compile' && draft.document_id) {
    const preview = await previewLlmWikiCompile(draft.document_id, draft.payload.chapter_indices, draft.payload.focus_aspect)
    taskReviewPreviewId.value = preview.preview_id
    draft.payload.chapter_indices = preview.chapter_indices
    taskReviewError.value = preview.engine_error ?? ''
    taskReviewEngines.value = [[preview.provider, preview.model, preview.endpoint].filter(Boolean).join(' · ')].filter(Boolean)
  } else if (draft.kind === 'research_turn' || draft.kind === 'cross_work') {
    const [settings, routing] = await Promise.all([loadEngineSettings(), loadTaskRouting()])
    const roles = ['research', 'verification', 'subagent'] as const
    const compatible = roles.some(role => (routing[role]?.provider ?? settings.active) === 'openai_compat')
      ? await loadCompatConfig() : null
    taskReviewEngines.value = roles.map(role => {
      const route = routing[role]
      const provider = route?.provider ?? settings.active
      const profile = provider !== null ? settings.profiles[provider] : undefined
      return [provider ?? '未配置', route?.model ?? profile?.model, provider === 'openai_compat' ? compatible?.base_url : null]
        .filter(Boolean).join(' · ')
    }).filter((value, index, values) => values.indexOf(value) === index)
  }
  taskReview.value = draft
}

async function resumeAgentTask(task: AgentTask) {
  agentError.value = ''
  try {
    const draft = await agentResumeTask(task.task_id)
    if (draft.kind === 'book_sync' && draft.payload.sub_id) {
      const jobId = await startBookSync({
        sub_id: draft.payload.sub_id, resume_task_id: draft.task_id, resume_saved: true,
      })
      handleBookSyncStarted(jobId)
      dialog.value = null
      await refreshAgentTasks()
      return
    }
    if (dialog.value === 'tasks') dialog.value = null
    await reviewAgentTask(draft)
  } catch (err) {
    agentError.value = errorMessage(err)
  }
}

async function handleAgentSuggestion(item: AgentSuggestion, action: 'accepted' | 'dismissed' | 'mute') {
  agentError.value = ''
  try {
    if (action === 'accepted' && item.action_kind === 'open_task_center') {
      dialog.value = 'tasks'
    } else if (action === 'accepted' && item.document_id) {
      if (dialog.value === 'tasks') dialog.value = null
      await openBookById(item.document_id)
      const target = book.value
      if (!target || target.document_id !== item.document_id) throw new Error('建议对应的作品快照已不可用。')
      const first = item.action_args.first_chapter ?? 1
      const total = item.action_args.new_chapters ?? 0
      if (item.action_kind === 'open_knowledge_build') {
        openTopicMapsSidebar()
      } else {
        const draft: AgentResume = {
          kind: 'wiki_compile',
          document_id: target.document_id,
          snapshot_hash: item.snapshot_hash,
          grant: null,
          payload: { chapter_indices: Array.from({ length: total }, (_, index) => first + index) },
        }
        activeTab.value = 'overview'
        await reviewAgentTask(draft)
      }
    }
    await agentAckSuggestion(item.suggestion_id, action)
    await refreshAgentTasks()
  } catch (err) {
    agentError.value = errorMessage(err)
  }
}

async function confirmAgentTask() {
  const draft = taskReview.value
  if (!draft || taskReviewBusy.value) return
  taskReviewBusy.value = true
  taskReviewError.value = ''
  try {
    const docId = draft.document_id
    const payload = draft.payload
    if (docId && draft.kind !== 'book_sync') {
      await openBookById(docId)
      if (book.value?.document_id !== docId) throw new Error('原作品快照已不可用。')
    }
    if (draft.kind === 'semantic_index' && docId) {
      await retryLocalSemanticIndex(docId)
    } else if (draft.kind === 'wiki_compile' && docId) {
      if (!taskReviewPreviewId.value) throw new Error('Wiki 预编译预览已失效。')
      await startWorkspaceWikiCompile({ documentId: docId, chapterIndices: payload.chapter_indices, // 恢复任务也立即同步到两个入口。
        focusAspect: payload.focus_aspect, previewId: taskReviewPreviewId.value, resumeTaskId: draft.task_id, authorized: true }) // 保留原有预览授权和续跑范围。
      activeTab.value = 'overview'
    } else if (draft.kind === 'passage' && docId) {
      if (payload.recheck_study_id) openRecheck(payload.recheck_study_id, docId)
      else if (payload.start_offset !== undefined && payload.end_offset !== undefined) {
        openPassage({ start_offset: payload.start_offset, end_offset: payload.end_offset }, payload.selection_only ?? false)
        passageInitialQuestion.value = payload.question ?? ''
      }
      passageResumeTaskId.value = draft.task_id
    } else if (draft.kind === 'research_turn' || draft.kind === 'cross_work') {
      if (!docId && payload.document_ids?.[0]) await openBookById(payload.document_ids[0])
      companionMode.value = 'ai'
      companionCollapsed.value = false
      resumeDraft.value = draft
    } else {
      throw new Error('缺少续跑所需的原任务参数。')
    }
    taskReview.value = null
    await refreshAgentTasks()
  } catch (err) {
    taskReviewError.value = errorMessage(err)
  } finally {
    taskReviewBusy.value = false
  }
}

function handleRestoredBackup() {
  notice.value = '研究空间已从备份恢复，已重新载入本地书库与快照。'
  void loadLibrary().then(() => {
    if (book.value?.document_id) {
      void refreshChapterGuideState(book.value.document_id, false)
      void refreshBookmarks()
    }
  })
  semanticRevision.value += 1
}

const extraUnlisteners: UnlistenFn[] = []

onMounted(() => {
  mobilePortraitQuery.addEventListener('change', updateMobileLayout)
  mobileLandscapeQuery.addEventListener('change', updateMobileLayout)
  webOverlayQuery.addEventListener('change', updateMobileLayout)
  if (companionWeb) {
    document.addEventListener('fullscreenchange', syncWebFullscreenState)
    window.visualViewport?.addEventListener('resize', sizeCompanionViewport)
    window.visualViewport?.addEventListener('scroll', sizeCompanionViewport)
    document.addEventListener('focusout', resetCompanionKeyboard)
    document.addEventListener('selectionchange', trackTextSelectionForMobileTap)
    sizeCompanionViewport()
  }
  if (companionWeb) {
    window.addEventListener('offline', markCompanionOffline)
    window.addEventListener('online', refreshCompanionConnection)
    window.addEventListener('pageshow', refreshCompanionConnection)
    window.addEventListener('subtext:companion-connected', refreshCompanionReading)
    window.addEventListener('subtext:annotations-synced', handleAnnotationSync)
  }
  const subscribe = <T,>(name: string, handle: (event: { payload: T }) => void) => {
    void listen<T>(name, handle).then(stop => {
      if (unmounting) stop()
      else extraUnlisteners.push(stop)
    }).catch(() => {})
  }
  subscribe('companion-reading-position', handleWorkspaceReadingEvent)
  subscribe('companion-annotations-changed', handleAnnotationEvent)
  subscribe('companion-bookmarks-changed', handleBookmarkEvent)
  if (companionWeb) {
    subscribe('companion-refresh', refreshCompanionReading)
    subscribe('companion-library-changed', refreshCompanionLibrary)
    subscribe('agent-task-update', refreshAgentTasks)
    subscribe('agent-suggestion-changed', refreshAgentTasks)
  }
  document.addEventListener('visibilitychange', saveWhenHidden)
  window.addEventListener('pagehide', storeReadingPosition)
  window.addEventListener('keydown', handleGlobalKeydown)
  void listen<string>('semantic-index-changed', ({ payload }) => {
    if (payload === book.value?.document_id) semanticRevision.value += 1
  }).then(unlisten => {
    if (unmounting) unlisten()
    else stopIndexUpdates = unlisten
  }).catch(() => {})
  void listen<ChapterGuideUpdateEvent>('chapter-guide-update', ({ payload }) => {
    const job = guideJob.value // 只从当前请求接收流式预览。
    if (!job || payload.document_id !== job.docId || payload.request_id !== job.requestId) return // 忽略旧页或上一次生成。
    const progress = payload.progress // 其范围由后端绑定到同一正文页。
    if (progress.phase === 'streaming' && progress.partial) guidePartial.value = progress.partial // 更新本页卡片的预览文本。
  }).then(unlisten => {
    if (unmounting) unlisten()
    else stopGuideUpdate = unlisten
  }).catch(() => {})
  void listen<ChapterGuideFinishedEvent>('chapter-guide-finished', ({ payload }) => {
    const job = guideJob.value // 匹配实际在途的当前页或预备任务。
    if (!job || payload.document_id !== job.docId || payload.request_id !== job.requestId) return // 请求标识必须一致。
    guideJob.value = null // 结束当前页的等待状态。
    guidePartial.value = null // 完成后仅展示已核验结果。
    const isCurrent = job.pageKey === guidePageKey.value // 翻到目标页后同一任务成为本页导览。
    if (payload.state === 'finished' && payload.data && guideState.value) { // 应用本页任务的最终状态。
      if (payload.data.needs_reconfirm && isCurrent) guideState.value = { ...guideState.value, needs_reconfirm: true } // 只有当前页的模型操作反馈端点变化。
      else if (payload.data.guide && isCurrent) guideState.value = { ...guideState.value, guide: payload.data.guide } // 正在阅读时直接展示已完成结果。
      else if (payload.data.guide && guideState.value.next_page) { // 后台完成时保留本页卡片并记录下一页已缓存。
        guideState.value = { ...guideState.value, next_page: { ...guideState.value.next_page, cached: true } } // 翻页后按精确范围读取本地结果。
      } // 没有内容的页不会产生结果缓存。
      bookUsageRevision.value += 1 // 刷新作品 Token 用量。
    } else if (isCurrent && payload.state === 'failed' && payload.error) { // 背景失败可以在实际翻到该页后重试。
      guideError.value = payload.error // 错误只属于仍在阅读的页。
    }
    if (isCurrent && payload.data?.guide) {
      if (companionWeb && book.value) void getChapterGuideState(book.value.document_id, page.value).catch(() => {})
      schedulePageGuide()
    } // 当前页完成后继续预备它的下一页。
  }).then(unlisten => {
    if (unmounting) unlisten()
    else stopGuideFinished = unlisten
  }).catch(() => {})
  void loadLibrary()
  void agentRouterEnabled().then(enabled => {
    if (unmounting || !enabled) return
    routerEnabled.value = true
    void refreshAgentTasks()
  }).catch(() => {})
  void restoreBookSync()
})
onBeforeUnmount(() => {
  unmounting = true
  mobilePortraitQuery.removeEventListener('change', updateMobileLayout)
  mobileLandscapeQuery.removeEventListener('change', updateMobileLayout)
  webOverlayQuery.removeEventListener('change', updateMobileLayout)
  document.removeEventListener('fullscreenchange', syncWebFullscreenState)
  window.visualViewport?.removeEventListener('resize', sizeCompanionViewport)
  window.visualViewport?.removeEventListener('scroll', sizeCompanionViewport)
  document.removeEventListener('focusout', resetCompanionKeyboard)
  document.removeEventListener('selectionchange', trackTextSelectionForMobileTap)
  window.removeEventListener('offline', markCompanionOffline)
  window.removeEventListener('online', refreshCompanionConnection)
  window.removeEventListener('pageshow', refreshCompanionConnection)
  window.removeEventListener('subtext:companion-connected', refreshCompanionReading)
  window.removeEventListener('subtext:annotations-synced', handleAnnotationSync)
  extraUnlisteners.forEach(stop => stop())
  if (taskTimer !== undefined) clearTimeout(taskTimer)
  stopIndexUpdates?.()
  stopGuideUpdate?.()
  stopGuideFinished?.()
  stopPageGuide() // 卸载时取消本页生成和等待中的计时器。
  clearImmersiveHideTimer()
  if (bookmarkToastTimer !== undefined) window.clearTimeout(bookmarkToastTimer)
  document.removeEventListener('visibilitychange', saveWhenHidden)
  window.removeEventListener('pagehide', storeReadingPosition)
  window.removeEventListener('keydown', handleGlobalKeydown)
  window.clearTimeout(positionTimer)
  clearMobileChromeTimer()
  revokeAllMediaUrls()
  revokeAllCoverUrls()
})
</script>

<template>
  <div
    class="app-shell"
    :class="{
      'companion-web': companionWeb,
      'companion-mobile': compactCompanion,
      'mobile-chrome-auto': mobileChromeAuto,
      'mobile-chrome-open': mobileChromeOpen,
      'mobile-nav-open': compactCompanion && mobileNavVisible,
      'mobile-reader-focused': mobileReaderFocused,
      'companion-landscape': landscapeCompanion,
      'mobile-library-open': mobileDrawer === 'library',
      'mobile-research-open': mobileDrawer === 'research',
      'rail-collapsed': railCollapsed,
      'companion-collapsed': companionCollapsed,
      'companion-wide': companionWide && !companionCollapsed,
    }"
  >
    <!-- Left Collapsible Library Rail -->
    <LibraryPane
      :books="books"
      :active-id="book?.document_id"
      :shelf-open="shelfOpen"
      :loading="loadingLibrary"
      :theme="readingPreferences.theme"
      :pinned-ids="pinnedBookIds"
      :recent-map="recentBookMap"
      :book-tasks="bookTaskBadges"
      :book-covers="bookCovers"
      :task-summary="taskDockSummary"
      :remote="companionWeb"
      :online="companionOnline"
      :inert="compactCompanion && mobileDrawer !== 'library'"
      @companion-gateway="dialog = 'companion-gateway'"
      @open="openBookFromNavigation"
      @toggle-pin="togglePinBook"
      @open-shelf="shelfOpen = !shelfOpen; mobileDrawer = null"
      @open-tasks="dialog = 'tasks'"
      @import="dialog = 'import'"
      @discovery="dialog = 'discovery'"
      @engines="openEnginesDialog('engine')"
      @backup="dialog = 'backup'"
      @reading-settings="toggleReadingSettingsDrawer"
      @open-guide="dialog = 'onboarding'"
      @cycle-theme="cycleTheme"
    >
      <template v-if="compactCompanion" #navigation>
        <div class="mobile-library-header">
          <span>书库</span>
          <div style="display: flex; align-items: center; gap: 4px;">
            <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="手机操作指引" title="手机操作指引" @click="openMobileGuide">
              <HelpCircle aria-hidden="true" />
            </button>
            <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭书库" @click="mobileDrawer = null">
              <X aria-hidden="true" />
            </button>
          </div>
        </div>
      </template>
    </LibraryPane>

    <button v-if="compactCompanion && mobileDrawer" class="mobile-drawer-shade" type="button"
      aria-label="关闭抽屉" @click="mobileDrawer = null" />
    <button
      v-else-if="!compactCompanion && overlayWeb && (!railCollapsed || !companionCollapsed)"
      class="web-drawer-shade"
      type="button"
      aria-label="收起侧栏"
      @click="railCollapsed = true; companionCollapsed = true"
    />

    <!-- Center Unified Single-Book Workspace -->
    <div
      class="workspace-column"
      :class="{
        'is-immersive-reading': immersiveReading,
        'is-immersive-chrome-open': immersiveReading && immersiveChromeRevealed,
      }"
      :inert="compactCompanion && mobileDrawer !== null"
      @dblclick="handleReaderDoubleClick"
      @pointerdown="handleMobilePointerDown"
      @pointermove="handleMobilePointerMove"
      @pointerup="handleMobilePointerUp"
      @pointercancel="clearMobileTaps"
    >
      <!-- 沉浸专注阅读时的轻盈页眉：默认收起双层工具栏，鼠标移至顶部时平滑浮现 -->
      <div
        v-if="immersiveReading && book"
        class="immersive-peek-bar"
        :class="{ 'is-hidden': immersiveChromeRevealed }"
        title="移至顶部展开工具栏 · 双击退出专注模式"
        @mouseenter="revealImmersiveChrome"
      >
        <span class="immersive-peek-meta">
          <span class="immersive-peek-title">{{ splitBookTitle(book.title).main }}</span>
          <template v-if="immersiveChapterLabel">
            <span class="immersive-peek-dot" aria-hidden="true">·</span>
            <span class="immersive-peek-chapter">{{ immersiveChapterLabel }}</span>
          </template>
          <template v-if="page && book.char_count">
            <span class="immersive-peek-dot" aria-hidden="true">·</span>
            <span class="tabular">{{ Math.min(100, Math.round((page.end_offset / book.char_count) * 100)) }}%</span>
          </template>
        </span>
        <span class="immersive-peek-actions">
          <button
            class="immersive-peek-btn"
            type="button"
            title="退出沉浸专注模式（Cmd/Ctrl + \）"
            @click.stop="toggleBothSidebars"
          >
            <Minimize2 aria-hidden="true" />退出专注
          </button>
          <button
            class="immersive-peek-btn"
            type="button"
            title="切换操作系统窗口全屏（F11）"
            @click.stop="handleToggleWindowFullscreen"
          >
            <Maximize2 aria-hidden="true" />{{ windowFullscreen ? '退出全屏' : '全屏' }}
          </button>
        </span>
      </div>

      <header
        class="workspace-topbar"
        @mouseenter="immersiveReading && revealImmersiveChrome()"
        @mouseleave="immersiveReading && scheduleHideImmersiveChrome()"
        @focusin="immersiveReading && revealImmersiveChrome()"
        @focusout="immersiveReading && scheduleHideImmersiveChrome()"
      >
        <div class="topbar-left">
          <button
            class="btn btn-icon-sm btn-ghost"
            type="button"
            :title="railCollapsed ? '展开左侧书库（双击顶栏或页边留白可同时展开双侧栏）' : '收起左侧书库（双击顶栏或页边留白可同时收起双侧栏）'"
            aria-label="切换左侧书库栏"
            @click="railCollapsed = !railCollapsed"
          >
            <PanelLeft aria-hidden="true" />
          </button>

          <div v-if="shelfOpen" class="topbar-book-info">
            <span class="topbar-book-title">全部书架</span>
            <span class="topbar-book-sub tabular">{{ books.length }} 部作品</span>
          </div>
          <div v-else-if="book" class="topbar-book-info">
            <span class="topbar-book-title" :title="book.title">{{ splitBookTitle(book.title).main }}</span>
            <span v-if="book.short_genre_label" class="badge badge-neutral topbar-book-genre">
              {{ book.short_genre_label }}
            </span>
            <span class="topbar-book-sub tabular">{{ formatCharCount(book.char_count) }}</span>
          </div>
          <span v-else class="topbar-book-title">Subtext · 文学研究工作台</span>
        </div>

        <div v-if="shelfOpen && book" class="topbar-shelf-return">
          <button
            type="button"
            class="btn btn-sm btn-secondary"
            @click="shelfOpen = false"
          >
            <ArrowLeft aria-hidden="true" />
            返回《{{ splitBookTitle(book.title).main }}》
          </button>
        </div>

        <nav v-else-if="book" class="segmented workspace-tabs" data-tour="workspace-tabs" role="tablist" aria-label="单书工作区视图">
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="activeTab === 'overview'"
            @click="activeTab = 'overview'"
          >
            <LayoutDashboard aria-hidden="true" />概览
          </button>
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="activeTab === 'reader'"
            @click="activeTab = 'reader'"
          >
            <BookOpen aria-hidden="true" />原文精读
          </button>
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="activeTab === 'research'"
            @click="activeTab = 'research'"
          >
            <BookMarked aria-hidden="true" />我的研究
          </button>
        </nav>

        <div v-if="companionWeb && compactCompanion" class="companion-connection" role="status">
          <span class="status-dot" :class="{ 'is-offline': !companionOnline }" aria-hidden="true" />
          {{ companionOnline ? '已连接' : '离线' }}
        </div>

        <div class="topbar-right">
          <span
            v-if="companionWeb && !compactCompanion"
            class="companion-connection is-desktop-pill"
            role="status"
            :title="companionOnline ? '已连接至桌面端 Subtext' : '离线伴读（电脑未连接）'"
          >
            <span class="status-dot" :class="{ 'is-offline': !companionOnline }" aria-hidden="true" />
            <span class="companion-conn-text">{{ companionOnline ? '已连接' : '离线' }}</span>
          </span>
          <button
            class="btn btn-sm btn-ghost"
            :aria-pressed="!companionCollapsed && companionMode === 'search'"
            type="button"
            title="原文精确搜索"
            aria-label="原文精确搜索"
            @click="companionMode = 'search'; companionCollapsed = false"
          >
            <Search aria-hidden="true" /><span class="topbar-search-label">搜索</span>
          </button>
          <button
            class="btn btn-icon-sm btn-ghost subbar-focus-btn"
            :class="{ 'is-active': bothSidebarsCollapsed }"
            :aria-pressed="bothSidebarsCollapsed"
            type="button"
            :title="bothSidebarsCollapsed ? '退出专注阅读（恢复左右侧栏，Cmd/Ctrl + \\）' : '专注阅读：一键收起双侧栏（Cmd/Ctrl + \\）'"
            :aria-label="bothSidebarsCollapsed ? '退出专注阅读' : '进入专注阅读'"
            @click="toggleBothSidebars"
          >
            <Minimize2 v-if="bothSidebarsCollapsed" aria-hidden="true" />
            <Maximize2 v-else aria-hidden="true" />
          </button>
          <button
            class="btn btn-icon-sm btn-ghost"
            type="button"
            :title="companionCollapsed ? '展开右侧研究与搜索侧栏（双击顶栏或页边留白可同时展开双侧栏）' : '收起右侧侧栏（双击顶栏或页边留白可同时收起双侧栏）'"
            aria-label="切换右侧研究侧栏"
            @click="companionCollapsed = !companionCollapsed"
          >
            <PanelRight aria-hidden="true" />
          </button>
        </div>
      </header>

      <div v-if="companionAccessRequired" class="companion-sync-banner" role="status">
        <span>Cloudflare Access 需要重新登录。已缓存的正文仍可阅读。</span>
        <a class="btn btn-sm btn-soft" href="/">重新登录</a>
      </div>

      <div v-if="syncConflict || incomingPosition || companionSyncError" class="companion-sync-banner" role="status">
        <template v-if="syncConflict">
          <span>电脑和手机都有新的阅读进度</span>
          <button class="btn btn-sm btn-soft" type="button" @click="handlePositionConflict(false)">使用电脑位置</button>
          <button class="btn btn-sm btn-ghost" type="button" @click="handlePositionConflict(true)">保留手机位置</button>
        </template>
        <template v-else-if="incomingPosition">
          <button class="btn btn-sm btn-soft" type="button" @click="followIncomingPosition()">
            {{ companionWeb ? '桌面端已读至新位置 · 点击跳转同步' : '伴读端已读至新位置 · 点击跳转同步' }}
          </button>
          <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭进度提示" @click="incomingPosition = null"><X /></button>
        </template>
        <template v-else>
          <span>{{ companionSyncError }}</span>
          <button class="btn btn-sm btn-soft" type="button" @click="syncCompanionWrites()">重试同步</button>
        </template>
      </div>
      <div v-if="libraryError || notice" class="banner-strip">
        <div class="callout" :class="libraryError ? 'callout-danger' : 'callout-success'">
          <div class="callout-body" :role="libraryError ? 'alert' : 'status'">{{ libraryError || notice }}</div>
          <div class="callout-actions">
            <button v-if="libraryError && !books.length" class="btn btn-sm btn-secondary" type="button" @click="loadLibrary">重试</button>
            <button v-if="notice && !libraryError" class="btn btn-sm btn-ghost" type="button" @click="notice = ''">知道了</button>
          </div>
        </div>
      </div>

      <div class="workspace-body">
        <!-- Full Bookshelf Management View -->
        <BookshelfPane
          v-if="shelfOpen"
          :books="books"
          :active-id="book?.document_id"
          :pinned-ids="pinnedBookIds"
          :recent-map="recentBookMap"
          :book-tasks="bookTaskBadges"
          :book-covers="bookCovers"
          :book-progress="bookProgress"
          :cover-busy-id="coverBusyId"
          @open="openBookFromNavigation"
          @toggle-pin="togglePinBook"
          @import="dialog = 'import'"
          @discovery="dialog = 'discovery'"
          @document-deleted="handleDocumentDeleted"
          @change-cover="handleChangeBookCover"
          @reset-cover="handleResetBookCover"
        />

        <!-- Empty Welcome Stage when no books imported -->
        <div v-else-if="!book && !loadingLibrary" class="welcome-stage">
          <div class="welcome-card">
            <span class="welcome-mark">
              <img src="/app-icon.png" alt="Subtext" class="welcome-mark-img" />
            </span>
            <h1 class="welcome-title">以可信原文为基础的文学理解</h1>
            <p class="welcome-desc">
              Subtext 是本地优先的 AI 文学研究桌面工作台。导入您收藏的小说或名著文本，即可离线精读、毫秒级中文短词精确搜索，并在严格原文复核下开展跨章专题研究。
            </p>
            <div class="welcome-actions">
              <button class="btn btn-primary btn-lg" type="button" @click="dialog = 'import'">
                <FolderPlus aria-hidden="true" />导入第一部作品
              </button>
              <button class="btn btn-secondary btn-lg" type="button" @click="dialog = 'discovery'">
                <Compass aria-hidden="true" />书源订阅与下载
              </button>
              <button v-if="!companionWeb" class="btn btn-secondary btn-lg" type="button" @click="openEnginesDialog('engine')">
                <Cpu aria-hidden="true" />配置 AI 引擎
              </button>
              <button v-if="!companionWeb" class="btn btn-ghost btn-lg" type="button" @click="dialog = 'onboarding'">
                <Sparkles aria-hidden="true" />30 秒上手引导
              </button>
            </div>
            <div class="welcome-pillars">
              <div class="pillar-card">
                <BookOpen aria-hidden="true" />
                <h3>不可变原文快照</h3>
                <p>支持 TXT、无 DRM EPUB 与 Markdown，所有引用绑定 Unicode 码点坐标与 SHA-256 校验。</p>
              </div>
              <div class="pillar-card">
                <Sparkles aria-hidden="true" />
                <h3>自主翻书与独立复核</h3>
                <p>受控文学研究 Agent 自主查目录、跨章精读并实时锁定原文锚点，经独立证据复核后生成深度分析。</p>
              </div>
              <div class="pillar-card">
                <ShieldCheck aria-hidden="true" />
                <h3>本机优先与可控外发</h3>
                <p>无需账号，所有书籍与研究资产存于本机，支持一致性加密校验备份与跨系统安全迁移。</p>
              </div>
            </div>
          </div>
        </div>

        <template v-else-if="book">
          <OverviewPane
            v-show="activeTab === 'overview'"
            :book="book"
            :catalog="catalog"
            :engine-settings="engineSettings"
            :annotation-count="annotations.length"
            :study-count="studyCount"
            :session-count="sessionCount"
            :active="activeTab === 'overview'"
            :usage-revision="bookUsageRevision"
            :semantic-revision="semanticRevision"
            :cover="bookCovers[book.document_id] ?? null"
            :cover-busy="coverBusyId === book.document_id"
            :progress-ratio="book.char_count > 0 && bookProgress[book.document_id] ? bookProgress[book.document_id] / book.char_count : null"
            :wiki-compile="wikiCompile"
            :wiki-compile-outcome="wikiCompileOutcome"
            @change-cover="handleChangeBookCover(book.document_id)"
            @reset-cover="handleResetBookCover(book.document_id)"
            @start-wiki-compile="startCurrentWikiCompile"
            @stop-wiki-compile="stopWorkspaceWikiCompile"
            @start-reading="activeTab = 'reader'"
            @open-research-hub="activeTab = 'research'"
            @open-llm-wiki="openLlmWiki"
            @open-topic-maps="openTopicMapsSidebar"
            @open-search="companionMode = 'search'; companionCollapsed = false"
            @catalog-rebuilt="handleCatalogRebuilt"
            @genre-changed="handleBookGenreChanged"
            @document-deleted="handleDocumentDeleted"
          >
            <template v-if="bookSuggestions.length" #task-suggestions>
              <div v-for="item in bookSuggestions" :key="item.suggestion_id" class="callout callout-info">
                <div class="callout-body">
                  <strong>{{ item.title }}</strong>
                  <p>{{ item.detail }}</p>
                  <div style="display: flex; gap: 6px; flex-wrap: wrap;">
                    <button type="button" class="btn btn-sm btn-secondary" @click="handleAgentSuggestion(item, 'accepted')">去确认</button>
                    <button type="button" class="btn btn-sm btn-ghost" @click="handleAgentSuggestion(item, 'dismissed')">忽略</button>
                    <button type="button" class="btn btn-sm btn-ghost" @click="handleAgentSuggestion(item, 'mute')">本书不再提示</button>
                  </div>
                </div>
              </div>
            </template>
          </OverviewPane>

          <ReaderPane
            v-show="activeTab === 'reader'"
            ref="reader"
            :book="book"
            :page="page"
            :catalog="catalog"
            :mobile="compactCompanion"
            :mobile-focused="mobileReaderFocused"
            :selected-match="selectedMatch"
            :annotations="annotations"
            :bookmarks="bookmarks"
            :bookmark-busy="bookmarkBusy"
            :bookmark-toast="bookmarkToast"
            :reading-settings-open="dialog === 'reading-settings'"
            :page-references="pageReferences"
            :page-styles="pageStyles"
            :page-media="pageMedia"
            :total-media-count="totalMediaCount"
            :media-blob-urls="mediaBlobUrls"
            :media-loading-ids="mediaLoadingIds"
            :show-return-banner="returnPosition !== null && !returnBannerDismissed"
            :loading="reading"
            :error="readerError"
            :progress-error="progressError"
            :preferences="readingPreferences"
            :guide-state="guideState"
            :guide-loading="guideLoading"
            :guide-partial="guideLoading ? guidePartial : null"
            :guide-error="guideError"
            @turn-page="turnPage"
            @jump-chapter="jumpToChapter"
            @jump-to-offset="jumpToOffset"
            @return-to-reading="returnToReading"
            @dismiss-return-banner="returnBannerDismissed = true"
            @open-bookmarks="openBookmarks"
            @toggle-quick-bookmark="toggleQuickBookmark"
            @open-annotations="openAnnotationsModal($event, '')"
            @annotations-changed="annotations = $event"
            @open-reading-settings="toggleReadingSettingsDrawer"
            @reading-scroll="handleReaderScroll"
            @analyze-selection="openPassage($event, true)"
            @attach-to-research="attachToResearch"
            @toggle-guide-enabled="handleToggleGuideEnabled"
            @regenerate-guide="handleRegenerateGuide"
            @toggle-guide-collapsed="handleToggleGuideCollapsed"
            @locate-guide-quote="handleLocateGuideQuote"
            @reconfirm-guide-endpoint="openGuideConfirmDialog(true)"
            @jump-reference="handleJumpReference"
            @save-lookup-annotation="handleSaveLookupAnnotation"
            @deep-research-lookup="handleDeepResearchLookup"
            @open-world-entity="openTopicMapsSidebar"
            @jump-book-quote="handleJumpBookQuote"
            @open-engines="openEnginesDialog('engine')"
            @open-fast-model-config="openEnginesDialog('routing')"
            @lookup-usage-changed="bookUsageRevision += 1"
            @open-media-lightbox="openMediaLightbox"
            @request-media-load="loadMediaBatch"
            @subbar-hover="hovering => hovering ? revealImmersiveChrome() : scheduleHideImmersiveChrome()"
            @toggle-mobile-focus="toggleMobileReaderFocus"
          />

          <MyResearchPane
            v-if="activeTab === 'research'"
            :key="book.document_id"
            :book="book"
            :catalog="catalog"
            :annotations="annotations"
            :annotations-loading="annotationsLoading"
            :annotations-error="annotationsError"
            :current-offset="page?.start_offset ?? 0"
            :initial-study-id="focusedStudy"
            :initial-wiki-target="focusedWikiTarget"
            :wiki-compile="wikiCompile"
            :wiki-compile-outcome="wikiCompileOutcome"
            @start-wiki-compile="startCurrentWikiCompile"
            @stop-wiki-compile="stopWorkspaceWikiCompile"
            @cite="citePassage"
            @recheck="openRecheck"
            @jump-annotation="jumpToAnnotation"
            @jump-bookmark="jumpToBookmark"
            @annotations-changed="annotations = $event"
            @reload-annotations="refreshAnnotations"
            @studies-count-changed="studyCount = $event"
          />
        </template>
      </div>
    </div>

    <!-- Right Companion AI Research & Search Sidebar -->
    <aside class="companion-sidebar" aria-label="随行研究与搜索侧栏"
      :inert="compactCompanion && mobileDrawer !== 'research'">
      <div class="companion-header">
        <div class="segmented" data-tour="companion-tabs" role="tablist" aria-label="侧栏模式">
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="companionMode === 'ai'"
            @click="companionMode = 'ai'"
          >
            <Sparkles aria-hidden="true" />对话
          </button>
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="companionMode === 'maps'"
            @click="openTopicMapsSidebar()"
          >
            <Compass aria-hidden="true" />导图<template v-if="topicMapCount"> ({{ topicMapCount }})</template>
          </button>
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="companionMode === 'search'"
            @click="companionMode = 'search'"
          >
            <Search aria-hidden="true" />搜索
          </button>
        </div>

        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          v-if="!compactCompanion"
          :title="companionWide ? '恢复标准侧栏宽度' : '展开宽屏研究模式'"
          aria-label="切换宽屏研究模式"
          @click="companionWide = !companionWide"
        >
          <Minimize2 v-if="companionWide" aria-hidden="true" />
          <Maximize2 v-else aria-hidden="true" />
        </button>
        <div v-else class="mobile-research-actions">
          <button v-if="book" class="btn btn-icon-sm btn-ghost" type="button" aria-label="我的研究"
            @click="mobileDrawer = null; activeTab = 'research'; shelfOpen = false">
            <BookMarked aria-hidden="true" />
          </button>
          <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭研究抽屉" @click="mobileDrawer = null">
            <X aria-hidden="true" />
          </button>
        </div>
      </div>

      <ResearchSidebar
        v-show="companionMode !== 'search'"
        ref="researchSidebar"
        :section="companionMode === 'maps' ? 'maps' : 'chat'"
        :book="book"
        :books="books"
        :catalog="catalog"
        :engine-settings="engineSettings"
        :current-chapter-offset="currentChapterOffset"
        :attached-selection="attachedResearchSelection"
        :pending-prompt="pendingResearchPrompt"
        :resume-draft="resumeDraft"
        :wiki-compile="wikiCompile"
        :wiki-compile-outcome="wikiCompileOutcome"
        @section-change="s => { companionMode = s === 'maps' ? 'maps' : 'ai' }"
        @map-count-change="topicMapCount = $event"
        @start-wiki-compile="startCurrentWikiCompile"
        @stop-wiki-compile="stopWorkspaceWikiCompile"
        @cite="citeFromSidebar"
        @clear-attachment="attachedResearchSelection = null"
        @open-engines="openEnginesDialog('engine')"
        @open-llm-wiki="openLlmWiki"
        @select-book="openBookById"
        @sessions-changed="sessionCount = $event"
        @usage-changed="bookUsageRevision += 1"
      />

      <SearchPane
        v-show="companionMode === 'search'"
        ref="searchPane"
        :key="book?.document_id ?? ''"
        :document-id="book?.document_id ?? ''"
        :available="page !== null"
        :result="result"
        :catalog="catalog"
        :selected-match="selectedMatch"
        :searching="searching"
        :reading="reading"
        :error="searchError"
        @search="search"
        @select="goToMatch"
        @analyze="openSearchPassage"
      />
    </aside>

    <button v-if="compactCompanion && !mobileReaderFocused" class="mobile-nav-handle" type="button"
      :aria-label="mobileNavVisible ? '收起伴读导航' : '展开伴读导航'" :aria-expanded="mobileNavVisible"
      @pointerdown="startMobileNavDrag" @pointerup="endMobileNavDrag" @pointercancel="navDrag = undefined" @click="toggleMobileNav">
      <span aria-hidden="true" />
    </button>
    <Transition name="mobile-nav">
      <nav v-if="mobileNavVisible" class="mobile-companion-nav" aria-label="伴读导航" @pointerdown.stop="bumpMobileChromeTimer">
        <button type="button" :aria-pressed="mobileDrawer === 'library'" @click="toggleMobileDrawer('library')">
          <span class="mobile-nav-pill"><Library aria-hidden="true" /></span>
          <span class="mobile-nav-label">书库</span>
        </button>
        <button type="button" :aria-pressed="!mobileDrawer && activeTab === 'reader'" @click="showMobileReader">
          <span class="mobile-nav-pill"><BookOpen aria-hidden="true" /></span>
          <span class="mobile-nav-label">精读</span>
        </button>
        <button type="button" :aria-pressed="mobileDrawer === 'research'" @click="toggleMobileDrawer('research')">
          <span class="mobile-nav-pill"><Sparkles aria-hidden="true" /></span>
          <span class="mobile-nav-label">AI 研究</span>
        </button>
      </nav>
    </Transition>

    <!-- Focused Dialogs -->
    <CompanionGateway v-if="!companionWeb && dialog === 'companion-gateway'" @close="dialog = null" />
    <DocumentImport v-if="dialog === 'import'" @close="dialog = null" @imported="finishImport" />
    <BookDiscovery
      v-if="dialog === 'discovery'"
      @close="dialog = null"
      @synced="handleBookSourceSynced"
      @sync-started="handleBookSyncStarted"
      @open-book="openBookById"
    />
    <EnginePreferences
      v-if="dialog === 'engines'"
      :initial-tab="engineInitialTab"
      @close="closeEngineSettings"
      @updated="engineSettings = $event; semanticRevision += 1; if (book?.document_id) void refreshChapterGuideState(book.document_id, false)"
    />
    <WorkspaceBackup
      v-if="dialog === 'backup'"
      @close="dialog = null"
      @restored="handleRestoredBackup"
    />
    <ReadingPreferencesDialog
      v-if="dialog === 'reading-settings'"
      :current="readingPreferences"
      :load-failed="readingPreferencesLoadFailed"
      :mobile="compactCompanion"
      @close="dialog = null"
      @preview="previewReadingPreferences"
      @open-mobile-guide="openMobileGuide"
    />
    <MobileCompanionGuide
      v-if="mobileGuideOpen"
      @close="dismissMobileGuide"
      @open-reading-settings="dismissMobileGuide(); dialog = 'reading-settings'"
    />
    <OnboardingGuide
      v-if="dialog === 'onboarding'"
      :book-count="books.length"
      :engine-configured="onboardingEngineConfigured"
      :engine-label="onboardingEngineLabel"
      @prepare-step="handleOnboardingStepPrepare"
      @close="dismissOnboarding"
      @open-import="dialog = 'import'"
      @open-discovery="dialog = 'discovery'"
      @open-engines="openEnginesDialog('engine')"
      @open-reading-settings="dialog = 'reading-settings'"
    />
    <TaskCenter
      v-if="dialog === 'tasks'"
      :tasks="agentTasks"
      :suggestions="agentSuggestions"
      :books="books"
      :error="agentError"
      :now="agentNow"
      :hide-legacy-cards="routerReady"
      :bg-sync="bgSync"
      @close="dialog = null"
      @cancel="cancelAgentTask"
      @delete-task="deleteAgentTask"
      @resume="resumeAgentTask"
      @view="viewAgentTask"
      @suggestion="handleAgentSuggestion"
      @open-bg-sync="dialog = 'discovery'"
      @pause-bg-sync="pauseBackgroundSync"
    />
    <DialogFrame
      v-if="guideConfirmOpen && book && guideState"
      :title="guideConfirmIsReconfirm ? '确认 AI 导览模型端点' : `为《${book.title}》开启 AI 导览`"
      :busy="guideConfirmBusy"
      @close="guideConfirmOpen = false"
    >
      <p style="margin-top: 0;">
        开启后页首以单行启发微导览（约 24–46 字）抛出一句阅读思考或文本内处境，不做概括剧透、不推挤正文；当前页就绪后在后台静默预备紧邻下一页。确认一次本书端点后，书内划词「AI 语境」也将免重复弹窗。
      </p>
      <div class="callout callout-info" style="margin: 12px 0;">
        <div class="callout-body" style="display: flex; flex-direction: column; gap: 4px; font-size: 12.5px;">
          <div>
            <strong>体裁自适应视角：</strong>
            {{ guideState.genre_label || '小说叙事' }} · {{ guideState.genre_lens_label || '悬念追问' }}
          </div>
          <div>
            <strong>当前模型路由：</strong>
            {{ guideState.engine.provider_label }}
            <template v-if="guideState.engine.model"> · <span class="mono">{{ guideState.engine.model }}</span></template>
            <template v-if="guideState.engine.route_role === 'companion'">（伴读极速通道）</template>
            <template v-else-if="guideState.engine.effort">（推理强度自动压低至 {{ guideState.engine.effort }}）</template>
          </div>
          <div v-if="guideState.engine.compat_base_url">
            <strong>目标端点：</strong><span class="mono">{{ guideState.engine.compat_base_url }}</span>
            （{{ guideState.engine.is_local ? '本机服务' : '外部 HTTPS 端点' }}）
          </div>
          <div>
            <strong>发送范围：</strong>按作品体裁仅发送当前页及紧邻下一页的页首片段（1,200–1,800 码点，防剧透页尾），每次最多附带 360 个码点页前衔接。
          </div>
        </div>
      </div>
      <p v-if="guideConfirmError" class="callout callout-danger" role="alert">{{ guideConfirmError }}</p>
      <div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; flex-wrap: wrap;">
        <button
          type="button"
          class="btn btn-secondary"
          @click="guideConfirmOpen = false; openEnginesDialog(guideState.engine.ready ? 'routing' : 'engine')"
        >
          {{ guideState.engine.ready ? '配置伴读极速模型' : '去配置 AI 引擎' }}
        </button>
        <button type="button" class="btn btn-ghost" :disabled="guideConfirmBusy" @click="guideConfirmOpen = false">
          暂不开启
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="guideConfirmBusy || !guideState.engine.ready"
          @click="confirmEnableGuide"
        >
          {{ guideConfirmIsReconfirm ? '确认并继续' : '确认开启本页导览' }}
        </button>
      </div>
    </DialogFrame>

    <DialogFrame v-if="wikiCompilePreview" title="确认 Wiki 预编译" :busy="!!wikiCompile"
      @close="wikiCompilePreview = undefined">
      <p>《{{ wikiCompilePreview.title }}》</p>
      <template v-if="wikiCompilePreview.chapter_indices.length">
        <p class="field-help">本次章节 {{ wikiCompilePreview.chapter_indices.join('、') }}</p>
        <p class="field-help">目标模型 {{ [wikiCompilePreview.provider, wikiCompilePreview.model, wikiCompilePreview.endpoint].filter(Boolean).join(' · ') || '未配置' }}</p>
        <p>确认后将把上述章节中构建所需的原文片段发送给此模型。</p>
      </template>
      <p v-else>当前快照没有待编译章节。</p>
      <p v-if="wikiCompilePreview.engine_error" class="callout callout-danger" role="alert">{{ wikiCompilePreview.engine_error }}</p>
      <button type="button" class="btn btn-primary"
        :disabled="!!wikiCompile || !!wikiCompilePreview.engine_error || !wikiCompilePreview.chapter_indices.length"
        @click="confirmWikiCompile">确认发送并编译</button>
    </DialogFrame>

    <DialogFrame v-if="taskReview" :title="`确认${agentTaskLabels[taskReview.kind]}`"
      :busy="taskReviewBusy" @close="taskReview = null">
      <p v-if="taskBookNames">{{ taskBookNames }}<template v-if="taskReview.snapshot_hash"> · {{ taskReview.snapshot_hash.slice(0, 12) }}</template></p>
      <p v-if="taskReview.payload.scope_label">{{ taskReview.payload.scope_label }}</p>
      <p v-if="taskReview.payload.scope_start !== undefined && taskReview.payload.scope_end !== undefined" class="field-help">
        原文坐标 {{ taskReview.payload.scope_start }}–{{ taskReview.payload.scope_end }}
      </p>
      <p v-if="taskReview.payload.question">{{ taskReview.payload.question }}</p>
      <p v-if="taskReview.payload.chapter_indices?.length" :title="taskReview.payload.chapter_indices.join('、')">
        待处理章节 {{ taskReview.payload.chapter_indices.slice(0, 16).join('、') }}
        <template v-if="taskReview.payload.chapter_indices.length > 16">等 {{ taskReview.payload.chapter_indices.length }} 章</template>
      </p>
      <p v-if="taskReview.grant?.routes?.length" class="field-help">
        原任务模型 {{ taskReview.grant.routes.map(route =>
          [route.provider, route.model, route.endpoint].filter(Boolean).join(' · ')).join(' / ') }}
      </p>
      <p v-if="taskReviewEngines.length" class="field-help">当前配置 {{ taskReviewEngines.join(' / ') }}</p>
      <p v-if="['knowledge_build', 'wiki_compile'].includes(taskReview.kind)">
        确认后将把上述范围内构建所需的原文与分析请求发送给当前配置的模型。
      </p>
      <p v-if="taskReviewError" class="callout callout-danger" role="alert">{{ taskReviewError }}</p>
      <button type="button" class="btn btn-primary" :disabled="taskReviewBusy || !!taskReviewError" @click="confirmAgentTask">
        {{ ['research_turn', 'cross_work', 'passage'].includes(taskReview.kind) ? '打开原问题' : '确认继续' }}
      </button>
    </DialogFrame>
    <PassageAnalysis
      v-if="dialog === 'passage' && passageTarget && book?.document_id === passageTarget.documentId"
      :target="passageTarget"
      :initial-question="passageInitialQuestion"
      :resume-task-id="passageResumeTaskId"
      @close="closePassage"
      @configure="configurePassage"
      @cite="citePassage"
      @studies="openStudies"
    />
    <ReadingBookmarks
      v-if="dialog === 'bookmarks' && book"
      :key="book.document_id"
      :document-id="book.document_id"
      :catalog="catalog"
      :offset="bookmarkOffset"
      @close="dialog = null"
      @jump="jumpToBookmark"
      @changed="bookmarks = $event"
    />
    <ReadingAnnotations
      v-if="dialog === 'annotations' && book"
      :key="book.document_id"
      :document-id="book.document_id"
      :catalog="catalog"
      :annotations="annotations"
      :selection="annotationSelection"
      :initial-body="annotationInitialBody"
      :loading="annotationsLoading"
      :load-error="annotationsError"
      @close="dialog = null; annotationInitialBody = ''"
      @reload="refreshAnnotations"
      @changed="annotations = $event"
      @jump="jumpToAnnotation"
    />
    <CommandPalette
      v-if="commandPaletteOpen"
      :books="books"
      :active-book="book"
      :catalog="catalog"
      :active-tab="activeTab"
      :rail-collapsed="railCollapsed"
      :companion-collapsed="companionCollapsed"
      :companion-mode="companionMode === 'search' ? 'search' : 'ai'"
      :companion-wide="companionWide"
      :can-return="returnPosition !== null"
      :has-reader-selection="Boolean(reader?.hasSelection?.())"
      :preferences="readingPreferences"
      :pinned-ids="pinnedBookIds"
      :recent-map="recentBookMap"
      @close="commandPaletteOpen = false"
      @switch-book="openBookFromNavigation"
      @jump-chapter="handleCommandPaletteJumpChapter"
      @switch-tab="tab => { shelfOpen = false; activeTab = tab }"
      @open-topic-maps="openTopicMapsSidebar"
      @set-companion="handleCommandPaletteCompanion"
      @new-research-session="handleCommandPaletteNewSession"
      @return-to-reading="returnToReading"
      @reader-selection-action="act => reader?.runSelectionAction(act)"
      @update-preference="updateReadingPreferencePatch"
      @open-dialog="dlg => { if (dlg === 'bookmarks') openBookmarks(); else if (dlg === 'annotations') openAnnotationsModal(null, ''); else dialog = dlg }"
      @exact-search="handleCommandPaletteExactSearch"
      @prefill-research="handleCommandPalettePrefillResearch"
    />
    <ReaderMediaLightbox
      v-if="mediaLightbox.open && (allBookMedia.length || pageMedia.length)"
      :items="allBookMedia.length ? allBookMedia : pageMedia"
      :initial-media-id="mediaLightbox.mediaId"
      :initial-gallery-mode="mediaLightbox.gallery"
      :blob-urls="mediaBlobUrls"
      :loading-ids="mediaLoadingIds"
      @close="mediaLightbox.open = false"
      @request-load="loadMediaBatch"
      @jump-to-offset="jumpToMediaOffset"
    />
  </div>
</template>
