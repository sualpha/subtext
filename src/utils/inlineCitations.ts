import type { ResearchPoint, ResearchTurn, WebSourceEvidence } from '../research'

export type InlineCitationItem =
  | {
      kind: 'point'
      id: string
      displayNumber: number
      displayLabel: string
      point: ResearchPoint
    }
  | {
      kind: 'web'
      id: string
      displayNumber: number
      displayLabel: string
      index: number
      source: WebSourceEvidence
    }

export type InlineAnswerSegment =
  | { kind: 'text'; text: string }
  | {
      kind: 'cite_group'
      items: InlineCitationItem[]
      label: string
      isWebOnly: boolean
      hasWeb: boolean
      tooltip: string
    }

export interface TurnCitationIndex {
  pointById: Map<string, ResearchPoint>
  webById: Map<string, { index: number; source: WebSourceEvidence }>
  pointNumbers: Map<string, number>
  webNumbers: Map<string, number>
}

const CITE_TOKEN_RE = /\[([EW]\d+)\]/g
const CLUSTER_SEP_RE = /^[ \t,，、;；·]*$/
const TRAILING_CJK_SPACE_RE = /([\u4E00-\u9FFF\u3000-\u303F\uFF00-\uFFEF])[ \t]+$/
const LEADING_PUNCT_SPACE_RE = /^[ \t]+(?=[。，；：、！？）》」』】.,;:!?)])/

export function buildTurnCitationIndex(turn: ResearchTurn): TurnCitationIndex {
  const pointById = new Map<string, ResearchPoint>()
  for (const pt of turn.points) {
    if (pt.evidence_id && pt.quote !== null && !pointById.has(pt.evidence_id)) {
      pointById.set(pt.evidence_id, pt)
    }
  }
  const webById = new Map<string, { index: number; source: WebSourceEvidence }>()
  for (const [idx, ws] of (turn.web_sources ?? []).entries()) {
    if (ws.evidence_id && !webById.has(ws.evidence_id)) {
      webById.set(ws.evidence_id, { index: idx, source: ws })
    }
  }

  const pointNumbers = new Map<string, number>()
  const webNumbers = new Map<string, number>()
  let nextPointNum = 1
  let nextWebNum = 1

  const registerId = (id: string) => {
    if (pointById.has(id)) {
      if (!pointNumbers.has(id)) {
        pointNumbers.set(id, nextPointNum++)
      }
    } else if (webById.has(id)) {
      if (!webNumbers.has(id)) {
        webNumbers.set(id, nextWebNum++)
      }
    }
  }

  const texts = [
    turn.summary,
    ...(turn.deliverable?.sections ?? []).map(sec => sec.content),
  ]
  for (const text of texts) {
    if (!text) continue
    CITE_TOKEN_RE.lastIndex = 0
    let match: RegExpExecArray | null
    while ((match = CITE_TOKEN_RE.exec(text)) !== null) {
      registerId(match[1]!)
    }
  }

  // Assign stable sequential numbers for any remaining evidence items (e.g. only in section.evidence_ids).
  for (const id of pointById.keys()) {
    registerId(id)
  }
  for (const id of webById.keys()) {
    registerId(id)
  }

  return { pointById, webById, pointNumbers, webNumbers }
}

export function displayLabelForEvidence(index: TurnCitationIndex, evidenceId?: string | null): string | null {
  if (!evidenceId) return null
  const ptNum = index.pointNumbers.get(evidenceId)
  if (ptNum !== undefined) return String(ptNum)
  const webNum = index.webNumbers.get(evidenceId)
  if (webNum !== undefined) return `外${webNum}`
  return null
}

function buildGroupTooltip(items: InlineCitationItem[]): string {
  if (items.length === 1) {
    const item = items[0]!
    if (item.kind === 'point') {
      return `${item.displayLabel} · ${item.point.chapter || '正文'}：「${item.point.quote}」`
    }
    return `${item.displayLabel} · ${item.source.source_label || item.source.domain}：${item.source.title}`
  }
  const nums = items.map(i => i.displayLabel).join('、')
  const isWebOnly = items.every(i => i.kind === 'web')
  return isWebOnly
    ? `点击查看 ${items.length} 条外部考据（${nums}）`
    : `点击查看 ${items.length} 处原文出处（${nums}）`
}

function createCiteGroup(items: InlineCitationItem[]): InlineAnswerSegment {
  const deduped: InlineCitationItem[] = []
  const seen = new Set<string>()
  for (const item of items) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    deduped.push(item)
  }
  const isWebOnly = deduped.every(i => i.kind === 'web')
  const hasWeb = deduped.some(i => i.kind === 'web')
  const label =
    deduped.length === 1
      ? deduped[0]!.displayLabel
      : isWebOnly
        ? `外${deduped.length}`
        : `引${deduped.length}`
  return {
    kind: 'cite_group',
    items: deduped,
    label,
    isWebOnly,
    hasWeb,
    tooltip: buildGroupTooltip(deduped),
  }
}

export function parseInlineCitationSegments(
  turn: ResearchTurn,
  text: string,
  providedIndex?: TurnCitationIndex,
): InlineAnswerSegment[] {
  if (!text) return []
  const index = providedIndex ?? buildTurnCitationIndex(turn)

  type RawToken =
    | { kind: 'text'; text: string }
    | { kind: 'item'; item: InlineCitationItem }

  const raw: RawToken[] = []
  CITE_TOKEN_RE.lastIndex = 0
  let lastIndex = 0
  let match: RegExpExecArray | null

  while ((match = CITE_TOKEN_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      raw.push({ kind: 'text', text: text.slice(lastIndex, match.index) })
    }
    const id = match[1]!
    const pt = index.pointById.get(id)
    const web = index.webById.get(id)
    if (pt) {
      const displayNumber = index.pointNumbers.get(id) ?? 0
      raw.push({
        kind: 'item',
        item: {
          kind: 'point',
          id,
          displayNumber,
          displayLabel: displayNumber > 0 ? String(displayNumber) : id,
          point: pt,
        },
      })
    } else if (web) {
      const displayNumber = index.webNumbers.get(id) ?? 0
      raw.push({
        kind: 'item',
        item: {
          kind: 'web',
          id,
          displayNumber,
          displayLabel: displayNumber > 0 ? `外${displayNumber}` : id,
          index: web.index,
          source: web.source,
        },
      })
    } else {
      raw.push({ kind: 'text', text: match[0] })
    }
    lastIndex = CITE_TOKEN_RE.lastIndex
  }
  if (lastIndex < text.length) {
    raw.push({ kind: 'text', text: text.slice(lastIndex) })
  }

  const out: InlineAnswerSegment[] = []
  let i = 0
  while (i < raw.length) {
    const token = raw[i]!
    if (token.kind === 'text') {
      const prev = out[out.length - 1]
      if (prev && prev.kind === 'text') {
        prev.text += token.text
      } else {
        out.push({ kind: 'text', text: token.text })
      }
      i += 1
      continue
    }

    const items: InlineCitationItem[] = [token.item]
    let j = i + 1
    while (j < raw.length) {
      const next = raw[j]!
      if (next.kind === 'item') {
        items.push(next.item)
        j += 1
        continue
      }
      const afterSep = raw[j + 1]
      if (afterSep && afterSep.kind === 'item' && CLUSTER_SEP_RE.test(next.text)) {
        items.push(afterSep.item)
        j += 2
        continue
      }
      break
    }
    out.push(createCiteGroup(items))
    i = j
  }

  // Tidy stray single spaces around collapsed inline citation badges next to CJK text / punctuation.
  for (let k = 0; k < out.length; k++) {
    const seg = out[k]!
    if (seg.kind !== 'cite_group') continue
    const prev = out[k - 1]
    const next = out[k + 1]
    if (prev && prev.kind === 'text') {
      prev.text = prev.text.replace(TRAILING_CJK_SPACE_RE, '$1')
    }
    if (next && next.kind === 'text') {
      next.text = next.text.replace(LEADING_PUNCT_SPACE_RE, '')
      if (prev && prev.kind === 'text' && /[ \t]+$/.test(prev.text) && /^[ \t]+/.test(next.text)) {
        next.text = next.text.replace(/^[ \t]+/, '')
      }
    }
  }

  return out.filter(seg => seg.kind !== 'text' || seg.text.length > 0)
}

const STRIP_CITE_CLUSTER_RE = /\[[EW]\d+\](?:[ \t,，、;；·]*\[[EW]\d+\])*/g

/**
 * Strip inline `[E1]` / `[W1]` citation codes and tidy surrounding whitespace
 * so text can be copied cleanly for sharing.
 */
export function stripInlineCitations(text: string): string {
  if (!text) return ''
  return text
    .replace(STRIP_CITE_CLUSTER_RE, '')
    .replace(/([\u4E00-\u9FFF\u3000-\u303F\uFF00-\uFFEF])[ \t]+(?=[。，；：、！？）》」』】.,;:!?)\n]|$)/g, '$1')
    .replace(/[ \t]+(?=[。，；：、！？）》」』】.,;:!?)])/g, '')
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/[ \t]+\n/g, '\n')
    .trim()
}

export function formatCleanTurnText(turn: ResearchTurn): string {
  const blocks: string[] = []
  const summary = stripInlineCitations(turn.summary || '')
  if (summary) blocks.push(summary)
  const sections = turn.deliverable?.sections ?? []
  for (const sec of sections) {
    const heading = (sec.heading || '').trim()
    const body = stripInlineCitations(sec.content || '')
    if (!body) continue
    if (sections.length === 1 && body === summary) continue
    blocks.push(heading ? `${heading}\n${body}` : body)
  }
  return blocks.join('\n\n')
}
