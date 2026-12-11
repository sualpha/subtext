<script setup lang="ts">
import { BookmarkPlus, Loader2, Settings, Sparkles, Square } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { errorMessage } from '../library'
import {
  cancelPassage, passageStatus, previewPassage, savePassageStudy, startPassage,
  type PassagePoint, type PassagePreview, type PassageStatus, type PassageTarget, type StudyReceipt,
} from '../passage'
import { isCompanionConnectionError, isTauriDesktop } from '../utils/transport'
import DialogFrame from './DialogFrame.vue'
import PassagePoints from './PassagePoints.vue'

const props = defineProps<{ target: PassageTarget; initialQuestion?: string; resumeTaskId?: string }>()
const emit = defineEmits<{
  close: []
  configure: []
  cite: [point: PassagePoint, documentId: string]
  studies: [studyId: string]
}>()

const rechecking = computed(() => 'recheckStudyId' in props.target)
const preview = ref<PassagePreview | null>(null)
const question = ref(props.initialQuestion ?? '')
const resumeTaskId = ref(props.resumeTaskId)
const loading = ref(true)
const working = ref(false)
const cancelling = ref(false)
const error = ref('')
const status = ref<PassageStatus | null>(null)
const job = ref<number>()
const finishedJob = ref<number>()
const saving = ref(false)
const saved = ref<StudyReceipt | null>(null)
const saveError = ref('')
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false

async function loadPreview() {
  loading.value = true
  error.value = ''
  preview.value = null
  clearResult()
  try {
    preview.value = await previewPassage(props.target)
    if (rechecking.value) question.value = preview.value.question ?? ''
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    loading.value = false
  }
}

onMounted(loadPreview)

function stopWatching() {
  if (timer !== undefined) clearTimeout(timer)
  timer = undefined
}

onBeforeUnmount(() => {
  disposed = true
  stopWatching()
  if (job.value !== undefined) void cancelPassage(job.value).catch(() => {})
})

async function watchJob(id: number) {
  try {
    if (!isTauriDesktop() && document.hidden) {
      timer = setTimeout(() => { void watchJob(id) }, 1200)
      return
    }
    const update = await passageStatus(id)
    if (disposed) return
    status.value = update
    if (update.state === 'running' || update.state === 'cancelling') {
      timer = setTimeout(() => { void watchJob(id) }, 400)
      return
    }
    if (update.state === 'finished') finishedJob.value = id
  } catch (failure) {
    if (disposed) return
    if (isCompanionConnectionError(failure)) {
      timer = setTimeout(() => { void watchJob(id) }, 1600)
      return
    }
    error.value = errorMessage(failure)
    await cancelPassage(id).catch(() => {})
  }
  job.value = undefined
  working.value = false
  cancelling.value = false
  if (rechecking.value && finishedJob.value === id) await saveStudy()
}

function clearResult() {
  finishedJob.value = undefined
  status.value = null
  saved.value = null
  saveError.value = ''
}

async function submit() {
  if (!preview.value || !question.value.trim() || working.value || saving.value) return
  working.value = true
  error.value = ''
  clearResult()
  try {
    const id = await startPassage(preview.value, question.value.trim(), resumeTaskId.value)
    if (disposed) {
      await cancelPassage(id).catch(() => {})
      return
    }
    job.value = id
    resumeTaskId.value = undefined
    await watchJob(id)
  } catch (failure) {
    if (!disposed) {
      error.value = errorMessage(failure)
      working.value = false
    }
  }
}

async function saveStudy() {
  if (finishedJob.value === undefined || saving.value || saved.value) return
  saving.value = true
  saveError.value = ''
  try {
    saved.value = await savePassageStudy(finishedJob.value)
  } catch (failure) {
    saveError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

async function cancel() {
  if (job.value === undefined || cancelling.value) return
  cancelling.value = true
  try {
    await cancelPassage(job.value)
  } catch (failure) {
    error.value = errorMessage(failure)
    cancelling.value = false
  }
}
</script>

<template>
  <DialogFrame :title="rechecking ? '重新核查收藏解读' : '精细片段解读'" :busy="saving" wide @close="emit('close')">
    <p v-if="loading" class="field-help" role="status">正在读取原文快照与引擎配置…</p>
    <div v-if="error" class="callout callout-danger" role="alert">{{ error }}</div>
    <div v-if="!loading && !preview" class="dialog-actions">
      <button class="btn btn-secondary" type="button" @click="emit('configure')">
        <Settings aria-hidden="true" />打开 AI 引擎设置
      </button>
      <button class="btn btn-ghost" type="button" @click="loadPreview">重试</button>
    </div>

    <form v-if="preview" class="form-grid" @submit.prevent="submit">
      <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;">
        <strong class="serif" style="font-size: 15px;">{{ preview.document_title }}</strong>
        <span class="badge badge-neutral">
          {{ preview.provider === 'codex' ? 'Codex' : preview.provider === 'openai_compat' ? 'OpenAI 兼容/本地' : 'WorkBuddy' }} · {{ preview.model || '引擎默认模型' }}
          <template v-if="preview.effort"> · {{ preview.effort }}</template>
        </span>
      </div>

      <p v-if="rechecking" class="field-help mono">
        原收藏范围 · [{{ preview.start_offset }}, {{ preview.end_offset }})（Unicode 码点）
      </p>
      <p v-if="preview.compat_base_url" class="field-help">模型端点 {{ preview.compat_base_url }}</p>

      <blockquote class="source-blockquote">{{ preview.text }}</blockquote>

      <div class="field">
        <label class="field-label" for="passage-question">{{ rechecking ? '原问题' : '想理解什么' }}</label>
        <textarea
          id="passage-question"
          v-model="question"
          class="textarea"
          rows="3"
          maxlength="300"
          :disabled="working || saving"
          :readonly="rechecking"
          placeholder="例如：这段细节描写如何写出人物内心的犹豫与克制？"
          @input="clearResult"
        />
      </div>

      <p class="field-help">
        {{ rechecking
          ? '确认后将发送上方原范围文本与原问题。最多发起两次调用（生成与独立复核），完成后保存为关联的独立版本。'
          : `确认后仅发送${preview.selection_only ? '所选正文' : '上方片段'}与问题，最多调用两次（生成与独立证据复核）。` }}
      </p>

      <div class="dialog-actions">
        <button
          v-if="working"
          class="btn btn-danger"
          type="button"
          :disabled="job === undefined || cancelling"
          @click="cancel"
        >
          <Square aria-hidden="true" />{{ cancelling ? '正在取消…' : rechecking ? '取消核查' : '取消解读' }}
        </button>
        <button
          v-else-if="!rechecking || finishedJob === undefined"
          class="btn btn-primary"
          type="submit"
          :disabled="!question.trim() || saving"
        >
          <Sparkles aria-hidden="true" />{{ rechecking ? '同意发送并重新核查' : '同意发送并解读' }}
        </button>
      </div>

      <div v-if="working" class="callout callout-info" role="status">
        <Loader2 class="spin" aria-hidden="true" />
        <div class="callout-body">{{ rechecking ? '正在按原范围重新生成与独立复核…' : '正在生成候选观点并独立复核原文支持…' }}</div>
      </div>

      <div v-if="status?.state === 'failed'" class="callout callout-danger" role="alert">
        <div class="callout-body">{{ status.error }}</div>
        <button v-if="rechecking" class="btn btn-sm btn-secondary" type="button" @click="loadPreview">重新预览</button>
      </div>

      <div v-if="status?.state === 'cancelled'" class="callout callout-warn" role="status">
        {{ rechecking ? '核查已取消。' : '片段解读已取消。' }}
      </div>

      <section v-if="status?.state === 'finished'" style="padding-top: 14px; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 12px;" aria-label="解读结果">
        <h3 style="font-size: 14.5px; font-weight: 650;">{{ rechecking ? '本次核查结果' : '通过独立复核的片段解读' }}</h3>
        <div v-if="!status.result.points.length" class="callout callout-warn">
          {{ rechecking ? '本次核查暂未找到有充分原文支持的观点。' : '这段原文暂不足以支持可发布的解读观点。' }}
        </div>
        <PassagePoints v-else :points="status.result.points" @cite="emit('cite', $event, preview.document_id)" />
        <p v-if="status.result.omitted && status.result.points.length" class="field-help">
          复核阶段已过滤 {{ status.result.omitted }} 条缺少可定位或足够支持引文的候选观点。
        </p>

        <div v-if="saveError" class="callout callout-danger" role="alert">{{ saveError }}</div>

        <div v-if="rechecking || status.result.points.length" style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <button v-if="!saved" class="btn btn-soft" type="button" :disabled="saving" @click="saveStudy">
            <BookmarkPlus aria-hidden="true" />
            {{ rechecking ? (saving ? '正在保存核查版本…' : '重试保存核查版本') : (saving ? '正在收藏…' : '收藏到我的研究') }}
          </button>
          <template v-else>
            <span class="badge badge-success" role="status">{{ rechecking ? '已保存为独立核查版本' : '已收藏到本机' }}</span>
            <button class="btn btn-sm btn-secondary" type="button" @click="emit('studies', saved.study_id)">
              {{ rechecking ? '在「我的研究」中查看' : '前往我的研究' }}
            </button>
          </template>
        </div>
      </section>
    </form>
  </DialogFrame>
</template>
