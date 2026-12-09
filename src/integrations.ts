import { invoke } from '@tauri-apps/api/core'

export type Provider = 'codex' | 'workbuddy' | 'openai_compat'

interface Profile {
  model: string | null
  effort: string | null
}

export interface EngineSettings {
  active: Provider | null
  profiles: Partial<Record<Provider, Profile>>
}

export interface EngineStatus {
  installed: boolean
  logged_in: boolean | null
  detail?: string | null
  login_state?: 'required' | 'pending' | 'ready' | null
  models: { id: string; label: string; preferred: boolean; efforts: string[] }[]
}

export interface CompatConfig {
  base_url: string
  label: string
  is_local: boolean
  has_api_key: boolean
  keychain_available: boolean
}

export interface AiUsageRecord {
  recorded_at: string
  provider: string
  model: string | null
  task_kind: string
  calls: number
  status: string
  prompt_tokens?: number | null
  completion_tokens?: number | null
}

export interface AiUsageSummary {
  today_calls: number
  total_calls: number
  tokens_status: 'reported' | 'unknown' | string
  reported_prompt_tokens?: number
  reported_completion_tokens?: number
  recent: AiUsageRecord[]
}

export interface DocumentAiUsage {
  document_id: string
  calls: number
  prompt_tokens: number | null
  completion_tokens: number | null
  unknown_calls: number
}

export const loadEngineSettings = () => invoke<EngineSettings>('load_engine_settings')
export const probeEngine = (provider: Provider) => invoke<EngineStatus>('probe_engine', { provider })
export const startWorkBuddyLogin = () => invoke<Omit<EngineStatus, 'installed'>>('start_workbuddy_login')
export const endWorkBuddyLogin = () => invoke<Omit<EngineStatus, 'installed'>>('end_workbuddy_login')
export const saveEngineSettings = (provider: Provider, model: string | null, effort: string | null) =>
  invoke<EngineSettings>('save_engine_settings', { provider, model, effort })
export const loadCompatConfig = () => invoke<CompatConfig>('load_compat_config')
export const saveCompatConfig = (config: {
  base_url: string
  label?: string
  api_key?: string | null
  clear_key?: boolean
}) => invoke<CompatConfig>('save_compat_config', { config })
export const loadAiUsage = () => invoke<AiUsageSummary>('load_ai_usage')
export const loadDocumentAiUsage = (documentId: string) =>
  invoke<DocumentAiUsage>('load_document_ai_usage', { documentId })

export type TaskRole = 'companion' | 'research' | 'extraction' | 'verification' | 'subagent'

export interface TaskRouteEntry {
  provider: Provider | null
  model: string | null
  effort: string | null
}

export type TaskRouting = Record<TaskRole, TaskRouteEntry>

export interface EmbeddingConfig {
  backend: 'local_bge' | 'openai_compat' | 'local_tfidf'
  model: string
}

export type FactSearchProvider = 'builtin_humanities' | 'bocha' | 'tavily' | 'exa' | 'searxng'

export interface FactSearchConfig {
  provider: FactSearchProvider
  base_url: string
  has_api_key: boolean
  keychain_available: boolean
}

export interface FactSearchTestResult {
  ok: boolean
  ms: number
  detail: string
  channels?: string[]
}

export const loadFactSearchConfig = () => invoke<FactSearchConfig>('load_fact_search_config')
export const saveFactSearchConfig = (config: {
  provider: FactSearchProvider
  base_url?: string
  api_key?: string | null
  clear_key?: boolean
}) => invoke<FactSearchConfig>('save_fact_search_config', { config })
export const testFactSearchConfig = (provider?: FactSearchProvider, baseUrl?: string) =>
  invoke<FactSearchTestResult>('test_fact_search_config', { provider: provider ?? null, baseUrl: baseUrl ?? null })
export const openExternalUrl = (url: string) => invoke<void>('open_external_url', { url })

export interface SemanticIndexStatus {
  building?: boolean
  build_error?: string
  retry_local?: boolean
  external_endpoint: string | null
  status: 'ready' | 'not_built' | 'incompatible'
  backend: string
  model: string
  vector_dim?: number
  chunk_count: number
  dense_chunk_count?: number
  dense_ready?: boolean
  fts_ready?: boolean
  l1_enriched_count?: number
  created_at: string | null
  incompatible_reason: string | null
}

export interface SemanticHit {
  start_offset: number
  end_offset: number
  chapter: string | null
  score: number
  fts_score?: number
  dense_score?: number
  channels?: string[]
  snippet: string
  quote: string
}

export interface SemanticSearchResult {
  backend: string
  model: string
  channels?: string[]
  disclaimer: string
  results: SemanticHit[]
}

export const loadTaskRouting = () => invoke<TaskRouting>('load_task_routing')
export const saveTaskRouting = (routing: TaskRouting) => invoke<TaskRouting>('save_task_routing', { routing })
export const loadEmbeddingConfig = () => invoke<EmbeddingConfig>('load_embedding_config')
export const saveEmbeddingConfig = (backend: EmbeddingConfig['backend'], model?: string | null) =>
  invoke<EmbeddingConfig>('save_embedding_config', { backend, model: model || null })
export const semanticIndexStatus = (documentId: string) =>
  invoke<SemanticIndexStatus>('semantic_index_status', { documentId })
export const buildSemanticIndex = (documentId: string, expectedExternalEndpoint: string | null) =>
  invoke<SemanticIndexStatus>('build_semantic_index', { documentId, expectedExternalEndpoint })
export const retryLocalSemanticIndex = (documentId: string) =>
  invoke<void>('retry_local_semantic_index', { documentId })
export const semanticSearchDocument = (documentId: string, query: string, expectedExternalEndpoint: string | null, limit = 12) =>
  invoke<SemanticSearchResult>('semantic_search_document', { documentId, query, expectedExternalEndpoint, limit })
