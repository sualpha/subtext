<script setup lang="ts">
import { ArrowLeft, BookMarked, Download, Flag } from '@lucide/vue'
import { nextTick, onMounted, ref } from 'vue'
import { errorMessage } from '../library'
import {
  feedbackCategories, getStudyEvidence, saveStudyFeedback,
  type FeedbackInput, type PassagePoint, type StudyEvidence,
} from '../passage'
import StudyFeedbackExport from './StudyFeedbackExport.vue'

const props = defineProps<{ documentId: string; studyId: string; pointIndex: number }>()
const emit = defineEmits<{ back: []; cite: [point: PassagePoint] }>()
const busy = defineModel<boolean>('busy', { required: true })
const heading = ref<HTMLElement | null>(null)
const evidence = ref<StudyEvidence | null>(null)
const loading = ref(true)
const loadError = ref('')
const editing = ref(false)
const category = ref<FeedbackInput['category']>('uncertain')
const note = ref('')
const saveError = ref('')
const status = ref('')
const showingExport = ref(false)
const exportButton = ref<HTMLButtonElement | null>(null)

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    evidence.value = await getStudyEvidence(props.documentId, props.studyId, props.pointIndex)
  } catch (cause) {
    loadError.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}

function jump() {
  const point = evidence.value?.point
  if (point && point.quote !== null) emit('cite', { ...point, quote: point.quote })
}

function edit() {
  category.value = evidence.value?.feedback?.category ?? 'uncertain'
  note.value = evidence.value?.feedback?.note ?? ''
  status.value = ''
  saveError.value = ''
  editing.value = true
}

async function save() {
  const detail = evidence.value
  if (!detail || busy.value) return
  busy.value = true
  saveError.value = ''
  try {
    const saved = await saveStudyFeedback(props.documentId, props.studyId, props.pointIndex, {
      category: category.value,
      note: note.value,
    })
    evidence.value = { ...detail, feedback: saved }
    editing.value = false
    status.value = '反馈已保存在本机。'
  } catch (cause) {
    saveError.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}

async function backFromExport() {
  showingExport.value = false
  await nextTick()
  exportButton.value?.focus()
}

onMounted(() => {
  heading.value?.focus()
  void load()
})
</script>

<template>
  <StudyFeedbackExport
    v-if="showingExport && evidence?.feedback"
    v-model:busy="busy"
    :document-id="documentId"
    :study-id="studyId"
    :point-index="pointIndex"
    :saved-note="evidence.feedback.note"
    @back="backFromExport"
  />
  <section v-else class="form-grid" aria-labelledby="study-evidence-heading">
    <div style="display: flex; align-items: center; gap: 8px;">
      <button class="btn btn-sm btn-ghost" type="button" :disabled="busy" @click="emit('back')">
        <ArrowLeft aria-hidden="true" />返回收藏详情
      </button>
    </div>

    <h3 id="study-evidence-heading" ref="heading" tabindex="-1" style="font-size: 16px; font-weight: 650;">证据详情与本地反馈</h3>
    <p v-if="loading" class="field-help" role="status">正在读取原文证据…</p>
    <div v-else-if="loadError" class="callout callout-danger" role="alert">
      <div class="callout-body">{{ loadError }}</div>
      <button class="btn btn-sm btn-secondary" type="button" @click="load">重试</button>
    </div>

    <template v-else-if="evidence">
      <p class="point-interpretation">{{ evidence.point.interpretation }}</p>
      <dl class="meta-grid">
        <dt>来源</dt><dd>原著正文</dd>
        <dt>作用</dt><dd>收藏时用于支持此条解读</dd>
        <dt>版本文件</dt><dd class="mono">{{ evidence.filename ?? '原版本文件暂不可用' }}</dd>
        <dt>快照 ID</dt><dd class="mono">{{ evidence.document_id }}</dd>
        <dt>章回（起点）</dt><dd>{{ evidence.chapter ?? '暂无可定位的目录项' }}</dd>
        <dt>原文范围</dt><dd class="mono">[{{ evidence.point.start_offset }}, {{ evidence.point.end_offset }}) · Unicode 码点</dd>
      </dl>

      <template v-if="evidence.point.quote !== null">
        <blockquote class="source-blockquote" aria-label="引文与上下文">
          <span>{{ evidence.before }}</span><mark>{{ evidence.point.quote }}</mark><span>{{ evidence.after }}</span>
        </blockquote>
        <div>
          <button class="btn btn-sm btn-soft" type="button" :disabled="busy" @click="jump">
            <BookMarked aria-hidden="true" />跳到原文定位
          </button>
        </div>
      </template>
      <div v-else class="callout callout-danger" role="status">引文暂无法在原快照中校验。</div>

      <section style="padding-top: 14px; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 10px;" aria-label="本地反馈">
        <h4 style="font-size: 14px; font-weight: 600;">本地反馈（仅保存于本机）</h4>
        <div v-if="status" class="callout callout-success" role="status">{{ status }}</div>

        <form v-if="editing" class="form-grid" @submit.prevent="save">
          <div class="field">
            <span class="field-label">反馈类别</span>
            <div class="pill-group">
              <label v-for="option in feedbackCategories" :key="option.value" class="pill-option">
                <input v-model="category" type="radio" name="feedback-category" :value="option.value" :disabled="busy" />
                {{ option.label }}
              </label>
            </div>
          </div>
          <div class="field">
            <label class="field-label" for="study-feedback-note">补充说明（可选）</label>
            <textarea id="study-feedback-note" v-model="note" class="textarea" rows="3" maxlength="1000" :disabled="busy" />
          </div>
          <div v-if="saveError" class="callout callout-danger" role="alert">{{ saveError }}</div>
          <div class="dialog-actions">
            <button class="btn btn-sm btn-ghost" type="button" :disabled="busy" @click="editing = false">取消</button>
            <button class="btn btn-sm btn-primary" type="submit" :disabled="busy">{{ busy ? '保存中…' : '保存反馈' }}</button>
          </div>
        </form>

        <template v-else>
          <div v-if="evidence.feedback" class="point-card">
            <span class="badge badge-warn" style="align-self: flex-start;">
              {{ feedbackCategories.find(item => item.value === evidence?.feedback?.category)?.label }}
            </span>
            <p v-if="evidence.feedback.note" style="white-space: pre-wrap; font-size: 13.5px;">{{ evidence.feedback.note }}</p>
          </div>
          <div style="display: flex; flex-wrap: wrap; gap: 8px;">
            <button class="btn btn-sm btn-secondary" type="button" @click="edit">
              <Flag aria-hidden="true" />{{ evidence.feedback ? '编辑本地反馈' : '标记存疑或记录错误' }}
            </button>
            <button v-if="evidence.feedback" ref="exportButton" class="btn btn-sm btn-soft" type="button" @click="showingExport = true">
              <Download aria-hidden="true" />脱敏预览与导出反馈
            </button>
          </div>
        </template>
      </section>
    </template>
  </section>
</template>
