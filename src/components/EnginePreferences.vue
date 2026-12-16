<script setup lang="ts">
import { Activity, AlertTriangle, Cpu, Globe, KeyRound, RefreshCw, Search, Trash2 } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  loadAiUsage, loadCompatConfig, loadEmbeddingConfig, loadFactSearchConfig,
  endWorkBuddyLogin, loadEngineSettings, probeEngine, saveCompatConfig,
  saveEmbeddingConfig, saveEngineSettings, saveFactSearchConfig, startWorkBuddyLogin,
  testFactSearchConfig,
  type AiUsageSummary, type CompatConfig, type EmbeddingConfig,
  type EngineSettings, type EngineStatus, type FactSearchConfig, type FactSearchProvider,
  type FactSearchTestResult, type Provider,
} from '../integrations'
import { errorMessage } from '../library'
import DialogFrame from './DialogFrame.vue'
import TokenCount from './TokenCount.vue'

const props = defineProps<{
  initialTab?: 'engine' | 'retrieval' | 'usage'
}>()
const emit = defineEmits<{ close: []; updated: [settings: EngineSettings] }>()

const tab = ref<'engine' | 'retrieval' | 'usage'>(props.initialTab ?? 'engine')
const provider = ref<Provider>('codex')
const settings = ref<EngineSettings>({ active: null, profiles: {} })
const statuses = ref<Partial<Record<Provider, EngineStatus>>>({})
const model = ref('')
const effort = ref('')
const loading = ref(true)
const probing = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const workBuddyAuthBusy = ref(false)
let loginTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false

// OpenAI-compatible / Local model config
const compat = ref<CompatConfig>({
  base_url: 'http://127.0.0.1:11434/v1',
  label: '本地 / OpenAI 兼容服务',
  is_local: true,
  has_api_key: false,
  keychain_available: true,
})
const apiKeyInput = ref('')
const compatSaving = ref(false)

const usage = ref<AiUsageSummary | null>(null)
const reportedTotal = computed(() => {
  const summary = usage.value
  return summary?.tokens_status === 'reported'
    ? (summary.reported_prompt_tokens ?? 0) + (summary.reported_completion_tokens ?? 0)
    : null
})
const usageLoading = ref(false)
const usageError = ref('')

// Retrieval & fact search settings
const retrievalSaving = ref(false)
const retrievalError = ref('')
const retrievalNotice = ref('')
const embedConfig = ref<EmbeddingConfig>({
  backend: 'local_bge',
  model: 'bge-small-zh-v1.5-int8',
})
const embedModelInput = ref('')
const factSearch = ref<FactSearchConfig>({
  provider: 'builtin_humanities',
  base_url: '',
  has_api_key: false,
  keychain_available: true,
})
const factSearchKeyInput = ref('')
const factSearchTesting = ref(false)
const factSearchTestResult = ref<FactSearchTestResult | null>(null)

const names: Record<Provider, string> = {
  codex: 'Codex CLI',
  workbuddy: 'WorkBuddy CLI',
  openai_compat: 'OpenAI 兼容 / 本地模型',
}
const status = computed(() => statuses.value[provider.value])
const codexInstallations = computed(() => statuses.value.codex?.codex_installations ?? []) // 仅在探测结果中读取可选安装。
const selectedModel = computed(() => status.value?.models.find(item => item.id === model.value))
const repeatedModelLabels = computed(() => {
  const seen = new Set<string>()
  const repeated = new Set<string>()
  for (const item of status.value?.models ?? []) {
    if (seen.has(item.label)) repeated.add(item.label)
    seen.add(item.label)
  }
  return repeated
})
function modelOptionLabel(item: { id: string; label: string; preferred: boolean }) {
  const suffix = repeatedModelLabels.value.has(item.label) && item.label !== item.id
    ? `（${item.id}）`
    : ''
  return `${item.label}${suffix}${item.preferred ? ' · 默认' : ''}`
}
const efforts = computed(() => selectedModel.value?.efforts ?? [])
const missingWorkBuddyModel = computed(() => provider.value === 'workbuddy'
  && !!status.value?.models.length && !!model.value && !selectedModel.value)

function loadProfile() {
  const profile = settings.value.profiles[provider.value]
  model.value = profile?.model ?? ''
  effort.value = profile?.effort ?? ''
}

watch(provider, () => {
  loadProfile()
  error.value = ''
  notice.value = ''
})

async function refreshUsage() {
  usageLoading.value = true
  usageError.value = ''
  try {
    usage.value = await loadAiUsage()
  } catch (err) {
    usageError.value = errorMessage(err)
  } finally {
    usageLoading.value = false
  }
}

onMounted(async () => {
  try {
    const [loadedSettings, loadedCompat, loadedEmbed, loadedFactSearch] = await Promise.all([
      loadEngineSettings(),
      loadCompatConfig(),
      loadEmbeddingConfig(),
      loadFactSearchConfig(),
    ])
    settings.value = loadedSettings
    compat.value = loadedCompat
    embedConfig.value = loadedEmbed
    factSearch.value = loadedFactSearch
    embedModelInput.value = loadedEmbed.backend === 'openai_compat' ? loadedEmbed.model : ''
    if (settings.value.active) provider.value = settings.value.active
    loadProfile()
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    loading.value = false
  }
  void refreshUsage()
})

async function saveRetrieval() {
  if (retrievalSaving.value) return
  retrievalSaving.value = true
  retrievalError.value = ''
  retrievalNotice.value = ''
  try {
    const targetBackend = embedConfig.value.backend === 'openai_compat' ? 'openai_compat' : 'local_bge'
    embedConfig.value = await saveEmbeddingConfig(
      targetBackend,
      targetBackend === 'openai_compat' ? embedModelInput.value.trim() : null,
    )
    factSearch.value = await saveFactSearchConfig({
      provider: factSearch.value.provider,
      base_url: factSearch.value.base_url.trim(),
      api_key: factSearchKeyInput.value.trim() || null,
      clear_key: false,
    })
    factSearchKeyInput.value = ''
    retrievalNotice.value = '已保存向量索引与史实考据搜索源配置。'
    emit('updated', { ...settings.value })
  } catch (err) {
    retrievalError.value = errorMessage(err)
  } finally {
    retrievalSaving.value = false
  }
}

async function clearFactSearchKey() {
  if (retrievalSaving.value) return
  retrievalSaving.value = true
  retrievalError.value = ''
  retrievalNotice.value = ''
  try {
    factSearch.value = await saveFactSearchConfig({
      provider: factSearch.value.provider,
      base_url: factSearch.value.base_url.trim(),
      clear_key: true,
    })
    factSearchKeyInput.value = ''
    factSearchTestResult.value = null
    retrievalNotice.value = '已从系统凭据存储移除考据搜索 API Key。'
  } catch (err) {
    retrievalError.value = errorMessage(err)
  } finally {
    retrievalSaving.value = false
  }
}

async function runFactSearchTest() {
  if (factSearchTesting.value) return
  factSearchTesting.value = true
  factSearchTestResult.value = null
  retrievalError.value = ''
  try {
    if (factSearchKeyInput.value.trim()) {
      factSearch.value = await saveFactSearchConfig({
        provider: factSearch.value.provider,
        base_url: factSearch.value.base_url.trim(),
        api_key: factSearchKeyInput.value.trim(),
      })
      factSearchKeyInput.value = ''
    }
    factSearchTestResult.value = await testFactSearchConfig(
      factSearch.value.provider,
      factSearch.value.base_url.trim(),
    )
  } catch (err) {
    factSearchTestResult.value = { ok: false, ms: 0, detail: errorMessage(err) }
  } finally {
    factSearchTesting.value = false
  }
}

async function saveCompatEndpoint(clearKey = false) {
  if (compatSaving.value) return
  compatSaving.value = true
  error.value = ''
  notice.value = ''
  try {
    compat.value = await saveCompatConfig({
      base_url: compat.value.base_url,
      label: compat.value.label,
      api_key: clearKey ? null : (apiKeyInput.value.trim() || null),
      clear_key: clearKey,
    })
    apiKeyInput.value = ''
    notice.value = clearKey
      ? '已从系统凭据存储移除 API Key。'
      : `已保存端点配置（${compat.value.is_local ? '本机 loopback 服务' : 'HTTPS 云端服务'}）。`
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    compatSaving.value = false
  }
}

async function refreshModels(codexPath: string | null = null) { // 刷新已选安装或预览另一个安装的目录。
  const target = provider.value
  probing.value = true
  error.value = ''
  notice.value = ''
  try {
    if (target === 'openai_compat') {
      await saveCompatEndpoint(false)
    }
    let next = await probeEngine(target, codexPath) // 优先读取暂选安装的模型。
    if (target === 'codex' && codexPath && next.codex_path !== codexPath) { // 处理安装已卸载或发生变化的情况。
      error.value = '所选 Codex CLI 已不可用，已重新检测本机安装。' // 说明选择回退的原因。
      next = await probeEngine(target) // 重新获取仍然可用的安装。
    } // 更新设置所显示的模型目录。
    statuses.value[target] = next // 将目录和实际安装一起显示。
    if (target === 'codex' && codexPath && next.models.length && !selectedModel.value) { // 原模型不在新目录时切回默认。
      model.value = '' // 清除旧安装的模型选择。
      effort.value = '' // 推理强度随模型重置。
    } // 新目录仍支持原模型时保留它。
    if (selectedModel.value && !efforts.value.includes(effort.value)) effort.value = ''
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    probing.value = false
  }
}

function changeCodexInstallation(event: Event) { // 选择路径后发起目录预览。
  const select = event.currentTarget as HTMLSelectElement // 读取本次选择的安装。
  const path = select.value // 在探测前取得选项的路径。
  select.value = statuses.value.codex?.codex_path ?? '' // 等目录返回后再切换显示。
  void refreshModels(path) // 实际研究在保存后才使用该安装。
} // 保持选择与目录同步。

async function changeWorkBuddyLogin(start: boolean) {
  if (workBuddyAuthBusy.value) return
  workBuddyAuthBusy.value = true
  error.value = ''
  notice.value = ''
  try {
    const loginStatus = await (start ? startWorkBuddyLogin() : endWorkBuddyLogin())
    statuses.value.workbuddy = { installed: true, ...loginStatus }
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    workBuddyAuthBusy.value = false
  }
}

watch([provider, loading], ([current, pending]) => {
  if (current === 'workbuddy' && !pending && !probing.value) void refreshModels()
})

watch([provider, loading, tab], ([current, pending, activeTab]) => { // 首次打开 Codex 引擎页时自动探测。
  if (current === 'codex' && activeTab === 'engine' && !pending && !probing.value && !statuses.value.codex) void refreshModels() // 有结果时保留现有选择。
}) // 与其他提供方共用原有加载状态。

async function pollWorkBuddyLogin() {
  if (disposed || provider.value !== 'workbuddy' || statuses.value.workbuddy?.login_state !== 'pending') return
  if (!workBuddyAuthBusy.value && !probing.value) {
    try {
      const next = await probeEngine('workbuddy')
      if (statuses.value.workbuddy?.login_state === 'pending' && !workBuddyAuthBusy.value) {
        statuses.value.workbuddy = next
      }
    } catch (failure) {
      error.value = errorMessage(failure)
    }
  }
  if (!disposed && provider.value === 'workbuddy' && statuses.value.workbuddy?.login_state === 'pending') {
    loginTimer = setTimeout(() => { void pollWorkBuddyLogin() }, 1200)
  }
}

watch(() => [provider.value, statuses.value.workbuddy?.login_state], () => {
  clearTimeout(loginTimer)
  if (provider.value === 'workbuddy' && statuses.value.workbuddy?.login_state === 'pending') {
    loginTimer = setTimeout(() => { void pollWorkBuddyLogin() }, 1200)
  }
})

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(loginTimer)
})

async function saveEngine() {
  if (probing.value || saving.value || loading.value || missingWorkBuddyModel.value) return
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    if (provider.value === 'openai_compat') {
      compat.value = await saveCompatConfig({
        base_url: compat.value.base_url,
        label: compat.value.label,
        api_key: apiKeyInput.value.trim() || null,
        clear_key: false,
      })
      apiKeyInput.value = ''
    }
    const codexPath = provider.value === 'codex' ? status.value?.codex_path : null // 单个安装由探测自动选中。
    settings.value = await saveEngineSettings(provider.value, model.value.trim() || null, effort.value || null, codexPath) // 安装和统一首选引擎一起生效。
    notice.value = `已保存 ${names[provider.value]} 作为首选引擎。`
    emit('updated', settings.value)
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

</script>

<template>
  <DialogFrame title="AI 引擎" :busy="saving || compatSaving" wide @close="emit('close')">
    <div class="segmented" style="width: 100%;" role="tablist" aria-label="引擎配置分页">
      <button type="button" class="segmented-btn" style="flex: 1; justify-content: center;" role="tab" :aria-selected="tab === 'engine'" @click="tab = 'engine'">
        <Cpu aria-hidden="true" />引擎与模型
      </button>
      <button type="button" class="segmented-btn" style="flex: 1; justify-content: center;" role="tab" :aria-selected="tab === 'retrieval'" @click="tab = 'retrieval'">
        <Search aria-hidden="true" />检索与考据
      </button>
      <button type="button" class="segmented-btn" style="flex: 1; justify-content: center;" role="tab" :aria-selected="tab === 'usage'" @click="tab = 'usage'; void refreshUsage()">
        <Activity aria-hidden="true" />调用记录
      </button>
    </div>

    <!-- Tab 1: Engine & Model -->
    <form v-if="tab === 'engine'" class="form-grid" @submit.prevent="saveEngine">
      <div class="field">
        <label class="field-label" for="engine-provider">模型接入方式</label>
        <select id="engine-provider" v-model="provider" class="select" :disabled="loading || probing || saving || workBuddyAuthBusy">
          <option value="codex">Codex（本机 CLI）</option>
          <option value="workbuddy">WorkBuddy（桌面版或兼容 CLI）</option>
          <option value="openai_compat">OpenAI 兼容 API / 本地模型（Ollama / LM Studio / 自定义 HTTPS）</option>
        </select>
        <p v-if="settings.active" class="field-help">当前已保存的首选引擎：{{ names[settings.active] }}。</p>
      </div>

      <template v-if="provider === 'openai_compat'">
        <div class="field">
          <label class="field-label" for="compat-url">服务端点 Base URL</label>
          <input
            id="compat-url"
            v-model="compat.base_url"
            class="input mono"
            placeholder="例如 http://127.0.0.1:11434/v1 或 https://api.openai.com/v1"
            :disabled="loading || probing || saving"
          />
          <span class="field-help">
            本机回环端点支持离线研究。远程端点使用 HTTPS，任务会将预览的内容发送至该端点。
          </span>
        </div>

        <div class="field">
          <div style="display: flex; align-items: center; justify-content: space-between;">
            <label class="field-label" for="compat-key">API Key（可选，系统钥匙串加密保存）</label>
            <span class="badge" :class="compat.has_api_key ? 'badge-success' : 'badge-neutral'">
              <KeyRound style="width: 12px; height: 12px;" aria-hidden="true" />
              {{ compat.has_api_key ? '已存于系统凭据库' : '未配置密钥（本地模型可留空）' }}
            </span>
          </div>
          <div style="display: flex; gap: 8px;">
            <input
              id="compat-key"
              v-model="apiKeyInput"
              class="input mono"
              type="password"
              autocomplete="off"
              :placeholder="compat.has_api_key ? '留空保持已存密钥，输入新值可更新…' : '输入 API Key（绝不写入 SQLite 或备份）'"
              :disabled="loading || probing || saving || !compat.keychain_available"
            />
            <button
              v-if="compat.has_api_key"
              class="btn btn-sm btn-danger"
              type="button"
              :disabled="compatSaving"
              title="从系统钥匙串移除密钥"
              @click="saveCompatEndpoint(true)"
            >
              <Trash2 aria-hidden="true" />清除
            </button>
          </div>
          <span v-if="!compat.keychain_available" class="field-help" style="color: var(--danger-ink);">
            当前环境系统凭据存储不可用，Subtext 不会以明文落盘保存 API Key。
          </span>
        </div>
      </template>

      <p v-else-if="provider === 'codex'" class="field-help">
        使用本机 <code>codex login</code> 管理登录状态；Subtext 不读取也不保存账号凭据。
      </p>
      <p v-else class="field-help">
        WorkBuddy Lite 通过浏览器登录，会话在退出 Subtext 时结束。模型选项来自 WorkBuddy 当前账号。
      </p>

      <!-- 有多个可用安装时才显示选择器。 -->
      <div v-if="provider === 'codex' && codexInstallations.length > 1" class="field">
        <!-- 用版本和路径区分各个安装。 -->
        <label class="field-label" for="codex-installation">Codex CLI 安装</label>
        <!-- 探测和保存期间锁定选择。 -->
        <select id="codex-installation" :value="status?.codex_path" class="select mono" :disabled="probing || saving" @change="changeCodexInstallation">
          <!-- 选项值使用本机安装路径。 -->
          <option v-for="path in codexInstallations" :key="path" :value="path">{{ status?.codex_versions?.[path] ? `${status.codex_versions[path]} · ${path}` : path }}</option>
        </select><!-- 安装列表结束。 -->
      </div><!-- 多安装选择区域结束。 -->

      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
        <button v-if="provider === 'workbuddy' && status?.login_state === 'required'"
          class="btn btn-sm btn-primary" type="button" :disabled="workBuddyAuthBusy || probing || saving" @click="changeWorkBuddyLogin(true)">
          <KeyRound aria-hidden="true" />登录 WorkBuddy
        </button>
        <button v-if="provider === 'workbuddy' && (status?.login_state === 'pending' || status?.login_state === 'ready')"
          class="btn btn-sm btn-ghost" type="button" :disabled="workBuddyAuthBusy || saving" @click="changeWorkBuddyLogin(false)">
          {{ status.login_state === 'pending' ? '取消登录' : '退出 WorkBuddy 登录' }}
        </button>
        <!-- 刷新时继续读取当前选择的安装。 -->
        <button class="btn btn-sm btn-secondary" type="button" :disabled="loading || probing || saving" @click="refreshModels(status?.codex_path ?? null)">
          <RefreshCw :class="{ spin: probing }" aria-hidden="true" />
          {{ probing ? '正在连接探测…' : provider === 'openai_compat' ? '测试连接并读取模型' : '刷新模型目录' }}
        </button>
        <span v-if="status" class="field-help" role="status">
          {{ status.detail || (status.models.length ? `已检测到 ${status.models.length} 个可用模型。` : '未返回可选模型。') }}
        </span>
      </div>

      <div class="field">
        <label class="field-label" for="engine-model">模型标识</label>
        <input
          v-if="provider === 'openai_compat' && !status?.models.length"
          id="engine-model"
          v-model="model"
          class="input mono"
          placeholder="例如 qwen2.5:14b、gpt-4.1-mini、deepseek-chat"
          :disabled="loading || saving || probing"
        />
        <select v-else id="engine-model" v-model="model" class="select" :disabled="loading || saving || probing" @change="effort = ''">
          <option value="">{{ provider === 'openai_compat' ? '请选择模型…' : '使用引擎默认' }}</option>
          <option v-if="model && !selectedModel" :value="model">{{ model }}（已保存）</option>
          <option v-for="item in status?.models" :key="item.id" :value="item.id">
            {{ modelOptionLabel(item) }}
          </option>
        </select>
        <p v-if="selectedModel && selectedModel.label !== selectedModel.id" class="field-help mono">
          模型 ID：{{ selectedModel.id }}
        </p>
        <p v-if="missingWorkBuddyModel" class="field-help" role="status">已保存的模型不在当前目录，请重新选择。</p>
      </div>

      <div v-if="provider !== 'openai_compat' && (efforts.length || effort)" class="field">
        <label class="field-label" for="engine-effort">推理强度</label>
        <select id="engine-effort" v-model="effort" class="select" :disabled="saving || probing">
          <option value="">使用模型默认</option>
          <option v-if="effort && !efforts.includes(effort)" :value="effort">{{ effort }}（已保存）</option>
          <option v-for="item in efforts" :key="item" :value="item">{{ item }}</option>
        </select>
      </div>

      <div v-if="error" class="callout callout-danger" role="alert">{{ error }}</div>
      <div v-if="notice" class="callout callout-success" role="status">{{ notice }}</div>
      <div class="dialog-actions">
        <button class="btn btn-primary" type="submit" :disabled="loading || saving || probing || workBuddyAuthBusy || missingWorkBuddyModel">
          {{ saving ? '正在保存…' : '保存引擎偏好' }}
        </button>
      </div>
    </form>

    <!-- Tab 2: Retrieval & Fact Search -->
    <form v-else-if="tab === 'retrieval'" class="form-grid" @submit.prevent="saveRetrieval">
      <div class="point-card">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
          <strong style="font-size: 13px;">语义检索向量引擎</strong>
          <span class="field-help">与 SQLite FTS5 词法融合；切换模型后不混用旧向量空间</span>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
          <select
            :value="embedConfig.backend === 'openai_compat' ? 'openai_compat' : 'local_bge'"
            class="select"
            :disabled="retrievalSaving"
            @change="embedConfig.backend = (($event.target as HTMLSelectElement).value as EmbeddingConfig['backend'])"
          >
            <option value="local_bge">内置 BGE-Small 中文向量（默认 · 纯离线）</option>
            <option value="openai_compat">OpenAI 兼容 / 本地 Ollama 向量模型</option>
          </select>
          <input
            v-if="embedConfig.backend === 'openai_compat'"
            v-model="embedModelInput"
            class="input mono"
            :disabled="retrievalSaving"
            placeholder="例如 bge-m3 / nomic-embed-text"
          />
          <input
            v-else
            class="input mono"
            value="bge-small-zh-v1.5-int8"
            disabled
          />
        </div>
      </div>

      <div class="point-card">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
          <strong style="font-size: 13px; display: inline-flex; align-items: center; gap: 5px;">
            <Globe style="width: 14px; height: 14px;" aria-hidden="true" />史实 / 典故 / 原型考据搜索源
          </strong>
          <span class="field-help">仅在研究侧栏手动点亮「史实/原型」开关时调用</span>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
          <select
            :value="factSearch.provider"
            class="select"
            :disabled="retrievalSaving || factSearchTesting"
            @change="factSearch.provider = (($event.target as HTMLSelectElement).value as FactSearchProvider); factSearchTestResult = null"
          >
            <option value="builtin_humanities">内置免费人文专库（CBDB + 百科 + 维基 + OpenAlex）</option>
            <option value="bocha">博查 Bocha AI Search（国内直连 + 内置人文库）</option>
            <option value="tavily">Tavily AI Search（全网清洗 + 内置人文库）</option>
            <option value="exa">Exa 语义搜索（全网深度 + 内置人文库）</option>
            <option value="searxng">自建 SearXNG 实例（+ 内置人文库）</option>
          </select>
          <input
            v-if="factSearch.provider === 'bocha' || factSearch.provider === 'tavily' || factSearch.provider === 'exa'"
            v-model="factSearchKeyInput"
            type="password"
            class="input mono"
            :disabled="retrievalSaving || factSearchTesting || !factSearch.keychain_available"
            :placeholder="factSearch.has_api_key ? '已存系统钥匙串（留空保持不变）' : '输入搜索 API Key（存系统钥匙串）'"
          />
          <input
            v-else-if="factSearch.provider === 'searxng'"
            v-model="factSearch.base_url"
            class="input mono"
            :disabled="retrievalSaving || factSearchTesting"
            placeholder="例如 http://127.0.0.1:8080"
          />
          <input
            v-else
            class="input"
            value="免 API Key 开箱即用"
            disabled
          />
        </div>
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
          <span class="field-help">
            <template v-if="factSearch.provider === 'builtin_humanities'">
              默认覆盖历代人物（CBDB）、典故词条（百度百科/维基文库）、时代背景（维基百科）与学术论文摘要（OpenAlex）。
            </template>
            <template v-else-if="factSearch.provider === 'searxng'">
              支持本机 loopback 或 HTTPS 自建实例；外部考据结果仅作当前轮次快照展示，不写入原著正文知识。
            </template>
            <template v-else>
              API Key 仅存于系统钥匙串，不入数据库或备份；自动联动免费人文专库与全网深度原型检索。
            </template>
          </span>
          <div style="display: flex; align-items: center; gap: 6px;">
            <button
              v-if="factSearch.has_api_key && factSearch.provider !== 'builtin_humanities' && factSearch.provider !== 'searxng'"
              type="button"
              class="btn btn-sm btn-ghost"
              :disabled="retrievalSaving || factSearchTesting"
              @click="clearFactSearchKey"
            >
              <Trash2 style="width: 12px; height: 12px;" aria-hidden="true" />清除 Key
            </button>
            <button
              type="button"
              class="btn btn-sm btn-secondary"
              :disabled="retrievalSaving || factSearchTesting"
              @click="runFactSearchTest"
            >
              <RefreshCw :class="{ spin: factSearchTesting }" style="width: 12px; height: 12px;" aria-hidden="true" />
              {{ factSearchTesting ? '测试中…' : '测试连接' }}
            </button>
          </div>
        </div>
        <p
          v-if="factSearchTestResult"
          class="field-help"
          :style="factSearchTestResult.ok ? 'color: var(--success); margin: 0;' : 'color: var(--danger); margin: 0;'"
          role="status"
        >
          {{ factSearchTestResult.detail }}
        </p>
      </div>

      <div v-if="retrievalError" class="callout callout-danger" role="alert">{{ retrievalError }}</div>
      <div v-if="retrievalNotice" class="callout callout-success" role="status">{{ retrievalNotice }}</div>

      <div class="dialog-actions">
        <button class="btn btn-primary" type="submit" :disabled="retrievalSaving">
          {{ retrievalSaving ? '正在保存…' : '保存检索与考据配置' }}
        </button>
      </div>
    </form>

    <section v-else class="form-grid" aria-label="本地调用统计">
      <div v-if="usageError" class="callout callout-danger">{{ usageError }}</div>
      <p v-if="usageLoading && !usage" class="field-help">正在读取本机调用统计…</p>
      <template v-else-if="usage">
        <div class="stats-row">
          <div class="stat-tile">
            <span class="stat-value tabular">{{ usage.today_calls.toLocaleString('zh-CN') }} 次</span>
            <span class="stat-label">今日模型调用（UTC）</span>
          </div>
          <div class="stat-tile">
            <TokenCount :value="reportedTotal" class="stat-value tabular" />
            <span class="stat-label">累计已上报用量</span>
          </div>
          <div class="stat-tile">
            <span class="stat-value tabular">{{ usage.total_calls.toLocaleString('zh-CN') }} 次</span>
            <span class="stat-label">累计模型调用</span>
          </div>
        </div>

        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
          <p class="field-help" style="margin: 0;">
            <template v-if="usage.unknown_calls">{{ usage.unknown_calls }} 次调用未完整上报 · </template>仅统计 Subtext 发起的模型调用
          </p>
          <button class="btn btn-sm btn-ghost" type="button" :disabled="usageLoading" @click="refreshUsage">刷新</button>
        </div>

        <div v-if="usage.providers.length" style="display: grid; gap: 6px;">
          <div v-for="item in usage.providers" :key="item.provider" class="point-card">
            <strong>{{ names[item.provider as Provider] || item.provider }}</strong>
            <p class="field-help">
              {{ item.calls }} 次 · 输入 <TokenCount :value="item.prompt_tokens" /> / 输出 <TokenCount :value="item.completion_tokens" />
              <template v-if="item.unknown_calls"> · {{ item.unknown_calls }} 次未完整上报</template>
            </p>
          </div>
        </div>

        <div v-if="!usage.recent.length" class="rail-empty">暂无已记录的模型调用。</div>
        <div v-else style="display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow-y: auto;">
          <div
            v-for="(item, idx) in usage.recent"
            :key="idx"
            class="point-card"
            style="padding: 9px 12px; flex-direction: row; align-items: center; justify-content: space-between;"
          >
            <div>
              <strong style="font-size: 12.5px;">
                {{ names[item.provider as Provider] || item.provider }} · {{ item.model || '默认模型' }}
              </strong>
              <p class="field-help">
                {{ item.recorded_at }} · {{ item.task_kind }}
                · 输入 <TokenCount :value="item.prompt_tokens" /> / 输出 <TokenCount :value="item.completion_tokens" />
              </p>
            </div>
            <div style="display: flex; align-items: center; gap: 6px;">
              <span class="badge badge-neutral tabular">{{ item.calls }} 次</span>
              <span class="badge" :class="item.status === 'completed' ? 'badge-success' : 'badge-warn'">
                {{ item.status }}
              </span>
            </div>
          </div>
        </div>
      </template>
    </section>
  </DialogFrame>
</template>
