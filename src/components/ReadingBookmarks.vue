<script setup lang="ts">
import { BookmarkPlus, Trash2 } from '@lucide/vue'
import { onMounted, ref } from 'vue'
import { chapterAt, errorMessage, listBookmarks, setBookmark, type Bookmark, type Catalog } from '../library'
import DialogFrame from './DialogFrame.vue'

const props = defineProps<{
  documentId: string
  catalog: Catalog | null
  offset: number
}>()
const emit = defineEmits<{ close: []; jump: [bookmark: Bookmark]; changed: [bookmarks: Bookmark[]] }>()
const bookmarks = ref<Bookmark[]>([])
const loading = ref(true)
const changing = ref(false)
const error = ref('')

async function refresh() {
  bookmarks.value = await listBookmarks(props.documentId)
  emit('changed', bookmarks.value)
}

async function load() {
  error.value = ''
  loading.value = true
  try {
    await refresh()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}

async function change(offset: number, present: boolean) {
  changing.value = true
  error.value = ''
  try {
    await setBookmark(props.documentId, offset, present)
    await refresh()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    changing.value = false
  }
}

onMounted(load)
</script>

<template>
  <DialogFrame title="当前版本的书签" @close="emit('close')">
    <div style="display: flex; justify-content: space-between; align-items: center; gap: 10px;">
      <span class="field-help mono">当前位置码点 · {{ offset }}</span>
      <button
        class="btn btn-primary"
        type="button"
        :disabled="loading || changing || bookmarks.some(item => item.start_offset === offset)"
        @click="change(offset, true)"
      >
        <BookmarkPlus aria-hidden="true" />
        {{ bookmarks.some(item => item.start_offset === offset) ? '当前位置已加书签' : '添加当前位置' }}
      </button>
    </div>

    <div v-if="error" class="callout callout-danger" role="alert">
      <div class="callout-body">{{ error }}</div>
      <button class="btn btn-sm btn-secondary" type="button" @click="load">重试</button>
    </div>

    <p v-if="loading" class="field-help" role="status">正在读取书签…</p>
    <p v-else-if="!bookmarks.length && !error" class="rail-empty">当前版本还没有书签。</p>

    <div v-else style="display: flex; flex-direction: column; gap: 8px; max-height: 360px; overflow-y: auto;">
      <div
        v-for="bookmark in bookmarks"
        :key="bookmark.start_offset"
        class="point-card"
        style="flex-direction: row; align-items: center; justify-content: space-between;"
      >
        <button
          type="button"
          style="flex: 1; text-align: left; display: flex; flex-direction: column; gap: 4px;"
          :disabled="changing"
          @click="emit('jump', bookmark)"
        >
          <span class="serif" style="font-size: 14px; color: var(--ink);">{{ bookmark.quote.trim() || '空行' }}</span>
          <span class="field-help">
            {{ chapterAt(catalog, bookmark.start_offset)?.title || '正文' }} · {{ new Date(bookmark.created_at).toLocaleDateString('zh-CN') }}
          </span>
        </button>
        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          aria-label="移除书签"
          :disabled="changing"
          @click="change(bookmark.start_offset, false)"
        >
          <Trash2 aria-hidden="true" />
        </button>
      </div>
    </div>
  </DialogFrame>
</template>
