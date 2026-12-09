import { VISUAL_FORM_MAP, type TopicMapEdge, type TopicMapNode, type TopicVisualForm } from '../topicMaps'

export interface ExportTone {
  stroke: string
  bg: string
  badgeBg: string
  text: string
}

export interface ExportPlacedNode {
  node: TopicMapNode
  x: number
  y: number
  w: number
  h: number
  depth: number
  tone: ExportTone
  isRoot: boolean
  stepBadge?: string
  roleBadge?: string
  inlineChildren?: TopicMapNode[]
}

export interface ExportPlacedLink {
  id: string
  path: string
  stroke: string
  dashed?: boolean
  arrow?: boolean
  label?: string
  pillText?: string
  labelX?: number
  labelY?: number
  sourceId: string
  targetId: string
}

export interface ExportClusterHalo {
  id: string
  label: string
  cx: number
  cy: number
  r: number
  tone: ExportTone
}

export interface ExportSvgScene {
  width: number
  height: number
  nodes: ExportPlacedNode[]
  links: ExportPlacedLink[]
  halos: ExportClusterHalo[]
  spinePath?: string
  guideRings?: { cx: number; cy: number; r: number }[]
  cycleRing?: { cx: number; cy: number; rx: number; ry: number }
}

export interface ExportMatrixGroup {
  id: string
  head: TopicMapNode
  children: TopicMapNode[]
  tone: ExportTone
  index: number
}

export interface TopicMapExportInput {
  title: string
  visualForm: TopicVisualForm
  isSvgForm: boolean
  svgScene: ExportSvgScene
  rootNode: TopicMapNode | null
  topLevelNodes: TopicMapNode[]
  edges: TopicMapEdge[]
  matrixGroups: ExportMatrixGroup[]
  getDescendants: (parentId: string) => TopicMapNode[]
  getTone: (node: TopicMapNode | null | undefined) => ExportTone
  getTransitionLabel: (sourceId: string, targetId: string) => string
}

interface ThemeColors {
  bgCanvas: string
  bgSurface: string
  bgSubtle: string
  ink: string
  inkSecondary: string
  inkMuted: string
  border: string
  borderStrong: string
  accent: string
  accentSoft: string
  fontSans: string
  fontSerif: string
}

function readThemeColors(): ThemeColors {
  const cs = typeof window !== 'undefined' ? getComputedStyle(document.documentElement) : null
  const pick = (name: string, fallback: string) => {
    const val = cs?.getPropertyValue(name)?.trim()
    return val || fallback
  }
  return {
    bgCanvas: pick('--bg-canvas', '#f7f4ec'),
    bgSurface: pick('--bg-surface', '#fffdf8'),
    bgSubtle: pick('--bg-subtle', '#f0ebe0'),
    ink: pick('--ink', '#1e2421'),
    inkSecondary: pick('--ink-secondary', '#4d5752'),
    inkMuted: pick('--ink-muted', '#7c8580'),
    border: pick('--border', '#e4dfd2'),
    borderStrong: pick('--border-strong', '#d4cebe'),
    accent: pick('--accent', '#2d6a5b'),
    accentSoft: pick('--accent-soft', '#e7f1ee'),
    fontSans: "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif",
    fontSerif: "'Songti SC', 'Noto Serif SC', 'Source Han Serif SC', Georgia, serif",
  }
}

function escXml(raw: string): string {
  return String(raw || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;')
}

/** 估算中英文混排的视觉宽度（以全角字符 = 1 为单位） */
function visualUnits(text: string): number {
  let u = 0
  for (const ch of text) {
    u += /[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch) ? 1 : 0.56
  }
  return u
}

function truncateText(text: string, maxUnits: number): string {
  const clean = (text || '').trim()
  if (visualUnits(clean) <= maxUnits) return clean
  let out = ''
  let acc = 0
  for (const ch of clean) {
    const w = /[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch) ? 1 : 0.56
    if (acc + w + 0.8 > maxUnits) break
    out += ch
    acc += w
  }
  return `${out}…`
}

function wrapLines(text: string, maxUnits: number, maxLines = 4): string[] {
  const clean = (text || '').replace(/\s+/g, ' ').trim()
  if (!clean) return []
  const lines: string[] = []
  let cur = ''
  let acc = 0
  for (const ch of clean) {
    const w = /[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch) ? 1 : 0.56
    if (acc + w > maxUnits && cur) {
      lines.push(cur)
      if (lines.length >= maxLines) {
        lines[lines.length - 1] = truncateText(lines[lines.length - 1], maxUnits)
        return lines
      }
      cur = ch
      acc = w
    } else {
      cur += ch
      acc += w
    }
  }
  if (cur) lines.push(cur)
  return lines
}

function markerIdFor(color: string): string {
  const safe = (color || '#2d6a5b').replace(/[^a-zA-Z0-9]/g, '')
  return `exp-arrow-${safe || 'default'}`
}

function renderHeaderAndFooter(
  width: number,
  height: number,
  title: string,
  formLabel: string,
  theme: ThemeColors,
  showLegend: boolean,
): { headerSvg: string; footerSvg: string } {
  const badgeW = Math.max(66, Math.round(visualUnits(formLabel) * 11.5 + 22))
  const safeTitle = truncateText(title || '主题导图', Math.max(12, Math.floor((width - badgeW - 96) / 18)))
  const headerSvg = [
    `<rect x="0" y="0" width="${width}" height="64" fill="${escXml(theme.bgSurface)}" />`,
    `<line x1="0" y1="64" x2="${width}" y2="64" stroke="${escXml(theme.border)}" stroke-width="1" />`,
    `<text x="28" y="40" font-family="${escXml(theme.fontSerif)}" font-size="20" font-weight="700" fill="${escXml(theme.ink)}">${escXml(safeTitle)}</text>`,
    `<rect x="${width - badgeW - 24}" y="20" width="${badgeW}" height="24" rx="12" fill="${escXml(theme.accentSoft)}" />`,
    `<text x="${width - badgeW / 2 - 24}" y="36" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="11.5" font-weight="600" fill="${escXml(theme.accent)}">${escXml(formLabel)}</text>`,
  ].join('\n')

  const legendParts: string[] = []
  if (showLegend) {
    const ly = height - 18
    legendParts.push(
      `<circle cx="32" cy="${ly - 4}" r="4" fill="#2d6a5b" />`,
      `<text x="41" y="${ly}" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkSecondary)}">支持/亲近</text>`,
      `<circle cx="110" cy="${ly - 4}" r="4" fill="#a14b57" />`,
      `<text x="119" y="${ly}" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkSecondary)}">冲突/控制</text>`,
      `<circle cx="188" cy="${ly - 4}" r="4" fill="#9c6b22" />`,
      `<text x="197" y="${ly}" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkSecondary)}">对照/疏离</text>`,
    )
  }
  const footerSvg = [
    `<line x1="0" y1="${height - 38}" x2="${width}" y2="${height - 38}" stroke="${escXml(theme.border)}" stroke-width="1" />`,
    ...legendParts,
    `<text x="${width - 24}" y="${height - 15}" text-anchor="end" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkMuted)}">Subtext · 原文锚定主题导图</text>`,
  ].join('\n')
  return { headerSvg, footerSvg }
}

function buildSpatialSvg(input: TopicMapExportInput, theme: ThemeColors): { svg: string; width: number; height: number } {
  const scene = input.svgScene
  const headerH = 64
  const footerH = 40
  const padX = 24
  const padY = 16
  const width = Math.max(760, Math.round(scene.width + padX * 2))
  const height = Math.max(480, Math.round(scene.height + headerH + footerH + padY * 2))
  const offsetX = Math.round((width - scene.width) / 2)
  const offsetY = headerH + padY

  const colors = new Set<string>(['#2d6a5b', '#a14b57', '#9c6b22'])
  for (const l of scene.links) {
    if (l.arrow && l.stroke) colors.add(l.stroke)
  }

  const defs = [
    '<defs>',
    '<filter id="exp-card-shadow" x="-8%" y="-10%" width="116%" height="126%">',
    '<feDropShadow dx="0" dy="2" stdDeviation="3" flood-color="#141816" flood-opacity="0.08" />',
    '</filter>',
    ...Array.from(colors).map(c =>
      `<marker id="${markerIdFor(c)}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse"><path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="${escXml(c)}" /></marker>`,
    ),
    '</defs>',
  ].join('\n')

  const parts: string[] = []

  // 点阵微背景
  parts.push(`<rect x="0" y="0" width="${width}" height="${height}" fill="${escXml(theme.bgCanvas)}" />`)

  const stageParts: string[] = []

  // 1. 导轨环
  if (scene.guideRings?.length) {
    for (const ring of scene.guideRings) {
      stageParts.push(
        `<circle cx="${ring.cx}" cy="${ring.cy}" r="${ring.r}" fill="none" stroke="#2d6a5b" stroke-opacity="0.14" stroke-width="1.25" stroke-dasharray="4 6" />`,
      )
    }
  }

  // 2. 环状背景轨道
  if (scene.cycleRing) {
    const c = scene.cycleRing
    stageParts.push(
      `<ellipse cx="${c.cx}" cy="${c.cy}" rx="${c.rx}" ry="${c.ry}" fill="none" stroke="#2d6a5b" stroke-opacity="0.16" stroke-width="2" stroke-dasharray="6 6" />`,
    )
  }

  // 3. 聚落底盘
  for (const h of scene.halos) {
    stageParts.push(
      `<circle cx="${h.cx}" cy="${h.cy}" r="${h.r}" fill="${escXml(h.tone.bg)}" stroke="${escXml(h.tone.stroke)}" stroke-opacity="0.24" stroke-width="1.4" stroke-dasharray="5 5" />`,
      `<text x="${h.cx}" y="${h.cy - h.r + 24}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="12" font-weight="600" fill="${escXml(h.tone.stroke)}" fill-opacity="0.88">${escXml(h.label)}</text>`,
    )
  }

  // 4. 鱼骨脊椎
  if (scene.spinePath) {
    stageParts.push(
      `<path d="${escXml(scene.spinePath)}" stroke="#2d6a5b" stroke-width="3.2" fill="none" marker-end="url(#${markerIdFor('#2d6a5b')})" />`,
    )
  }

  // 5. 连线层
  for (const l of scene.links) {
    const dash = l.dashed ? ' stroke-dasharray="6 4"' : ''
    const marker = l.arrow ? ` marker-end="url(#${markerIdFor(l.stroke)})"` : ''
    stageParts.push(
      `<path d="${escXml(l.path)}" fill="none" stroke="${escXml(l.stroke)}" stroke-width="${l.arrow ? 2.1 : 1.8}" stroke-opacity="0.8"${dash}${marker} />`,
    )
  }

  // 6. 极简节点卡片层
  for (const item of scene.nodes) {
    const { x, y, w, h, isRoot, tone, node } = item
    const rx = isRoot ? 13 : 10
    if (isRoot) {
      stageParts.push(
        `<rect x="${x - 4}" y="${y - 4}" width="${w + 8}" height="${h + 8}" rx="${rx + 3}" fill="${escXml(tone.bg)}" />`,
        `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" fill="${escXml(theme.bgSurface)}" stroke="${escXml(tone.stroke)}" stroke-width="2" filter="url(#exp-card-shadow)" />`,
        `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" fill="${escXml(tone.bg)}" />`,
      )
      const titleText = truncateText(node.label, Math.floor((w - 24) / 14.5))
      const evCount = node.evidence?.length || 0
      const titleY = evCount > 0 ? y + h / 2 - 4 : y + h / 2 + 5
      stageParts.push(
        `<text x="${x + w / 2}" y="${titleY}" text-anchor="middle" font-family="${escXml(theme.fontSerif)}" font-size="14.5" font-weight="700" fill="${escXml(theme.ink)}">${escXml(titleText)}</text>`,
      )
      if (evCount > 0) {
        const evTxt = `原著 ${evCount}`
        const evW = Math.max(44, Math.round(visualUnits(evTxt) * 9.5 + 14))
        stageParts.push(
          `<rect x="${x + w / 2 - evW / 2}" y="${y + h / 2 + 7}" width="${evW}" height="17" rx="8.5" fill="${escXml(tone.badgeBg)}" />`,
          `<text x="${x + w / 2}" y="${y + h / 2 + 19}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="10" font-weight="600" fill="${escXml(tone.stroke)}">${escXml(evTxt)}</text>`,
        )
      }
      continue
    }

    // 非根节点：清爽卡片 + 左侧阵营色条
    stageParts.push(
      `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" fill="${escXml(theme.bgSurface)}" stroke="${escXml(theme.borderStrong)}" stroke-width="1" filter="url(#exp-card-shadow)" />`,
      `<path d="M ${x + 3.5} ${y + 1} L ${x + 3.5} ${y + h - 1}" stroke="${escXml(tone.stroke)}" stroke-width="3.5" stroke-linecap="round" />`,
    )

    const hasMeta = Boolean(item.roleBadge || (node.evidence?.length || 0) > 0)
    const hasKids = Boolean(item.inlineChildren?.length)
    let titleStartX = x + 13
    const titleY = hasKids ? y + 22 : (hasMeta ? y + 21 : y + h / 2 + 4.5)

    if (item.stepBadge) {
      stageParts.push(
        `<rect x="${titleStartX}" y="${titleY - 12}" width="24" height="16" rx="4" fill="${escXml(tone.badgeBg)}" />`,
        `<text x="${titleStartX + 12}" y="${titleY}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="10" font-weight="700" fill="${escXml(tone.stroke)}">${escXml(item.stepBadge)}</text>`,
      )
      titleStartX += 29
    }

    const maxTitleUnits = Math.max(4, Math.floor((w - (titleStartX - x) - 10) / 12.5))
    const titleText = truncateText(node.label, maxTitleUnits)
    stageParts.push(
      `<text x="${titleStartX}" y="${titleY}" font-family="${escXml(theme.fontSans)}" font-size="12.5" font-weight="600" fill="${escXml(theme.ink)}">${escXml(titleText)}</text>`,
    )

    if (hasMeta) {
      const metaY = titleY + 18
      let metaX = x + 13
      if (item.roleBadge) {
        const rb = truncateText(item.roleBadge, Math.max(4, Math.floor((w - 66) / 10)))
        const rbW = Math.max(30, Math.round(visualUnits(rb) * 10 + 12))
        stageParts.push(
          `<rect x="${metaX}" y="${metaY - 11}" width="${rbW}" height="15" rx="7.5" fill="${escXml(tone.badgeBg)}" />`,
          `<text x="${metaX + rbW / 2}" y="${metaY}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="9.8" font-weight="600" fill="${escXml(tone.stroke)}">${escXml(rb)}</text>`,
        )
        metaX += rbW + 6
      }
      const evCount = node.evidence?.length || 0
      if (evCount > 0) {
        const evTxt = `${evCount} 处`
        const evW = Math.max(32, Math.round(visualUnits(evTxt) * 9.5 + 12))
        const evX = Math.max(metaX, x + w - evW - 10)
        stageParts.push(
          `<rect x="${evX}" y="${metaY - 11}" width="${evW}" height="15" rx="7.5" fill="${escXml(tone.bg)}" />`,
          `<text x="${evX + evW / 2}" y="${metaY}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="9.5" font-weight="600" fill="${escXml(tone.stroke)}">${escXml(evTxt)}</text>`,
        )
      }
    }

    if (item.inlineChildren?.length) {
      let cx = x + 13
      let cy = y + 48
      for (const kid of item.inlineChildren.slice(0, 6)) {
        const kl = truncateText(kid.label, 8)
        const kw = Math.max(36, Math.round(visualUnits(kl) * 10 + 12))
        if (cx + kw > x + w - 10) {
          cx = x + 13
          cy += 22
        }
        if (cy + 16 > y + h - 4) break
        stageParts.push(
          `<rect x="${cx}" y="${cy}" width="${kw}" height="18" rx="5" fill="${escXml(tone.bg)}" stroke="${escXml(tone.stroke)}" stroke-opacity="0.3" stroke-width="0.9" />`,
          `<text x="${cx + kw / 2}" y="${cy + 12.5}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="9.8" fill="${escXml(theme.ink)}">${escXml(kl)}</text>`,
        )
        cx += kw + 5
      }
    }
  }

  // 7. 顶层关系胶囊（保证永不被卡片压住）
  for (const l of scene.links) {
    const pill = l.pillText || l.label
    if (!pill || l.labelX === undefined || l.labelY === undefined) continue
    const pw = Math.max(48, Math.round(visualUnits(pill) * 11 + 20))
    const ph = 21
    stageParts.push(
      `<rect x="${l.labelX - pw / 2}" y="${l.labelY - ph / 2}" width="${pw}" height="${ph}" rx="10.5" fill="${escXml(theme.bgSurface)}" stroke="${escXml(l.stroke)}" stroke-opacity="0.56" stroke-width="1.15" />`,
      `<text x="${l.labelX}" y="${l.labelY + 3.8}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="10.5" font-weight="600" fill="${escXml(l.stroke)}">${escXml(pill)}</text>`,
    )
  }

  parts.push(`<g transform="translate(${offsetX}, ${offsetY})">\n${stageParts.join('\n')}\n</g>`)

  const formLabel = VISUAL_FORM_MAP[input.visualForm]?.short || input.visualForm
  const hasArrowLinks = scene.links.some(l => l.arrow)
  const { headerSvg, footerSvg } = renderHeaderAndFooter(width, height, input.title, formLabel, theme, hasArrowLinks)
  parts.push(headerSvg, footerSvg)

  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">\n${defs}\n${parts.join('\n')}\n</svg>`
  return { svg, width, height }
}

function buildFlowSvg(input: TopicMapExportInput, theme: ThemeColors): { svg: string; width: number; height: number } {
  const width = input.visualForm === 'matrix' ? 1040 : 920
  const padX = 36
  const contentW = width - padX * 2
  const bodyParts: string[] = []
  let y = 84

  // 顶部主题综述卡片
  if (input.rootNode) {
    const sumLines = wrapLines(input.rootNode.summary || '', Math.floor((contentW - 40) / 13), 3)
    const heroH = 54 + sumLines.length * 19
    bodyParts.push(
      `<rect x="${padX}" y="${y}" width="${contentW}" height="${heroH}" rx="13" fill="${escXml(theme.bgSurface)}" stroke="${escXml(theme.borderStrong)}" stroke-width="1.2" />`,
      `<text x="${padX + 20}" y="${y + 30}" font-family="${escXml(theme.fontSerif)}" font-size="16.5" font-weight="700" fill="${escXml(theme.ink)}">${escXml(truncateText(input.rootNode.label, 36))}</text>`,
    )
    sumLines.forEach((line, idx) => {
      bodyParts.push(
        `<text x="${padX + 20}" y="${y + 52 + idx * 19}" font-family="${escXml(theme.fontSans)}" font-size="12.5" fill="${escXml(theme.inkSecondary)}">${escXml(line)}</text>`,
      )
    })
    y += heroH + 20
  }

  if (input.visualForm === 'timeline') {
    input.topLevelNodes.forEach((stage, idx) => {
      const tone = input.getTone(stage)
      const kids = input.getDescendants(stage.id)
      const sumLines = wrapLines(stage.summary || '', Math.floor((contentW - 92) / 12.5), 3)
      const kidRows = Math.ceil(kids.length / 2)
      const cardH = 44 + sumLines.length * 18 + (kidRows > 0 ? kidRows * 52 + 12 : 0)

      bodyParts.push(
        `<rect x="${padX}" y="${y}" width="${contentW}" height="${cardH}" rx="12" fill="${escXml(theme.bgSurface)}" stroke="${escXml(tone.stroke)}" stroke-opacity="0.4" stroke-width="1.4" />`,
        `<rect x="${padX + 16}" y="${y + 14}" width="32" height="32" rx="9" fill="${escXml(tone.bg)}" stroke="${escXml(tone.stroke)}" stroke-opacity="0.45" />`,
        `<text x="${padX + 32}" y="${y + 35}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="12.5" font-weight="700" fill="${escXml(tone.stroke)}">${String(idx + 1).padStart(2, '0')}</text>`,
        `<text x="${padX + 62}" y="${y + 33}" font-family="${escXml(theme.fontSans)}" font-size="14.5" font-weight="700" fill="${escXml(theme.ink)}">${escXml(truncateText(stage.label, 32))}</text>`,
      )
      sumLines.forEach((line, li) => {
        bodyParts.push(
          `<text x="${padX + 62}" y="${y + 54 + li * 18}" font-family="${escXml(theme.fontSans)}" font-size="12" fill="${escXml(theme.inkSecondary)}">${escXml(line)}</text>`,
        )
      })
      if (kids.length) {
        const subY0 = y + 48 + sumLines.length * 18
        const colW = (contentW - 86) / 2
        kids.forEach((sub, ki) => {
          const col = ki % 2
          const row = Math.floor(ki / 2)
          const sx = padX + 62 + col * (colW + 10)
          const sy = subY0 + row * 52
          bodyParts.push(
            `<rect x="${sx}" y="${sy}" width="${colW}" height="44" rx="8" fill="${escXml(theme.bgSubtle)}" stroke="${escXml(theme.border)}" />`,
            `<text x="${sx + 10}" y="${sy + 18}" font-family="${escXml(theme.fontSans)}" font-size="12" font-weight="600" fill="${escXml(theme.ink)}">${escXml(truncateText(sub.label, 18))}</text>`,
            `<text x="${sx + 10}" y="${sy + 35}" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkSecondary)}">${escXml(truncateText(sub.summary || '', 26))}</text>`,
          )
        })
      }
      y += cardH
      if (idx < input.topLevelNodes.length - 1) {
        const trans = input.getTransitionLabel(stage.id, input.topLevelNodes[idx + 1].id)
        bodyParts.push(
          `<line x1="${padX + 32}" y1="${y}" x2="${padX + 32}" y2="${y + 28}" stroke="${escXml(theme.borderStrong)}" stroke-width="2" />`,
        )
        if (trans) {
          const tw = Math.max(54, Math.round(visualUnits(trans) * 11 + 18))
          bodyParts.push(
            `<rect x="${padX + 48}" y="${y + 4}" width="${tw}" height="20" rx="10" fill="${escXml(theme.bgSurface)}" stroke="${escXml(theme.border)}" />`,
            `<text x="${padX + 48 + tw / 2}" y="${y + 18}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkSecondary)}">${escXml(trans)}</text>`,
          )
        }
        y += 28
      }
    })
  } else if (input.visualForm === 'pyramid') {
    const n = Math.max(1, input.topLevelNodes.length)
    const leftW = Math.round(contentW * 0.42)
    const rightX = padX + leftW + 18
    const rightW = contentW - leftW - 18
    input.topLevelNodes.forEach((tier, idx) => {
      const tone = input.getTone(tier)
      const kids = input.getDescendants(tier.id)
      const sumLines = wrapLines(tier.summary || '', Math.floor((rightW - 28) / 12), 3)
      const rowH = Math.max(70, 32 + sumLines.length * 18 + (kids.length ? 26 : 0))
      const topRatio = 0.36 + (idx * 0.56) / Math.max(1, n)
      const botRatio = 0.36 + ((idx + 1) * 0.56) / Math.max(1, n)
      const cx = padX + leftW / 2
      const tw = leftW * topRatio
      const bw = leftW * botRatio
      const pts = `${cx - tw / 2},${y + 3} ${cx + tw / 2},${y + 3} ${cx + bw / 2},${y + rowH - 3} ${cx - bw / 2},${y + rowH - 3}`
      bodyParts.push(
        `<polygon points="${pts}" fill="${escXml(tone.bg)}" stroke="${escXml(tone.stroke)}" stroke-width="1.5" />`,
        `<text x="${cx}" y="${y + rowH / 2 - 4}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="10.5" font-weight="700" fill="${escXml(tone.stroke)}">L${idx + 1}</text>`,
        `<text x="${cx}" y="${y + rowH / 2 + 14}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="13" font-weight="700" fill="${escXml(theme.ink)}">${escXml(truncateText(tier.label, 12))}</text>`,
        `<rect x="${rightX}" y="${y}" width="${rightW}" height="${rowH}" rx="11" fill="${escXml(theme.bgSurface)}" stroke="${escXml(theme.borderStrong)}" />`,
      )
      sumLines.forEach((line, li) => {
        bodyParts.push(
          `<text x="${rightX + 14}" y="${y + 24 + li * 18}" font-family="${escXml(theme.fontSans)}" font-size="12" fill="${escXml(theme.inkSecondary)}">${escXml(line)}</text>`,
        )
      })
      if (kids.length) {
        let kx = rightX + 14
        const ky = y + rowH - 26
        for (const sub of kids.slice(0, 5)) {
          const sl = truncateText(sub.label, 10)
          const sw = Math.max(44, Math.round(visualUnits(sl) * 10.5 + 16))
          if (kx + sw > rightX + rightW - 10) break
          bodyParts.push(
            `<rect x="${kx}" y="${ky}" width="${sw}" height="20" rx="10" fill="${escXml(tone.bg)}" stroke="${escXml(tone.stroke)}" stroke-opacity="0.35" />`,
            `<text x="${kx + sw / 2}" y="${ky + 13.5}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="10.5" fill="${escXml(theme.ink)}">${escXml(sl)}</text>`,
          )
          kx += sw + 6
        }
      }
      y += rowH + 12
    })
  } else {
    // 面状板块对照（Matrix）：2 列规整排版
    const cols = input.matrixGroups.length === 1 ? 1 : 2
    const gap = 16
    const colW = (contentW - gap * (cols - 1)) / cols
    for (let rowStart = 0; rowStart < input.matrixGroups.length; rowStart += cols) {
      const slice = input.matrixGroups.slice(rowStart, rowStart + cols)
      const heights = slice.map(z => {
        const headLines = wrapLines(z.head.summary || '', Math.floor((colW - 36) / 12), 2)
        return 52 + headLines.length * 17 + z.children.length * 56 + 10
      })
      const rowH = Math.max(120, ...heights)
      slice.forEach((z, ci) => {
        const zx = padX + ci * (colW + gap)
        const headLines = wrapLines(z.head.summary || '', Math.floor((colW - 36) / 12), 2)
        bodyParts.push(
          `<rect x="${zx}" y="${y}" width="${colW}" height="${rowH}" rx="12" fill="${escXml(theme.bgSurface)}" stroke="${escXml(theme.borderStrong)}" />`,
          `<rect x="${zx}" y="${y}" width="${colW}" height="4" rx="2" fill="${escXml(z.tone.stroke)}" />`,
          `<rect x="${zx + 14}" y="${y + 14}" width="26" height="20" rx="6" fill="${escXml(z.tone.bg)}" />`,
          `<text x="${zx + 27}" y="${y + 28}" text-anchor="middle" font-family="${escXml(theme.fontSans)}" font-size="10.5" font-weight="700" fill="${escXml(z.tone.stroke)}">0${z.index}</text>`,
          `<text x="${zx + 48}" y="${y + 29}" font-family="${escXml(theme.fontSans)}" font-size="14" font-weight="700" fill="${escXml(theme.ink)}">${escXml(truncateText(z.head.label, 20))}</text>`,
        )
        headLines.forEach((line, li) => {
          bodyParts.push(
            `<text x="${zx + 14}" y="${y + 50 + li * 17}" font-family="${escXml(theme.fontSans)}" font-size="11.5" fill="${escXml(theme.inkSecondary)}">${escXml(line)}</text>`,
          )
        })
        let cy = y + 48 + headLines.length * 17
        for (const sub of z.children) {
          bodyParts.push(
            `<rect x="${zx + 14}" y="${cy}" width="${colW - 28}" height="48" rx="8" fill="${escXml(z.tone.bg)}" stroke="${escXml(z.tone.stroke)}" stroke-opacity="0.22" />`,
            `<text x="${zx + 24}" y="${cy + 19}" font-family="${escXml(theme.fontSans)}" font-size="12" font-weight="600" fill="${escXml(theme.ink)}">${escXml(truncateText(sub.label, 22))}</text>`,
            `<text x="${zx + 24}" y="${cy + 37}" font-family="${escXml(theme.fontSans)}" font-size="11" fill="${escXml(theme.inkSecondary)}">${escXml(truncateText(sub.summary || '', 30))}</text>`,
          )
          cy += 56
        }
      })
      y += rowH + gap
    }
  }

  const height = Math.max(460, Math.round(y + 52))
  const formLabel = VISUAL_FORM_MAP[input.visualForm]?.short || input.visualForm
  const { headerSvg, footerSvg } = renderHeaderAndFooter(width, height, input.title, formLabel, theme, false)
  const svg = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">`,
    `<rect x="0" y="0" width="${width}" height="${height}" fill="${escXml(theme.bgCanvas)}" />`,
    ...bodyParts,
    headerSvg,
    footerSvg,
    '</svg>',
  ].join('\n')
  return { svg, width, height }
}

export function buildTopicMapExportSvg(input: TopicMapExportInput): { svg: string; width: number; height: number } {
  const theme = readThemeColors()
  if (input.isSvgForm) return buildSpatialSvg(input, theme)
  return buildFlowSvg(input, theme)
}

export async function rasterizeSvgToPngBase64(svgMarkup: string, width: number, height: number): Promise<string> {
  const maxDim = 4096
  const baseScale = 2
  const scale = Math.min(baseScale, maxDim / Math.max(1, width), maxDim / Math.max(1, height))
  const outW = Math.max(1, Math.round(width * scale))
  const outH = Math.max(1, Math.round(height * scale))

  const blob = new Blob([svgMarkup], { type: 'image/svg+xml;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image()
      el.onload = () => resolve(el)
      el.onerror = () => reject(new Error('无法光栅化导图图像。'))
      el.src = url
    })
    const canvas = document.createElement('canvas')
    canvas.width = outW
    canvas.height = outH
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('浏览器画布不可用。')
    ctx.scale(scale, scale)
    ctx.drawImage(img, 0, 0, width, height)
    return canvas.toDataURL('image/png')
  } finally {
    URL.revokeObjectURL(url)
  }
}
