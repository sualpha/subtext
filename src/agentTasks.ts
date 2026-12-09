import { invoke } from '@tauri-apps/api/core'

export type AgentTaskKind = 'research_turn' | 'cross_work' | 'knowledge_build' | 'topic_map' | 'wiki_compile' | 'passage' | 'chapter_guide' | 'book_sync' | 'semantic_index'
export type AgentTaskState = 'queued' | 'running' | 'paused' | 'partial' | 'done' | 'failed' | 'cancelled' | 'interrupted'

export interface AgentTask {
  task_id: string
  kind: AgentTaskKind
  document_id: string | null
  snapshot_hash: string | null
  snapshots?: Record<string, string> | null
  label: string
  state: AgentTaskState
  exit_reason: string | null
  resumable: number
  updated_at: string
  started_at: string | null
  progress: { phase?: string; done?: number; total?: number; verified_quotes?: number } | null
}

export interface AgentSuggestion {
  suggestion_id: string
  document_id: string | null
  snapshot_hash: string | null
  title: string
  detail: string
  action_kind: 'open_knowledge_build' | 'open_wiki_compile' | 'open_task_center'
  action_args: { first_chapter?: number; new_chapters?: number; scope_start?: number }
}

export interface AgentResume {
  task_id?: string
  kind: AgentTaskKind
  document_id: string | null
  snapshot_hash: string | null
  payload: {
    document_ids?: string[]
    session_id?: string
    question?: string
    scope_kind?: 'full_book' | 'chapter'
    scope_start?: number
    scope_end?: number
    scope_label?: string
    depth?: 'quick' | 'deep'
    strategy_mode?: 'auto' | 'full' | 'wiki' | 'rag' | 'rlm' | 'exhaustive'
    include_external_refs?: boolean
    enable_web_fact_check?: boolean
    attached_range?: { start_offset: number; end_offset: number }
    start_offset?: number
    end_offset?: number
    selection_only?: boolean
    recheck_study_id?: string
    chapter_indices?: number[]
    focus_aspect?: string
    sub_id?: string
  }
  grant: { routes?: { provider?: string; model?: string; effort?: string; endpoint?: string }[] } | null
}

export const agentTaskLabels: Record<AgentTaskKind, string> = {
  research_turn: '文学研究', cross_work: '多书研究', knowledge_build: '知识抽取', topic_map: '主题导图',
  wiki_compile: 'Wiki 预编译', passage: '片段解读', chapter_guide: '本页导览', book_sync: '书源下载', semantic_index: '检索索引构建', // 沿用任务类型与历史记录，界面显示当前导览范围。
}

export const agentRouterEnabled = () => invoke<boolean>('agent_router_enabled')
export const agentListTasks = () => invoke<AgentTask[]>('agent_list_tasks')
export const agentDeleteTask = (taskId: string) => invoke<void>('agent_delete_task', { taskId }) // 删除指定的非活动任务记录。
export const agentCancelTask = (taskId: string) => invoke<void>('agent_cancel_task', { taskId })
export const agentResumeTask = (taskId: string) => invoke<AgentResume>('agent_resume_task', { taskId })
export const agentListSuggestions = () => invoke<AgentSuggestion[]>('agent_list_suggestions')
export const agentAckSuggestion = (suggestionId: string, action: 'accepted' | 'dismissed' | 'mute') =>
  invoke<void>('agent_ack_suggestion', { suggestionId, action })
