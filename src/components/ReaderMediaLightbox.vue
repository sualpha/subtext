<script setup lang="ts">
import {
  BookOpen, ChevronLeft, ChevronRight, Grid, Loader2, RotateCcw, X, ZoomIn, ZoomOut,
} from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { mediaDisplayTitle, type EpubMediaItem } from '../epubMedia'

const props = defineProps<{
  items: EpubMediaItem[]
  initialMediaId?: string | null
  initialGalleryMode?: boolean
  blobUrls: Record<string, string>
  loadingIds: Record<string, boolean>
}>()

const emit = defineEmits<{
  close: []
  requestLoad: [mediaIds: string[]]
  jumpToOffset: [offset: number]
}>()

const galleryOpen = ref(Boolean(props.initialGalleryMode))
const activeIndex = ref(0)
const scale = ref(1)
const translateX = ref(0)
const translateY = ref(0)
const dragging = ref(false)
let dragStartX = 0
let dragStartY = 0
let originX = 0
let originY = 0

function syncInitialSelection() {
  if (props.initialMediaId) {
    const idx = props.items.findIndex(item => item.media_id === props.initialMediaId)
    if (idx >= 0) {
      activeIndex.value = idx
      galleryOpen.value = false
      return
    }
  }
  activeIndex.value = 0
}

watch(() => [props.initialMediaId, props.initialGalleryMode, props.items.length], () => {
  syncInitialSelection()
}, { immediate: true })

const currentItem = computed<EpubMediaItem | null>(() => props.items[activeIndex.value] ?? null)
const currentUrl = computed(() => (currentItem.value ? props.blobUrls[currentItem.value.media_id] : undefined))
const currentLoading = computed(() => (currentItem.value ? Boolean(props.loadingIds[currentItem.value.media_id]) : false))

function resetView() {
  scale.value = 1
  translateX.value = 0
  translateY.value = 0
}

function clampScale(next: number) {
  return Math.min(5, Math.max(0.5, Math.round(next * 100) / 100))
}

function zoomBy(delta: number) {
  const next = clampScale(scale.value + delta)
  scale.value = next
  if (next <= 1) {
    translateX.value = 0
    translateY.value = 0
  }
}

function toggleDoubleClickZoom() {
  if (scale.value > 1.2) {
    resetView()
  } else {
    scale.value = 2.2
  }
}

function selectIndex(idx: number) {
  if (!props.items.length) return
  activeIndex.value = (idx + props.items.length) % props.items.length
  galleryOpen.value = false
  resetView()
}

function requestVisibleMedia() {
  if (galleryOpen.value) {
    const missing = props.items
      .filter(it => !props.blobUrls[it.media_id] && !props.loadingIds[it.media_id])
      .slice(0, 8)
      .map(it => it.media_id)
    if (missing.length) emit('requestLoad', missing)
    return
  }
  const targets = [
    props.items[activeIndex.value],
    props.items[activeIndex.value + 1],
    props.items[activeIndex.value - 1],
  ].filter((x): x is EpubMediaItem => Boolean(x))
  const missing = targets
    .filter(it => !props.blobUrls[it.media_id] && !props.loadingIds[it.media_id])
    .map(it => it.media_id)
  if (missing.length) emit('requestLoad', missing)
}

watch([activeIndex, galleryOpen, () => props.items.length], () => {
  requestVisibleMedia()
}, { immediate: true })

function handleWheel(e: WheelEvent) {
  if (galleryOpen.value) return
  e.preventDefault()
  const step = e.deltaY < 0 ? 0.2 : -0.2
  zoomBy(step)
}

function handlePointerDown(e: PointerEvent) {
  if (galleryOpen.value || scale.value <= 1) return
  if (e.button !== 0) return
  dragging.value = true
  dragStartX = e.clientX
  dragStartY = e.clientY
  originX = translateX.value
  originY = translateY.value
  ;(e.currentTarget as HTMLElement | null)?.setPointerCapture?.(e.pointerId)
}

function handlePointerMove(e: PointerEvent) {
  if (!dragging.value) return
  translateX.value = originX + (e.clientX - dragStartX)
  translateY.value = originY + (e.clientY - dragStartY)
}

function handlePointerUp() {
  dragging.value = false
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    emit('close')
    return
  }
  if (galleryOpen.value) return
  if (e.key === 'ArrowLeft') {
    e.preventDefault()
    selectIndex(activeIndex.value - 1)
  } else if (e.key === 'ArrowRight') {
    e.preventDefault()
    selectIndex(activeIndex.value + 1)
  } else if (e.key === '+' || e.key === '=') {
    e.preventDefault()
    zoomBy(0.25)
  } else if (e.key === '-') {
    e.preventDefault()
    zoomBy(-0.25)
  } else if (e.key === '0') {
    e.preventDefault()
    resetView()
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown, true)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown, true)
})
</script>

<template>
  <div
    class="media-lightbox-backdrop"
    role="dialog"
    aria-modal="true"
    aria-label="原书插图与地图查看器"
    @pointerdown.self="emit('close')"
  >
    <header class="media-lightbox-bar">
      <div class="media-lightbox-title-wrap">
        <span class="media-lightbox-count tabular">
          {{ galleryOpen ? `全书图录 · 共 ${items.length} 幅` : `${activeIndex + 1} / ${items.length}` }}
        </span>
        <span v-if="!galleryOpen && currentItem" class="media-lightbox-title">
          {{ mediaDisplayTitle(currentItem) }}
        </span>
        <span v-if="!galleryOpen && currentItem?.chapter_title" class="media-lightbox-chapter">
          · {{ currentItem.chapter_title }}
        </span>
      </div>

      <div class="media-lightbox-controls">
        <template v-if="!galleryOpen">
          <button type="button" class="media-bar-btn" title="缩小（-）" @click="zoomBy(-0.25)">
            <ZoomOut aria-hidden="true" />
          </button>
          <span class="media-zoom-label tabular">{{ Math.round(scale * 100) }}%</span>
          <button type="button" class="media-bar-btn" title="放大（+）" @click="zoomBy(0.25)">
            <ZoomIn aria-hidden="true" />
          </button>
          <button type="button" class="media-bar-btn" title="适应屏幕（0）" @click="resetView">
            <RotateCcw aria-hidden="true" />
          </button>
          <button
            v-if="currentItem"
            type="button"
            class="media-bar-btn is-text"
            title="跳转至该插图在正文中的位置（保留原阅读位可返回）"
            @click="emit('jumpToOffset', currentItem.anchor_offset); emit('close')"
          >
            <BookOpen aria-hidden="true" />定位正文
          </button>
        </template>

        <button
          v-if="items.length > 1"
          type="button"
          class="media-bar-btn is-text"
          :class="{ active: galleryOpen }"
          @click="galleryOpen = !galleryOpen"
        >
          <Grid aria-hidden="true" />{{ galleryOpen ? '返回大图' : '全书图录' }}
        </button>

        <button type="button" class="media-bar-btn" aria-label="关闭灯箱" title="关闭（Esc）" @click="emit('close')">
          <X aria-hidden="true" />
        </button>
      </div>
    </header>

    <div v-if="galleryOpen" class="media-gallery-grid">
      <button
        v-for="(item, idx) in items"
        :key="item.media_id"
        type="button"
        class="media-gallery-card"
        :class="{ active: idx === activeIndex }"
        @click="selectIndex(idx)"
      >
        <div class="media-gallery-thumb">
          <img
            v-if="blobUrls[item.media_id]"
            :src="blobUrls[item.media_id]"
            :alt="mediaDisplayTitle(item)"
            draggable="false"
          />
          <span v-else class="media-thumb-placeholder">
            <Loader2 aria-hidden="true" class="spin-icon" />
          </span>
        </div>
        <div class="media-gallery-meta">
          <span class="media-gallery-caption">{{ mediaDisplayTitle(item) }}</span>
          <span class="media-gallery-sub">{{ item.chapter_title || `第 ${item.ordinal} 幅` }}</span>
        </div>
      </button>
    </div>

    <div
      v-else
      class="media-lightbox-stage"
      :class="{ 'is-zoomed': scale > 1, 'is-dragging': dragging }"
      @wheel.prevent="handleWheel"
      @pointerdown="handlePointerDown"
      @pointermove="handlePointerMove"
      @pointerup="handlePointerUp"
      @pointercancel="handlePointerUp"
      @dblclick="toggleDoubleClickZoom"
    >
      <button
        v-if="items.length > 1"
        type="button"
        class="media-nav-btn is-prev"
        aria-label="上一幅插图"
        title="上一幅（←）"
        @pointerdown.stop
        @click.stop="selectIndex(activeIndex - 1)"
      >
        <ChevronLeft aria-hidden="true" />
      </button>

      <div v-if="currentUrl" class="media-stage-canvas">
        <img
          :src="currentUrl"
          :alt="currentItem ? mediaDisplayTitle(currentItem) : ''"
          class="media-stage-img"
          draggable="false"
          :style="{
            transform: `translate3d(${translateX}px, ${translateY}px, 0) scale(${scale})`,
          }"
        />
      </div>
      <div v-else class="media-stage-loading">
        <Loader2 aria-hidden="true" class="spin-icon" />
        <span>{{ currentLoading ? '正在安全解码原书插图…' : '等待加载插图…' }}</span>
      </div>

      <button
        v-if="items.length > 1"
        type="button"
        class="media-nav-btn is-next"
        aria-label="下一幅插图"
        title="下一幅（→）"
        @pointerdown.stop
        @click.stop="selectIndex(activeIndex + 1)"
      >
        <ChevronRight aria-hidden="true" />
      </button>
    </div>

    <footer v-if="!galleryOpen && currentItem" class="media-lightbox-foot">
      <span>滚轮或 +/- 无级缩放（50%–500%），放大后可拖拽细看地图与世系细节；双击复位</span>
      <span v-if="currentItem.width && currentItem.height" class="tabular">
        {{ currentItem.width }} × {{ currentItem.height }} px
      </span>
    </footer>
  </div>
</template>
