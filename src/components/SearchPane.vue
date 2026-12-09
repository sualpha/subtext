<script setup lang="ts">
import { Database, Loader2, Search, Sparkles } from '@lucide/vue'
import { listen } from '@tauri-apps/api/event'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  buildSemanticIndex, retryLocalSemanticIndex, semanticIndexStatus, semanticSearchDocument,
  type SemanticHit, type SemanticIndexStatus, type SemanticSearchResult,
} from '../integrations'
import { chapterAt, errorMessage, type Catalog, type Match, type SearchResult } from '../library'

const props = defineProps<{
  documentId: string
  available: boolean
  result: SearchResult | null
  catalog: Catalog | null
  selectedMatch: Match | null
  searching: boolean
  reading: boolean
  error: string
}>()

const emit = defineEmits<{ search: [query: string]; select: [match: Match]; analyze: [] }>()

const mode = ref<'exact' | 'semantic'>('exact')
const query = ref('')

const semStatus = ref<SemanticIndexStatus | null>(null)
const semResult = ref<SemanticSearchResult | null>(null)
const semSearching = ref(false)
const semBuilding = ref(false)
const semError = ref('')
let semSearchReq = 0
let semStatusReq = 0
let unlistenIndex: (() => void) | null = null

const matches = computed(() => (props.result?.matches ?? []).map(match => ({
  match,
  chapter: chapterAt(props.catalog, match.start_offset)?.title,
})))

const semHits = computed(() => (semResult.value?.results ?? []).map(hit => ({
  hit,
  chapter: hit.chapter || chapterAt(props.catalog, hit.start_offset)?.title,
})))

const canAnalyzeSelected = computed(() => {
  if (!props.selectedMatch) return false
  if (mode.value === 'exact') {
    return matches.value.some(({ match }) =>
      match.start_offset === props.selectedMatch?.start_offset && match.end_offset === props.selectedMatch?.end_offset,
    )
  }
  return semHits.value.some(({ hit }) =>
    hit.start_offset === props.selectedMatch?.start_offset && hit.end_offset === props.selectedMatch?.end_offset,
  )
})

async function refreshSemStatus() {
  if (!props.documentId) {
    semStatus.value = null
    return
  }
  const req = ++semStatusReq
  try {
    const st = await semanticIndexStatus(props.documentId)
    if (req === semStatusReq) semStatus.value = st
  } catch (err) {
    if (req === semStatusReq) semError.value = errorMessage(err)
  }
}

watch(() => [props.documentId, mode.value] as const, () => {
  if (mode.value === 'semantic') {
    semError.value = ''
    void refreshSemStatus()
  }
})

watch(() => props.documentId, () => {
  semResult.value = null
  semError.value = ''
})

onMounted(async () => {
  try {
    unlistenIndex = await listen<string>('semantic-index-changed', (event) => {
      if (event.payload === props.documentId && mode.value === 'semantic') {
        void refreshSemStatus()
      }
    })
  } catch {
    // 非 Tauri 环境忽略事件监听
  }
})

onBeforeUnmount(() => {
  unlistenIndex?.()
})

async function submitSearch() {
  const clean = query.value.trim()
  if (!clean || !props.available) return
  if (mode.value === 'exact') {
    emit('search', clean)
    return
  }
  if (!props.documentId || semSearching.value) return
  const req = ++semSearchReq
  semSearching.value = true
  semError.value = ''
  semResult.value = null
  try {
    const status = await semanticIndexStatus(props.documentId)
    if (req !== semSearchReq) return
    semStatus.value = status
    const found = await semanticSearchDocument(props.documentId, clean, status.external_endpoint, 16)
    if (req === semSearchReq) semResult.value = found
  } catch (err) {
    if (req === semSearchReq) semError.value = errorMessage(err)
  } finally {
    if (req === semSearchReq) semSearching.value = false
  }
}

async function runBuildSemantic() {
  if (!props.documentId || semBuilding.value || semStatus.value?.building) return
  semBuilding.value = true
  semError.value = ''
  try {
    if (semStatus.value?.retry_local) {
      await retryLocalSemanticIndex(props.documentId)
      await refreshSemStatus()
    } else {
      const built = await buildSemanticIndex(props.documentId, semStatus.value?.external_endpoint ?? null)
      semStatus.value = built
    }
  } catch (err) {
    semError.value = errorMessage(err)
  } finally {
    semBuilding.value = false
  }
}

function selectSemanticHit(hit: SemanticHit) {
  emit('select', {
    start_offset: hit.start_offset,
    end_offset: hit.end_offset,
    match: hit.quote || hit.snippet.slice(0, 40),
    before: '',
    after: '',
  })
}

defineExpose({
  runExactSearch(q: string) {
    mode.value = 'exact'
    query.value = q
    if (q.trim()) emit('search', q.trim())
  },
})
</script>

<template>
  <div class="search-sidebar-body">
    <div style="display: flex; gap: 6px; margin-bottom: 8px;" role="tablist" aria-label="检索模式">
      <button
        type="button"
        role="tab"
        :aria-selected="mode === 'exact'"
        class="btn btn-sm"
        :class="mode === 'exact' ? 'btn-soft' : 'btn-ghost'"
        style="flex: 1;"
        @click="mode = 'exact'"
      >
        精确搜索
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="mode === 'semantic'"
        class="btn btn-sm"
        :class="mode === 'semantic' ? 'btn-soft' : 'btn-ghost'"
        style="flex: 1;"
        @click="mode = 'semantic'"
      >
        混合语义
      </button>
    </div>

    <form class="search-box" role="search" @submit.prevent="submitSearch">
      <input
        v-model="query"
        class="input"
        type="search"
        :aria-label="mode === 'exact' ? '关键词或原句精确搜索' : '按剧情、心理或意象语义检索'"
        :placeholder="mode === 'exact' ? '精确搜索关键词、单字或原句…' : '按剧情、心理、氛围或意象描述搜索…'"
        :maxlength="mode === 'exact' ? 128 : 200"
        :disabled="!available"
      />
      <button
        type="submit"
        class="btn btn-primary btn-icon"
        aria-label="执行搜索"
        :disabled="!available || (mode === 'exact' ? searching : semSearching) || !query.trim()"
      >
        <Search aria-hidden="true" />
      </button>
    </form>

    <p v-if="!available" class="field-help">打开一部作品后，即可在本机执行毫秒级确定性精确检索与混合语义检索。</p>

    <!-- Exact Search View -->
    <template v-else-if="mode === 'exact'">
      <p v-if="searching" class="field-help" role="status">正在检索原文快照…</p>
      <div v-else-if="error" class="callout callout-danger" role="alert">{{ error }}</div>
      <template v-else-if="result">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
          <span class="badge badge-neutral tabular" role="status">
            {{ result.truncated ? `显示前 ${result.matches.length} 处匹配` : `共 ${result.matches.length} 处匹配` }}
          </span>
          <button
            v-if="canAnalyzeSelected"
            class="btn btn-sm btn-soft"
            type="button"
            :disabled="reading"
            @click="emit('analyze')"
          >
            <Sparkles aria-hidden="true" />解读命中片段
          </button>
        </div>

        <p v-if="!result.matches.length" class="field-help" style="padding: 12px 2px;">
          未在当前版本中找到完全一致的文字。可尝试缩短关键词、切换上方「混合语义」，或在「AI 研究」直接按剧情与意象查找。
        </p>
        <div v-else class="search-list">
          <button
            v-for="{ match, chapter } in matches"
            :key="match.start_offset"
            class="search-hit"
            type="button"
            :disabled="reading"
            :aria-current="selectedMatch?.start_offset === match.start_offset ? 'true' : undefined"
            @click="emit('select', match)"
          >
            <span v-if="chapter" class="search-hit-chapter">{{ chapter }}</span>
            <span class="search-hit-snippet">
              <span>{{ match.before }}</span><mark>{{ match.match }}</mark><span>{{ match.after }}</span>
            </span>
          </button>
        </div>
      </template>
      <div v-else class="rail-empty" style="margin-top: 12px;">
        支持中文一至二字精确检索与原句定位。<br />点击任意命中可跳回原文高亮并保留续读位置。
      </div>
    </template>

    <!-- Hybrid Semantic Search View -->
    <template v-else>
      <div
        v-if="semStatus && (semStatus.status !== 'ready' || semStatus.building)"
        class="point-card"
        style="margin-top: 6px; padding: 10px 12px; gap: 8px;"
      >
        <p class="field-help" style="margin: 0;">
          <template v-if="semStatus.building || semBuilding">正在本机后台构建混合语义索引…</template>
          <template v-else-if="semStatus.status === 'incompatible'">{{ semStatus.incompatible_reason }}</template>
          <template v-else>当前版本尚未构建混合语义索引（本机离线，不改写原文坐标）。</template>
        </p>
        <p v-if="semStatus.external_endpoint" class="field-help" style="margin: 0;">
          外部向量端点：{{ semStatus.external_endpoint }}
        </p>
        <button
          class="btn btn-sm btn-secondary"
          type="button"
          :disabled="semBuilding || semStatus.building"
          @click="runBuildSemantic"
        >
          <Loader2 v-if="semBuilding || semStatus.building" class="spin" aria-hidden="true" />
          <Database v-else aria-hidden="true" />
          {{ semStatus.status === 'incompatible' ? '安全重建索引' : '构建混合语义索引' }}
        </button>
      </div>

      <p v-if="semSearching" class="field-help" role="status">正在融合语义向量与词法相关性…</p>
      <div v-else-if="semError" class="callout callout-danger" role="alert">{{ semError }}</div>
      <template v-else-if="semResult">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
          <span class="badge badge-neutral tabular" role="status">
            召回 {{ semResult.results.length }} 段相关片段
          </span>
          <button
            v-if="canAnalyzeSelected"
            class="btn btn-sm btn-soft"
            type="button"
            :disabled="reading"
            @click="emit('analyze')"
          >
            <Sparkles aria-hidden="true" />解读命中片段
          </button>
        </div>

        <p class="field-help" style="margin: 4px 0 6px;">{{ semResult.disclaimer }}</p>

        <p v-if="!semResult.results.length" class="field-help" style="padding: 10px 2px;">
          未找到高度相关的原文片段，可换用更具体的动作、场景或情绪描述重试。
        </p>
        <div v-else class="search-list">
          <button
            v-for="{ hit, chapter } in semHits"
            :key="`${hit.start_offset}-${hit.end_offset}`"
            class="search-hit"
            type="button"
            :disabled="reading"
            :aria-current="selectedMatch?.start_offset === hit.start_offset ? 'true' : undefined"
            @click="selectSemanticHit(hit)"
          >
            <span style="display: flex; align-items: center; justify-content: space-between; gap: 6px; width: 100%;">
              <span class="search-hit-chapter">{{ chapter || '正文' }}</span>
              <span class="badge badge-neutral tabular" style="font-size: 11px;">
                {{ Math.round(hit.score * 100) }}%
              </span>
            </span>
            <span class="search-hit-snippet">{{ hit.snippet }}</span>
          </button>
        </div>
      </template>
      <div v-else class="rail-empty" style="margin-top: 12px;">
        结合本机中文语义向量（BGE-Small）与 FTS5 词法排序，支持按剧情、心境与意象跨字面查找。
      </div>
    </template>
  </div>
</template>
