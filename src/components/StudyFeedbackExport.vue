<script setup lang="ts">
import { ArrowLeft, Download } from '@lucide/vue'
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { errorMessage } from '../library'
import {
  exportStudyFeedback, previewStudyFeedbackExport, type FeedbackExportPreview, type FeedbackExportTarget,
} from '../passage'

const props = defineProps<{ documentId: string; studyId: string; pointIndex: number; savedNote: string }>()
const emit = defineEmits<{ back: [] }>()
const busy = defineModel<boolean>('busy', { required: true })
const heading = ref<HTMLElement | null>(null)
const includeNote = ref(false)
const note = ref(props.savedNote)
const includedNote = computed(() => (includeNote.value ? note.value : null))
const preview = shallowRef<{ target: FeedbackExportTarget; file: FeedbackExportPreview } | null>(null)
const loading = ref(true)
const refresh = ref(0)
const previewError = ref('')
const exportError = ref('')
const status = ref('')

watch([includedNote, refresh], ([description], previous, onCleanup) => {
  preview.value = null
  previewError.value = ''
  loading.value = true
  if (description !== previous?.[0]) {
    exportError.value = ''
    status.value = ''
  }
  const target = {
    document_id: props.documentId,
    study_id: props.studyId,
    point_index: props.pointIndex,
    note: description,
  }
  let current = true
  const timer = window.setTimeout(async () => {
    try {
      const file = await previewStudyFeedbackExport(target)
      if (current) preview.value = { target, file }
    } catch (cause) {
      if (current) previewError.value = errorMessage(cause)
    } finally {
      if (current) loading.value = false
    }
  }, description === null ? 0 : 180)
  onCleanup(() => {
    current = false
    window.clearTimeout(timer)
  })
}, { immediate: true, flush: 'sync' })

async function save() {
  const rendered = preview.value
  if (!rendered || busy.value) return
  busy.value = true
  exportError.value = ''
  status.value = ''
  try {
    const saved = await exportStudyFeedback(rendered.target, rendered.file.preview_id)
    if (saved) status.value = `已导出至 ${saved.filename}`
  } catch (cause) {
    exportError.value = errorMessage(cause)
    refresh.value += 1
  } finally {
    busy.value = false
  }
}

onMounted(() => heading.value?.focus())
</script>

<template>
  <section class="form-grid" aria-labelledby="feedback-export-heading">
    <div>
      <button class="btn btn-sm btn-ghost" type="button" :disabled="busy" @click="emit('back')">
        <ArrowLeft aria-hidden="true" />返回证据详情
      </button>
    </div>

    <h3 id="feedback-export-heading" ref="heading" tabindex="-1" style="font-size: 16px; font-weight: 650;">
      反馈脱敏导出预览
    </h3>
    <p class="field-help">默认仅导出定位所需的标识、快照与引文哈希及反馈类别，不包含私人问题、笔记与原文正文。</p>

    <label style="display: inline-flex; align-items: center; gap: 7px; font-size: 13px; cursor: pointer;">
      <input v-model="includeNote" type="checkbox" class="toggle-input" style="margin: 0;" :disabled="busy" />
      在本次导出的 Markdown 中包含个人说明
    </label>

    <div v-if="includeNote" class="field">
      <label class="field-label" for="feedback-export-note">本次导出的说明（编辑不影响本机原记录）</label>
      <textarea id="feedback-export-note" v-model="note" class="textarea" :disabled="busy" rows="3" maxlength="1000" />
    </div>

    <p v-if="loading" class="field-help" role="status">正在生成脱敏预览…</p>
    <div v-else-if="previewError" class="callout callout-danger" role="alert">
      <div class="callout-body">{{ previewError }}</div>
      <button class="btn btn-sm btn-secondary" type="button" @click="refresh += 1">重试</button>
    </div>
    <pre v-else-if="preview" class="code-preview" tabindex="0" aria-label="Markdown 文件内容">{{ preview.file.markdown }}</pre>

    <div v-if="exportError" class="callout callout-danger" role="alert">{{ exportError }}</div>
    <div v-if="status" class="callout callout-success" role="status">{{ status }}</div>

    <div class="dialog-actions">
      <button class="btn btn-primary" type="button" :disabled="busy || !preview" @click="save">
        <Download aria-hidden="true" />{{ busy ? '正在保存…' : '保存 Markdown' }}
      </button>
    </div>
  </section>
</template>
