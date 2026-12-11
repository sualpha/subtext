import { CLAIM_TYPE_LABELS } from './research'
import { invoke, isTauriDesktop } from './utils/transport'
import { markdownQuote, shareCompanionFile, shareCompanionMarkdown } from './utils/companionExport'

export type TopicVisualForm =
  | 'tree'
  | 'radial'
  | 'org'
  | 'timeline'
  | 'flowchart'
  | 'fishbone'
  | 'cycle'
  | 'pyramid'
  | 'matrix'
  | 'network'

export interface VisualFormMeta {
  id: TopicVisualForm
  label: string
  short: string
  category: '层级发散' | '演进因果' | '闭环纵深' | '对照关联'
  desc: string
}

export const TOPIC_VISUAL_FORMS: VisualFormMeta[] = [
  { id: 'tree', label: '树状 · 思维导图', short: '树状导图', category: '层级发散', desc: '总分拆解、多维剖析、概念与论点层级' },
  { id: 'radial', label: '辐射状 · 中心发散', short: '辐射发散', category: '层级发散', desc: '围绕单一核心向四周多角度发散映射' },
  { id: 'org', label: '层级图 · 垂直结构树', short: '垂直层级', category: '层级发散', desc: '权力体系、家族世系、自顶向下支配架构' },
  { id: 'timeline', label: '线状 · 叙事时间轴', short: '线状时间轴', category: '演进因果', desc: '成长弧线、阶段演变、历史与旅程推进' },
  { id: 'flowchart', label: '流程状 · 因果推演', short: '因果流程', category: '演进因果', desc: '因果链条、条件分叉、行动决策与后果' },
  { id: 'fishbone', label: '鱼骨图 · 根因剖析', short: '鱼骨根因', category: '演进因果', desc: '拆解重大事件或悲剧背后的多条深层诱因' },
  { id: 'cycle', label: '环状 · 循环闭环', short: '环状闭环', category: '闭环纵深', desc: '心理/权力/宿命往复循环与反馈机制' },
  { id: 'pyramid', label: '金字塔 · 逐层递进', short: '金字塔', category: '闭环纵深', desc: '由表及里的深层剖析或价值认知阶梯' },
  { id: 'matrix', label: '面状 · 板块对照', short: '面状对照', category: '对照关联', desc: '二元对立、四象限立场与空间板块比较' },
  { id: 'network', label: '网状 · 主题关联', short: '网状关联', category: '对照关联', desc: '围绕单一主题的关键要素多向交织张力' },
]

export const VISUAL_FORM_MAP: Record<TopicVisualForm, VisualFormMeta> = Object.fromEntries(
  TOPIC_VISUAL_FORMS.map(m => [m.id, m]),
) as Record<TopicVisualForm, VisualFormMeta>

export interface TopicMapEvidence {
  document_id?: string
  source_kind?: 'work' | 'reference'
  ref_id?: string | null
  snapshot_hash?: string
  work_title?: string
  start_offset: number
  end_offset: number
  quote_hash: string
  quote: string
  chapter_index?: number
  chapter_title?: string
  valid?: boolean
}

export interface TopicMapNode {
  id: string
  parent_id: string | null
  label: string
  summary: string
  group: string
  step_order: number
  tag?: string
  claim_type: 'explicit_fact' | 'attribution' | 'inference' | 'interpretation'
  evidence: TopicMapEvidence[]
}

export interface TopicMapEdge {
  id: string
  source: string
  target: string
  label: string
  kind: 'hierarchy' | 'sequence' | 'cycle_step' | 'tension' | 'support' | 'contrast'
}

export interface TopicMapDimension {
  title: string
  summary: string
  key_tension?: string
  evidence: TopicMapEvidence[]
}

export interface TopicMapAnalysis {
  thesis?: string
  dimensions?: TopicMapDimension[]
  retrieval_coverage?: {
    strategy?: string
    semantic_used?: boolean
    window_count?: number
    covered_chapters?: number
    total_chapters?: number
    followup_keywords?: string[]
  }
}

export interface TopicMapRecord {
  map_id: string
  document_id: string
  snapshot_hash: string
  topic: string
  title: string
  visual_form: TopicVisualForm
  ai_recommended_form: TopicVisualForm
  form_reason: string
  analysis: TopicMapAnalysis
  nodes: TopicMapNode[]
  edges: TopicMapEdge[]
  stats: {
    node_count: number
    edge_count: number
    grounded_nodes: number
  }
  provider: string
  model: string
  created_at: string
  updated_at: string
}

export interface TopicMapSummary {
  map_id: string
  document_id: string
  snapshot_hash: string
  snapshot_matches: boolean
  topic: string
  title: string
  visual_form: TopicVisualForm
  ai_recommended_form: TopicVisualForm
  form_reason: string
  node_count: number
  grounded_nodes: number
  provider: string
  model: string
  created_at: string
  updated_at: string
}

export const listTopicMaps = (documentId: string) =>
  invoke<TopicMapSummary[]>('list_topic_maps', { documentId })

export const getTopicMap = (documentId: string, mapId: string) =>
  invoke<TopicMapRecord>('get_topic_map', { documentId, mapId })

export const deleteTopicMap = (documentId: string, mapId: string) =>
  invoke<{ deleted: boolean; map_id: string }>('delete_topic_map', { documentId, mapId })

export async function exportTopicMapMarkdown(documentId: string, mapId: string, suggestedName?: string) {
  if (isTauriDesktop()) return invoke<{ cancelled: boolean; path?: string; bytes?: number }>('export_topic_map_markdown', {
    documentId, mapId, suggestedName,
  })
  const map = await getTopicMap(documentId, mapId)
  const ids = new Map(map.nodes.map((node, index) => [node.id, `N${index + 1}`]))
  const escapeLabel = (text: string) => text.replace(/[&"<>|`]/g, char => `&#${char.charCodeAt(0)};`).replace(/\s+/g, ' ')
  const mermaid = [
    '```mermaid', 'flowchart TD',
    ...map.nodes.map(node => `  ${ids.get(node.id)}["${escapeLabel(node.label)}"]`),
    ...map.edges.filter(edge => ids.has(edge.source) && ids.has(edge.target)).map(edge =>
      `  ${ids.get(edge.source)} -->|"${escapeLabel(edge.label)}"| ${ids.get(edge.target)}`),
    '```',
  ].join('\n')
  const body = [
    `# ${map.title}`, `原文快照 ${map.document_id} · SHA-256 ${map.snapshot_hash}`,
    `图形 ${VISUAL_FORM_MAP[map.visual_form].label} · ${map.form_reason}`, map.analysis.thesis ?? '', mermaid,
    ...map.nodes.flatMap(node => [
      `## ${node.label} · ${CLAIM_TYPE_LABELS[node.claim_type]}`, node.summary,
      ...node.evidence.flatMap(evidence => [
        `原文快照 ${evidence.document_id ?? map.document_id} · 码点 ${evidence.start_offset}–${evidence.end_offset} · SHA-256 ${evidence.quote_hash}`,
        markdownQuote(evidence.quote),
      ]),
    ]),
  ].filter(Boolean).join('\n\n')
  const file = await shareCompanionMarkdown(suggestedName ?? map.title, body)
  return { cancelled: !file, path: file?.filename }
}

export async function saveTopicMapAsset(format: 'png' | 'svg', content: string, suggestedName?: string) {
  if (isTauriDesktop()) return invoke<{ cancelled: boolean; path?: string; bytes?: number }>('save_topic_map_asset', {
    format, content, suggestedName,
  })
  const name = (suggestedName || 'Subtext-主题导图').split(/[/:\\]/).join('-')
  const filename = name.endsWith(`.${format}`) ? name : `${name}.${format}`
  const data = format === 'svg' ? content : Uint8Array.from(atob(content), char => char.charCodeAt(0))
  const file = await shareCompanionFile(new File([data], filename, {
    type: format === 'svg' ? 'image/svg+xml' : 'image/png',
  }))
  return { cancelled: !file, path: file?.filename }
}
