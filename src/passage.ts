import { invoke, isTauriDesktop } from './utils/transport'
import { markdownQuote, shareCompanionMarkdown } from './utils/companionExport'
import type { Provider } from './integrations'
import type { TextRange } from './library'

export const MAX_PASSAGE_SELECTION = 700

export type PassageTarget = {
  documentId: string
  range: TextRange
  selectionOnly: boolean
} | {
  documentId: string
  recheckStudyId: string
}

export interface PassagePreview {
  document_id: string
  document_title: string
  selection_start: number
  selection_end: number
  selection_only?: true
  recheck_study_id?: string
  question?: string
  start_offset: number
  end_offset: number
  text: string
  preview_id: string
  provider: Provider
  model: string | null
  effort: string | null
  compat_base_url?: string | null
}

export interface PassagePoint {
  start_offset: number
  end_offset: number
  quote: string
  interpretation: string
}

export type StudyPoint = Omit<PassagePoint, 'quote'> & { quote: string | null }

export interface StudyReceipt {
  study_id: string
  saved_at: string
}

export interface StudySummary extends StudyReceipt {
  question: string
  provider: Provider
  removed_at: string | null
  recheck_of: string | null
}

export interface SavedStudy extends StudySummary {
  document_id: string
  model: string | null
  effort: string | null
  omitted: number
  points: StudyPoint[]
  rechecks: (StudyReceipt & { removed_at: string | null })[]
}

export const feedbackCategories = [
  { value: 'uncertain', label: '存疑' },
  { value: 'attribution', label: '归属错误' },
  { value: 'support', label: '证据不足' },
  { value: 'location', label: '引文定位错误' },
  { value: 'other', label: '其他错误' },
] as const

export interface FeedbackInput {
  category: typeof feedbackCategories[number]['value']
  note: string
}

export interface StudyEvidence {
  document_id: string
  filename: string | null
  chapter: string | null
  point: StudyPoint
  before: string
  after: string
  feedback: (FeedbackInput & { updated_at: string }) | null
}

export interface FeedbackExportTarget {
  document_id: string
  study_id: string
  point_index: number
  note: string | null
}

export interface FeedbackExportPreview {
  markdown: string
  preview_id: string
}

interface PassageResult {
  document_id: string
  preview_id: string
  points: PassagePoint[]
  attempts: number
  omitted: number
}

export type PassageStatus =
  | { state: 'running' | 'cancelling' | 'cancelled' }
  | { state: 'failed'; error: string }
  | { state: 'finished'; result: PassageResult }

export const previewPassage = (target: PassageTarget) => 'recheckStudyId' in target
  ? invoke<PassagePreview>('preview_study_recheck', { documentId: target.documentId, studyId: target.recheckStudyId })
  : invoke<PassagePreview>('preview_passage', {
    documentId: target.documentId, startOffset: target.range.start_offset, endOffset: target.range.end_offset,
    selectionOnly: target.selectionOnly,
  })

export const startPassage = (preview: PassagePreview, question: string, resumeTaskId?: string) =>
  invoke<number>('start_passage', {
    request: {
      document_id: preview.document_id,
      start_offset: preview.selection_start,
      end_offset: preview.selection_end,
      selection_only: preview.selection_only ?? false,
      recheck_study_id: preview.recheck_study_id ?? null,
      preview_id: preview.preview_id,
      resume_task_id: resumeTaskId,
      question,
      authorized: true,
    },
  })

export const passageStatus = (jobId: number) => invoke<PassageStatus>('passage_status', { jobId })
export const cancelPassage = (jobId: number) => invoke<void>('cancel_passage', { jobId })
export const savePassageStudy = (jobId: number) => invoke<StudyReceipt>('save_passage_study', { jobId })
export const listPassageStudies = (documentId: string, removed: boolean) =>
  invoke<StudySummary[]>('list_passage_studies', { documentId, removed })
export const getPassageStudy = (documentId: string, studyId: string) =>
  invoke<SavedStudy>('get_passage_study', { documentId, studyId })
export const getStudyEvidence = (documentId: string, studyId: string, pointIndex: number) =>
  invoke<StudyEvidence>('get_study_evidence', { documentId, studyId, pointIndex })
export const saveStudyFeedback = (documentId: string, studyId: string, pointIndex: number, feedback: FeedbackInput) =>
  invoke<NonNullable<StudyEvidence['feedback']>>('save_study_feedback', { documentId, studyId, pointIndex, feedback })
export const previewStudyFeedbackExport = (target: FeedbackExportTarget) =>
  invoke<FeedbackExportPreview>('preview_study_feedback_export', { target })
export const exportStudyFeedback = (target: FeedbackExportTarget, previewId: string) =>
  invoke<{ filename: string } | null>('export_study_feedback', { target, previewId })
export const setPassageStudyRemoved = (documentId: string, studyId: string, removed: boolean) =>
  invoke<{ removed_at: string | null }>('set_passage_study_removed', { documentId, studyId, removed })
export async function exportPassageStudy(documentId: string, studyId: string) {
  if (isTauriDesktop()) return invoke<{ filename: string } | null>('export_passage_study', { documentId, studyId })
  const study = await getPassageStudy(documentId, studyId)
  const points = study.points.flatMap(point => [
    `## 文学解读 · 原文码点 ${point.start_offset}–${point.end_offset}`,
    point.quote ? markdownQuote(point.quote) : '此处引文不可用。',
    point.interpretation,
  ])
  return shareCompanionMarkdown(`Subtext-片段解读-${studyId.slice(0, 8)}`, [
    `# ${study.question}`, `原文快照 ${documentId} · ${study.provider} ${study.model ?? ''}`,
    ...points,
    ...(study.omitted ? [`由于引文未通过核验，已省略 ${study.omitted} 条结果。`] : []),
  ].join('\n\n'))
}
