<script setup lang="ts">
import {
  ArrowUpRight, BookMarked, BookOpen, Compass, CornerDownLeft, CornerUpLeft,
  Cpu, FolderPlus, Globe, HelpCircle, Highlighter, Image as ImageIcon, LayoutDashboard,
  ListTree, Maximize2, MessageSquarePlus, Moon, Palette, PanelRight, Search,
  ShieldCheck, Sparkles, Sun, Type, X,
} from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'
import { formatCharCount, type Book, type Catalog, type Chapter } from '../library'
import {
  FONT_SIZE_PX_MAX, FONT_SIZE_PX_MIN, fontFamilies, fontSizePxToPreset, isDarkTheme,
  readingModes, readingThemes, type ReadingPreferences,
} from '../readingPreferences'

const props = defineProps<{
  books: Book[]
  activeBook: Book | null
  catalog: Catalog | null
  activeTab: 'overview' | 'reader' | 'research'
  railCollapsed: boolean
  companionCollapsed: boolean
  companionMode: 'ai' | 'search'
  companionWide: boolean
  canReturn: boolean
  hasReaderSelection: boolean
  preferences: ReadingPreferences
  pinnedIds: string[]
  recentMap: Record<string, number>
  mediaCount?: number
}>()

const emit = defineEmits<{
  close: []
  switchBook: [book: Book]
  jumpChapter: [offset: number]
  switchTab: [tab: 'overview' | 'reader' | 'research']
  openTopicMaps: []
  setCompanion: [mode: 'ai' | 'search' | 'toggle' | 'toggle-both' | 'toggle-wide' | 'toggle-fullscreen']
  newResearchSession: []
  returnToReading: []
  readerSelectionAction: [action: 'dict' | 'annotate' | 'research']
  updatePreference: [patch: Partial<ReadingPreferences>]
  openDialog: [dialog: 'import' | 'discovery' | 'engines' | 'backup' | 'tasks' | 'bookmarks' | 'annotations' | 'reading-settings' | 'onboarding']
  openMediaGallery: []
  exactSearch: [query: string]
  prefillResearch: [query: string]
}>()

interface PaletteItem {
  id: string
  group: string
  title: string
  subtitle?: string
  badge?: string
  icon: Component
  keywords?: string
  run: () => void
}

const inputEl = ref<HTMLInputElement | null>(null)
const listEl = ref<HTMLElement | null>(null)
const query = ref('')
const activeIndex = ref(0)
let previousFocus: HTMLElement | null = null

const CN_DIGIT_MAP: Record<string, number> = {
  零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4,
  五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
}
const CN_UNIT_MAP: Record<string, number> = { 十: 10, 百: 100, 千: 1000 }

function cnNumToInt(raw: string): number | null {
  let total = 0
  let current = 0
  let touched = false
  for (const ch of raw) {
    if (ch in CN_DIGIT_MAP) {
      current = CN_DIGIT_MAP[ch]!
      touched = true
    } else if (ch in CN_UNIT_MAP) {
      const unit = CN_UNIT_MAP[ch]!
      touched = true
      if (current === 0 && unit === 10 && total === 0) current = 1
      total += current * unit
      current = 0
    } else if (ch >= '0' && ch <= '9') {
      total = total * 10 + Number(ch)
      touched = true
    } else {
      return null
    }
  }
  return touched ? total + current : null
}

function normalizeForChapterMatch(text: string): string {
  const lower = text.toLowerCase()
  const replaced = lower.replace(
    /第([零〇一二两三四五六七八九十百千0-9]+)([章节回卷部篇幕])/g,
    (_m, numStr: string, unit: string) => {
      const n = cnNumToInt(numStr)
      return n !== null ? `第${n}${unit} ${n} ` : _m
    },
  )
  return `${lower} ${replaced}`
}

const parsedQuery = computed(() => {
  const trimmed = query.value.trimStart()
  if (trimmed.startsWith('#')) {
    return { scope: 'chapter' as const, term: trimmed.slice(1).trim().toLowerCase() }
  }
  if (trimmed.startsWith('@')) {
    return { scope: 'book' as const, term: trimmed.slice(1).trim().toLowerCase() }
  }
  if (trimmed.startsWith('>')) {
    return { scope: 'command' as const, term: trimmed.slice(1).trim().toLowerCase() }
  }
  return { scope: 'all' as const, term: trimmed.trim().toLowerCase() }
})

function setScopePrefix(prefix: '' | '#' | '@' | '>') {
  const currentTerm = parsedQuery.value.term
  query.value = prefix ? `${prefix}${currentTerm ? ` ${currentTerm}` : ''}` : currentTerm
  void nextTick(() => inputEl.value?.focus())
}

const commandItems = computed<PaletteItem[]>(() => {
  const items: PaletteItem[] = []
  const hasBook = Boolean(props.activeBook)

  if (props.canReturn) {
    items.push({
      id: 'ctx-return-reading',
      group: '当前上下文',
      title: '返回先前的续读位置',
      subtitle: '结束临时跳转，回到原来的阅读段落',
      badge: '置顶',
      icon: CornerUpLeft,
      keywords: 'return back 返回 原阅读位置 续读',
      run: () => { emit('returnToReading'); emit('close') },
    })
  }

  if (hasBook && props.activeTab === 'reader' && props.hasReaderSelection) {
    items.push(
      {
        id: 'ctx-sel-dict',
        group: '当前上下文',
        title: '查询所选正文的离线词典释义',
        subtitle: 'Cmd/Ctrl + D',
        icon: BookOpen,
        keywords: 'dict lookup 查词 词典 释义',
        run: () => { emit('readerSelectionAction', 'dict'); emit('close') },
      },
      {
        id: 'ctx-sel-annotate',
        group: '当前上下文',
        title: '为所选正文添加语义高亮或批注',
        icon: Highlighter,
        keywords: 'annotate highlight 批注 高亮 划线',
        run: () => { emit('readerSelectionAction', 'annotate'); emit('close') },
      },
      {
        id: 'ctx-sel-research',
        group: '当前上下文',
        title: '将所选正文带入右侧 AI 研究侧栏',
        icon: MessageSquarePlus,
        keywords: 'research ai 带入研究 提问',
        run: () => { emit('readerSelectionAction', 'research'); emit('close') },
      },
    )
  }

  if (hasBook) {
    items.push(
      {
        id: 'tab-reader',
        group: '工作区导航',
        title: '切换至：原文精读',
        badge: props.activeTab === 'reader' ? '当前' : undefined,
        icon: BookOpen,
        keywords: 'reader 阅读 正文 精读',
        run: () => { emit('switchTab', 'reader'); emit('close') },
      },
      {
        id: 'tab-overview',
        group: '工作区导航',
        title: '切换至：理解概览',
        badge: props.activeTab === 'overview' ? '当前' : undefined,
        icon: LayoutDashboard,
        keywords: 'overview 概览 统计 索引 token',
        run: () => { emit('switchTab', 'overview'); emit('close') },
      },
      {
        id: 'tab-maps',
        group: '随行研究与检索',
        title: '打开右侧 AI 研究栏：主题导图（边读原文边查导图）',
        icon: Compass,
        keywords: 'map mindmap topic 主题导图 思维导图 时间轴 鱼骨图 环状 金字塔 矩阵 关系图',
        run: () => { emit('openTopicMaps'); emit('close') },
      },
      {
        id: 'tab-research',
        group: '工作区导航',
        title: '切换至：我的研究（复利 Wiki · 收藏 · 批注）',
        badge: props.activeTab === 'research' ? '当前' : undefined,
        icon: BookMarked,
        keywords: 'my research wiki 我的研究 收藏 知识卡 笔记',
        run: () => { emit('switchTab', 'research'); emit('close') },
      },
    )

    if ((props.mediaCount ?? 0) > 0) {
      items.push({
        id: 'open-epub-gallery',
        group: '工作区导航',
        title: `查看本书原书插图与地图图录（共 ${props.mediaCount} 幅）`,
        subtitle: '支持高倍无级缩放与跨章节对照查看',
        icon: ImageIcon,
        keywords: 'image map illustration 插图 地图 图录 世系表 大观园',
        run: () => { emit('openMediaGallery'); emit('close') },
      })
    }

    items.push(
      {
        id: 'comp-ai',
        group: '随行研究与检索',
        title: '打开右侧随行栏：AI 文学研究',
        badge: !props.companionCollapsed && props.companionMode === 'ai' ? '当前' : undefined,
        icon: Sparkles,
        keywords: 'sidebar ai research 研究侧栏 对话 提问',
        run: () => { emit('setCompanion', 'ai'); emit('close') },
      },
      {
        id: 'comp-new-session',
        group: '随行研究与检索',
        title: '新建独立 AI 研究会话',
        subtitle: '隔离历史上下文，开启新专题探讨',
        icon: MessageSquarePlus,
        keywords: 'new session 新建会话 新对话 独立研究',
        run: () => { emit('newResearchSession'); emit('close') },
      },
      {
        id: 'comp-search',
        group: '随行研究与检索',
        title: '打开右侧随行栏：原文精确与混合语义检索',
        badge: !props.companionCollapsed && props.companionMode === 'search' ? '当前' : undefined,
        icon: Search,
        keywords: 'search 搜索 检索 查找 词法 语义',
        run: () => { emit('setCompanion', 'search'); emit('close') },
      },
      {
        id: 'comp-toggle-both',
        group: '随行研究与检索',
        title: props.railCollapsed && props.companionCollapsed
          ? '退出专注模式：同时展开左右两个侧边栏'
          : '专注阅读模式：同时收起左右两个侧边栏',
        subtitle: '也可直接双击顶部栏或阅读页左右留白切换',
        icon: Maximize2,
        keywords: 'focus zen immersive sidebar toggle 专注 沉浸 双击 收起 展开 两个 侧边栏',
        run: () => { emit('setCompanion', 'toggle-both'); emit('close') },
      },
      {
        id: 'comp-toggle',
        group: '随行研究与检索',
        title: props.companionCollapsed ? '展开右侧随行侧栏' : '仅收起右侧随行侧栏',
        icon: PanelRight,
        keywords: 'sidebar toggle 收起 展开 右侧 侧边栏',
        run: () => { emit('setCompanion', 'toggle'); emit('close') },
      },
      {
        id: 'comp-wide',
        group: '随行研究与检索',
        title: props.companionWide ? '退出右侧研究宽屏模式' : '展开右侧研究为宽屏阅读模式',
        icon: Maximize2,
        keywords: 'wide宽屏 展开 研究栏',
        run: () => { emit('setCompanion', 'toggle-wide'); emit('close') },
      },
      {
        id: 'dlg-annotations',
        group: '精读与个人资产',
        title: '管理与导出本书全部批注与高亮',
        icon: Highlighter,
        keywords: 'annotations export 批注 高亮 导出 markdown',
        run: () => { emit('openDialog', 'annotations'); emit('close') },
      },
      {
        id: 'dlg-bookmarks',
        group: '精读与个人资产',
        title: '查看与管理本书书签',
        icon: BookMarked,
        keywords: 'bookmark 书签',
        run: () => { emit('openDialog', 'bookmarks'); emit('close') },
      },
    )
  }

  // 阅读排版、主题与字体快捷动作
  items.push({
    id: 'dlg-reading-settings',
    group: '排版、字体与主题',
    title: '打开右侧实时排版抽屉（字号、行距、段距、字距、色卡）',
    subtitle: '无遮罩实时预览正文排版、本机字库与扩展词表',
    icon: Type,
    keywords: 'font typography settings 排版 字体 字号 行距 段距 字距 版心 本机字体 词表 色卡',
    run: () => { emit('openDialog', 'reading-settings'); emit('close') },
  })

  items.push({
    id: 'view-window-fullscreen',
    group: '排版、字体与主题',
    title: '切换窗口全屏（F11）',
    subtitle: '进入或退出操作系统全屏窗口',
    icon: Maximize2,
    keywords: 'fullscreen window 全屏 窗口 沉浸 专注 f11',
    run: () => { emit('setCompanion', 'toggle-fullscreen'); emit('close') },
  })

  for (const rm of readingModes) {
    items.push({
      id: `reading-mode-${rm.value}`,
      group: '排版、字体与主题',
      title: `切换翻页模式：${rm.label}`,
      subtitle: rm.hint,
      badge: props.preferences.reading_mode === rm.value ? '当前' : undefined,
      icon: BookOpen,
      keywords: `reading mode page pagination ${rm.value} ${rm.label} ${rm.hint} 翻页 分页 单页 双页 书本 滚动`,
      run: () => { emit('updatePreference', { reading_mode: rm.value }); emit('close') },
    })
  }

  for (const th of readingThemes) {
    items.push({
      id: `theme-${th.value}`,
      group: '排版、字体与主题',
      title: `切换主题：${th.label}`,
      subtitle: th.hint,
      badge: props.preferences.theme === th.value ? '当前' : undefined,
      icon: isDarkTheme(th.value) ? Moon : (th.value === 'light' ? Sun : Palette),
      keywords: `theme ${th.value} ${th.label} ${th.hint} 主题 纸色 浅色 深色 夜间 暗色 护眼 羊皮 竹青 豆沙绿 夜青`,
      run: () => { emit('updatePreference', { theme: th.value }); emit('close') },
    })
  }

  for (const ff of fontFamilies.filter(f => f.value !== 'system_custom')) {
    items.push({
      id: `font-${ff.value}`,
      group: '排版、字体与主题',
      title: `切换正文字体：${ff.label}`,
      subtitle: ff.hint,
      badge: props.preferences.font_family === ff.value ? '当前' : undefined,
      icon: Type,
      keywords: `font ${ff.value} ${ff.label} ${ff.hint} 字体 宋体 霞鹜文楷 黑体 楷体 仿宋`,
      run: () => { emit('updatePreference', { font_family: ff.value }); emit('close') },
    })
  }

  const curPx = props.preferences.font_size_px
  if (curPx < FONT_SIZE_PX_MAX) {
    const nextPx = Math.min(FONT_SIZE_PX_MAX, curPx + 1)
    items.push({
      id: 'font-size-up',
      group: '排版、字体与主题',
      title: `增大正文字号（至 ${nextPx}px）`,
      icon: Type,
      keywords: 'font size zoom in 增大 放大 字号 大字',
      run: () => { emit('updatePreference', { font_size_px: nextPx, font_size: fontSizePxToPreset(nextPx) }); emit('close') },
    })
  }
  if (curPx > FONT_SIZE_PX_MIN) {
    const prevPx = Math.max(FONT_SIZE_PX_MIN, curPx - 1)
    items.push({
      id: 'font-size-down',
      group: '排版、字体与主题',
      title: `减小正文字号（至 ${prevPx}px）`,
      icon: Type,
      keywords: 'font size zoom out 减小 缩小 字号 小字',
      run: () => { emit('updatePreference', { font_size_px: prevPx, font_size: fontSizePxToPreset(prevPx) }); emit('close') },
    })
  }

  // 全局系统动作
  items.push(
    {
      id: 'dlg-import',
      group: '书库与系统设置',
      title: '导入本地作品（TXT / 无 DRM EPUB / Markdown）',
      icon: FolderPlus,
      keywords: 'import epub txt markdown 导入 本地文件 新书',
      run: () => { emit('openDialog', 'import'); emit('close') },
    },
    {
      id: 'dlg-discovery',
      group: '书库与系统设置',
      title: '打开书源与追更下载',
      icon: Globe,
      keywords: 'legado source download 书源 搜书 追更 下载',
      run: () => { emit('openDialog', 'discovery'); emit('close') },
    },
    {
      id: 'dlg-tasks',
      group: '书库与系统设置',
      title: '打开后台任务中心',
      icon: Cpu,
      keywords: 'tasks router 后台任务 进度 续跑',
      run: () => { emit('openDialog', 'tasks'); emit('close') },
    },
    {
      id: 'dlg-engines',
      group: '书库与系统设置',
      title: '配置 AI 引擎、伴读极速模型与向量分工',
      icon: Sparkles,
      keywords: 'engine model api key ollama codex workbuddy 模型 引擎 设置',
      run: () => { emit('openDialog', 'engines'); emit('close') },
    },
    {
      id: 'dlg-backup',
      group: '书库与系统设置',
      title: '工作区一致性备份与恢复（.zip）',
      icon: ShieldCheck,
      keywords: 'backup restore zip 备份 恢复 迁移',
      run: () => { emit('openDialog', 'backup'); emit('close') },
    },
    {
      id: 'dlg-onboarding',
      group: '书库与系统设置',
      title: '打开新手使用引导（30 秒速览）',
      subtitle: '了解导入、划词词典、四色批注、AI 研究与十形态主题导图',
      icon: HelpCircle,
      keywords: 'help guide onboarding tutorial 新手 引导 教程 帮助 怎么用',
      run: () => { emit('openDialog', 'onboarding'); emit('close') },
    },
  )

  return items
})

const chapterSource = computed<Chapter[]>(() => props.catalog?.navigation ?? props.catalog?.chapters ?? [])

const sortedBooks = computed<Book[]>(() => {
  const pinnedSet = new Set(props.pinnedIds)
  return [...props.books].sort((a, b) => {
    const aActive = a.document_id === props.activeBook?.document_id ? 1 : 0
    const bActive = b.document_id === props.activeBook?.document_id ? 1 : 0
    if (aActive !== bActive) return bActive - aActive
    const aPin = pinnedSet.has(a.document_id) ? 1 : 0
    const bPin = pinnedSet.has(b.document_id) ? 1 : 0
    if (aPin !== bPin) return bPin - aPin
    return (props.recentMap[b.document_id] ?? 0) - (props.recentMap[a.document_id] ?? 0)
  })
})

function matchScore(haystack: string, term: string): number {
  if (!term) return 1
  const lower = haystack.toLowerCase()
  if (lower === term) return 100
  if (lower.startsWith(term)) return 80
  const idx = lower.indexOf(term)
  if (idx >= 0) return Math.max(20, 60 - idx)
  // 支持空格分词交集匹配
  const parts = term.split(/\s+/).filter(Boolean)
  if (parts.length > 1 && parts.every(p => lower.includes(p))) return 35
  return 0
}

const visibleItems = computed<PaletteItem[]>(() => {
  const { scope, term } = parsedQuery.value
  const results: PaletteItem[] = []

  // 1) 命令匹配
  if (scope === 'all' || scope === 'command') {
    const scoredCmds = commandItems.value
      .map(item => ({
        item,
        score: matchScore(`${item.title} ${item.subtitle ?? ''} ${item.keywords ?? ''}`, term),
      }))
      .filter(x => x.score > 0)
    if (term) scoredCmds.sort((a, b) => b.score - a.score)
    const cap = scope === 'command' ? 40 : (term ? 10 : 9)
    results.push(...scoredCmds.slice(0, cap).map(x => x.item))
  }

  // 2) 当前书章节目录匹配（支持中文数字与阿拉伯数字双向归一）
  if ((scope === 'all' || scope === 'chapter') && props.activeBook && chapterSource.value.length) {
    const numQuery = cnNumToInt(term.replace(/^第|[章节回卷部篇幕]$/g, ''))
    const normalizedTerm = numQuery !== null ? String(numQuery) : term
    const matchedChaps: { item: PaletteItem; score: number }[] = []

    chapterSource.value.forEach((chap, idx) => {
      const hay = normalizeForChapterMatch(chap.title)
      let score = matchScore(hay, term)
      if (score === 0 && normalizedTerm !== term) {
        score = matchScore(hay, `第${normalizedTerm}`) || matchScore(hay, normalizedTerm)
      }
      if (!term || score > 0) {
        matchedChaps.push({
          score,
          item: {
            id: `chap-${chap.start_offset}-${idx}`,
            group: `当前作品目录 · 《${props.activeBook!.title}》`,
            title: chap.title,
            subtitle: chap.level > 1 ? `第 ${chap.level} 级目录` : undefined,
            icon: ListTree,
            run: () => { emit('jumpChapter', chap.start_offset); emit('close') },
          },
        })
      }
    })
    if (term) matchedChaps.sort((a, b) => b.score - a.score)
    const cap = scope === 'chapter' ? 80 : (term ? 12 : 6)
    results.push(...matchedChaps.slice(0, cap).map(x => x.item))
  }

  // 3) 书架切书匹配
  if ((scope === 'all' || scope === 'book') && sortedBooks.value.length) {
    const matchedBooks = sortedBooks.value
      .map(b => ({
        book: b,
        score: matchScore(`${b.title} ${b.filename} ${b.short_genre_label ?? ''}`, term),
      }))
      .filter(x => !term || x.score > 0)
    if (term) matchedBooks.sort((a, b) => b.score - a.score)
    const cap = scope === 'book' ? 50 : (term ? 8 : 5)
    for (const { book: b } of matchedBooks.slice(0, cap)) {
      const isCurrent = b.document_id === props.activeBook?.document_id
      results.push({
        id: `book-${b.document_id}`,
        group: '切换本地书库作品',
        title: `《${b.title}》`,
        subtitle: `${b.short_genre_label || b.format.toUpperCase()} · ${formatCharCount(b.char_count)}`,
        badge: isCurrent ? '当前作品' : (props.pinnedIds.includes(b.document_id) ? '置顶' : undefined),
        icon: BookOpen,
        run: () => {
          if (!isCurrent) emit('switchBook', b)
          emit('close')
        },
      })
    }
  }

  // 4) 非空输入下的双兜底直达动作（精确搜索 + 预填 AI 研究提问，严守 U20 不静默外发）
  const rawClean = query.value.replace(/^[#@>]\s*/, '').trim()
  if (scope === 'all' && rawClean && props.activeBook) {
    results.push(
      {
        id: 'fallback-exact-search',
        group: '直达检索与研究',
        title: `在《${props.activeBook.title}》中精确搜索「${rawClean}」`,
        subtitle: '打开右侧检索栏执行本机确定性词法查找',
        icon: Search,
        run: () => { emit('exactSearch', rawClean); emit('close') },
      },
      {
        id: 'fallback-prefill-ai',
        group: '直达检索与研究',
        title: `带入 AI 研究提问：「${rawClean}」`,
        subtitle: '填入右侧研究输入框并聚焦，由您确认后发送',
        icon: ArrowUpRight,
        run: () => { emit('prefillResearch', rawClean); emit('close') },
      },
    )
  }

  return results
})

const groupedSections = computed(() => {
  const sections: { group: string; entries: { item: PaletteItem; flatIndex: number }[] }[] = []
  let idx = 0
  for (const item of visibleItems.value) {
    let sec = sections.find(s => s.group === item.group)
    if (!sec) {
      sec = { group: item.group, entries: [] }
      sections.push(sec)
    }
    sec.entries.push({ item, flatIndex: idx })
    idx += 1
  }
  return sections
})

watch(visibleItems, items => {
  if (activeIndex.value >= items.length) {
    activeIndex.value = 0
  }
})

watch(query, () => {
  activeIndex.value = 0
})

function scrollActiveIntoView() {
  void nextTick(() => {
    const activeEl = listEl.value?.querySelector<HTMLElement>(`[data-palette-idx="${activeIndex.value}"]`)
    activeEl?.scrollIntoView({ block: 'nearest' })
  })
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    emit('close')
    return
  }
  const total = visibleItems.value.length
  if (!total) return
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    activeIndex.value = (activeIndex.value + 1) % total
    scrollActiveIntoView()
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    activeIndex.value = (activeIndex.value - 1 + total) % total
    scrollActiveIntoView()
  } else if (e.key === 'Enter') {
    e.preventDefault()
    visibleItems.value[activeIndex.value]?.run()
  }
}

onMounted(() => {
  previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  void nextTick(() => {
    inputEl.value?.focus()
  })
})

onBeforeUnmount(() => {
  if (previousFocus && document.contains(previousFocus)) {
    previousFocus.focus({ preventScroll: true })
  }
})
</script>

<template>
  <div
    class="cmd-palette-backdrop"
    role="presentation"
    @pointerdown.self="emit('close')"
    @keydown="handleKeydown"
  >
    <div
      class="cmd-palette-panel"
      role="dialog"
      aria-modal="true"
      aria-label="全局快捷命令与跳转面板"
    >
      <div class="cmd-palette-head">
        <Search aria-hidden="true" class="cmd-palette-search-icon" />
        <input
          ref="inputEl"
          v-model="query"
          type="text"
          class="cmd-palette-input"
          placeholder="输入章节名（如 #3 / #第三回）、@书名切换作品，或 > 搜索排版与视图命令…"
          aria-label="命令面板搜索框"
          autocomplete="off"
          spellcheck="false"
        />
        <button
          v-if="query"
          type="button"
          class="btn btn-icon-sm btn-ghost"
          aria-label="清空输入"
          @click="query = ''; inputEl?.focus()"
        >
          <X aria-hidden="true" />
        </button>
        <kbd class="cmd-kbd">ESC</kbd>
      </div>

      <div class="cmd-scope-strip" role="toolbar" aria-label="快速过滤范围">
        <button
          type="button"
          class="cmd-scope-chip"
          :class="{ active: parsedQuery.scope === 'all' }"
          @click="setScopePrefix('')"
        >
          全部
        </button>
        <button
          v-if="activeBook && chapterSource.length"
          type="button"
          class="cmd-scope-chip"
          :class="{ active: parsedQuery.scope === 'chapter' }"
          @click="setScopePrefix('#')"
        >
          <code>#</code> 跳章节 ({{ chapterSource.length }})
        </button>
        <button
          v-if="books.length"
          type="button"
          class="cmd-scope-chip"
          :class="{ active: parsedQuery.scope === 'book' }"
          @click="setScopePrefix('@')"
        >
          <code>@</code> 切书 ({{ books.length }})
        </button>
        <button
          type="button"
          class="cmd-scope-chip"
          :class="{ active: parsedQuery.scope === 'command' }"
          @click="setScopePrefix('>')"
        >
          <code>&gt;</code> 命令与排版
        </button>
      </div>

      <div ref="listEl" class="cmd-palette-list" role="listbox" aria-label="匹配结果">
        <p v-if="!visibleItems.length" class="cmd-palette-empty muted">
          没有找到匹配的章节、书籍或命令。
        </p>
        <template v-else>
          <section v-for="section in groupedSections" :key="section.group" class="cmd-palette-group">
            <div class="cmd-group-title">{{ section.group }}</div>
            <button
              v-for="entry in section.entries"
              :key="entry.item.id"
              type="button"
              role="option"
              class="cmd-palette-item"
              :class="{ active: entry.flatIndex === activeIndex }"
              :aria-selected="entry.flatIndex === activeIndex"
              :data-palette-idx="entry.flatIndex"
              @pointermove="activeIndex = entry.flatIndex"
              @click="entry.item.run()"
            >
              <component :is="entry.item.icon" aria-hidden="true" class="cmd-item-icon" />
              <div class="cmd-item-text">
                <span class="cmd-item-title">{{ entry.item.title }}</span>
                <span v-if="entry.item.subtitle" class="cmd-item-sub muted">{{ entry.item.subtitle }}</span>
              </div>
              <span v-if="entry.item.badge" class="badge badge-neutral cmd-item-badge">{{ entry.item.badge }}</span>
              <CornerDownLeft v-if="entry.flatIndex === activeIndex" aria-hidden="true" class="cmd-item-enter" />
            </button>
          </section>
        </template>
      </div>

      <footer class="cmd-palette-foot muted">
        <span><kbd class="cmd-kbd">↑</kbd> <kbd class="cmd-kbd">↓</kbd> 选择</span>
        <span><kbd class="cmd-kbd">↵</kbd> 执行</span>
        <span><kbd class="cmd-kbd">#</kbd> 章节 · <kbd class="cmd-kbd">@</kbd> 书籍 · <kbd class="cmd-kbd">&gt;</kbd> 命令</span>
      </footer>
    </div>
  </div>
</template>
