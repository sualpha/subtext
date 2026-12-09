<script setup lang="ts">
import { Check, Highlighter, MessageSquarePlus, Trash2, X } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ANNOTATION_COLORS, errorMessage, removeReadingAnnotation, saveReadingAnnotation,
  type AnnotationColor, type QuotedRange, type ReadingAnnotation,
} from '../library'
import type { PopoverAnchorBox } from './ReaderLookupPopover.vue'

const props = defineProps<{
  documentId: string
  selection: QuotedRange
  existing: ReadingAnnotation | null
  anchor: PopoverAnchorBox
  chapterTitle?: string
  initialColor?: AnnotationColor
}>()

const emit = defineEmits<{
  close: []
  changed: [annotations: ReadingAnnotation[]]
  attachToResearch: [payload: { selection: QuotedRange; prompt: string }]
}>()

const popoverEl = ref<HTMLElement | null>(null)
const textareaEl = ref<HTMLTextAreaElement | null>(null)
const draftColor = ref<AnnotationColor>(props.existing?.color ?? props.initialColor ?? 'jade')
const draftBody = ref(props.existing?.body ?? '')
const busy = ref(false)
const confirmDelete = ref(false)
const error = ref('')

watch(
  () => [props.selection.start_offset, props.selection.end_offset, props.existing?.color, props.existing?.body],
  () => {
    draftColor.value = props.existing?.color ?? props.initialColor ?? 'jade'
    draftBody.value = props.existing?.body ?? ''
    confirmDelete.value = false
    error.value = ''
  },
)

const popoverStyle = computed(() => {
  const { anchor } = props
  const width = Math.min(392, Math.max(280, anchor.containerWidth - 24))
  const centerX = (anchor.left + anchor.right) / 2
  const left = Math.max(12, Math.min(centerX - width / 2, anchor.containerWidth - width - 12))
  const preferAbove = anchor.top >= 240
  if (preferAbove) {
    const bottom = Math.max(12, anchor.containerHeight - anchor.top + 10)
    return {
      width: `${width}px`,
      left: `${Math.round(left)}px`,
      bottom: `${Math.round(bottom)}px`,
    }
  }
  const top = Math.min(Math.max(12, anchor.bottom + 10), Math.max(12, anchor.containerHeight - 210))
  return {
    width: `${width}px`,
    left: `${Math.round(left)}px`,
    top: `${Math.round(top)}px`,
  }
})

const shortQuote = computed(() => {
  const pts = Array.from(props.selection.quote)
  return pts.length <= 72 ? props.selection.quote : `${pts.slice(0, 72).join('')}…`
})

async function pickColor(color: AnnotationColor) {
  draftColor.value = color
  error.value = ''
  if (!props.existing || busy.value) return
  busy.value = true
  try {
    const updated = await saveReadingAnnotation(
      props.documentId,
      props.selection,
      draftBody.value.trim(),
      color,
    )
    emit('changed', updated)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}

async function saveAndClose() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const updated = await saveReadingAnnotation(
      props.documentId,
      props.selection,
      draftBody.value.trim(),
      draftColor.value,
    )
    emit('changed', updated)
    emit('close')
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}

async function removeCurrent() {
  if (!props.existing || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const updated = await removeReadingAnnotation(props.documentId, props.selection)
    emit('changed', updated)
    emit('close')
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}

function sendToResearch() {
  emit('attachToResearch', {
    selection: props.selection,
    prompt: draftBody.value.trim(),
  })
}

function handleTextareaKeydown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
    e.preventDefault()
    void saveAndClose()
  }
}

function handleOutsidePointerDown(e: PointerEvent) {
  if (busy.value) return
  const el = popoverEl.value
  if (el && !el.contains(e.target as Node)) {
    emit('close')
  }
}

onMounted(() => {
  window.setTimeout(() => {
    document.addEventListener('pointerdown', handleOutsidePointerDown)
  }, 0)
  void nextTick(() => {
    textareaEl.value?.focus({ preventScroll: true })
  })
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', handleOutsidePointerDown)
})
</script>

<template>
  <aside
    ref="popoverEl"
    class="lookup-popover ann-inline-popover"
    :style="popoverStyle"
    role="dialog"
    aria-label="行内高亮与个人批注"
    data-non-corpus="true"
  >
    <header class="lookup-popover-head">
      <div class="lookup-title-wrap">
        <div class="lookup-title-row">
          <Highlighter aria-hidden="true" style="width: 14px; height: 14px; color: var(--accent);" />
          <span class="lookup-ref-label">{{ existing ? '编辑高亮与批注' : '添加高亮与批注' }}</span>
          <span v-if="chapterTitle" class="badge badge-neutral" style="font-size: 10.5px;">{{ chapterTitle }}</span>
        </div>
      </div>
      <button type="button" class="btn btn-icon-sm btn-ghost" aria-label="关闭批注气泡" :disabled="busy" @click="emit('close')">
        <X aria-hidden="true" />
      </button>
    </header>

    <div class="lookup-popover-body" style="gap: 8px;">
      <div class="ann-color-picker-row" role="radiogroup" aria-label="选择语义高亮颜色">
        <button
          v-for="opt in ANNOTATION_COLORS"
          :key="opt.value"
          type="button"
          role="radio"
          class="ann-color-chip"
          :class="{ active: draftColor === opt.value }"
          :data-ann-color="opt.value"
          :aria-checked="draftColor === opt.value"
          :title="opt.label"
          :disabled="busy"
          @click="pickColor(opt.value)"
        >
          <span class="ann-color-dot" :data-ann-color="opt.value" />
          <span>{{ opt.shortLabel }}</span>
        </button>
      </div>

      <p class="ann-quote-preview" :data-ann-color="draftColor">「{{ shortQuote }}」</p>

      <textarea
        ref="textareaEl"
        v-model="draftBody"
        class="textarea ann-inline-textarea"
        rows="3"
        maxlength="4000"
        placeholder="记录人物伏笔、核心论点或考据存疑；留空则仅保存语义色高亮（Cmd/Ctrl + Enter 保存）"
        :disabled="busy"
        @keydown="handleTextareaKeydown"
      />

      <p v-if="error" class="lookup-warn-text" role="alert">{{ error }}</p>
    </div>

    <footer class="lookup-popover-foot">
      <div class="lookup-foot-btns">
        <button
          type="button"
          class="btn btn-xs btn-ghost"
          title="将原句与您的批注带入右侧 AI 研究侧栏"
          :disabled="busy"
          @click="sendToResearch"
        >
          <MessageSquarePlus aria-hidden="true" />带入研究
        </button>
        <template v-if="existing">
          <button
            v-if="!confirmDelete"
            type="button"
            class="btn btn-xs btn-ghost"
            style="color: var(--danger-ink);"
            :disabled="busy"
            @click="confirmDelete = true"
          >
            <Trash2 aria-hidden="true" />移除
          </button>
          <button
            v-else
            type="button"
            class="btn btn-xs btn-danger"
            :disabled="busy"
            @click="removeCurrent"
          >
            确认移除
          </button>
        </template>
      </div>
      <button type="button" class="btn btn-xs btn-primary" :disabled="busy" @click="saveAndClose">
        <Check aria-hidden="true" />{{ busy ? '保存中…' : (draftBody.trim() ? '保存批注' : '保存高亮') }}
      </button>
    </footer>
  </aside>
</template>
