<script setup lang="ts">
import { BookMarked, Trash2 } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import {
  ANNOTATION_COLORS, ANNOTATION_STYLES, chapterAt, errorMessage,
  removeReadingAnnotation, saveReadingAnnotation,
  type AnnotationColor, type AnnotationStyle, type Catalog, type QuotedRange, type ReadingAnnotation, type TextRange,
} from '../library'
import DialogFrame from './DialogFrame.vue'
import MarkStyleIcon from './MarkStyleIcon.vue'
import MarkStylePicker from './MarkStylePicker.vue'

const props = defineProps<{
  documentId: string
  catalog: Catalog | null
  annotations: ReadingAnnotation[]
  selection: QuotedRange | null
  initialBody?: string
  loading: boolean
  loadError: string
}>()
const emit = defineEmits<{
  close: []
  reload: []
  changed: [annotations: ReadingAnnotation[]]
  jump: [annotation: QuotedRange]
}>()

const draft = ref<QuotedRange | null>(props.selection)
const body = ref('')
const draftColor = ref<AnnotationColor>('jade')
const draftStyle = ref<AnnotationStyle>('highlight')
const filter = ref('')
const colorFilter = ref<AnnotationColor | 'all'>('all')
const styleFilter = ref<AnnotationStyle | 'all'>('all')
const busy = ref(false)
const error = ref('')
const status = ref('')
const pendingRemoval = ref<ReadingAnnotation | null>(null)

function sameRange(first: TextRange, second: TextRange) {
  return first.start_offset === second.start_offset && first.end_offset === second.end_offset
}

const existing = computed(() => {
  const selected = draft.value
  return selected && props.annotations.find(item => sameRange(item, selected))
})
watch([draft, existing, () => props.initialBody], () => {
  const base = existing.value?.body ?? ''
  draftColor.value = existing.value?.color ?? 'jade'
  draftStyle.value = existing.value?.style ?? 'highlight'
  const prefill = props.initialBody?.trim() ?? ''
  if (prefill && draft.value && props.selection && sameRange(draft.value, props.selection)) {
    body.value = base && !base.includes(prefill) ? `${base}\n\n${prefill}` : (base || prefill)
  } else {
    body.value = base
  }
}, { immediate: true })

const filtered = computed(() => {
  const query = filter.value.trim().toLowerCase()
  return props.annotations.filter(item => {
    if (colorFilter.value !== 'all' && (item.color || 'jade') !== colorFilter.value) return false
    if (styleFilter.value !== 'all' && (item.style || 'highlight') !== styleFilter.value) return false
    return !query || item.body.toLowerCase().includes(query) || item.quote?.toLowerCase().includes(query)
  })
})

function edit(item: ReadingAnnotation) {
  if (item.quote === null) return
  error.value = ''
  status.value = ''
  draft.value = { start_offset: item.start_offset, end_offset: item.end_offset, quote: item.quote }
  draftColor.value = item.color || 'jade'
  draftStyle.value = item.style || 'highlight'
}

function jump(item: ReadingAnnotation) {
  if (item.quote !== null) emit('jump', { ...item, quote: item.quote })
}

function excerpt(quote: string) {
  const points = Array.from(quote)
  return points.length <= 96 ? quote : points.slice(0, 96).join('') + '…'
}

async function save() {
  if (!draft.value || busy.value || props.loading || props.loadError) return
  const text = body.value.trim()
  busy.value = true
  error.value = ''
  try {
    emit('changed', await saveReadingAnnotation(props.documentId, draft.value, text, draftColor.value, draftStyle.value))
    draft.value = null
    status.value = text ? '批注已保存。' : '标注已保存。'
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}

async function remove() {
  if (!pendingRemoval.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    emit('changed', await removeReadingAnnotation(props.documentId, pendingRemoval.value))
    pendingRemoval.value = null
    status.value = '批注和划线已移除。'
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <DialogFrame title="划线与批注" :busy wide @close="emit('close')">
    <div v-if="loadError" class="callout callout-danger" role="alert">
      <div class="callout-body">{{ loadError }}</div>
      <button class="btn btn-sm btn-secondary" type="button" @click="emit('reload')">重试</button>
    </div>
    <div v-if="error" class="callout callout-danger" role="alert">{{ error }}</div>
    <div v-if="status" class="callout callout-success" role="status">{{ status }}</div>
    <p v-if="loading" class="field-help" role="status">正在读取批注…</p>

    <form v-if="draft" class="form-grid" @submit.prevent="save">
      <blockquote class="source-blockquote" :data-ann-color="draftColor">{{ draft.quote }}</blockquote>
      <div class="field">
        <span class="field-label">划线与颜色</span>
        <MarkStylePicker
          :color="draftColor"
          :style-mode="draftStyle"
          :disabled="busy"
          @select-style="draftStyle = $event"
          @select-color="draftColor = $event"
        />
      </div>
      <div class="field">
        <label class="field-label" for="annotation-text">个人批注（可选）</label>
        <textarea
          id="annotation-text"
          v-model="body"
          class="textarea"
          rows="4"
          maxlength="4000"
          placeholder="记录您的文学随想或考据笔记；留空则仅保存原文高亮。"
          :disabled="busy || loading || !!loadError"
        />
      </div>
      <div class="dialog-actions">
        <button class="btn btn-ghost" type="button" :disabled="busy" @click="draft = null; error = ''">取消</button>
        <button class="btn btn-primary" type="submit" :disabled="busy || loading || !!loadError">
          {{ busy ? '正在保存…' : '保存批注与高亮' }}
        </button>
      </div>
    </form>

    <div v-else-if="pendingRemoval" class="callout callout-warn">
      <div class="callout-body">确定要移除所选批注及其原文高亮？此操作不影响作品原文。</div>
      <div class="callout-actions">
        <button class="btn btn-sm btn-ghost" type="button" :disabled="busy" @click="pendingRemoval = null; error = ''">取消</button>
        <button class="btn btn-sm btn-danger" type="button" :disabled="busy" @click="remove">确认移除</button>
      </div>
    </div>

    <template v-else-if="!loading && !loadError">
      <p v-if="!annotations.length" class="rail-empty">
        在「原文精读」中划选一段正文即可一键点色高亮或写批注，单击正文划线处也可就地编辑。
      </p>
      <template v-else>
        <div style="display: flex; flex-direction: column; gap: 8px;">
          <input
            v-model="filter"
            class="input"
            style="width: 100%; height: 34px;"
            type="search"
            placeholder="搜索划线原文或批注…"
            aria-label="搜索划线原文或批注"
            :disabled="busy"
          />
          <div class="ann-filter-strip" role="group" aria-label="按样式筛选">
            <button
              type="button"
              class="ann-filter-pill"
              :class="{ active: styleFilter === 'all' && colorFilter === 'all' }"
              @click="styleFilter = 'all'; colorFilter = 'all'"
            >
              全部 ({{ annotations.length }})
            </button>
            <button
              v-for="st in ANNOTATION_STYLES"
              :key="st.value"
              type="button"
              class="ann-filter-pill is-style-pill"
              :class="{ active: styleFilter === st.value }"
              :title="`筛选${st.label}`"
              :aria-label="`筛选${st.label}`"
              @click="styleFilter = styleFilter === st.value ? 'all' : st.value"
            >
              <MarkStyleIcon :style-mode="st.value" />
              <span>{{ st.label }}</span>
            </button>
          </div>
          <div class="ann-filter-strip" role="group" aria-label="按颜色筛选">
            <button
              v-for="opt in ANNOTATION_COLORS"
              :key="opt.value"
              type="button"
              class="ann-filter-pill is-dot-only"
              :class="{ active: colorFilter === opt.value }"
              :title="`筛选${opt.label}`"
              :aria-label="`筛选${opt.label}`"
              @click="colorFilter = colorFilter === opt.value ? 'all' : opt.value"
            >
              <span class="ann-color-dot" :data-ann-color="opt.value" />
            </button>
          </div>
        </div>

        <p v-if="!filtered.length" class="rail-empty">没有匹配的划线或批注。</p>
        <div v-else style="display: flex; flex-direction: column; gap: 8px; max-height: 380px; overflow-y: auto;">
          <div v-for="item in filtered" :key="`${item.start_offset}-${item.end_offset}`" class="point-card">
            <p v-if="item.body" class="point-interpretation" style="white-space: pre-wrap;">{{ item.body }}</p>
            <p class="field-help serif" style="line-height: 1.8;">
              <template v-if="item.quote === null">原文暂无法校验</template>
              <mark
                v-else
                class="annotation-highlight"
                :data-ann-color="item.color || 'jade'"
                :data-ann-style="item.style || 'highlight'"
              >「{{ excerpt(item.quote) }}」</mark>
            </p>
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
              <div style="display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1;">
                <span
                  class="ann-style-badge"
                  :data-ann-color="item.color || 'jade'"
                  :title="ANNOTATION_STYLES.find(s => s.value === (item.style || 'highlight'))?.label"
                >
                  <MarkStyleIcon :style-mode="item.style || 'highlight'" />
                </span>
                <span
                  class="badge badge-neutral"
                  style="min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;"
                >{{ chapterAt(catalog, item.start_offset)?.title || '正文' }}</span>
              </div>
              <div style="display: inline-flex; align-items: center; gap: 4px; flex-shrink: 0; white-space: nowrap;">
                <button v-if="item.quote !== null" class="btn btn-sm btn-soft" type="button" :disabled="busy" @click="jump(item)">
                  <BookMarked aria-hidden="true" />跳转
                </button>
                <button v-if="item.quote !== null" class="btn btn-sm btn-ghost" type="button" :disabled="busy" @click="edit(item)">编辑</button>
                <button class="btn btn-sm btn-ghost" type="button" aria-label="删除" :disabled="busy" @click="pendingRemoval = item; status = ''">
                  <Trash2 aria-hidden="true" />
                </button>
              </div>
            </div>
          </div>
        </div>
      </template>
    </template>
  </DialogFrame>
</template>
