<script setup lang="ts">
import {
  ChevronRight, Compass, Cpu, HardDriveDownload, HelpCircle, Library, ListTodo, Loader2, Moon,
  Pin, Plus, Search, Smartphone, Sun, Type, X,
} from '@lucide/vue'
import { computed, ref } from 'vue'
import type { BookCoverEntry } from '../bookCovers'
import { documentFormatName, formatCharCount, type Book } from '../library'
import { sortBooks, splitBookTitle, type BookTaskBadge } from '../libraryShelf'
import { getThemeMeta, isDarkTheme, type ReadingPreferences } from '../readingPreferences'
import BookCover from './BookCover.vue'

export interface TaskDockSummary {
  visible: boolean
  runningCount: number
  attentionCount: number
  totalCount: number
  primaryTitle?: string
  primaryMeta?: string
  progressPct?: number | null
  hasError?: boolean
}

const RAIL_VISIBLE_LIMIT = 12

const props = defineProps<{
  books: Book[]
  activeId?: string
  shelfOpen: boolean
  loading: boolean
  theme: ReadingPreferences['theme']
  pinnedIds: string[]
  recentMap: Record<string, number>
  bookTasks: Record<string, BookTaskBadge>
  bookCovers: Record<string, BookCoverEntry>
  remote?: boolean
  online?: boolean
  taskSummary: TaskDockSummary
}>()

defineEmits<{
  open: [book: Book]
  togglePin: [documentId: string]
  openShelf: []
  openTasks: []
  import: []
  discovery: []
  engines: []
  backup: []
  companionGateway: []
  readingSettings: []
  openGuide: []
  cycleTheme: []
}>()

const filterQuery = ref('')

const pinnedSet = computed(() => new Set(props.pinnedIds))

const repeatedTitles = computed(() => {
  const titles = new Set<string>()
  const repeated = new Set<string>()
  for (const book of props.books) {
    const main = splitBookTitle(book.title).main
    if (titles.has(main)) repeated.add(main)
    titles.add(main)
  }
  return repeated
})

const orderedBooks = computed(() =>
  sortBooks(props.books, 'recent', pinnedSet.value, props.recentMap),
)

const normalizedQuery = computed(() => filterQuery.value.trim().toLowerCase())

const visibleBooks = computed(() => {
  const q = normalizedQuery.value
  if (q) {
    return orderedBooks.value.filter(item =>
      item.title.toLowerCase().includes(q)
      || item.filename.toLowerCase().includes(q)
      || (item.short_genre_label?.toLowerCase().includes(q) ?? false)
      || item.document_id.toLowerCase().startsWith(q),
    )
  }
  if (orderedBooks.value.length <= RAIL_VISIBLE_LIMIT) return orderedBooks.value

  const picked = orderedBooks.value.slice(0, RAIL_VISIBLE_LIMIT)
  if (props.activeId && !picked.some(item => item.document_id === props.activeId)) {
    const activeBook = orderedBooks.value.find(item => item.document_id === props.activeId)
    if (activeBook) {
      return [...picked.slice(0, RAIL_VISIBLE_LIMIT - 1), activeBook]
    }
  }
  return picked
})

const hiddenCount = computed(() =>
  normalizedQuery.value ? 0 : Math.max(0, orderedBooks.value.length - visibleBooks.value.length),
)

const themeLabel = computed(() => getThemeMeta(props.theme).label)

function bookTooltip(item: Book): string {
  const parts = [item.title]
  if (item.filename && item.filename !== item.title) parts.push(`文件：${item.filename}`)
  parts.push(`${documentFormatName(item.format)} · ${formatCharCount(item.char_count)}`)
  const task = props.bookTasks[item.document_id]
  if (task) parts.push(`任务：${task.label}`)
  return parts.join('\n')
}
</script>

<template>
  <aside class="library-rail" aria-label="本地书库导航">
    <div class="rail-header">
      <div class="brand-lockup">
        <span class="brand-emblem" aria-hidden="true">
          <img src="/app-icon.png" alt="" class="brand-emblem-img" />
        </span>
        <span class="brand-name">Subtext</span>
      </div>
      <button
        class="btn btn-icon-sm btn-ghost"
        type="button"
        :title="`切换阅读主题（当前：${themeLabel}）`"
        :aria-label="`切换阅读主题，当前${themeLabel}`"
        @click="$emit('cycleTheme')"
      >
        <Moon v-if="isDarkTheme(theme)" aria-hidden="true" />
        <Sun v-else aria-hidden="true" />
      </button>
    </div>

    <slot name="navigation" />
    <div class="rail-primary-actions" data-tour="import-actions">
      <button class="btn btn-primary" type="button" :disabled="loading" @click="$emit('import')">
        <Plus aria-hidden="true" />导入文档
      </button>
      <button
        class="btn btn-secondary btn-icon"
        type="button"
        title="书源搜书与追更下载"
        aria-label="书源与追更"
        @click="$emit('discovery')"
      >
        <Compass aria-hidden="true" />
      </button>
    </div>

    <div class="rail-shelf-controls">
      <button
        type="button"
        data-tour="shelf-entry"
        class="rail-shelf-entry"
        :aria-current="shelfOpen ? 'page' : undefined"
        @click="$emit('openShelf')"
      >
        <Library aria-hidden="true" />
        <span>全部书架</span>
        <span class="rail-count-pill tabular">{{ books.length }}</span>
      </button>

      <div v-if="books.length >= 4" class="rail-filter-box">
        <Search class="rail-filter-icon" aria-hidden="true" />
        <input
          v-model="filterQuery"
          type="search"
          class="rail-filter-input"
          placeholder="快速筛选书名…"
          aria-label="快速筛选本地书库"
        />
        <button
          v-if="filterQuery"
          type="button"
          class="rail-filter-clear"
          aria-label="清空筛选"
          @click="filterQuery = ''"
        >
          <X aria-hidden="true" />
        </button>
      </div>
    </div>

    <div class="rail-section-label">
      <span>
        {{ normalizedQuery ? '筛选结果' : (hiddenCount > 0 ? '置顶与最近' : '本地书库') }}
      </span>
      <button
        v-if="hiddenCount > 0"
        type="button"
        class="rail-section-link"
        @click="$emit('openShelf')"
      >
        全部 {{ books.length }}
        <ChevronRight aria-hidden="true" />
      </button>
      <span v-else class="tabular">{{ visibleBooks.length }}</span>
    </div>

    <div class="rail-books">
      <p v-if="loading" class="rail-empty" role="status">正在读取本地书库…</p>
      <div v-else-if="!books.length" class="rail-empty">
        暂无作品。<br />支持 TXT、无 DRM EPUB 与 Markdown。
      </div>
      <div v-else-if="!visibleBooks.length" class="rail-empty">
        未找到匹配「{{ filterQuery }}」的作品。
      </div>
      <ul v-else class="rail-book-list">
        <li
          v-for="item in visibleBooks"
          :key="item.document_id"
          class="book-row-item"
          :class="{
            'is-active': !shelfOpen && item.document_id === activeId,
            'is-pinned': pinnedSet.has(item.document_id),
          }"
        >
          <button
            type="button"
            class="book-row book-row-with-cover"
            :aria-current="!shelfOpen && item.document_id === activeId ? 'true' : undefined"
            :title="bookTooltip(item)"
            @click="$emit('open', item)"
          >
            <BookCover :book="item" :cover="bookCovers[item.document_id]" size="mini" />
            <span class="book-row-body">
              <span class="book-row-top">
                <span class="book-row-title">{{ splitBookTitle(item.title).main }}</span>
                <span
                  v-if="bookTasks[item.document_id]?.state === 'running'"
                  class="book-row-status is-running"
                  :title="bookTasks[item.document_id].label"
                >
                  <Loader2 class="spin" aria-hidden="true" />
                </span>
                <span
                  v-else-if="bookTasks[item.document_id]?.state === 'attention'"
                  class="book-row-status is-attention"
                  :title="bookTasks[item.document_id].label"
                />
              </span>
              <span class="book-row-meta">
                <span v-if="item.short_genre_label" class="book-row-genre">{{ item.short_genre_label }}</span>
                <span v-if="item.short_genre_label" class="book-row-sep" aria-hidden="true">·</span>
                <span class="tabular">{{ formatCharCount(item.char_count) }}</span>
                <span
                  v-if="repeatedTitles.has(splitBookTitle(item.title).main)"
                  class="mono book-row-hash"
                >
                  · {{ item.document_id.slice(0, 6) }}
                </span>
              </span>
            </span>
          </button>

          <button
            type="button"
            class="book-row-pin"
            :aria-label="pinnedSet.has(item.document_id) ? `取消置顶《${item.title}》` : `置顶《${item.title}》`"
            :title="pinnedSet.has(item.document_id) ? '取消置顶' : '置顶到书库顶部'"
            @click.stop="$emit('togglePin', item.document_id)"
          >
            <Pin aria-hidden="true" />
          </button>
        </li>
      </ul>

      <button
        v-if="hiddenCount > 0"
        type="button"
        class="rail-more-btn"
        @click="$emit('openShelf')"
      >
        <span>展开全部书架（还有 {{ hiddenCount }} 本）</span>
        <ChevronRight aria-hidden="true" />
      </button>
    </div>

    <!-- Compact Single-Row Task Dock (opens wide Task Center panel) -->
    <div v-if="taskSummary.visible" class="rail-task-dock">
      <button
        type="button"
        class="task-dock-btn"
        :class="{
          'is-running': taskSummary.runningCount > 0,
          'is-attention': taskSummary.runningCount === 0 && taskSummary.attentionCount > 0,
          'is-error': taskSummary.runningCount === 0 && taskSummary.hasError,
        }"
        @click="$emit('openTasks')"
      >
        <span class="task-dock-row">
          <Loader2
            v-if="taskSummary.runningCount > 0"
            class="task-dock-icon spin"
            aria-hidden="true"
          />
          <ListTodo v-else class="task-dock-icon" aria-hidden="true" />

          <span class="task-dock-label">
            <template v-if="taskSummary.runningCount > 0">
              {{ taskSummary.primaryTitle || '后台任务运行中' }}
            </template>
            <template v-else-if="taskSummary.hasError">
              任务中心 · 状态异常
            </template>
            <template v-else>
              任务中心
            </template>
          </span>

          <span v-if="taskSummary.runningCount > 0" class="task-dock-badge is-accent tabular">
            {{ taskSummary.primaryMeta || `${taskSummary.runningCount} 运行中` }}
            <template v-if="taskSummary.runningCount > 1"> · +{{ taskSummary.runningCount - 1 }}</template>
          </span>
          <span v-else-if="taskSummary.attentionCount > 0" class="task-dock-badge is-warn tabular">
            {{ taskSummary.attentionCount }} 待处理
          </span>
          <span v-else-if="taskSummary.totalCount > 0" class="task-dock-meta tabular">
            {{ taskSummary.totalCount }}
          </span>
          <span v-else class="task-dock-meta">空闲</span>
        </span>

        <span
          v-if="taskSummary.runningCount > 0 && taskSummary.progressPct != null"
          class="task-dock-progress"
          aria-hidden="true"
        >
          <span class="task-dock-progress-fill" :style="{ width: `${taskSummary.progressPct}%` }" />
        </span>
      </button>
    </div>

    <!-- Compact Single-Row Utility Footer -->
    <footer class="rail-footer-compact" aria-label="工作台设置">
      <div class="rail-footer-icons" data-tour="rail-settings">
        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          v-if="!remote"
          title="AI 引擎配置"
          aria-label="AI 引擎"
          @click="$emit('engines')"
        >
          <Cpu aria-hidden="true" />
        </button>
        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          v-if="!remote"
          title="备份与迁移"
          aria-label="备份与迁移"
          @click="$emit('backup')"
        >
          <HardDriveDownload aria-hidden="true" />
        </button>
        <button v-if="!remote" class="btn btn-icon-sm btn-ghost" type="button" title="个人伴读网关"
          aria-label="个人伴读网关" @click="$emit('companionGateway')">
          <Smartphone aria-hidden="true" />
        </button>
        <button
          class="btn btn-icon-sm btn-ghost"
          data-prefs-trigger="true"
          type="button"
          title="阅读排版设置"
          aria-label="阅读排版"
          @click="$emit('readingSettings')"
        >
          <Type aria-hidden="true" />
        </button>
        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          v-if="!remote"
          title="首次使用引导"
          aria-label="使用引导"
          @click="$emit('openGuide')"
        >
          <HelpCircle aria-hidden="true" />
        </button>
      </div>
      <span
        class="rail-local-compact"
        :title="remote ? (online ? `已连接桌面端 · 当前主题：${themeLabel}` : `离线伴读 · 当前主题：${themeLabel}`) : `本机优先存储 · 当前阅读主题：${themeLabel}`"
      >
        <span class="status-dot" :class="{ 'is-offline': remote && !online }" aria-hidden="true" />
        <span>{{ remote ? (online ? '桌面已连' : '离线伴读') : '本机存储' }}</span>
      </span>
    </footer>
  </aside>
</template>
