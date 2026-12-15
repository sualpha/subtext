<script setup lang="ts">
import { FileCheck2, FolderOpen } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import {
  confirmDocumentImport, discardDocumentImport, documentFormatName, errorMessage,
  formatBytes, previewDocumentImport,
  type DocumentImportPreview, type DocumentImportResult,
} from '../library'
import DialogFrame from './DialogFrame.vue'
import { isTauriDesktop, previewUploadedDocument } from '../utils/transport'

const desktop = isTauriDesktop()

const emit = defineEmits<{ close: []; imported: [result: DocumentImportResult] }>()
const preview = shallowRef<DocumentImportPreview | null>(null)
const choosing = ref(false)
const confirming = ref(false)
const busy = computed(() => choosing.value || confirming.value)
const error = ref('')
const title = ref<HTMLElement | null>(null)
const number = new Intl.NumberFormat('zh-CN')
let disposed = false

async function choose(file?: File) {
  if (busy.value) return
  choosing.value = true
  error.value = ''
  try {
    const selected = file ? await previewUploadedDocument<DocumentImportPreview>(file) : await previewDocumentImport()
    if (disposed) {
      if (selected) void discardDocumentImport(selected.preview_id).catch(() => {})
      return
    }
    if (selected) {
      preview.value = selected
      await nextTick()
      title.value?.focus()
    } else if (!preview.value) {
      emit('close')
    }
  } catch (cause) {
    if (preview.value) void discardDocumentImport(preview.value.preview_id).catch(() => {})
    preview.value = null
    error.value = errorMessage(cause)
  } finally {
    choosing.value = false
  }
}

async function confirm() {
  const selected = preview.value
  if (!selected || busy.value) return
  confirming.value = true
  error.value = ''
  try {
    const imported = await confirmDocumentImport(selected.preview_id)
    preview.value = null
    emit('imported', imported)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    confirming.value = false
  }
}

function chooseUpload(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  if (file) void choose(file)
  input.value = ''
}

onMounted(() => { if (desktop) void choose() })
onBeforeUnmount(() => {
  disposed = true
  if (preview.value) void discardDocumentImport(preview.value.preview_id).catch(() => {})
})
</script>

<template>
  <DialogFrame title="导入本地文档预览" :busy wide @close="emit('close')">
    <label v-if="!desktop" class="field">
      <span class="field-label">选择 TXT、EPUB 或 Markdown 文件（最多 256 MiB）</span>
      <input type="file" class="input" accept=".txt,.epub,.md,.markdown" :disabled="busy" @change="chooseUpload" />
    </label>
    <p v-if="choosing" class="field-help" role="status">{{ desktop ? '正在打开文件选择框并检查编码与目录…' : '正在上传并检查编码与目录…' }}</p>
    <div v-if="error" class="callout callout-danger" role="alert">{{ error }}</div>

    <template v-if="preview">
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px;">
        <h3 ref="title" tabindex="-1" class="serif" style="font-size: 20px; font-weight: 700;">{{ preview.title }}</h3>
        <span class="badge badge-accent">{{ documentFormatName(preview.format) }}</span>
      </div>

      <dl class="meta-grid">
        <dt>本地文件</dt><dd class="mono">{{ preview.filename }}</dd>
        <dt>文本编码</dt>
        <dd>{{ preview.format === 'epub' ? 'EPUB 正文已安全提取为纯文本' : preview.encoding + (preview.has_utf8_bom ? '（含 BOM）' : '') }}</dd>
        <dt>文件大小</dt><dd class="tabular">{{ formatBytes(preview.size_bytes) }}</dd>
        <dt>正文长度</dt><dd class="tabular">{{ number.format(preview.char_count) }} 个 Unicode 字符</dd>
      </dl>

      <div v-if="preview.disposition === 'duplicate'" class="callout callout-info">
        此文件内容已在本地书库中，确认后将直接打开原有快照
        <span v-if="preview.existing" class="mono">（{{ preview.existing.document_id.slice(0, 8) }}）</span>。
      </div>
      <div v-else-if="preview.disposition === 'same_filename'" class="callout callout-warn">
        书库已有同名文件，但本次内容不同；确认后将创建独立的不可变快照，不影响旧版引用。
      </div>

      <div class="field">
        <span class="field-label">正文开头预览</span>
        <pre class="source-blockquote" tabindex="0" aria-label="正文预览">{{ preview.text }}</pre>
        <span v-if="preview.char_count > Array.from(preview.text).length" class="field-help">
          仅展示前 {{ number.format(Array.from(preview.text).length) }} 个字符供编码核对。
        </span>
      </div>

      <div class="field">
        <span class="field-label">目录结构预览</span>
        <!-- EPUB 预览展示原书目录标题和顺序。 -->
        <template v-if="(preview.catalog.navigation ?? preview.catalog.chapters).length">
          <div style="display: flex; flex-wrap: wrap; gap: 6px; padding: 10px; border-radius: var(--radius-sm); background: var(--bg-rail);">
            <span v-for="(chapter, index) in preview.catalog.navigation ?? preview.catalog.chapters" :key="index" class="badge badge-neutral">
              {{ chapter.title }}
            </span>
          </div>
          <span v-if="preview.catalog.truncated" class="field-help">仅预览前 {{ (preview.catalog.navigation ?? preview.catalog.chapters).length }} 项目录。</span>
        </template>
        <p v-else class="field-help">未识别到明确章回或标题，确认后可按连续正文阅读与精确搜索。</p>
      </div>
    </template>

    <div v-if="preview || error" class="dialog-actions">
      <button class="btn btn-secondary" v-if="desktop" type="button" :disabled="busy" @click="choose()">
        <FolderOpen aria-hidden="true" />重新选择文件
      </button>
      <button v-if="preview" class="btn btn-primary" type="button" :disabled="busy" @click="confirm">
        <FileCheck2 aria-hidden="true" />
        {{ confirming ? '正在创建快照…' : preview.disposition === 'duplicate' ? '打开已有快照' : '确认导入书库' }}
      </button>
    </div>
  </DialogFrame>
</template>
