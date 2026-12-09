import { invoke } from '@tauri-apps/api/core'
import type {
  ResearchDeliverable, ResearchDepth, ResearchTraceStep, RlmProgressEvent, WebSourceEvidence,
} from './research'

export interface ExternalReferenceSummary {
  ref_id: string
  title: string
  ref_kind: 'commentary' | 'paper' | 'historical' | 'annotation'
  ref_kind_label: string
  author: string
  source_edition: string
  license_note: string
  applicable_scope: string
  filename: string
  text_hash: string
  char_count: number
  imported_at: string
  source_layer: 'external_opinion'
  linked_works: { document_id: string; title: string }[]
}

export interface CrossWorkCitation {
  source_kind: 'work' | 'reference'
  source_index: number
  work_index: number
  document_id: string
  ref_id: string | null
  work_title: string
  snapshot_hash: string
  start_offset: number
  end_offset: number
  quote_hash: string
  chapter: string | null
  quote: string | null
}

export interface CrossWorkReport {
  report_id: string
  group_id: string | null
  title: string
  question: string
  works: { document_id: string; title: string; snapshot_hash: string }[]
  references: {
    ref_id: string
    title: string
    ref_kind_label: string
    author: string
    snapshot_hash: string
  }[]
  provider: string
  model: string | null
  status: string
  summary: string
  limitations: string
  points: {
    dimension: string
    analysis: string
    citations: CrossWorkCitation[]
  }[]
  web_sources?: WebSourceEvidence[]
  trace?: ResearchTraceStep[]
  deliverable?: ResearchDeliverable
  omitted: number
  attempts: number
  created_at: string
}

export interface CrossWorkReportSummary {
  report_id: string
  group_id: string | null
  title: string
  question: string
  works: { document_id: string; title: string; snapshot_hash: string }[]
  references: {
    ref_id: string
    title: string
    ref_kind_label: string
    author: string
    snapshot_hash: string
  }[]
  status: string
  created_at: string
}

export type CrossWorkJobStatus =
  | { state: 'running' | 'cancelling'; phase?: string; trace?: ResearchTraceStep[]; rlm_progress?: RlmProgressEvent }
  | { state: 'cancelled' }
  | { state: 'failed'; error: string }
  | { state: 'finished'; report: CrossWorkReport }

export const listExternalReferences = (documentId?: string | null) =>
  invoke<ExternalReferenceSummary[]>('list_external_references', { documentId: documentId || null })

export const startCrossWork = (request: {
  resume_task_id?: string
  group_id?: string | null
  document_ids: string[]
  ref_ids: string[]
  question: string
  focus_keywords?: string
  depth?: ResearchDepth
  mode?: 'harness' | 'legacy'
  strategy_mode?: string
  enable_web_fact_check?: boolean
  preview_id?: string | null
  authorized: true
}) => invoke<number>('start_cross_work', { request })

export const crossWorkStatus = (jobId: number) =>
  invoke<CrossWorkJobStatus>('cross_work_status', { jobId })

export const cancelCrossWork = (jobId: number) =>
  invoke<void>('cancel_cross_work', { jobId })

export const listCrossWorkReports = (groupId?: string | null) =>
  invoke<CrossWorkReportSummary[]>('list_cross_work_reports', { groupId: groupId || null })

export const getCrossWorkReport = (reportId: string) =>
  invoke<CrossWorkReport>('get_cross_work_report', { reportId })

export const deleteCrossWorkReport = (reportId: string) =>
  invoke<{ deleted: boolean }>('delete_cross_work_report', { reportId })

export const exportCrossWorkReport = (reportId: string) =>
  invoke<{ filename: string } | null>('export_cross_work_report', { reportId })
