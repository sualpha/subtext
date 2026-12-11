<script setup lang="ts">
import {
  BookOpen, Download, Library, Loader2, Minimize2, Pause, Plus, RefreshCw, Search, Settings2, Trash2, Upload,
} from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  activeBookSync, bookSyncStatus, cancelBookSync, configureBookSource, deleteBookSource,
  deleteBookSubscription, importBookSources, listBookSources,
  listBookSubscriptions, loadBookSourceRepairSettings, searchBookSources, startBookSync, // 读取书源修复的本次模型配置。
  type BookSource, type BookSourceImportIssue, type BookSourceRepairSettings, type BookSubscription, type BookSyncProgress, // 使用修复设置的类型。
  type SourceSearchBook,
} from '../bookSources'
import { errorMessage, type Book } from '../library'
import { openExternalUrl } from '../integrations' // 仅搜书的结果可以打开上游书页。
import { isTauriDesktop } from '../utils/transport'
import DialogFrame from './DialogFrame.vue'

const desktop = isTauriDesktop()
const emit = defineEmits<{
  close: []
  synced: [book: Book]
  syncStarted: [jobId: number]
  openBook: [documentId: string]
}>()

const tab = ref<'search' | 'manage' | 'subscriptions'>('search')
const loading = ref(true)
const sources = ref<BookSource[]>([])
const subscriptions = ref<BookSubscription[]>([])
const error = ref('')
const notice = ref('')

// Manage / Import state
const importContent = ref('')
const importing = ref(false)
const repairingImport = ref(false) // 区分普通导入和自动修复中。
const repairSettings = ref<BookSourceRepairSettings>() // 本次可使用的引擎信息。
const repairLabel = computed(() => { // 明示发起修复时使用的模型。
  const profile = repairSettings.value?.profile // 直接使用本机路由解析结果。
  if (!profile?.provider) return '' // 未配置时仅能本机处理格式。
  const names: Record<string, string> = { codex: 'Codex', workbuddy: 'WorkBuddy', openai_compat: 'OpenAI 兼容' } // 和引擎设置使用同类名称。
  return [names[profile.provider] || profile.provider, profile.model, profile.compat_base_url].filter(Boolean).join(' · ') // 展示实际发送目标。
})
const importIssues = ref<BookSourceImportIssue[]>([])
const savingSourceId = ref<string | null>(null)
const priorityDrafts = ref<Record<string, number>>({})
const intervalDrafts = ref<Record<string, number>>({})
const concurrencyDrafts = ref<Record<string, number | string>>({})

// Search state
const query = ref('')
const filterSourceId = ref('')
const filterInitialized = ref(false)
const searching = ref(false)
const searched = ref(false)
const searchPage = ref(1)
const searchResults = ref<SourceSearchBook[]>([])
const searchErrors = ref<{ source_id: string; source_name: string; message: string }[]>([])

// Active background sync state
const activeJobId = ref<number>()
const syncing = ref(false)
const cancelling = ref(false)
const syncProgress = ref<BookSyncProgress | null>(null)
let pollTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false

const enabledSources = computed(() => sources.value.filter(item => item.enabled))
const defaultSourceId = computed(() => enabledSources.value[0]?.source_id ?? '')

const SYNC_STATUS_LABELS: Record<string, string> = {
  idle: '已同步',
  running: '同步中',
  paused: '已暂停',
  completed: '全书已同步',
  catalog: '目录已检查', // 追更目录不产生正文下载进度。
  error: '同步失败',
  access_denied: '需访问权限',
  rate_limited: '触发限流',
  network: '网络异常',
  unsupported: '规则不兼容',
  mismatch: '标题不匹配',
  incomplete: '正文不完整',
}

const BOOK_STATUS_LABELS: Record<string, string> = {
  ongoing: '连载中',
  completed: '已完结',
  unknown: '状态未知',
}

function hydrateDrafts(list: BookSource[]) {
  const p: Record<string, number> = {}
  const iv: Record<string, number> = {}
  const concurrency: Record<string, number> = {}
  for (const s of list) {
    p[s.source_id] = s.priority
    iv[s.source_id] = s.request_interval_seconds
    concurrency[s.source_id] = s.download_concurrency
  }
  priorityDrafts.value = p
  intervalDrafts.value = iv
  concurrencyDrafts.value = concurrency
}

async function refreshAll() {
  loading.value = true
  error.value = ''
  try {
    const [srcList, subList, runningJob] = await Promise.all([
      listBookSources(),
      listBookSubscriptions(),
      activeBookSync().catch(() => null),
    ])
    sources.value = srcList
    subscriptions.value = subList
    hydrateDrafts(srcList)
    if (!filterInitialized.value) {
      filterSourceId.value = defaultSourceId.value
      filterInitialized.value = true
    } else if (filterSourceId.value && !enabledSources.value.some(s => s.source_id === filterSourceId.value)) {
      filterSourceId.value = defaultSourceId.value
    }
    if (!srcList.length && tab.value === 'search') {
      tab.value = 'manage'
    }
    if (runningJob && (runningJob.state === 'running' || runningJob.state === 'cancelling') && runningJob.job_id) {
      activeJobId.value = runningJob.job_id
      syncing.value = true
      cancelling.value = runningJob.state === 'cancelling'
      syncProgress.value = runningJob.progress
      void pollSync(runningJob.job_id)
    }
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

onMounted(() => { // 加载书源时并行读取修复配置。
  void refreshAll() // 普通搜书与书库操作独立可用。
  void loadBookSourceRepairSettings().then(value => { repairSettings.value = value }).catch(() => {}) // 读取失败时保留本机格式修复。
})

function stopPoll() {
  if (pollTimer !== undefined) clearTimeout(pollTimer)
  pollTimer = undefined
}

onBeforeUnmount(() => {
  disposed = true
  stopPoll()
})

async function runImportSources(autoRepair = false) { // 修复通过后由后台直接导入。
  if (!importContent.value.trim() || importing.value) return
  importing.value = true
  repairingImport.value = autoRepair // 显示实际执行路径。
  error.value = ''
  notice.value = ''
  importIssues.value = []
  try {
    const res = await importBookSources(importContent.value.trim(), autoRepair, repairSettings.value?.profile) // 传递用户所见的模型。
    importIssues.value = res.rejected
    if (res.imported > 0 && (!autoRepair || !res.rejected.length)) importContent.value = '' // 自动修复部分失败时保留输入。
    notice.value = res.rejected.length
      ? `已导入 ${res.imported} 条文字书源，跳过 ${res.rejected.length} 条。`
      : `已成功导入 ${res.imported} 条书源。`
    sources.value = await listBookSources()
    hydrateDrafts(sources.value)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    importing.value = false
    repairingImport.value = false // 退出本次修复状态。
  }
}

async function openSearchBook(url: string) { // 仅支持搜书的源仍保留可访问书页。
  try {
    await openExternalUrl(url) // 仅在用户点击时打开。
  } catch (err) {
    error.value = errorMessage(err) // 显示系统打开失败的原因。
  }
}

function handleJsonFilePick(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  if (file.size > 2 * 1024 * 1024) {
    error.value = '书源 JSON 文件不能超过 2 MiB。'
    input.value = ''
    return
  }
  void file.text()
    .then(text => {
      importContent.value = text
      error.value = ''
    })
    .catch(() => { error.value = '读取本地书源 JSON 文件失败。' })
  input.value = ''
}

async function saveSourceSettings(source: BookSource, overrides?: { enabled?: boolean }) {
  savingSourceId.value = source.source_id
  error.value = ''
  notice.value = ''
  try {
    const concurrency = concurrencyDrafts.value[source.source_id] ?? source.download_concurrency
    if (typeof concurrency !== 'number' || !Number.isSafeInteger(concurrency) || concurrency < 1) {
      throw new Error('请输入有效的正整数作为下载并发上限。')
    }
    const updated = await configureBookSource({
      source_id: source.source_id,
      enabled: overrides?.enabled ?? source.enabled,
      priority: priorityDrafts.value[source.source_id] ?? source.priority,
      request_interval_seconds: intervalDrafts.value[source.source_id] ?? source.request_interval_seconds,
      download_concurrency: concurrency,
    })
    sources.value = await listBookSources()
    hydrateDrafts(sources.value)
    if (filterSourceId.value && !enabledSources.value.some(s => s.source_id === filterSourceId.value)) {
      filterSourceId.value = defaultSourceId.value
    }
    notice.value = `已保存书源「${updated.name}」配置。`
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    savingSourceId.value = null
  }
}

async function removeSource(source: BookSource) {
  savingSourceId.value = source.source_id
  error.value = ''
  notice.value = ''
  try {
    await deleteBookSource(source.source_id)
    sources.value = sources.value.filter(s => s.source_id !== source.source_id)
    if (filterSourceId.value === source.source_id) {
      filterSourceId.value = defaultSourceId.value
    }
    subscriptions.value = await listBookSubscriptions()
    notice.value = `已移除书源「${source.name}」。`
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    savingSourceId.value = null
  }
}

async function runSearch(page = 1) {
  if (!query.value.trim() || searching.value || !enabledSources.value.length) return
  searching.value = true
  error.value = ''
  notice.value = ''
  searchErrors.value = []
  try {
    const res = await searchBookSources(query.value.trim(), page, filterSourceId.value || null)
    searchResults.value = res.books
    searchErrors.value = res.errors
    searchPage.value = res.page
    searched.value = true
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    searching.value = false
  }
}

async function triggerSync(input: {
  resume_saved?: boolean
  source_id?: string
  book_url?: string
  sub_id?: string
  title?: string
  author?: string
  synopsis?: string
}) {
  if (syncing.value) return
  syncing.value = true
  cancelling.value = false
  error.value = ''
  notice.value = ''
  syncProgress.value = {
    stage: 'directory',
    title: input.title || '订阅作品',
    downloaded: 0,
    total: 0,
    chapter_title: '正在连接书源并读取目录…',
  }
  tab.value = 'subscriptions'
  try {
    const jobId = await startBookSync(input)
    activeJobId.value = jobId
    emit('syncStarted', jobId)
    await pollSync(jobId)
  } catch (err) {
    error.value = errorMessage(err)
    syncing.value = false
    syncProgress.value = null
  }
}

async function pollSync(jobId: number) {
  try {
    const update = await bookSyncStatus(jobId)
    if (disposed) return
    if (update.state === 'running' || update.state === 'cancelling') {
      syncProgress.value = update.progress
      cancelling.value = update.state === 'cancelling'
      pollTimer = setTimeout(() => { void pollSync(jobId) }, 450)
      return
    }
    subscriptions.value = await listBookSubscriptions()
    if (update.state === 'finished') {
      const { subscription, document, partial, error: partialErr } = update.result
      if (document) emit('synced', document)
      if (partialErr) {
        error.value = `同步中断（已保存前 ${subscription.downloaded_chapters} 章）：${partialErr}`
      } else if (subscription.catalog_only && !update.cancelled) { // 目录订阅报告新增章节数。
        notice.value = `《${subscription.title}》目录共 ${subscription.remote_chapters} 章，本次发现 ${update.result.new_chapters ?? 0} 个新章节。` // 以本次实际检查为准。
      } else if (update.cancelled || partial) {
        notice.value = `已暂停《${subscription.title}》下载（已保存 ${subscription.downloaded_chapters}/${subscription.remote_chapters} 章，随时可断点续传）。`
      } else {
        notice.value = `《${subscription.title}》已同步 ${subscription.downloaded_chapters} 章并作为不可变快照写入本地书库。`
      }
    } else if (update.state === 'cancelled') {
      notice.value = '下载已暂停，已下载章节已保留在本地。'
    } else if (update.state === 'failed') {
      error.value = update.error
    }
  } catch (err) {
    if (!disposed) error.value = errorMessage(err)
  }
  activeJobId.value = undefined
  syncing.value = false
  cancelling.value = false
  syncProgress.value = null
}

async function pauseActiveSync() {
  if (activeJobId.value === undefined || cancelling.value) return
  cancelling.value = true
  try {
    await cancelBookSync(activeJobId.value)
  } catch (err) {
    error.value = errorMessage(err)
    cancelling.value = false
  }
}

async function removeSubscription(sub: BookSubscription) {
  error.value = ''
  notice.value = ''
  try {
    await deleteBookSubscription(sub.sub_id)
    subscriptions.value = subscriptions.value.filter(item => item.sub_id !== sub.sub_id)
    notice.value = `已移除《${sub.title}》的追更记录（已入库的本地原文快照不受影响）。`
  } catch (err) {
    error.value = errorMessage(err)
  }
}
</script>

<template>
  <DialogFrame title="书源与追更下载" :busy="importing" wide @close="emit('close')">
    <div class="segmented" style="width: 100%;" role="tablist" aria-label="书源功能切换">
      <button type="button" class="segmented-btn" style="flex: 1; justify-content: center;" role="tab" :aria-selected="tab === 'search'" @click="tab = 'search'">
        <Search aria-hidden="true" />搜书
      </button>
      <button v-if="desktop" type="button" class="segmented-btn" style="flex: 1; justify-content: center;" role="tab" :aria-selected="tab === 'manage'" @click="tab = 'manage'">
        <Settings2 aria-hidden="true" />书源（{{ sources.length }}）
      </button>
      <button type="button" class="segmented-btn" style="flex: 1; justify-content: center;" role="tab" :aria-selected="tab === 'subscriptions'" @click="tab = 'subscriptions'">
        <Library aria-hidden="true" />追更（{{ subscriptions.length }}）
      </button>
    </div>

    <div v-if="error" class="callout callout-danger" role="alert">{{ error }}</div>
    <div v-if="notice" class="callout callout-success" role="status">{{ notice }}</div>

    <!-- Active Live Download Progress Banner (Can Minimize to Background!) -->
    <div v-if="syncing && syncProgress" class="callout callout-info" role="status">
      <Loader2 class="spin" aria-hidden="true" />
      <div class="callout-body" style="flex: 1;">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
          <strong>
            {{ syncProgress.title ? `《${syncProgress.title}》` : '' }}
            {{ syncProgress.stage === 'directory' ? '正在解析目录' : `已下载 ${syncProgress.downloaded} / ${syncProgress.total} 章` }}
          </strong>
          <div style="display: flex; gap: 6px;">
            <button class="btn btn-sm btn-ghost" type="button" title="关闭弹窗并在后台继续下载" @click="emit('close')">
              <Minimize2 aria-hidden="true" />后台下载
            </button>
            <button class="btn btn-sm btn-secondary" type="button" :disabled="cancelling" @click="pauseActiveSync">
              <Pause aria-hidden="true" />{{ cancelling ? '正在保存…' : '暂停' }}
            </button>
          </div>
        </div>
        <p class="field-help" style="margin-top: 4px;">
          {{ syncProgress.chapter_title }}（可直接关闭本弹窗，下载会在后台继续并在左侧书库栏显示进度）
        </p>
      </div>
    </div>

    <!-- Tab 1: Search -->
    <section v-if="tab === 'search'" class="form-grid" aria-label="应用内书源搜书">
      <div v-if="!loading && !enabledSources.length" class="callout callout-warn">
        <div class="callout-body">
          尚无已启用的书源。请先切换到「书源」粘贴阅读（Legado）书源订阅链接或 JSON 文件导入。
        </div>
        <div class="callout-actions">
          <button v-if="desktop" class="btn btn-sm btn-secondary" type="button" @click="tab = 'manage'">前往导入书源</button>
          <span v-else class="field-help">请在桌面端导入或启用书源。</span>
        </div>
      </div>

      <form style="display: flex; gap: 8px; flex-wrap: wrap;" @submit.prevent="runSearch(1)">
        <input
          v-model="query"
          class="input"
          style="flex: 1; min-width: 180px;"
          maxlength="120"
          placeholder="输入书名或作者名，在已启用的书源内直接检索…"
          :disabled="searching || !enabledSources.length"
          autofocus
        />
        <select v-model="filterSourceId" class="select" style="width: auto; min-width: 130px;" :disabled="searching || !enabledSources.length">
          <option value="">全部启用书源</option>
          <option v-for="s in enabledSources" :key="s.source_id" :value="s.source_id">{{ s.name }}</option>
        </select>
        <button class="btn btn-primary" type="submit" :disabled="searching || !query.trim() || !enabledSources.length">
          <Loader2 v-if="searching" class="spin" aria-hidden="true" />
          <Search v-else aria-hidden="true" />
          {{ searching ? '搜索中…' : '搜索' }}
        </button>
      </form>

      <div v-if="searchErrors.length" class="callout callout-warn">
        <div class="callout-body">
          <div v-for="errItem in searchErrors" :key="errItem.source_id">
            <strong>{{ errItem.source_name }}：</strong>{{ errItem.message }}
          </div>
        </div>
      </div>

      <div v-if="searchResults.length" style="display: flex; flex-direction: column; gap: 8px; max-height: 360px; overflow-y: auto;">
        <article v-for="item in searchResults" :key="`${item.source_id}:${item.book_url}`" class="point-card">
          <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 10px;">
            <div>
              <strong class="serif" style="font-size: 14.5px;">{{ item.title }}</strong>
              <p class="field-help" style="margin-top: 2px;">
                {{ item.author || '作者未知' }} · <span class="badge badge-neutral">{{ item.source_name }}</span>
                <template v-if="item.last_chapter"> · 最新：{{ item.last_chapter }}</template>
              </p>
            </div>
            <button v-if="item.capability === 'search'" class="btn btn-sm btn-secondary" type="button" @click="openSearchBook(item.book_url)">
              查看书页
            </button>
            <button v-else
              class="btn btn-sm btn-primary"
              type="button"
              :disabled="syncing"
              @click="triggerSync({ source_id: item.source_id, book_url: item.book_url, title: item.title, author: item.author, synopsis: item.synopsis })"
            >
              <Download aria-hidden="true" />{{ item.capability === 'catalog' ? '订阅追更' : '订阅并下载入库' }}
            </button>
          </div>
          <p v-if="item.synopsis" class="field-help" style="margin-top: 4px; line-height: 1.55;">{{ item.synopsis }}</p>
        </article>
      </div>
      <p v-else-if="searched && !searching" class="rail-empty">
        未在当前书源中找到相关书籍，可更换关键词或导入其他书源后重试。
      </p>
    </section>

    <!-- Tab 2: Manage & Subscribe Book Sources -->
    <section v-else-if="tab === 'manage'" class="form-grid" aria-label="书源订阅与管理">
      <div class="field">
        <label class="field-label" for="source-import-box">书源订阅链接（HTTP/HTTPS）或阅读（Legado）JSON</label>
        <textarea
          id="source-import-box"
          v-model="importContent"
          class="textarea mono"
          rows="3"
          placeholder="粘贴书源订阅 URL（例如 https://.../source.json）或直接粘贴阅读书源 JSON 内容…"
          :disabled="importing"
        />
        <span class="field-help">
          仅导入搜书、目录和正文下载规则均通过本地校验的书源。
        </span>
      </div>

      <p v-if="repairLabel && !repairSettings?.error" class="field-help">
        本机修复后仍有规则不兼容时，使用 {{ repairLabel }} 转换 JSON 中的相关选择器。
      </p>
      <p v-else class="field-help">配置 AI 引擎后可修复解析规则。常见 JSON 格式错误可以在本机处理。</p>

      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
        <button class="btn btn-primary" type="button" :disabled="importing || !importContent.trim()" @click="runImportSources(true)">
          <Loader2 v-if="repairingImport" class="spin" aria-hidden="true" />
          {{ repairingImport ? '正在检查书源 JSON…' : 'AI 修复并导入' }}
        </button>
        <button class="btn btn-secondary" type="button" :disabled="importing || !importContent.trim()" @click="runImportSources()">
          <Loader2 v-if="importing && !repairingImport" class="spin" aria-hidden="true" />
          <Plus v-else aria-hidden="true" />
          {{ importing && !repairingImport ? '正在拉取并校验…' : '直接导入' }}
        </button>
        <label class="btn btn-secondary" style="cursor: pointer;">
          <Upload aria-hidden="true" />选择本地 JSON 文件
          <input type="file" accept=".json,application/json" style="display: none;" @change="handleJsonFilePick" />
        </label>
      </div>

      <div v-if="importIssues.length" class="callout callout-warn" style="flex-direction: column; align-items: stretch;">
        <strong>已跳过的书源（{{ importIssues.length }} 条）</strong>
        <ul style="margin: 6px 0 0 18px; font-size: 12px; display: flex; flex-direction: column; gap: 4px; max-height: 140px; overflow-y: auto;">
          <li v-for="issue in importIssues" :key="issue.index">
            <strong>第 {{ issue.index }} 条 · {{ issue.name }}</strong>：{{ issue.issues.join('；') }}
          </li>
        </ul>
      </div>

      <div v-if="sources.length" style="display: flex; flex-direction: column; gap: 8px; max-height: 260px; overflow-y: auto;">
        <div v-for="src in sources" :key="src.source_id" class="point-card">
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
            <div>
              <strong style="font-size: 13.5px;">{{ src.name }}</strong>
              <span v-if="src.source_id === defaultSourceId" class="badge badge-success" style="margin-left: 6px;">默认</span>
              <span v-if="src.capability !== 'download'" class="badge badge-neutral" style="margin-left: 6px;">{{ src.capability === 'catalog' ? '搜书 · 追更目录' : '搜书' }}</span>
              <p class="field-help mono" style="font-size: 11px;">{{ src.base_url }}</p>
            </div>
            <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 12px; cursor: pointer;">
              <input
                type="checkbox"
                :checked="src.enabled"
                :disabled="savingSourceId === src.source_id"
                @change="saveSourceSettings(src, { enabled: ($event.target as HTMLInputElement).checked })"
              />
              <span>{{ src.enabled ? '已启用' : '已停用' }}</span>
            </label>
          </div>
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 6px;">
            <label class="field-help" style="display: inline-flex; align-items: center; gap: 4px;">
              优先级
              <input v-model.number="priorityDrafts[src.source_id]" class="input" style="width: 72px; height: 28px; font-size: 12px;" type="number" min="-10000" max="10000" />
            </label>
            <label class="field-help" style="display: inline-flex; align-items: center; gap: 4px;">
              请求间隔(秒)
              <input v-model.number="intervalDrafts[src.source_id]" class="input" style="width: 72px; height: 28px; font-size: 12px;" type="number" step="0.5" min="0.5" max="120" />
            </label>
            <label class="field-help" style="display: inline-flex; align-items: center; gap: 4px;">
              下载并发上限
              <input v-model.number="concurrencyDrafts[src.source_id]" class="input"
                style="width: 80px; height: 28px; font-size: 12px;" type="number" min="1" step="1" inputmode="numeric" />
              路
            </label>
            <button class="btn btn-sm btn-secondary" type="button" :disabled="savingSourceId === src.source_id" @click="saveSourceSettings(src)">
              保存
            </button>
            <button class="btn btn-sm btn-ghost" style="margin-left: auto; color: var(--danger-ink);" type="button" :disabled="savingSourceId === src.source_id" @click="removeSource(src)">
              <Trash2 aria-hidden="true" />删除
            </button>
          </div>
          <p v-if="src.last_error" class="field-help" style="color: var(--danger-ink); margin-top: 4px;">最近错误：{{ src.last_error }}</p>
        </div>
      </div>
      <p v-else class="rail-empty">尚未导入任何书源。粘贴书源订阅链接或 JSON 后即可在应用内搜书下载。</p>
    </section>

    <!-- Tab 4: Subscriptions Bookshelf -->
    <section v-else class="form-grid" aria-label="追更书架与断点续传">
      <div v-if="subscriptions.length" style="display: flex; flex-direction: column; gap: 8px; max-height: 380px; overflow-y: auto;">
        <article v-for="sub in subscriptions" :key="sub.sub_id" class="point-card">
          <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
            <div>
              <strong class="serif" style="font-size: 14.5px;">{{ sub.title }}</strong>
              <p class="field-help" style="margin-top: 2px;">
                {{ sub.author || '作者未知' }} · 书源：{{ sub.source_name }} · {{ BOOK_STATUS_LABELS[sub.book_status] || '状态未知' }}
              </p>
            </div>
            <span
              class="badge"
              :class="sub.sync_status === 'completed' || sub.sync_status === 'idle' ? 'badge-success' : sub.sync_status === 'paused' ? 'badge-neutral' : 'badge-warn'"
            >
              {{ SYNC_STATUS_LABELS[sub.sync_status] || sub.sync_status }} · {{ sub.catalog_only ? sub.remote_chapters : `${sub.downloaded_chapters} / ${sub.remote_chapters}` }} 章
            </span>
          </div>
          <p v-if="sub.last_error" class="field-help" style="color: var(--danger-ink); margin-top: 4px;">{{ sub.last_error }}</p>
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 8px;">
            <button
              v-if="sub.document_id"
              class="btn btn-sm btn-primary"
              type="button"
              @click="emit('openBook', sub.document_id); emit('close')"
            >
              <BookOpen aria-hidden="true" />打开阅读
            </button>
            <button
              class="btn btn-sm btn-secondary"
              type="button"
              :disabled="syncing"
              @click="triggerSync({ sub_id: sub.sub_id, title: sub.title, resume_saved: !sub.catalog_only && sub.downloaded_chapters < sub.remote_chapters })"
            >
              <RefreshCw aria-hidden="true" />
              {{ sub.catalog_only ? '检查新章节' : sub.downloaded_chapters < sub.remote_chapters ? '断点续传 / 下载剩余章节' : '检查更新并同步' }}
            </button>
            <button
              class="btn btn-sm btn-ghost"
              style="margin-left: auto; color: var(--danger-ink);"
              type="button"
              :disabled="syncing"
              v-if="desktop"
              @click="removeSubscription(sub)"
            >
              <Trash2 aria-hidden="true" />移除订阅
            </button>
          </div>
        </article>
      </div>
      <p v-else class="rail-empty">
        追更书架为空。先在「书源」导入订阅链接，再到「搜书」点击「订阅并下载入库」。
      </p>
    </section>
  </DialogFrame>
</template>
