<script setup lang="ts">
import {
  BookOpen, Compass, FolderPlus, LayoutGrid, List, Loader2, Pin, Search, Trash2, X,
} from '@lucide/vue'
import { computed, ref } from 'vue'
import type { BookCoverEntry } from '../bookCovers'
import {
  deleteDocument, documentFormatName, errorMessage, formatCharCount, type Book,
} from '../library'
import {
  formatImportedDate, loadShelfViewMode, saveShelfViewMode, sortBooks, splitBookTitle,
  type BookTaskBadge, type ShelfSortKey, type ShelfViewMode,
} from '../libraryShelf'
import { isTauriDesktop } from '../utils/transport'
import BookCover from './BookCover.vue'

const desktop = isTauriDesktop()
const props = defineProps<{
  books: Book[]
  activeId?: string
  pinnedIds: string[]
  recentMap: Record<string, number>
  bookTasks: Record<string, BookTaskBadge>
  bookCovers: Record<string, BookCoverEntry>
  bookProgress: Record<string, number>
  coverBusyId?: string | null
}>()

const emit = defineEmits<{
  open: [book: Book]
  togglePin: [documentId: string]
  import: []
  discovery: []
  documentDeleted: [documentId: string]
  changeCover: [documentId: string]
  resetCover: [documentId: string]
}>()

const query = ref('')
const genreFilter = ref<string>('all')
const sortBy = ref<ShelfSortKey>('recent')
const viewMode = ref<ShelfViewMode>(loadShelfViewMode())
const confirmDeleteId = ref<string | null>(null)
const deletingId = ref<string | null>(null)
const shelfError = ref('')

const pinnedSet = computed(() => new Set(props.pinnedIds))

const totalChars = computed(() =>
  props.books.reduce((sum, item) => sum + item.char_count, 0),
)

const genreTabs = computed(() => {
  const counts = new Map<string, number>()
  for (const item of props.books) {
    const label = item.short_genre_label || '未分类'
    counts.set(label, (counts.get(label) ?? 0) + 1)
  }
  const tabs: { key: string; label: string; count: number }[] = [
    { key: 'all', label: '全部', count: props.books.length },
  ]
  if (props.pinnedIds.length > 0) {
    const validPinned = props.books.filter(item => pinnedSet.value.has(item.document_id)).length
    if (validPinned > 0) tabs.push({ key: '__pinned__', label: '已置顶', count: validPinned })
  }
  for (const [label, count] of counts.entries()) {
    tabs.push({ key: label, label, count })
  }
  return tabs
})

const filteredBooks = computed(() => {
  const q = query.value.trim().toLowerCase()
  const filtered = props.books.filter(item => {
    if (genreFilter.value === '__pinned__' && !pinnedSet.value.has(item.document_id)) return false
    if (
      genreFilter.value !== 'all'
      && genreFilter.value !== '__pinned__'
      && (item.short_genre_label || '未分类') !== genreFilter.value
    ) {
      return false
    }
    if (!q) return true
    return (
      item.title.toLowerCase().includes(q)
      || item.filename.toLowerCase().includes(q)
      || (item.short_genre_label?.toLowerCase().includes(q) ?? false)
      || documentFormatName(item.format).toLowerCase().includes(q)
      || item.document_id.toLowerCase().startsWith(q)
    )
  })
  return sortBooks(filtered, sortBy.value, pinnedSet.value, props.recentMap)
})

function setViewMode(mode: ShelfViewMode) {
  viewMode.value = mode
  saveShelfViewMode(mode)
}

async function confirmRemoveBook(item: Book) {
  if (deletingId.value) return
  deletingId.value = item.document_id
  shelfError.value = ''
  try {
    await deleteDocument(item.document_id)
    confirmDeleteId.value = null
    emit('documentDeleted', item.document_id)
  } catch (err) {
    shelfError.value = errorMessage(err)
  } finally {
    deletingId.value = null
  }
}
</script>

<template>
  <section class="shelf-pane" aria-label="全部书架">
    <div class="shelf-inner">
      <header class="shelf-header">
        <div class="shelf-heading">
          <h1 class="shelf-title">本地书架</h1>
          <p class="shelf-stats tabular">
            共 {{ books.length }} 部作品 · 合计 {{ formatCharCount(totalChars) }}
            <template v-if="pinnedIds.length">
              · 已置顶 {{ books.filter(b => pinnedSet.has(b.document_id)).length }} 部
            </template>
          </p>
        </div>

        <div class="shelf-header-actions">
          <button type="button" class="btn btn-primary" @click="$emit('import')">
            <FolderPlus aria-hidden="true" />导入文档
          </button>
          <button type="button" class="btn btn-secondary" @click="$emit('discovery')">
            <Compass aria-hidden="true" />书源与追更
          </button>
        </div>
      </header>

      <div v-if="shelfError" class="callout callout-danger" role="alert">
        <div class="callout-body">{{ shelfError }}</div>
        <button type="button" class="btn btn-sm btn-ghost" @click="shelfError = ''">关闭</button>
      </div>

      <div class="shelf-toolbar">
        <div class="shelf-search-wrap">
          <Search class="shelf-search-icon" aria-hidden="true" />
          <input
            v-model="query"
            type="search"
            class="input shelf-search-input"
            placeholder="按书名、文件名、格式或快照 ID 搜索…"
            aria-label="搜索本地书架"
          />
          <button
            v-if="query"
            type="button"
            class="shelf-search-clear"
            aria-label="清空搜索"
            @click="query = ''"
          >
            <X aria-hidden="true" />
          </button>
        </div>

        <div class="shelf-toolbar-right">
          <select v-model="sortBy" class="select shelf-sort-select" aria-label="书架排序方式">
            <option value="recent">最近阅读优先</option>
            <option value="imported">最新导入优先</option>
            <option value="chars_desc">字数从高到低</option>
            <option value="title">按书名排序</option>
          </select>

          <div class="segmented" role="group" aria-label="书架显示模式">
            <button
              type="button"
              class="segmented-btn"
              :aria-pressed="viewMode === 'grid'"
              title="卡片网格视图"
              @click="setViewMode('grid')"
            >
              <LayoutGrid aria-hidden="true" />
            </button>
            <button
              type="button"
              class="segmented-btn"
              :aria-pressed="viewMode === 'list'"
              title="紧凑目录视图"
              @click="setViewMode('list')"
            >
              <List aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>

      <div v-if="genreTabs.length > 2" class="shelf-filter-pills" role="tablist" aria-label="按类型筛选">
        <button
          v-for="tab in genreTabs"
          :key="tab.key"
          type="button"
          class="shelf-pill"
          role="tab"
          :aria-selected="genreFilter === tab.key"
          @click="genreFilter = tab.key"
        >
          <span>{{ tab.label }}</span>
          <span class="shelf-pill-count tabular">{{ tab.count }}</span>
        </button>
      </div>

      <div v-if="!books.length" class="shelf-empty-state">
        <BookOpen aria-hidden="true" />
        <h2>本地书库还没有作品</h2>
        <p>导入本地 TXT、无 DRM EPUB 或 Markdown，或通过书源订阅下载长篇小说。</p>
        <div class="shelf-empty-actions">
          <button type="button" class="btn btn-primary" @click="$emit('import')">
            <FolderPlus aria-hidden="true" />导入第一部作品
          </button>
          <button type="button" class="btn btn-secondary" @click="$emit('discovery')">
            <Compass aria-hidden="true" />书源订阅与下载
          </button>
        </div>
      </div>

      <div v-else-if="!filteredBooks.length" class="shelf-empty-state">
        <Search aria-hidden="true" />
        <h2>没有符合条件的作品</h2>
        <p>尝试调整搜索词或切换类型筛选。</p>
        <button type="button" class="btn btn-secondary btn-sm" @click="query = ''; genreFilter = 'all'">
          重置筛选
        </button>
      </div>

      <!-- Grid View -->
      <div v-else-if="viewMode === 'grid'" class="shelf-grid">
        <article
          v-for="item in filteredBooks"
          :key="item.document_id"
          class="shelf-card"
          :class="{
            'is-active': item.document_id === activeId,
            'is-pinned': pinnedSet.has(item.document_id),
          }"
          @click="$emit('open', item)"
        >
          <div class="shelf-card-cover-wrap">
            <BookCover
              :book="item"
              :cover="bookCovers[item.document_id]"
              size="card"
              :progress-ratio="item.char_count > 0 && bookProgress[item.document_id] ? bookProgress[item.document_id] / item.char_count : null"
              :editable="desktop"
              :busy="coverBusyId === item.document_id"
              @change-cover="$emit('changeCover', item.document_id)"
              @reset-cover="$emit('resetCover', item.document_id)"
            />
            <span v-if="item.document_id === activeId" class="shelf-cover-active-tag">正在阅读</span>
            <button
              type="button"
              class="btn btn-icon-sm shelf-cover-pin-btn"
              :class="{ active: pinnedSet.has(item.document_id) }"
              :title="pinnedSet.has(item.document_id) ? '取消置顶' : '置顶到左侧栏顶部'"
              :aria-label="pinnedSet.has(item.document_id) ? `取消置顶《${item.title}》` : `置顶《${item.title}》`"
              @click.stop="$emit('togglePin', item.document_id)"
            >
              <Pin aria-hidden="true" />
            </button>
          </div>

          <div class="shelf-card-body">
            <h2 class="shelf-card-title" :title="item.title">
              {{ splitBookTitle(item.title).main }}
            </h2>
            <p class="shelf-card-subtitle" :title="item.filename">
              <span>{{ item.short_genre_label || documentFormatName(item.format) }}</span>
              <span>·</span>
              <span class="tabular">{{ formatCharCount(item.char_count) }}</span>
            </p>
          </div>

          <div v-if="bookTasks[item.document_id]" class="shelf-card-task" :class="`is-${bookTasks[item.document_id].state}`">
            <Loader2
              v-if="bookTasks[item.document_id].state === 'running'"
              class="spin"
              aria-hidden="true"
            />
            <span v-else class="status-dot" aria-hidden="true" />
            <span>{{ bookTasks[item.document_id].label }}</span>
          </div>

          <div class="shelf-card-foot" @click.stop>
            <template v-if="confirmDeleteId === item.document_id">
              <span class="shelf-delete-prompt">移除快照？</span>
              <div class="shelf-delete-actions">
                <button
                  type="button"
                  class="btn btn-xs btn-danger"
                  :disabled="deletingId === item.document_id"
                  @click="confirmRemoveBook(item)"
                >
                  {{ deletingId === item.document_id ? '移除中…' : '确认' }}
                </button>
                <button
                  type="button"
                  class="btn btn-xs btn-ghost"
                  :disabled="deletingId === item.document_id"
                  @click="confirmDeleteId = null"
                >
                  取消
                </button>
              </div>
            </template>
            <template v-else>
              <span class="shelf-card-meta tabular">
                <span class="format-tag">{{ documentFormatName(item.format) }}</span>
                <template v-if="formatImportedDate(item.imported_at)">
                  <span>{{ formatImportedDate(item.imported_at) }}</span>
                </template>
              </span>
              <button
                type="button"
                class="btn btn-icon-sm btn-ghost shelf-trash-btn"
                title="移除此作品快照"
                :aria-label="`移除《${item.title}》`"
                v-if="desktop"
                @click="confirmDeleteId = item.document_id"
              >
                <Trash2 aria-hidden="true" />
              </button>
            </template>
          </div>
        </article>
      </div>

      <!-- Compact Table / List View -->
      <div v-else class="shelf-table-wrap">
        <table class="data-table shelf-table">
          <thead>
            <tr>
              <th style="width: 38px;" aria-label="置顶" />
              <th>作品名称</th>
              <th style="width: 96px;">类型</th>
              <th style="width: 78px;">格式</th>
              <th style="width: 98px;">字数</th>
              <th style="width: 112px;">导入日期</th>
              <th style="width: 132px; text-align: right;">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in filteredBooks"
              :key="item.document_id"
              class="shelf-table-row"
              :class="{ 'is-active': item.document_id === activeId }"
              @click="$emit('open', item)"
            >
              <td @click.stop>
                <button
                  type="button"
                  class="btn btn-icon-sm btn-ghost shelf-pin-btn"
                  :class="{ active: pinnedSet.has(item.document_id) }"
                  :title="pinnedSet.has(item.document_id) ? '取消置顶' : '置顶'"
                  :aria-label="pinnedSet.has(item.document_id) ? `取消置顶《${item.title}》` : `置顶《${item.title}》`"
                  @click="$emit('togglePin', item.document_id)"
                >
                  <Pin aria-hidden="true" />
                </button>
              </td>
              <td>
                <div class="shelf-table-book-wrap">
                  <BookCover :book="item" :cover="bookCovers[item.document_id]" size="mini" />
                  <div style="min-width: 0;">
                    <div class="shelf-table-title-cell">
                      <span class="shelf-table-main" :title="item.title">
                        {{ splitBookTitle(item.title).main }}
                      </span>
                      <span v-if="item.document_id === activeId" class="badge badge-accent">当前</span>
                      <span
                        v-if="bookTasks[item.document_id]"
                        class="badge"
                        :class="bookTasks[item.document_id].state === 'running' ? 'badge-info' : 'badge-warn'"
                      >
                        {{ bookTasks[item.document_id].label }}
                      </span>
                    </div>
                    <div v-if="splitBookTitle(item.title).subtitle" class="shelf-table-sub">
                      {{ splitBookTitle(item.title).subtitle }}
                    </div>
                  </div>
                </div>
              </td>
              <td>
                <span v-if="item.short_genre_label" class="badge badge-neutral">
                  {{ item.short_genre_label }}
                </span>
                <span v-else class="muted">—</span>
              </td>
              <td><span class="format-tag">{{ documentFormatName(item.format) }}</span></td>
              <td class="tabular">{{ formatCharCount(item.char_count) }}</td>
              <td class="tabular muted">{{ formatImportedDate(item.imported_at) || '—' }}</td>
              <td style="text-align: right;" @click.stop>
                <div v-if="confirmDeleteId === item.document_id" class="shelf-delete-actions" style="justify-content: flex-end;">
                  <button
                    type="button"
                    class="btn btn-sm btn-danger"
                    :disabled="deletingId === item.document_id"
                    @click="confirmRemoveBook(item)"
                  >
                    确认移除
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm btn-ghost"
                    :disabled="deletingId === item.document_id"
                    @click="confirmDeleteId = null"
                  >
                    取消
                  </button>
                </div>
                <div v-else class="shelf-table-actions">
                  <button type="button" class="btn btn-sm btn-ghost" @click="$emit('open', item)">打开</button>
                  <button
                    type="button"
                    class="btn btn-icon-sm btn-ghost shelf-trash-btn"
                    title="移除作品快照"
                    :aria-label="`移除《${item.title}》`"
                    v-if="desktop"
                    @click="confirmDeleteId = item.document_id"
                  >
                    <Trash2 aria-hidden="true" />
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>

<style scoped>
.shelf-pane {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 28px 32px 48px;
}
.shelf-inner {
  max-width: 1120px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.shelf-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 14px;
}
.shelf-title {
  font-family: var(--font-serif);
  font-size: 24px;
  font-weight: 700;
  color: var(--ink);
  letter-spacing: -0.015em;
}
.shelf-stats {
  margin-top: 4px;
  font-size: 13px;
  color: var(--ink-muted);
}
.shelf-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.shelf-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.shelf-search-wrap {
  position: relative;
  flex: 1;
  min-width: 220px;
  max-width: 420px;
}
.shelf-search-icon {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  width: 15px;
  height: 15px;
  color: var(--ink-muted);
  pointer-events: none;
}
.shelf-search-input {
  padding-left: 34px;
  padding-right: 30px;
  height: 34px;
}
.shelf-search-clear {
  position: absolute;
  right: 6px;
  top: 50%;
  transform: translateY(-50%);
  width: 22px;
  height: 22px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  color: var(--ink-muted);
}
.shelf-search-clear:hover {
  background: var(--bg-hover);
  color: var(--ink);
}
.shelf-search-clear svg {
  width: 13px;
  height: 13px;
}
.shelf-toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
.shelf-sort-select {
  width: auto;
  height: 34px;
  padding: 0 28px 0 10px;
  font-size: 12.5px;
}
.shelf-filter-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.shelf-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px;
  border-radius: var(--radius-pill);
  font-size: 12.5px;
  color: var(--ink-secondary);
  background: var(--bg-surface);
  border: 1px solid var(--border);
  transition: background var(--transition), border-color var(--transition), color var(--transition);
}
.shelf-pill:hover {
  border-color: var(--border-strong);
  color: var(--ink);
}
.shelf-pill[aria-selected="true"] {
  background: var(--accent-soft);
  border-color: var(--accent-border);
  color: var(--accent);
  font-weight: 600;
}
.shelf-pill-count {
  font-size: 11px;
  opacity: 0.78;
}
.shelf-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(182px, 1fr));
  gap: 18px 16px;
}
.shelf-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 10px 10px 9px;
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  border: 1px solid var(--border);
  cursor: pointer;
  transition: border-color var(--transition), box-shadow var(--transition), transform 150ms var(--ease);
}
.shelf-card:hover {
  border-color: var(--border-strong);
  box-shadow: var(--shadow-md);
  transform: translateY(-2px);
}
.shelf-card.is-active {
  border-color: var(--accent-border);
  box-shadow: 0 0 0 1px var(--accent-soft), var(--shadow-sm);
}
.shelf-card-cover-wrap {
  position: relative;
  width: 100%;
}
.shelf-cover-active-tag {
  position: absolute;
  top: 7px;
  left: 9px;
  z-index: 3;
  padding: 2px 7px;
  border-radius: var(--radius-pill);
  background: var(--accent);
  color: var(--accent-ink);
  font-size: 10.5px;
  font-weight: 600;
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.25);
  pointer-events: none;
}
.shelf-cover-pin-btn {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 4;
  background: rgba(20, 20, 18, 0.48);
  color: #f4f1ea;
  backdrop-filter: blur(6px);
  opacity: 0;
  transition: opacity var(--transition), background var(--transition), color var(--transition);
}
.shelf-card:hover .shelf-cover-pin-btn,
.shelf-cover-pin-btn.active {
  opacity: 1;
}
.shelf-cover-pin-btn.active {
  background: var(--accent);
  color: var(--accent-ink);
}
.shelf-cover-pin-btn svg,
.shelf-pin-btn svg,
.shelf-trash-btn svg {
  width: 13px;
  height: 13px;
}
.shelf-table-book-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
.shelf-card-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 0 2px;
}
.shelf-card-title {
  font-family: var(--font-serif);
  font-size: 14.5px;
  font-weight: 700;
  line-height: 1.38;
  color: var(--ink);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}
.shelf-card.is-active .shelf-card-title {
  color: var(--accent);
}
.shelf-card-subtitle {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--ink-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.shelf-card-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--ink-muted);
}
.shelf-card-task {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  padding: 4px 8px;
  border-radius: var(--radius-xs);
  background: var(--accent-soft);
  color: var(--accent);
}
.shelf-card-task.is-attention {
  background: var(--warn-bg);
  color: var(--warn-ink);
}
.shelf-card-task svg {
  width: 12px;
  height: 12px;
}
.shelf-card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 9px;
  border-top: 1px solid var(--border);
  min-height: 30px;
}
.shelf-card-meta {
  font-size: 12px;
  color: var(--ink-muted);
}
.shelf-trash-btn {
  opacity: 0;
  color: var(--ink-muted);
}
.shelf-card:hover .shelf-trash-btn,
.shelf-table-row:hover .shelf-trash-btn,
.shelf-trash-btn:focus-visible {
  opacity: 1;
}
.shelf-trash-btn:hover {
  color: var(--danger-ink);
  background: var(--danger-bg);
}
.shelf-delete-prompt {
  font-size: 12px;
  color: var(--danger-ink);
  font-weight: 500;
}
.shelf-delete-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
.shelf-table-wrap {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
}
.shelf-table-row {
  cursor: pointer;
  transition: background var(--transition);
}
.shelf-table-row:hover {
  background: var(--bg-hover);
}
.shelf-table-row.is-active {
  background: var(--accent-soft);
}
.shelf-table-title-cell {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.shelf-table-main {
  font-family: var(--font-serif);
  font-size: 14.5px;
  font-weight: 650;
  color: var(--ink);
}
.shelf-table-row.is-active .shelf-table-main {
  color: var(--accent);
}
.shelf-table-sub {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--ink-muted);
  max-width: 420px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.shelf-table-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.shelf-empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 10px;
  padding: 56px 24px;
  border-radius: var(--radius-lg);
  border: 1px dashed var(--border-strong);
  background: var(--bg-surface);
  color: var(--ink-muted);
}
.shelf-empty-state svg {
  width: 30px;
  height: 30px;
  opacity: 0.7;
}
.shelf-empty-state h2 {
  font-family: var(--font-serif);
  font-size: 18px;
  color: var(--ink);
}
.shelf-empty-state p {
  font-size: 13px;
  max-width: 420px;
  line-height: 1.6;
}
.shelf-empty-actions {
  margin-top: 6px;
  display: flex;
  gap: 8px;
}
@media (max-width: 720px) {
  .shelf-pane {
    padding: 18px 16px 32px;
  }
}
</style>
