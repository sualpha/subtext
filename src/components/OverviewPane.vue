<script setup lang="ts">
import {
  ArrowRight, BookOpen, Compass, Database, FileText, ListTree, Loader2, RefreshCw, Sparkles, Trash2,
} from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import type { BookCoverEntry } from '../bookCovers'
import {
  buildSemanticIndex, loadDocumentAiUsage, retryLocalSemanticIndex, semanticIndexStatus,
  type DocumentAiUsage, type EngineSettings, type SemanticIndexStatus,
} from '../integrations'
import {
  BOOK_GENRE_OPTIONS, deleteDocument, documentMeta, errorMessage, formatCharCount,
  rebuildDocumentCatalog, setBookGenre, type Book, type Catalog,
} from '../library'
import {
  getBookProfile, type BookProfile,
} from '../research'
import { wikiCompileSummary, type LlmWikiCompileOutcome, type LlmWikiCompileRun } from '../wiki' // 使用共享任务状态和批次结果文案。
import BookCover from './BookCover.vue'

const props = defineProps<{
  book: Book
  catalog: Catalog | null
  engineSettings: EngineSettings
  annotationCount: number
  studyCount: number
  sessionCount: number
  active: boolean
  usageRevision: number
  semanticRevision: number
  cover?: BookCoverEntry | null
  coverBusy?: boolean
  progressRatio?: number | null
  wikiCompile?: LlmWikiCompileRun // 显示共享任务状态并避免重复发起。
  wikiCompileOutcome?: LlmWikiCompileOutcome // 显示当前快照最近一次任务结果。
}>()

const emit = defineEmits<{
  startReading: []
  openResearchHub: []
  openLlmWiki: [slug?: string]
  openTopicMaps: []
  openSearch: []
  catalogRebuilt: [catalog: Catalog]
  genreChanged: [updated: Book]
  documentDeleted: [documentId: string]
  changeCover: []
  resetCover: []
  startWikiCompile: [] // 交由工作区发起任务。
  stopWikiCompile: [] // 交由工作区停止任务。
}>()

const showManage = ref(false)
const customPattern = ref('')
const managing = ref(false)
const manageError = ref('')
const manageNotice = ref('')
const confirmDelete = ref(false)

const semStatus = ref<SemanticIndexStatus | null>(null)
const searchIndexName = computed(() => semStatus.value?.backend === 'openai_compat' && !semStatus.value.retry_local ? '向量混合索引' : '混合语义索引')
const buildingSemantic = ref(false)
const semanticError = ref('')
const bookProfile = ref<BookProfile | null>(null)
const currentWikiCompile = computed(() => props.wikiCompile?.documentId === props.book.document_id ? props.wikiCompile : undefined) // 仅显示当前快照的任务进度。
const wikiCompileProgress = computed(() => currentWikiCompile.value?.progress) // 读取同一份章节进度。
const currentWikiOutcome = computed(() => props.wikiCompileOutcome?.documentId === props.book.document_id ? props.wikiCompileOutcome.status : undefined) // 防止切书时串显示结果。
const wikiAllCompiled = computed(() => { // 全书完成后只保留查看入口。
  const outcome = currentWikiOutcome.value // 优先读取刚完成任务返回的累计统计。
  const stats = outcome?.state === 'finished' ? outcome.data.index ?? bookProfile.value?.wiki_stats : bookProfile.value?.wiki_stats // 无本次结果时读取画像。
  return !!stats && stats.total_chapters > 0 && stats.compiled_chapters >= stats.total_chapters // 空书目或未加载不算完成。
}) // 根据累积覆盖决定是否仍可续编。
const wikiCompileError = computed(() => currentWikiOutcome.value?.state === 'failed' ? currentWikiOutcome.value.error : '') // 保留编译失败提示。
const wikiCompileNotice = computed(() => { // 将任务终态转成概览提示。
  const result = currentWikiOutcome.value // 使用当前书的结果。
  if (result?.state === 'finished') return wikiCompileSummary(result.data) // 报告本批新增和全书状态。
  if (result?.state === 'cancelled') return '已停止后台预编译（已完成章节已保存）。' // 说明已结束章节可以复用。
  return '' // 其它状态由进度或错误提示处理。
}) // 保留概览已有的终态文案。
let overviewToken = 0
let semanticRequest = 0
let usageRequest = 0
const usage = ref<DocumentAiUsage | null>(null)
const usageLoading = ref(false)

async function refreshUsage() {
  const request = ++usageRequest
  const documentId = props.book.document_id
  if (usage.value?.document_id !== documentId) usage.value = null
  usageLoading.value = true
  try {
    const summary = await loadDocumentAiUsage(documentId)
    if (request === usageRequest && props.book.document_id === documentId) usage.value = summary
  } catch {
    // 静默忽略非阻塞用量读取失败
  } finally {
    if (request === usageRequest) usageLoading.value = false
  }
}

const reportedTotal = computed(() => {
  const input = usage.value?.prompt_tokens
  const output = usage.value?.completion_tokens
  return input == null && output == null ? null : (input ?? 0) + (output ?? 0)
})

const displayTitleParts = computed(() => {
  const raw = (props.book.title || '').trim()
  // 拆分出版 EPUB 中附带的长腰封/副标题括号（如「你当像鸟飞往你的山（超越《成为》的年度好书！…）」）
  const parenMatch = raw.match(/^(.+?)\s*[（(]([^）)]{8,})[）)]\s*$/)
  if (parenMatch && parenMatch[1]!.trim().length >= 2) {
    return { main: parenMatch[1]!.trim(), subtitle: parenMatch[2]!.trim() }
  }
  const colonMatch = raw.match(/^(.{2,24}?)\s*[：:]\s*(.{10,})$/)
  if (colonMatch) {
    return { main: colonMatch[1]!.trim(), subtitle: colonMatch[2]!.trim() }
  }
  return { main: raw, subtitle: '' }
})

function formatTokens(value: number | null) {
  return value === null ? '未知' : value.toLocaleString('zh-CN')
}

watch(() => [props.book.document_id, props.active, props.usageRevision], () => {
  if (props.active) void refreshUsage()
}, { immediate: true })

async function refreshLiveStatus() {
  const token = ++overviewToken
  const docId = props.book.document_id
  const profile = await getBookProfile(docId).catch(() => null) // 任务进度由工作区单独维护。
  if (token === overviewToken && props.book.document_id === docId) bookProfile.value = profile // 切书时忽略前一本书的响应。
}

async function refreshSemanticStatus() {
  const request = ++semanticRequest
  try {
    const status = await semanticIndexStatus(props.book.document_id)
    if (request === semanticRequest) semStatus.value = status
  } catch (error) {
    if (request === semanticRequest) semanticError.value = errorMessage(error)
  }
}

async function runBuildSemantic() {
  const status = semStatus.value
  const documentId = props.book.document_id
  if (!status || status.building || buildingSemantic.value) return
  buildingSemantic.value = true
  semanticError.value = ''
  try {
    if (status.retry_local) {
      await retryLocalSemanticIndex(documentId)
      if (props.book.document_id === documentId) await refreshSemanticStatus()
    } else {
      const built = await buildSemanticIndex(documentId, status.external_endpoint)
      if (props.book.document_id === documentId) semStatus.value = built
    }
  } catch (err) {
    semanticError.value = errorMessage(err)
  } finally {
    buildingSemantic.value = false
  }
}

watch(() => [props.book.document_id, props.engineSettings], () => { // 仅在切书或切换引擎时重置语义状态。
  semStatus.value = null
  semanticError.value = ''
  void refreshLiveStatus()
}, { immediate: true })

watch(currentWikiOutcome, outcome => { // 运行结束时刷新已保存的 Wiki 统计。
  if (outcome?.state === 'finished' || outcome?.state === 'cancelled') void refreshLiveStatus() // 兼顾完成与停止后的部分结果。
}) // 任务结束不影响语义索引的状态。

watch(() => [props.book.document_id, props.engineSettings, props.semanticRevision], () => {
  void refreshSemanticStatus()
}, { immediate: true })

async function runRebuildCatalog() {
  if (managing.value) return
  managing.value = true
  manageError.value = ''
  manageNotice.value = ''
  try {
    const next = await rebuildDocumentCatalog(props.book.document_id, customPattern.value.trim() || null)
    emit('catalogRebuilt', next)
    manageNotice.value = `目录已按当前规则重建，共识别 ${(next.navigation ?? next.chapters).length} 项。` // 按实际展示的目录项计数。
  } catch (err) {
    manageError.value = errorMessage(err)
  } finally {
    managing.value = false
  }
}

async function handleGenreChange(ev: Event) {
  const targetGenre = (ev.target as HTMLSelectElement).value
  if (!targetGenre || managing.value) return
  managing.value = true
  manageError.value = ''
  try {
    const updated = await setBookGenre(props.book.document_id, targetGenre)
    emit('genreChanged', updated)
    await refreshLiveStatus()
  } catch (err) {
    manageError.value = errorMessage(err)
  } finally {
    managing.value = false
  }
}

async function runDeleteDocument() {
  if (managing.value) return
  managing.value = true
  manageError.value = ''
  try {
    await deleteDocument(props.book.document_id)
    confirmDelete.value = false
    emit('documentDeleted', props.book.document_id)
  } catch (err) {
    manageError.value = errorMessage(err)
  } finally {
    managing.value = false
  }
}
</script>

<template>
  <div class="page-scroll">
    <div class="page-container">
      <slot name="task-suggestions" />
      <!-- Hero Card -->
      <section class="hero-card" aria-label="作品概览">
        <div class="hero-top">
          <div class="hero-brand-row">
            <BookCover
              :book="book"
              :cover="cover"
              size="hero"
              :progress-ratio="progressRatio"
              editable
              :busy="coverBusy"
              @change-cover="emit('changeCover')"
              @reset-cover="emit('resetCover')"
            />
            <div class="hero-brand-info">
              <div class="hero-title-group">
                <h1 class="hero-title" :title="book.title">{{ displayTitleParts.main }}</h1>
                <p v-if="displayTitleParts.subtitle" class="hero-subtitle" :title="displayTitleParts.subtitle">
                  {{ displayTitleParts.subtitle }}
                </p>
              </div>
              <div class="hero-meta-pills" style="align-items: center;">
                <select
                  class="select"
                  style="width: auto; height: 26px; padding: 0 8px; font-size: 12px; font-weight: 600;"
                  :value="book.primary_genre || bookProfile?.primary_genre || 'fiction_narrative'"
                  :disabled="managing"
                  title="书籍类型标识（导入或下载完成后自动识别，可随时手动调整）"
                  aria-label="书籍类型标识"
                  @change="handleGenreChange"
                >
                  <option v-for="g in BOOK_GENRE_OPTIONS" :key="g.value" :value="g.value">
                    类型：{{ g.label }}
                  </option>
                </select>
                <span class="badge badge-neutral">{{ documentMeta(book) }}</span>
                <span class="badge badge-neutral tabular">{{ formatCharCount(book.char_count) }}</span>
                <span class="badge badge-neutral tabular">
                  <!-- 概览数量与阅读目录一致。 -->
                  {{ catalog?.chapters.length ? `${(catalog.navigation ?? catalog.chapters).length}${catalog.truncated ? '+' : ''} 个目录项` : '连续正文' }}
                </span>
                <span v-if="bookProfile" class="badge badge-info" :title="`自动推荐研究范式：${bookProfile.recommended_strategy_label}`">
                  推荐{{ bookProfile.recommended_strategy_label }}
                </span>
              </div>
              <div class="hero-actions">
                <button class="btn btn-primary" type="button" @click="$emit('startReading')">
                  <BookOpen aria-hidden="true" />继续原文精读
                </button>
                <button class="btn btn-secondary" type="button" @click="$emit('openTopicMaps')">
                  <Compass aria-hidden="true" />主题导图
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- Compact Semantic Index + Snapshot Management Strip -->
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding-top: 10px; border-top: 1px solid var(--border);">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
            <span
              class="badge"
              :class="semStatus?.building ? 'badge-info' : semStatus?.build_error ? 'badge-warn' : semStatus?.status === 'ready' ? 'badge-success' : semStatus?.status === 'incompatible' ? 'badge-warn' : 'badge-neutral'"
              role="status"
            >
              <span class="status-dot" />
              {{
                semStatus?.building
                  ? '检索索引构建中'
                  : semStatus?.build_error
                    ? `${searchIndexName}构建失败`
                    : semStatus?.status === 'ready'
                      ? `${searchIndexName}已就绪 · ${semStatus.chunk_count} 切片${(semStatus.l1_enriched_count ?? 0) > 0 ? ' · 含 L1 提要' : ''}${semStatus.dense_ready === false ? '（仅词法）' : ''}`
                      : semStatus?.status === 'incompatible'
                        ? `${searchIndexName}待重建`
                        : bookProfile?.skip_background_index
                          ? '短篇直读 · 免索引'
                          : `${searchIndexName}未构建`
              }}
            </span>
            <button
              class="btn btn-sm btn-ghost"
              type="button"
              :disabled="buildingSemantic || semStatus?.building || !semStatus"
              @click="runBuildSemantic"
            >
              <Loader2 v-if="buildingSemantic || semStatus?.building" class="spin" aria-hidden="true" />
              <Database v-else aria-hidden="true" />
              {{ semStatus?.retry_local ? '重试索引' : semStatus?.external_endpoint ? '使用外部端点构建' : semStatus?.status === 'ready' ? '重建索引' : '构建索引' }}
            </button>
            <button
              v-if="semStatus?.status === 'ready'"
              class="btn btn-sm btn-ghost"
              type="button"
              @click="$emit('openSearch')"
            >
              去检索
            </button>
          </div>

          <button class="btn btn-sm btn-ghost" type="button" @click="showManage = !showManage">
            <ListTree aria-hidden="true" />{{ showManage ? '收起管理' : '目录重建与快照管理' }}
          </button>
        </div>

        <p v-if="semStatus?.external_endpoint" class="field-help" style="margin: 0;">
          当前已配置外部向量端点：构建会将正文分段发送至 {{ semStatus.external_endpoint }}。
        </p>
        <p v-if="semanticError || semStatus?.build_error" class="field-help" style="color: var(--danger); margin: 0;">
          {{ semanticError || semStatus?.build_error }}（精确词法搜索仍可正常使用）
        </p>

        <div v-if="showManage" style="padding-top: 12px; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 10px;">
          <p class="field-help" style="margin: 0;">
            版本文件：<span class="mono">{{ book.filename }}</span> · 快照 <span class="mono">{{ book.document_id.slice(0, 12) }}</span>
          </p>
          <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center;">
            <!-- 清空表达式后可用原始 EPUB 恢复书内目录。 -->
            <input
              v-model="customPattern"
              class="input mono"
              style="flex: 1; min-width: 200px; height: 32px;"
              :placeholder="book.format === 'epub' ? '可选：自定义分章正则（留空恢复书内目录）' : '可选：自定义分章正则（留空恢复默认章回/标题识别）'"
            />
            <button class="btn btn-sm btn-secondary" type="button" :disabled="managing" @click="runRebuildCatalog">
              <ListTree aria-hidden="true" />重建目录
            </button>
            <button v-if="!confirmDelete" class="btn btn-sm btn-danger" type="button" :disabled="managing" @click="confirmDelete = true">
              <Trash2 aria-hidden="true" />移除本书
            </button>
          </div>
          <div v-if="confirmDelete" class="callout callout-danger">
            <div class="callout-body">
              确定从本地书库移除《{{ book.title }}》的当前快照？已收藏的研究记录将保留但引文会标为「原快照不可用」。
            </div>
            <div class="callout-actions">
              <button class="btn btn-sm btn-ghost" type="button" @click="confirmDelete = false">取消</button>
              <button class="btn btn-sm btn-danger" type="button" :disabled="managing" @click="runDeleteDocument">确认移除</button>
            </div>
          </div>
          <div v-if="manageError" class="callout callout-danger">{{ manageError }}</div>
          <div v-if="manageNotice" class="callout callout-success">{{ manageNotice }}</div>
        </div>
      </section>

      <!-- LLM-Wiki Precompile Banner (Strictly for Non-Fiction / Philosophy / Biography — NOT Novels!) -->
      <section
        v-if="bookProfile?.document_id === book.document_id && (book.primary_genre || bookProfile.primary_genre) !== 'fiction_narrative' && (bookProfile.should_suggest_wiki || (bookProfile.wiki_stats?.total_pages ?? 0) > 0 || currentWikiCompile)"
        class="callout callout-info"
        aria-label="本书 LLM-Wiki 复利知识网状态"
      >
        <Sparkles aria-hidden="true" />
        <div class="callout-body" style="gap: 6px;">
          <template v-if="currentWikiCompile">
            <strong>正在后台预编译本书 LLM-Wiki 概念与章回骨架…</strong>
            <span class="field-help" style="margin: 0;">
              <template v-if="wikiCompileProgress?.total">
                本批进度 {{ wikiCompileProgress.completed }} / {{ wikiCompileProgress.total }} 章
                <template v-if="wikiCompileProgress.current_chapter"> · 当前：{{ wikiCompileProgress.current_chapter }}</template>
                （已生成 {{ wikiCompileProgress.pages_created ?? 0 }} 个知识页）
              </template>
              <template v-else>正在初始化章节骨架编译任务…</template>
            </span>
          </template>
          <template v-else-if="(bookProfile.wiki_stats?.compiled_chapters ?? 0) === 0 && bookProfile.should_suggest_wiki">
            <strong>建议预编译本书 LLM-Wiki 复利知识网（{{ bookProfile.primary_genre_label }} · {{ bookProfile.length_tier_label }}）</strong>
            <span>后台预编译概念定义、论证链与章回锚点后，后续 AI 研究将直接复用并持续沉淀。</span>
          </template>
          <template v-else>
            <strong>本书 LLM-Wiki 复利知识网（{{ bookProfile.wiki_stats?.total_pages ?? 0 }} 页 · 已编译 {{ bookProfile.wiki_stats?.compiled_chapters ?? 0 }}/{{ bookProfile.wiki_stats?.total_chapters ?? 0 }} 章）</strong>
            <span>通过复核的研究结论会自动沉淀回写至本书 Wiki，不替代原著正文。</span>
          </template>
          <div v-if="wikiCompileError" class="field-help" style="color: var(--danger); margin: 0;">{{ wikiCompileError }}</div>
          <div v-if="wikiCompileNotice" class="field-help" style="color: var(--success); margin: 0;">{{ wikiCompileNotice }}</div>
        </div>
        <div class="callout-actions">
          <button v-if="currentWikiCompile" class="btn btn-sm btn-danger" type="button" :disabled="currentWikiCompile.jobId === undefined || currentWikiCompile.cancelling" @click="$emit('stopWikiCompile')">
            停止编译
          </button>
          <button
            v-else-if="!wikiAllCompiled"
            class="btn btn-sm"
            :class="(bookProfile.wiki_stats?.compiled_chapters ?? 0) === 0 ? 'btn-primary' : 'btn-secondary'"
            type="button"
            :disabled="!!wikiCompile"
            @click="$emit('startWikiCompile')"
          >
            <RefreshCw aria-hidden="true" />{{ (bookProfile.wiki_stats?.compiled_chapters ?? 0) === 0 ? '后台预编译骨架' : '继续编译' }}
          </button>
          <button class="btn btn-sm btn-ghost" type="button" @click="$emit('openLlmWiki')">
            <ArrowRight aria-hidden="true" />查看 Wiki
          </button>
        </div>
      </section>

      <!-- Compact Research Assets + Inline Token Summary -->
      <section aria-label="本书研究记录">
        <div class="section-header">
          <h2 class="section-title"><FileText aria-hidden="true" />本书研究资产</h2>
          <button class="btn btn-sm btn-ghost" type="button" @click="$emit('openResearchHub')">
            进入我的研究 <ArrowRight aria-hidden="true" />
          </button>
        </div>
        <div class="stats-row">
          <button type="button" class="stat-tile" @click="$emit('startReading')">
            <span class="stat-value tabular">{{ sessionCount }}</span>
            <span class="stat-label">研究会话</span>
          </button>
          <button type="button" class="stat-tile" @click="$emit('openResearchHub')">
            <span class="stat-value tabular">{{ annotationCount }}</span>
            <span class="stat-label">高亮与批注</span>
          </button>
          <button type="button" class="stat-tile" @click="$emit('openResearchHub')">
            <span class="stat-value tabular">{{ studyCount }}</span>
            <span class="stat-label">收藏解读</span>
          </button>
        </div>
        <div
          v-if="usage?.document_id === book.document_id && usage.calls"
          style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; margin-top: 8px;"
        >
          <span class="field-help" style="margin: 0;">
            本书模型调用：{{ usage.calls }} 次 · 已上报 Token {{ formatTokens(reportedTotal) }}
            <template v-if="reportedTotal !== null">（输入 {{ formatTokens(usage.prompt_tokens) }} / 输出 {{ formatTokens(usage.completion_tokens) }}）</template>
            <template v-if="usage.unknown_calls"> · {{ usage.unknown_calls }} 次未完整上报</template>
          </span>
          <button class="btn btn-sm btn-ghost" type="button" :disabled="usageLoading" @click="refreshUsage">
            <RefreshCw aria-hidden="true" />刷新
          </button>
        </div>
      </section>
    </div>
  </div>
</template>
