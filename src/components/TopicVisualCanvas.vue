<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowLeft, ArrowRight, BookOpen, ChevronDown, ChevronRight, Download,
  FileCode2, FileText, Image as ImageIcon, Maximize2, Minimize2,
  Minus, Plus, RotateCcw, Search, Sparkles, X,
} from '@lucide/vue'
import {
  saveTopicMapAsset,
  type TopicMapEdge, type TopicMapEvidence, type TopicMapNode, type TopicVisualForm,
} from '../topicMaps'
import { buildTopicMapExportSvg, rasterizeSvgToPngBase64 } from '../utils/topicMapExport'

const props = withDefaults(defineProps<{
  title: string
  visualForm: TopicVisualForm
  nodes: TopicMapNode[]
  edges: TopicMapEdge[]
  selectedNodeId: string | null
  canExportMarkdown?: boolean
}>(), {
  canExportMarkdown: false,
})

const emit = defineEmits<{
  selectNode: [nodeId: string | null]
  jumpQuote: [evidence: TopicMapEvidence]
  expandNode: [nodeId: string]
  exportMarkdown: []
}>()

const CLAIM_LABELS: Record<string, string> = {
  explicit_fact: '原著事实',
  attribution: '人物言说',
  inference: '文本推断',
  interpretation: '主题解读',
}

interface AccentTone {
  stroke: string
  bg: string
  badgeBg: string
  text: string
}

const PALETTE: AccentTone[] = [
  { stroke: '#2d6a5b', bg: 'rgba(45, 106, 91, 0.08)', badgeBg: 'rgba(45, 106, 91, 0.14)', text: '#215447' },
  { stroke: '#b06d2c', bg: 'rgba(176, 109, 44, 0.08)', badgeBg: 'rgba(176, 109, 44, 0.15)', text: '#8c521b' },
  { stroke: '#45598a', bg: 'rgba(69, 89, 138, 0.08)', badgeBg: 'rgba(69, 89, 138, 0.14)', text: '#35466e' },
  { stroke: '#a14b57', bg: 'rgba(161, 75, 87, 0.08)', badgeBg: 'rgba(161, 75, 87, 0.14)', text: '#7d343f' },
  { stroke: '#2c7682', bg: 'rgba(44, 118, 130, 0.08)', badgeBg: 'rgba(44, 118, 130, 0.14)', text: '#1f5a63' },
  { stroke: '#6c5285', bg: 'rgba(108, 82, 133, 0.08)', badgeBg: 'rgba(108, 82, 133, 0.14)', text: '#513b66' },
]

const SVG_FORMS = new Set<TopicVisualForm>([
  'tree', 'radial', 'org', 'flowchart', 'fishbone', 'cycle', 'network',
])

const isSvgForm = computed(() => SVG_FORMS.has(props.visualForm))
const fullscreen = ref(false)
const collapsedIds = ref<Set<string>>(new Set())
const hoveredNodeId = ref<string | null>(null)

// ── 树结构索引与分组调色 ──
const nodeById = computed(() => {
  const m = new Map<string, TopicMapNode>()
  for (const n of props.nodes) m.set(n.id, n)
  return m
})

const rootNode = computed<TopicMapNode | null>(() =>
  nodeById.value.get('root') || props.nodes[0] || null,
)

const childrenMap = computed(() => {
  const m = new Map<string, TopicMapNode[]>()
  for (const n of props.nodes) {
    if (!n.parent_id) continue
    const list = m.get(n.parent_id) || []
    list.push(n)
    m.set(n.parent_id, list)
  }
  for (const list of m.values()) {
    list.sort((a, b) => (a.step_order || 999) - (b.step_order || 999))
  }
  return m
})

const topLevelNodes = computed<TopicMapNode[]>(() => {
  if (!rootNode.value) return []
  return childrenMap.value.get(rootNode.value.id) || []
})

const groupToneMap = computed(() => {
  const m = new Map<string, AccentTone>()
  let idx = 0
  for (const n of topLevelNodes.value) {
    const key = n.group || n.label || n.id
    if (!m.has(key)) {
      m.set(key, PALETTE[idx % PALETTE.length])
      idx += 1
    }
  }
  for (const n of props.nodes) {
    const key = n.group || '核心脉络'
    if (!m.has(key)) {
      m.set(key, PALETTE[idx % PALETTE.length])
      idx += 1
    }
  }
  return m
})

function toneFor(node: TopicMapNode | null | undefined): AccentTone {
  if (!node || node.id === rootNode.value?.id) return PALETTE[0]
  return groupToneMap.value.get(node.group || node.label) || PALETTE[0]
}

function toggleCollapse(nodeId: string, ev: MouseEvent) {
  ev.stopPropagation()
  const next = new Set(collapsedIds.value)
  if (next.has(nodeId)) next.delete(nodeId)
  else next.add(nodeId)
  collapsedIds.value = next
}

function hasChildren(nodeId: string): boolean {
  return (childrenMap.value.get(nodeId)?.length || 0) > 0
}

function childCount(nodeId: string): number {
  return childrenMap.value.get(nodeId)?.length || 0
}

// ── 通用 SVG 布局数据结构 ──
interface PlacedNode {
  node: TopicMapNode
  x: number
  y: number
  w: number
  h: number
  depth: number
  tone: AccentTone
  isRoot: boolean
  stepBadge?: string
  inlineChildren?: TopicMapNode[]
}

interface PlacedLink {
  id: string
  path: string
  stroke: string
  dashed?: boolean
  arrow?: boolean
  label?: string
  labelX?: number
  labelY?: number
  sourceId: string
  targetId: string
}

interface ClusterHalo {
  id: string
  label: string
  cx: number
  cy: number
  r: number
  tone: AccentTone
}

interface SvgScene {
  width: number
  height: number
  nodes: PlacedNode[]
  links: PlacedLink[]
  halos: ClusterHalo[]
  spinePath?: string
  guideRings?: { cx: number; cy: number; r: number }[]
  cycleRing?: { cx: number; cy: number; rx: number; ry: number }
}

function cubicH(x1: number, y1: number, x2: number, y2: number): string {
  const dx = Math.max(36, Math.abs(x2 - x1) * 0.48)
  const dir = x2 >= x1 ? 1 : -1
  return `M ${x1} ${y1} C ${x1 + dir * dx} ${y1}, ${x2 - dir * dx} ${y2}, ${x2} ${y2}`
}

function orthoV(x1: number, y1: number, x2: number, y2: number): string {
  const midY = (y1 + y2) / 2
  return `M ${x1} ${y1} L ${x1} ${midY} L ${x2} ${midY} L ${x2} ${y2}`
}

function clipToRectBorder(
  cx: number, cy: number, w: number, h: number,
  tx: number, ty: number, pad = 4,
): { x: number; y: number } {
  const dx = tx - cx
  const dy = ty - cy
  if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) return { x: cx, y: cy }
  const hw = w / 2 + pad
  const hh = h / 2 + pad
  const sx = Math.abs(dx) > 0.001 ? hw / Math.abs(dx) : Infinity
  const sy = Math.abs(dy) > 0.001 ? hh / Math.abs(dy) : Infinity
  const s = Math.min(sx, sy, 1)
  return { x: cx + dx * s, y: cy + dy * s }
}

function quadCurve(
  x1: number, y1: number, x2: number, y2: number, bend = 0.18, labelT = 0.5,
): { path: string; lx: number; ly: number } {
  const mx = (x1 + x2) / 2
  const my = (y1 + y2) / 2
  const dx = x2 - x1
  const dy = y2 - y1
  const cx = mx - dy * bend
  const cy = my + dx * bend
  const u = 1 - labelT
  const lx = u * u * x1 + 2 * u * labelT * cx + labelT * labelT * x2
  const ly = u * u * y1 + 2 * u * labelT * cy + labelT * labelT * y2
  return { path: `M ${x1} ${y1} Q ${cx} ${cy} ${x2} ${y2}`, lx, ly }
}

function deconflictLinkLabels(links: PlacedLink[]) {
  const placed: { x: number; y: number; hw: number; hh: number }[] = []
  for (const l of links) {
    if (!l.label || l.labelX === undefined || l.labelY === undefined) continue
    const hw = Math.max(24, linkPillText(l).length * 5.6 + 10)
    const hh = 11
    const lx = l.labelX
    let ly = l.labelY
    for (let step = 0; step < 6; step += 1) {
      const hit = placed.find(p => Math.abs(lx - p.x) < (hw + p.hw - 4) && Math.abs(ly - p.y) < (hh + p.hh + 2))
      if (!hit) break
      const dir = step % 2 === 0 ? -1 : 1
      const mult = Math.floor(step / 2) + 1
      ly = l.labelY + dir * mult * 22
    }
    l.labelY = ly
    placed.push({ x: lx, y: ly, hw, hh })
  }
}

/** 递归收集某分支下的全部子孙节点（保序且防环），确保展开到第 3 层后十种形态都不丢节点 */
function collectDescendants(parentId: string, respectCollapsed = false): TopicMapNode[] {
  const out: TopicMapNode[] = []
  const visited = new Set<string>([parentId])
  const walk = (nid: string) => {
    if (respectCollapsed && collapsedIds.value.has(nid)) return
    const kids = childrenMap.value.get(nid) || []
    for (const k of kids) {
      if (visited.has(k.id)) continue
      visited.add(k.id)
      out.push(k)
      walk(k.id)
    }
  }
  walk(parentId)
  return out
}

const COMPOUND_KINSHIP_RULES: [RegExp, string][] = [
  [/父亲的母亲|爸爸的妈妈|祖母|山下奶奶|奶奶/, '奶奶'],
  [/母亲的母亲|妈妈的妈妈|外祖母|外婆|姥姥/, '外婆'],
  [/父亲的父亲|爸爸的爸爸|祖父|爷爷/, '爷爷'],
  [/母亲的父亲|妈妈的父亲|外祖父|外公|姥爷/, '外公'],
]

const DIRECT_KINSHIP_RE = /(?:的|为|是)[^，。；、]{0,8}?(大哥|二哥|三哥|四哥|五哥|长兄|二兄|三兄|大姐|二姐|三姐|小弟|小妹|兄长|哥哥|姐姐|弟弟|妹妹|父亲|母亲|爸爸|妈妈|准嫂子|嫂子|姐夫|妹夫|弟妹|未婚妻|未婚夫|妻子|丈夫|初恋|男友|女友|恋人|导师|教授|恩师|老师|挚友|好友|朋友|室友|同学)/

const EDGE_ROLE_ALLOW_RE = /^(大哥|二哥|三哥|四哥|五哥|长兄|二兄|三兄|大姐|二姐|三姐|小弟|小妹|兄长|哥哥|姐姐|弟弟|妹妹|父亲|母亲|奶奶|外婆|爷爷|外公|准嫂子|嫂子|姐夫|妹夫|弟妹|未婚妻|未婚夫|妻子|丈夫|初恋|少年恋慕|男友|女友|恋人|导师|教授|恩师|老师|挚友|好友|朋友|室友|同学|宿敌|对手)$/

const GENERIC_SIBLING_EDGE_RE = /^(兄妹|兄弟|姐妹|手足)$/
const SIBLING_ROLE_RE = /^(大哥|二哥|三哥|四哥|五哥|长兄|二兄|三兄|大姐|二姐|三姐|小弟|小妹|兄长|哥哥|姐姐|弟弟|妹妹)$/
const ELDER_MENTOR_ROLE_RE = /^(奶奶|外婆|爷爷|外公|导师|教授|恩师|老师)$/

function rootDirectEdgePrefix(nodeId: string): string {
  const rid = rootNode.value?.id
  if (!rid || nodeId === rid) return ''
  const edge = props.edges.find(
    e => (e.source === rid && e.target === nodeId) || (e.source === nodeId && e.target === rid),
  )
  const raw = (edge?.label || '').trim()
  if (!raw) return ''
  const sepIdx = raw.search(/[；;。·]/)
  return sepIdx > 0 ? raw.slice(0, sepIdx).trim() : raw
}

function inferKinshipRole(node: TopicMapNode | null | undefined): string {
  if (!node || node.id === rootNode.value?.id) return ''
  const explicit = (node.tag || '').trim()
  if (explicit && explicit !== node.label && explicit !== '核心主题') return explicit

  const sum = (node.summary || '').trim().slice(0, 48)
  const labelAndSum = `${node.label} ${sum}`

  // 1) 优先识别复合亲属称谓（如『父亲的母亲』->『奶奶』，防止误判成『母亲』）
  for (const [re, role] of COMPOUND_KINSHIP_RULES) {
    if (re.test(labelAndSum)) return role
  }

  // 2) 若与主角的直接关系边写明了具体单方称谓（如『准嫂子』『少年恋慕』『初恋』），优先采用主角视角称谓
  const edgeHead = rootDirectEdgePrefix(node.id)
  if (edgeHead && EDGE_ROLE_ALLOW_RE.test(edgeHead) && edgeHead !== node.label) {
    return edgeHead
  }

  // 3) 从简介开头提取具体称谓/排行/职业身份（如『塔拉的姐姐』『塔拉的二哥』『塔拉的犹太历史课教授』）
  if (sum) {
    const m = sum.match(DIRECT_KINSHIP_RE)
    if (m && m[1] && m[1] !== node.label) return m[1]
  }
  return ''
}

function cardRoleBadge(node: TopicMapNode | null | undefined): string {
  if (!node || node.id === rootNode.value?.id) return ''
  const role = inferKinshipRole(node)
  if (role) return role
  if (props.visualForm === 'network' && node.group && node.group !== node.label && node.group !== '核心主题') {
    return node.group
  }
  return ''
}

function displayEdgeLabel(raw?: string, targetNode?: TopicMapNode | null): string {
  const text = (raw || '').trim()
  let base = text
  if (text.length > 8) {
    // 若模型在关系词后附带了长解释句（如『父女；反学校立场与求学选择冲突』），胶囊上精炼展示核心词，完整内容留给弹窗与检索
    const sepIdx = text.search(/[；;。]/)
    if (sepIdx >= 2 && sepIdx <= 8) base = text.slice(0, sepIdx)
    else base = `${text.slice(0, 7)}…`
  }
  if (targetNode) {
    const role = inferKinshipRole(targetNode)
    if (role && !base.includes(role)) {
      // 手足泛称（兄妹/兄弟/姐妹）直接落到具体排行与性别称谓（大哥/二哥/三哥/哥哥/姐姐/妹妹/弟弟）
      if (GENERIC_SIBLING_EDGE_RE.test(base) && SIBLING_ROLE_RE.test(role)) {
        return role
      }
      // 祖孙/师生等对偶词补充具体称谓（如『奶奶·祖孙』『教授·师生』『导师·师生』）
      if (/^(祖孙|师生)$/.test(base) && ELDER_MENTOR_ROLE_RE.test(role)) {
        return `${role}·${base}`
      }
    }
  }
  return base
}

function linkPillText(link: PlacedLink): string {
  const rid = rootNode.value?.id
  // 仅当连线与主角/中心节点直接相连时，才用对方的具体称谓细化『兄妹/姐妹/祖孙/师生』胶囊；旁系两人之间的边（如『肖恩→泰勒：兄弟』）保持原样
  if (rid && (link.sourceId === rid || link.targetId === rid)) {
    const otherId = link.sourceId === rid ? link.targetId : link.sourceId
    return displayEdgeLabel(link.label, nodeById.value.get(otherId))
  }
  return displayEdgeLabel(link.label)
}

function markerIdFor(color: string): string {
  const safe = (color || '#2d6a5b').replace(/[^a-zA-Z0-9]/g, '')
  return `tm-arrow-${safe || 'default'}`
}

const TENSION_LABEL_RE = /控制|压制|暴力|支配|冲突|反对|决裂|敌对|背叛|威胁|对抗|撕裂|羞辱|打压|排斥|施压|操纵/
const CONTRAST_LABEL_RE = /条件|对照|疏离|妥协|沉默|分化|隔阂|裂痕|分离/

function edgeStrokeColor(edge: TopicMapEdge, fallback = '#2d6a5b'): string {
  const lbl = edge.label || ''
  if (edge.kind === 'tension' || TENSION_LABEL_RE.test(lbl)) return '#a14b57'
  if (edge.kind === 'contrast' || CONTRAST_LABEL_RE.test(lbl)) return '#9c6b22'
  return fallback
}

// ── 7 种空间 SVG 形态的确定性零重叠布局引擎 ──
const svgScene = computed<SvgScene>(() => {
  const root = rootNode.value
  if (!root) return { width: 960, height: 540, nodes: [], links: [], halos: [] }

  // 1) 树状 · 横向思维导图（Tree）
  if (props.visualForm === 'tree') {
    const NODE_W = 204
    const ROOT_W = 224
    const NODE_H = 54
    const ROOT_H = 66
    const GAP_Y = 16
    const COL_X = 272
    const PAD = 48

    const heights = new Map<string, number>()
    const calcH = (nid: string): number => {
      const kids = collapsedIds.value.has(nid) ? [] : (childrenMap.value.get(nid) || [])
      const selfH = nid === root.id ? ROOT_H : NODE_H
      if (!kids.length) {
        heights.set(nid, selfH)
        return selfH
      }
      let sum = 0
      for (const k of kids) sum += calcH(k.id)
      sum += GAP_Y * (kids.length - 1)
      const h = Math.max(selfH, sum)
      heights.set(nid, h)
      return h
    }
    const totalH = calcH(root.id)
    const placed: PlacedNode[] = []
    const links: PlacedLink[] = []
    const posMap = new Map<string, PlacedNode>()
    let maxRight = 0

    const layout = (nid: string, depth: number, topY: number) => {
      const n = nodeById.value.get(nid)
      if (!n) return
      const w = nid === root.id ? ROOT_W : NODE_W
      const h = nid === root.id ? ROOT_H : NODE_H
      const subH = heights.get(nid) || h
      const x = PAD + depth * COL_X
      const y = topY + (subH - h) / 2
      const item: PlacedNode = { node: n, x, y, w, h, depth, tone: toneFor(n), isRoot: nid === root.id }
      placed.push(item)
      posMap.set(nid, item)
      maxRight = Math.max(maxRight, x + w)

      const kids = collapsedIds.value.has(nid) ? [] : (childrenMap.value.get(nid) || [])
      let curY = topY
      for (const k of kids) {
        const kh = heights.get(k.id) || NODE_H
        layout(k.id, depth + 1, curY)
        const childItem = posMap.get(k.id)
        if (childItem) {
          const matched = props.edges.find(
            e => (e.source === nid && e.target === k.id) || (e.source === k.id && e.target === nid),
          )
          const sx = x + w
          const sy = y + h / 2
          const ex = childItem.x
          const ey = childItem.y + childItem.h / 2
          links.push({
            id: `tr_${nid}_${k.id}`,
            path: cubicH(sx, sy, ex, ey),
            stroke: matched && (matched.kind === 'tension' || matched.kind === 'contrast') ? '#a14b57' : childItem.tone.stroke,
            dashed: matched?.kind === 'contrast',
            arrow: Boolean(matched?.label),
            label: matched?.label || undefined,
            labelX: matched?.label ? (sx + ex) / 2 : undefined,
            labelY: matched?.label ? (sy + ey) / 2 - 10 : undefined,
            sourceId: nid,
            targetId: k.id,
          })
        }
        curY += kh + GAP_Y
      }
    }
    layout(root.id, 0, PAD)
    // 补绘真正跨分支的横向关联弧线（跳过已由树形路径连接的祖先-后代冗余边，避免思维导图出现凌乱飞线）
    const isAncestor = (ancId: string, descId: string): boolean => {
      let cur = nodeById.value.get(descId)?.parent_id
      const guard = new Set<string>([descId])
      while (cur && !guard.has(cur)) {
        if (cur === ancId) return true
        guard.add(cur)
        cur = nodeById.value.get(cur)?.parent_id
      }
      return false
    }
    const treeParentPairs = new Set(links.map(l => `${l.sourceId}<->${l.targetId}`))
    for (const e of props.edges) {
      if (treeParentPairs.has(`${e.source}<->${e.target}`) || treeParentPairs.has(`${e.target}<->${e.source}`)) continue
      if (isAncestor(e.source, e.target) || isAncestor(e.target, e.source)) continue
      const a = posMap.get(e.source)
      const b = posMap.get(e.target)
      if (!a || !b) continue
      const p1 = clipToRectBorder(a.x + a.w / 2, a.y + a.h / 2, a.w, a.h, b.x + b.w / 2, b.y + b.h / 2, 3)
      const p2 = clipToRectBorder(b.x + b.w / 2, b.y + b.h / 2, b.w, b.h, a.x + a.w / 2, a.y + a.h / 2, 7)
      const q = quadCurve(p1.x, p1.y, p2.x, p2.y, 0.22)
      links.push({
        id: `tr_x_${e.id}`,
        path: q.path,
        stroke: edgeStrokeColor(e, '#2d6a5b'),
        dashed: true,
        arrow: true,
        label: e.label || undefined,
        labelX: e.label ? q.lx : undefined,
        labelY: e.label ? q.ly : undefined,
        sourceId: e.source,
        targetId: e.target,
      })
    }
    deconflictLinkLabels(links)
    return { width: Math.max(900, maxRight + PAD + 40), height: Math.max(460, totalH + PAD * 2), nodes: placed, links, halos: [] }
  }

  // 2) 辐射状 · 中心发散图（Radial）—— 统一均分扇区槽位 + 弦长保底外环半径 + 完整绘制关系词与跨节点关系弧线
  if (props.visualForm === 'radial') {
    const l1 = topLevelNodes.value
    const count = Math.max(1, l1.length)
    const kidLists = l1.map(n => collectDescendants(n.id, true))
    const totalL2 = kidLists.reduce((acc, arr) => acc + arr.length, 0)
    const weights = kidLists.map(arr => Math.max(1, arr.length))
    const totalWeight = weights.reduce((a, b) => a + b, 0)
    const sectorSpans = weights.map(w => (Math.PI * 2 * w) / totalWeight)
    let minL1Gap = count <= 1 ? Math.PI : Math.PI * 2
    for (let i = 0; i < count; i += 1) {
      const gap = (sectorSpans[i] + sectorSpans[(i + 1) % count]) / 2
      if (gap < minL1Gap) minL1Gap = gap
    }
    const starStagger = totalL2 === 0 && count >= 7 ? 88 : 0
    const minR1Base = totalL2 === 0 && count >= 5 ? 255 : 265
    const r1ByChord = count <= 1
      ? minR1Base
      : Math.ceil((starStagger > 0 ? 78 : 120) / Math.sin(Math.min(Math.PI / 2, minL1Gap / 2)))
    const r1 = Math.max(minR1Base, r1ByChord)
    const minUnitAng = (Math.PI * 2) / Math.max(1, totalWeight)
    const minR2ByChord = totalWeight <= 1 ? 0 : Math.ceil(106 / Math.sin(Math.min(Math.PI / 2, minUnitAng / 2)))
    const r2 = totalL2 > 0 ? Math.max(r1 + 245, minR2ByChord) : r1
    const stagger = totalL2 > 14 ? 72 : 0
    const cx = r2 + Math.max(stagger, starStagger) + 128
    const cy = r2 + Math.max(stagger, starStagger) + 86
    const placed: PlacedNode[] = []
    const links: PlacedLink[] = []
    const centerById = new Map<string, { x: number; y: number; w: number; h: number }>()
    const usedEdgeIds = new Set<string>()
    const edgePairSet = new Set(props.edges.map(e => `${e.source}->${e.target}`))

    const ROOT_W = 204
    const ROOT_H = 68
    placed.push({
      node: root, x: cx - ROOT_W / 2, y: cy - ROOT_H / 2, w: ROOT_W, h: ROOT_H, depth: 0, tone: PALETTE[0], isRoot: true,
    })
    centerById.set(root.id, { x: cx, y: cy, w: ROOT_W, h: ROOT_H })

    const findPairEdge = (aId: string, bId: string) =>
      props.edges.find(
        e => !usedEdgeIds.has(e.id) && ((e.source === aId && e.target === bId) || (e.source === bId && e.target === aId)),
      )

    let cursorAng = -Math.PI / 2
    let globalL2Idx = 0
    l1.forEach((n, idx) => {
      const sectorSpan = sectorSpans[idx]
      const ang = cursorAng + sectorSpan / 2
      const rSelf = r1 + (starStagger > 0 && idx % 2 === 1 ? starStagger : 0)
      const nx = cx + Math.cos(ang) * rSelf
      const ny = cy + Math.sin(ang) * rSelf
      const w = 176
      const h = 54
      const tone = toneFor(n)
      placed.push({ node: n, x: nx - w / 2, y: ny - h / 2, w, h, depth: 1, tone, isRoot: false })
      centerById.set(n.id, { x: nx, y: ny, w, h })

      const rel = findPairEdge(root.id, n.id)
      if (rel) usedEdgeIds.add(rel.id)
      const isRev = rel?.source === n.id
      const fromCenter = isRev ? { x: nx, y: ny, w, h } : { x: cx, y: cy, w: ROOT_W, h: ROOT_H }
      const toCenter = isRev ? { x: cx, y: cy, w: ROOT_W, h: ROOT_H } : { x: nx, y: ny, w, h }
      const pStart = clipToRectBorder(fromCenter.x, fromCenter.y, fromCenter.w, fromCenter.h, toCenter.x, toCenter.y, 3)
      const pEnd = clipToRectBorder(toCenter.x, toCenter.y, toCenter.w, toCenter.h, fromCenter.x, fromCenter.y, rel ? 7 : 3)
      const q = quadCurve(pStart.x, pStart.y, pEnd.x, pEnd.y, 0.06)
      const stroke = rel ? edgeStrokeColor(rel, tone.stroke) : tone.stroke
      links.push({
        id: `rad_${n.id}`,
        path: q.path,
        stroke,
        dashed: rel?.kind === 'contrast',
        arrow: Boolean(rel),
        label: rel?.label || undefined,
        labelX: rel?.label ? q.lx : undefined,
        labelY: rel?.label ? q.ly : undefined,
        sourceId: isRev ? n.id : root.id,
        targetId: isRev ? root.id : n.id,
      })

      const kids = kidLists[idx]
      if (kids.length) {
        kids.forEach((k, ki) => {
          const ka = cursorAng + ((ki + 0.5) / kids.length) * sectorSpan
          const rk = r2 + (globalL2Idx % 2 === 1 ? stagger : 0)
          globalL2Idx += 1
          const kx = cx + Math.cos(ka) * rk
          const ky = cy + Math.sin(ka) * rk
          const kw = 166
          const kh = 48
          placed.push({ node: k, x: kx - kw / 2, y: ky - kh / 2, w: kw, h: kh, depth: 2, tone, isRoot: false })
          centerById.set(k.id, { x: kx, y: ky, w: kw, h: kh })
          const kRel = findPairEdge(n.id, k.id)
          if (kRel) usedEdgeIds.add(kRel.id)
          const ks = clipToRectBorder(nx, ny, w, h, kx, ky, 3)
          const ke = clipToRectBorder(kx, ky, kw, kh, nx, ny, kRel ? 7 : 3)
          const qk = quadCurve(ks.x, ks.y, ke.x, ke.y, 0.05)
          links.push({
            id: `rad_${n.id}_${k.id}`,
            path: qk.path,
            stroke: kRel && (kRel.kind === 'tension' || kRel.kind === 'contrast') ? '#a14b57' : tone.stroke,
            dashed: !kRel || kRel.kind === 'contrast',
            arrow: Boolean(kRel),
            label: kRel?.label || undefined,
            labelX: kRel?.label ? qk.lx : undefined,
            labelY: kRel?.label ? qk.ly : undefined,
            sourceId: n.id,
            targetId: k.id,
          })
        })
      }
      cursorAng += sectorSpan
    })

    // 补绘全部横向/跨节点关系边（例如 父亲 -> 肖恩「结盟」、母亲 -> 父亲「依附」），绝不漏画任何关系
    for (const e of props.edges) {
      if (usedEdgeIds.has(e.id)) continue
      const a = centerById.get(e.source)
      const b = centerById.get(e.target)
      if (!a || !b) continue
      const hasReverse = edgePairSet.has(`${e.target}->${e.source}`)
      const bend = hasReverse ? 0.24 : 0.18
      const p1 = clipToRectBorder(a.x, a.y, a.w, a.h, b.x, b.y, 3)
      const p2 = clipToRectBorder(b.x, b.y, b.w, b.h, a.x, a.y, 7)
      const q = quadCurve(p1.x, p1.y, p2.x, p2.y, bend)
      links.push({
        id: `rad_x_${e.id}`,
        path: q.path,
        stroke: e.kind === 'tension' || e.kind === 'contrast' ? '#a14b57' : '#2d6a5b',
        dashed: true,
        arrow: true,
        label: e.label || undefined,
        labelX: e.label ? q.lx : undefined,
        labelY: e.label ? q.ly : undefined,
        sourceId: e.source,
        targetId: e.target,
      })
    }

    deconflictLinkLabels(links)
    const guideRings = totalL2 > 0
      ? [{ cx, cy, r: r1 }, { cx, cy, r: r2 }]
      : [{ cx, cy, r: r1 }]
    return { width: cx * 2, height: cy * 2, nodes: placed, links, halos: [], guideRings }
  }

  // 3) 层级图 · 垂直结构树（Org / Lineage）
  if (props.visualForm === 'org') {
    const NODE_W = 180
    const ROOT_W = 220
    const NODE_H = 54
    const ROOT_H = 66
    const GAP_X = 20
    const ROW_Y = 114
    const PAD = 48

    const widths = new Map<string, number>()
    const calcW = (nid: string): number => {
      const kids = collapsedIds.value.has(nid) ? [] : (childrenMap.value.get(nid) || [])
      const selfW = nid === root.id ? ROOT_W : NODE_W
      if (!kids.length) {
        widths.set(nid, selfW)
        return selfW
      }
      let sum = 0
      for (const k of kids) sum += calcW(k.id)
      sum += GAP_X * (kids.length - 1)
      const w = Math.max(selfW, sum)
      widths.set(nid, w)
      return w
    }
    const totalW = calcW(root.id)
    const placed: PlacedNode[] = []
    const links: PlacedLink[] = []
    const posMap = new Map<string, PlacedNode>()
    let maxBottom = 0

    const layout = (nid: string, depth: number, leftX: number) => {
      const n = nodeById.value.get(nid)
      if (!n) return
      const w = nid === root.id ? ROOT_W : NODE_W
      const h = nid === root.id ? ROOT_H : NODE_H
      const subW = widths.get(nid) || w
      const x = leftX + (subW - w) / 2
      const y = PAD + depth * ROW_Y
      const item: PlacedNode = { node: n, x, y, w, h, depth, tone: toneFor(n), isRoot: nid === root.id }
      placed.push(item)
      posMap.set(nid, item)
      maxBottom = Math.max(maxBottom, y + h)

      const kids = collapsedIds.value.has(nid) ? [] : (childrenMap.value.get(nid) || [])
      let curX = leftX
      for (const k of kids) {
        const kw = widths.get(k.id) || NODE_W
        layout(k.id, depth + 1, curX)
        const childItem = posMap.get(k.id)
        if (childItem) {
          const matched = props.edges.find(
            e => (e.source === nid && e.target === k.id) || (e.source === k.id && e.target === nid),
          )
          const sx = x + w / 2
          const sy = y + h
          const ex = childItem.x + childItem.w / 2
          const ey = childItem.y
          links.push({
            id: `org_${nid}_${k.id}`,
            path: orthoV(sx, sy, ex, ey),
            stroke: matched && (matched.kind === 'tension' || matched.kind === 'contrast') ? '#a14b57' : childItem.tone.stroke,
            dashed: matched?.kind === 'contrast',
            arrow: Boolean(matched?.label),
            label: matched?.label || undefined,
            labelX: matched?.label ? ex : undefined,
            labelY: matched?.label ? (sy + ey) / 2 - 2 : undefined,
            sourceId: nid,
            targetId: k.id,
          })
        }
        curX += kw + GAP_X
      }
    }
    layout(root.id, 0, PAD)
    return { width: Math.max(880, totalW + PAD * 2), height: Math.max(460, maxBottom + PAD + 24), nodes: placed, links, halos: [] }
  }

  // 4) 流程状 · 因果推演图（Flowchart）—— 顶部多车道错层弧线避免双向标签重叠
  if (props.visualForm === 'flowchart') {
    const stages = topLevelNodes.value
    const STEP_W = 206
    const STEP_H = 58
    const GAP_X = 94
    const SUB_H = 48
    const SUB_GAP = 14
    const PAD_X = 56
    const crossEdges = props.edges.filter(e => {
      const ai = stages.findIndex(s => s.id === e.source)
      const bi = stages.findIndex(s => s.id === e.target)
      return ai >= 0 && bi >= 0 && bi !== ai + 1
    })
    const TOP_Y = Math.max(132, 92 + Math.min(5, crossEdges.length) * 30)

    const placed: PlacedNode[] = []
    const links: PlacedLink[] = []
    const posMap = new Map<string, PlacedNode>()
    let maxY = TOP_Y + STEP_H + 80

    stages.forEach((st, idx) => {
      const x = PAD_X + idx * (STEP_W + GAP_X)
      const y = TOP_Y
      const tone = toneFor(st)
      const item: PlacedNode = {
        node: st, x, y, w: STEP_W, h: STEP_H, depth: 1, tone, isRoot: false, stepBadge: `0${idx + 1}`,
      }
      placed.push(item)
      posMap.set(st.id, item)

      const kids = collectDescendants(st.id, true)
      kids.forEach((k, ki) => {
        const ky = y + STEP_H + 38 + ki * (SUB_H + SUB_GAP)
        const kItem: PlacedNode = { node: k, x: x + 8, y: ky, w: STEP_W - 16, h: SUB_H, depth: 2, tone, isRoot: false }
        placed.push(kItem)
        posMap.set(k.id, kItem)
        maxY = Math.max(maxY, ky + SUB_H)
        links.push({
          id: `fl_sub_${st.id}_${k.id}`,
          path: ki === 0
            ? `M ${x + STEP_W / 2} ${y + STEP_H} L ${x + STEP_W / 2} ${ky}`
            : `M ${x + STEP_W / 2} ${ky - SUB_GAP} L ${x + STEP_W / 2} ${ky}`,
          stroke: tone.stroke,
          dashed: true,
          sourceId: st.id,
          targetId: k.id,
        })
      })
    })

    // 主流程横向箭头边
    for (let i = 0; i < stages.length - 1; i += 1) {
      const a = posMap.get(stages[i].id)!
      const b = posMap.get(stages[i + 1].id)!
      const matched = props.edges.find(e => e.source === stages[i].id && e.target === stages[i + 1].id)
      const yMid = a.y + a.h / 2
      links.push({
        id: `fl_seq_${i}`,
        path: `M ${a.x + a.w} ${yMid} L ${b.x - 4} ${yMid}`,
        stroke: a.tone.stroke,
        arrow: true,
        label: matched?.label || '推进',
        labelX: (a.x + a.w + b.x) / 2,
        labelY: yMid - 15,
        sourceId: stages[i].id,
        targetId: stages[i + 1].id,
      })
    }

    // 跨阶段因果/反馈弧线（按车道错层排布，双向边自动分离不重叠）
    crossEdges.forEach((e, lane) => {
      const a = posMap.get(e.source)
      const b = posMap.get(e.target)
      if (!a || !b) return
      const offsetX = ((lane % 3) - 1) * 26
      const ax = a.x + a.w / 2 + offsetX
      const bx = b.x + b.w / 2 - offsetX
      const ctrlY = Math.max(14, TOP_Y - 48 - lane * 34)
      const labelY = 0.25 * a.y + 0.5 * ctrlY + 0.25 * b.y
      links.push({
        id: `fl_arc_${e.id}`,
        path: `M ${ax} ${a.y - 2} Q ${(ax + bx) / 2} ${ctrlY} ${bx} ${b.y - 4}`,
        stroke: e.kind === 'support' ? '#2d6a5b' : '#a14b57',
        dashed: true,
        arrow: true,
        label: e.label,
        labelX: (ax + bx) / 2,
        labelY,
        sourceId: e.source,
        targetId: e.target,
      })
    })

    const totalW = Math.max(920, PAD_X * 2 + stages.length * (STEP_W + GAP_X) - GAP_X)
    return { width: totalW, height: Math.max(460, maxY + 56), nodes: placed, links, halos: [] }
  }

  // 5) 鱼骨图 · 根因剖析图（Fishbone / Ishikawa）—— 完整保留全部细因，零裁剪零重叠
  if (props.visualForm === 'fishbone') {
    const bones = topLevelNodes.value
    const cols = Math.max(1, Math.ceil(bones.length / 2))
    const boneKids = bones.map(b => collectDescendants(b.id, false))
    const maxKids = boneKids.reduce((mx, arr) => Math.max(mx, arr.length), 2)
    const ribVertical = Math.max(255, (maxKids + 1) * 70)
    const COL_STEP = 390
    const HEAD_W = 206
    const HEAD_H = 70
    const spineStartX = 250
    const spineEndX = spineStartX + cols * COL_STEP + 60
    const spineY = ribVertical + 108
    const placed: PlacedNode[] = []
    const links: PlacedLink[] = []

    // 右侧鱼头（结果/核心主题）
    placed.push({
      node: root, x: spineEndX, y: spineY - HEAD_H / 2, w: HEAD_W, h: HEAD_H, depth: 0, tone: PALETTE[0], isRoot: true,
    })

    bones.forEach((b, idx) => {
      const col = Math.floor(idx / 2)
      const isTop = idx % 2 === 0
      const sign = isTop ? -1 : 1
      const attachX = spineStartX + (col + 0.72) * COL_STEP
      const tipX = attachX - 96
      const tipY = spineY + sign * ribVertical
      const tone = toneFor(b)
      const bw = 188
      const bh = 52

      // 主骨斜线
      links.push({
        id: `fb_rib_${b.id}`,
        path: `M ${tipX} ${tipY} L ${attachX} ${spineY}`,
        stroke: tone.stroke,
        sourceId: b.id,
        targetId: root.id,
      })

      // 主因节点放在骨尖
      placed.push({
        node: b,
        x: tipX - bw / 2,
        y: isTop ? tipY - bh - 8 : tipY + 8,
        w: bw,
        h: bh,
        depth: 1,
        tone,
        isRoot: false,
      })

      // 完整呈现全部细因（绝不 slice 丢节点，含 3 层深入展开节点）
      const kids = boneKids[idx]
      kids.forEach((k, ki) => {
        const t = (ki + 1) / (kids.length + 1)
        const rx = tipX + (attachX - tipX) * t
        const ry = tipY + (spineY - tipY) * t
        const kw = 166
        const kh = 44
        const kx = rx - kw - 18
        const ky = ry - kh / 2
        placed.push({ node: k, x: kx, y: ky, w: kw, h: kh, depth: 2, tone, isRoot: false })
        links.push({
          id: `fb_sub_${k.id}`,
          path: `M ${kx + kw} ${ry} L ${rx} ${ry}`,
          stroke: tone.stroke,
          dashed: true,
          sourceId: k.id,
          targetId: b.id,
        })
      })
    })

    // 鱼尾折线 + 中心脊椎
    const tailX = spineStartX - 36
    const spinePath = `M ${tailX - 24} ${spineY - 34} L ${tailX} ${spineY} L ${tailX - 24} ${spineY + 34} M ${tailX} ${spineY} L ${spineEndX - 6} ${spineY}`
    return {
      width: Math.max(980, spineEndX + HEAD_W + 56),
      height: spineY * 2 + 24,
      nodes: placed,
      links,
      halos: [],
      spinePath,
    }
  }

  // 6) 环状 · 循环闭环图（Cycle）—— 阶段卡片内嵌可点击子节点胶囊，100% 信息完整不丢叶子
  if (props.visualForm === 'cycle') {
    const stages = topLevelNodes.value
    const n = Math.max(1, stages.length)
    const stageKids = stages.map(st => collectDescendants(st.id, false))
    const maxKids = stageKids.reduce((mx, arr) => Math.max(mx, arr.length), 0)
    const stageW = 216
    const stageH = maxKids > 0 ? Math.min(168, 70 + Math.ceil(maxKids / 2) * 26) : 64
    const rx = Math.max(320, n * 68)
    const ry = Math.max(255, n * 52 + (maxKids > 0 ? 32 : 0))
    const cx = rx + stageW / 2 + 64
    const cy = ry + stageH / 2 + 56
    const placed: PlacedNode[] = []
    const links: PlacedLink[] = []

    // 居中主题核心圆核
    placed.push({
      node: root, x: cx - 108, y: cy - 48, w: 216, h: 96, depth: 0, tone: PALETTE[0], isRoot: true,
    })

    const centers: { x: number; y: number; node: TopicMapNode; tone: AccentTone }[] = []
    stages.forEach((st, idx) => {
      const ang = -Math.PI / 2 + (idx * Math.PI * 2) / n
      const x = cx + Math.cos(ang) * rx
      const y = cy + Math.sin(ang) * ry
      const tone = toneFor(st)
      const kids = stageKids[idx]
      placed.push({
        node: st,
        x: x - stageW / 2,
        y: y - stageH / 2,
        w: stageW,
        h: stageH,
        depth: 1,
        tone,
        isRoot: false,
        stepBadge: `0${idx + 1}`,
        inlineChildren: kids,
      })
      centers.push({ x, y, node: st, tone })
    })

    // 顺时针环形流转箭头与标签（沿外圆弧清晰绕行卡片外侧）
    for (let i = 0; i < centers.length; i += 1) {
      const a = centers[i]
      const b = centers[(i + 1) % centers.length]
      const matched = props.edges.find(e => e.source === a.node.id && e.target === b.node.id)
      const angA = -Math.PI / 2 + (i * Math.PI * 2) / n
      const angB = -Math.PI / 2 + (((i + 1) % n) * Math.PI * 2) / n
      let dAng = angB - angA
      if (dAng <= 0) dAng += Math.PI * 2
      const startA = angA + dAng * 0.24
      const endA = angA + dAng * 0.76
      const midA = angA + dAng * 0.5
      const sx = cx + Math.cos(startA) * (rx * 1.03)
      const sy = cy + Math.sin(startA) * (ry * 1.03)
      const ex = cx + Math.cos(endA) * (rx * 1.03)
      const ey = cy + Math.sin(endA) * (ry * 1.03)
      const cpx = cx + Math.cos(midA) * (rx * 1.2)
      const cpy = cy + Math.sin(midA) * (ry * 1.2)
      const lx = 0.25 * sx + 0.5 * cpx + 0.25 * ex
      const ly = 0.25 * sy + 0.5 * cpy + 0.25 * ey
      links.push({
        id: `cyc_${i}`,
        path: `M ${sx} ${sy} Q ${cpx} ${cpy} ${ex} ${ey}`,
        stroke: a.tone.stroke,
        arrow: true,
        label: matched?.label || '循环推进',
        labelX: lx,
        labelY: ly,
        sourceId: a.node.id,
        targetId: b.node.id,
      })
    }

    return {
      width: cx * 2,
      height: cy * 2,
      nodes: placed,
      links,
      halos: [],
      cycleRing: { cx, cy, rx, ry },
    }
  }

  // 7) 网状 · 人物/主题关联图（Network）—— 主角居中紧凑双环零重叠布局 + 阵营色标 + 清晰彩色关系箭头
  const nonRoot = props.nodes.filter(n => n.id !== root.id)
  const hasRootEdges = props.edges.some(e => e.source === root.id || e.target === root.id)
  const grouped = new Map<string, TopicMapNode[]>()
  for (const n of nonRoot) {
    const g = n.group || '核心要素'
    const arr = grouped.get(g) || []
    arr.push(n)
    grouped.set(g, arr)
  }
  const groupEntries = Array.from(grouped.entries())
  const hasRealClusters = groupEntries.some(([, members]) => members.length >= 2)
  const NW = hasRootEdges ? 166 : 176
  const NH = hasRootEdges ? 52 : 54
  const ROOT_W = 196
  const ROOT_H = 66
  const placed: PlacedNode[] = []
  const halos: ClusterHalo[] = []
  let guideRings: { cx: number; cy: number; r: number }[] | undefined
  const centerById = new Map<string, { x: number; y: number; w: number; h: number; ring?: number }>()
  let cx = 620
  let cy = 540

  if (hasRootEdges && nonRoot.length >= 2) {
    // 主角/核心居中人物关系网：按阵营有序排布在紧凑双环（数学保证 N=2..24 零重叠且画布紧凑，所有连线与关系词一眼看清）
    const ordered: { node: TopicMapNode; gName: string; tone: AccentTone }[] = []
    groupEntries.forEach(([gName, members], gi) => {
      const tone = groupToneMap.value.get(gName) || PALETTE[gi % PALETTE.length]
      for (const m of members) ordered.push({ node: m, gName, tone })
    })
    const N = ordered.length
    const useTwoRings = N >= 8
    const innerCount = useTwoRings ? Math.floor(N / 2) : N
    const outerCount = useTwoRings ? N - innerCount : 0
    const rInner = Math.max(248, innerCount <= 2 ? 248 : Math.ceil(102 / Math.sin(Math.PI / innerCount)))
    const rOuter = useTwoRings ? Math.max(rInner + 204, Math.ceil(102 / Math.sin(Math.PI / outerCount))) : rInner
    const maxR = rOuter
    cx = maxR + NW / 2 + 56
    cy = maxR + NH / 2 + 56

    placed.push({
      node: root, x: cx - ROOT_W / 2, y: cy - ROOT_H / 2, w: ROOT_W, h: ROOT_H, depth: 0, tone: PALETTE[0], isRoot: true,
    })
    centerById.set(root.id, { x: cx, y: cy, w: ROOT_W, h: ROOT_H, ring: 0 })

    guideRings = useTwoRings
      ? [{ cx, cy, r: rInner }, { cx, cy, r: rOuter }]
      : [{ cx, cy, r: rInner }]

    let ii = 0
    let oi = 0
    ordered.forEach(({ node: m, tone }, idx) => {
      const onInner = !useTwoRings || (idx % 2 === 0 && ii < innerCount)
      let ang: number
      let r: number
      if (onInner) {
        ang = -Math.PI / 2 + ((ii + 0.5) / innerCount) * Math.PI * 2
        r = rInner
        ii += 1
      } else {
        ang = -Math.PI / 2 + (oi / outerCount) * Math.PI * 2
        r = rOuter
        oi += 1
      }
      const mx = cx + Math.cos(ang) * r
      const my = cy + Math.sin(ang) * r
      placed.push({ node: m, x: mx - NW / 2, y: my - NH / 2, w: NW, h: NH, depth: onInner ? 1 : 2, tone, isRoot: false })
      centerById.set(m.id, { x: mx, y: my, w: NW, h: NH, ring: onInner ? 1 : 2 })
    })
  } else if (!hasRealClusters && nonRoot.length >= 2) {
    // 无中心连线且无多成员聚落：紧凑单环排布
    const mCount = nonRoot.length
    const ringR = Math.max(240, Math.ceil(122 / Math.sin(Math.PI / mCount)))
    cx = ringR + NW / 2 + 76
    cy = ringR * 0.9 + NH / 2 + 76
    nonRoot.forEach((m, mi) => {
      const ma = -Math.PI / 2 + (mi * Math.PI * 2) / mCount
      const mx = cx + Math.cos(ma) * ringR
      const my = cy + Math.sin(ma) * ringR * 0.9
      const tone = toneFor(m)
      placed.push({ node: m, x: mx - NW / 2, y: my - NH / 2, w: NW, h: NH, depth: 1, tone, isRoot: false })
      centerById.set(m.id, { x: mx, y: my, w: NW, h: NH })
    })
  } else {
    const gCount = Math.max(1, groupEntries.length)
    const clusterSpecs = groupEntries.map(([gName, members], gi) => {
      const mCount = members.length
      const localR = mCount <= 1 ? 0 : Math.ceil(114 / Math.sin(Math.PI / mCount))
      const haloR = localR + 122
      const tone = groupToneMap.value.get(gName) || PALETTE[gi % PALETTE.length]
      return { gName, members, localR, haloR, tone }
    })
    const maxHaloR = clusterSpecs.reduce((mx, s) => Math.max(mx, s.haloR), 130)
    const clusterOrbit = gCount === 1
      ? 0
      : gCount === 2
        ? maxHaloR + 82
        : Math.max(maxHaloR * 1.5, (gCount * (maxHaloR * 2 + 64)) / (Math.PI * 2))
    cx = clusterOrbit + maxHaloR + 84
    cy = clusterOrbit * 0.88 + maxHaloR + 84

    clusterSpecs.forEach(({ gName, members, localR, haloR, tone }, gi) => {
      const gAng = -Math.PI / 2 + (gi * Math.PI * 2) / gCount
      const gcx = gCount === 1 ? cx : cx + Math.cos(gAng) * clusterOrbit
      const gcy = gCount === 1 ? cy : cy + Math.sin(gAng) * (clusterOrbit * 0.88)
      if (members.length >= 2) {
        halos.push({
          id: `halo_${gi}`,
          label: gName,
          cx: gcx,
          cy: gcy,
          r: haloR,
          tone,
        })
      }
      const mCount = members.length
      members.forEach((m, mi) => {
        const ma = -Math.PI / 2 + (mi * Math.PI * 2) / Math.max(1, mCount)
        const mx = gcx + (mCount === 1 && localR === 0 ? 0 : Math.cos(ma) * localR)
        const my = gcy + (mCount === 1 && localR === 0 ? 0 : Math.sin(ma) * localR * 0.88)
        placed.push({ node: m, x: mx - NW / 2, y: my - NH / 2, w: NW, h: NH, depth: m.parent_id === root.id ? 1 : 2, tone, isRoot: false })
        centerById.set(m.id, { x: mx, y: my, w: NW, h: NH })
      })
    })
  }

  const links: PlacedLink[] = []
  const usedPairs = new Set<string>()
  const edgePairSet = new Set(props.edges.map(e => `${e.source}->${e.target}`))
  for (const e of props.edges) {
    const a = centerById.get(e.source)
    const b = centerById.get(e.target)
    if (!a || !b) continue
    usedPairs.add(`${e.source}->${e.target}`)
    const hasReverse = edgePairSet.has(`${e.target}->${e.source}`)
    const isRootToOuter = (a.ring === 0 && b.ring === 2) || (a.ring === 2 && b.ring === 0)
    const isRootToInner = (a.ring === 0 && b.ring === 1) || (a.ring === 1 && b.ring === 0)
    const bend = hasReverse ? 0.22 : (isRootToInner ? 0.04 : (isRootToOuter ? 0.07 : 0.16))
    // 外环连线标签落于内/外环之间的开阔走廊，避免与内环标签挤在同一圆周上
    const labelT = a.ring === 0 && b.ring === 2
      ? 0.72
      : (a.ring === 2 && b.ring === 0 ? 0.28 : 0.52)
    const p1 = clipToRectBorder(a.x, a.y, a.w, a.h, b.x, b.y, 3)
    const p2 = clipToRectBorder(b.x, b.y, b.w, b.h, a.x, a.y, 7)
    const q = quadCurve(p1.x, p1.y, p2.x, p2.y, bend, labelT)
    const color = edgeStrokeColor(e, '#2d6a5b')
    links.push({
      id: `net_${e.id}`,
      path: q.path,
      stroke: color,
      dashed: e.kind === 'contrast',
      arrow: true,
      label: e.label,
      labelX: q.lx,
      labelY: q.ly,
      sourceId: e.source,
      targetId: e.target,
    })
  }
  deconflictLinkLabels(links)
  // 补上同组父子轻量虚线连线（同样裁切至卡片外沿）
  for (const m of nonRoot) {
    if (!m.parent_id || m.parent_id === root.id) continue
    const key = `${m.parent_id}->${m.id}`
    if (usedPairs.has(key)) continue
    const a = centerById.get(m.parent_id)
    const b = centerById.get(m.id)
    if (!a || !b) continue
    const p1 = clipToRectBorder(a.x, a.y, a.w, a.h, b.x, b.y, 2)
    const p2 = clipToRectBorder(b.x, b.y, b.w, b.h, a.x, a.y, 2)
    const q = quadCurve(p1.x, p1.y, p2.x, p2.y, 0.08)
    links.push({
      id: `net_p_${m.id}`,
      path: q.path,
      stroke: toneFor(m).stroke,
      dashed: true,
      sourceId: m.parent_id,
      targetId: m.id,
    })
  }

  return { width: cx * 2, height: cy * 2, nodes: placed, links, halos, guideRings }
})

// ── 面状矩阵分组数据 ──
const matrixGroups = computed(() => {
  const root = rootNode.value
  const top = topLevelNodes.value
  if (top.length >= 2) {
    return top.map((head, idx) => ({
      id: head.id,
      head,
      children: collectDescendants(head.id, false),
      tone: toneFor(head),
      index: idx + 1,
    }))
  }
  const byGroup = new Map<string, TopicMapNode[]>()
  for (const n of props.nodes) {
    if (n.id === root?.id) continue
    const g = n.group || '主题维度'
    const list = byGroup.get(g) || []
    list.push(n)
    byGroup.set(g, list)
  }
  return Array.from(byGroup.entries()).map(([gName, items], idx) => ({
    id: `g_${idx}`,
    head: items[0],
    children: items.slice(1),
    tone: groupToneMap.value.get(gName) || PALETTE[idx % PALETTE.length],
    index: idx + 1,
  }))
})

// ── 线状时间轴步骤间标签 ──
function transitionLabelBetween(sourceId: string, targetId: string): string {
  const found = props.edges.find(e => e.source === sourceId && e.target === targetId)
  return found?.label || ''
}

// ── 聚焦高亮邻居（网状交互降噪） + WKWebView 安全的按色箭头定义 ──
const arrowMarkerColors = computed(() => {
  const set = new Set<string>(['#2d6a5b', '#a14b57'])
  for (const link of svgScene.value.links) {
    if (link.arrow && link.stroke) set.add(link.stroke)
  }
  return Array.from(set)
})

const activeFocusId = computed(() => hoveredNodeId.value || props.selectedNodeId)

// ── 关系条件搜索与类型筛选（适用于所有带关系连线的空间图） ──
type RelKindFilter = 'all' | 'support' | 'tension' | 'contrast'
const relQuery = ref('')
const relKindFilter = ref<RelKindFilter>('all')
const matchTrayCollapsed = ref(false)

function classifyLinkKind(link: PlacedLink): 'support' | 'tension' | 'contrast' {
  if (link.stroke === '#a14b57') return 'tension'
  if (link.stroke === '#9c6b22') return 'contrast'
  return 'support'
}

const hasRelationSearch = computed(() =>
  isSvgForm.value && svgScene.value.links.some(l => Boolean(l.label) || Boolean(l.arrow)),
)

const relKindCounts = computed(() => {
  let all = 0
  let support = 0
  let tension = 0
  let contrast = 0
  for (const l of svgScene.value.links) {
    if (!l.label && !l.arrow) continue
    all += 1
    const k = classifyLinkKind(l)
    if (k === 'tension') tension += 1
    else if (k === 'contrast') contrast += 1
    else support += 1
  }
  return { all, support, tension, contrast }
})

const hasActiveRelFilter = computed(() =>
  Boolean(relQuery.value.trim()) || relKindFilter.value !== 'all',
)

const filteredRelState = computed(() => {
  if (!hasActiveRelFilter.value) return null
  const q = relQuery.value.trim().toLowerCase()
  const kindF = relKindFilter.value
  const matchedLinks: PlacedLink[] = []
  const matchedLinkIds = new Set<string>()
  const matchedNodeIds = new Set<string>()

  const nodeText = (n: TopicMapNode | undefined): string => {
    if (!n) return ''
    return `${n.label} ${n.tag || ''} ${inferKinshipRole(n)} ${n.group || ''} ${n.summary || ''}`.toLowerCase()
  }

  for (const l of svgScene.value.links) {
    if (!l.label && !l.arrow) continue
    if (kindF !== 'all' && classifyLinkKind(l) !== kindF) continue
    const src = nodeById.value.get(l.sourceId)
    const dst = nodeById.value.get(l.targetId)
    if (q) {
      const hay = `${l.label || ''} ${linkPillText(l)} ${nodeText(src)} ${nodeText(dst)}`
      if (!hay.includes(q)) continue
    }
    matchedLinks.push(l)
    matchedLinkIds.add(l.id)
    matchedNodeIds.add(l.sourceId)
    matchedNodeIds.add(l.targetId)
  }

  // 若只输入了关键词且类型为「全部」，也把自身属性直接命中的节点标亮
  if (q && kindF === 'all') {
    for (const n of props.nodes) {
      if (nodeText(n).includes(q)) matchedNodeIds.add(n.id)
    }
  }

  return { matchedLinks, matchedLinkIds, matchedNodeIds }
})

function resetRelFilter() {
  relQuery.value = ''
  relKindFilter.value = 'all'
  matchTrayCollapsed.value = false
}

const neighborIds = computed(() => {
  const fid = activeFocusId.value
  if (!fid || (props.visualForm !== 'network' && !(props.visualForm === 'radial' && props.edges.length > 0))) return null
  const set = new Set<string>([fid])
  for (const l of svgScene.value.links) {
    if (l.sourceId === fid) set.add(l.targetId)
    if (l.targetId === fid) set.add(l.sourceId)
  }
  return set
})

function isLinkHighlighted(link: PlacedLink): boolean {
  if (filteredRelState.value) {
    if (!filteredRelState.value.matchedLinkIds.has(link.id)) return false
    if (activeFocusId.value) {
      return link.sourceId === activeFocusId.value || link.targetId === activeFocusId.value
    }
    return true
  }
  if (neighborIds.value) {
    return neighborIds.value.has(link.sourceId) && neighborIds.value.has(link.targetId)
  }
  return true
}

function isNodeDimmed(nodeId: string): boolean {
  if (filteredRelState.value) {
    if (!filteredRelState.value.matchedNodeIds.has(nodeId)) return true
    if (neighborIds.value && !neighborIds.value.has(nodeId)) return true
    return false
  }
  return Boolean(neighborIds.value && !neighborIds.value.has(nodeId))
}

// ── SVG 平移缩放控制 ──
const viewportRef = ref<HTMLElement | null>(null)
const zoom = ref(1)
const pan = ref({ x: 24, y: 24 })
const dragging = ref(false)
const dragOrigin = ref({ x: 0, y: 0, px: 0, py: 0 })
let resizeObs: ResizeObserver | null = null
let userTouchedViewport = false

function fitView() {
  const el = viewportRef.value
  if (!el || !isSvgForm.value) return
  const vw = el.clientWidth || 860
  const vh = el.clientHeight || 540
  const sw = svgScene.value.width || 900
  const sh = svgScene.value.height || 500
  const scale = Math.min(1.06, Math.max(0.22, Math.min((vw - 28) / sw, (vh - 28) / sh)))
  zoom.value = Number(scale.toFixed(3))
  pan.value = {
    x: Math.round((vw - sw * scale) / 2),
    y: Math.round((vh - sh * scale) / 2),
  }
}

function zoomBy(delta: number) {
  userTouchedViewport = true
  zoom.value = Math.min(2.1, Math.max(0.28, Number((zoom.value + delta).toFixed(2))))
}

function onWheel(e: WheelEvent) {
  if (!isSvgForm.value) return
  userTouchedViewport = true
  if (e.ctrlKey || e.metaKey) {
    e.preventDefault()
    zoomBy(e.deltaY < 0 ? 0.1 : -0.1)
  } else {
    e.preventDefault()
    pan.value = {
      x: pan.value.x - e.deltaX,
      y: pan.value.y - e.deltaY,
    }
  }
}

function onPointerDown(e: PointerEvent) {
  if (!isSvgForm.value) return
  const target = e.target as HTMLElement | null
  if (target?.closest('[data-node-card]') || target?.closest('.tm-match-tray')) return
  userTouchedViewport = true
  dragging.value = true
  dragOrigin.value = { x: e.clientX, y: e.clientY, px: pan.value.x, py: pan.value.y }
}

function onPointerMove(e: PointerEvent) {
  if (!dragging.value) return
  pan.value = {
    x: dragOrigin.value.px + (e.clientX - dragOrigin.value.x),
    y: dragOrigin.value.py + (e.clientY - dragOrigin.value.y),
  }
}

function onPointerUp() {
  dragging.value = false
}

const selectedNode = computed<TopicMapNode | null>(() => {
  if (!props.selectedNodeId) return null
  return nodeById.value.get(props.selectedNodeId) || null
})

interface NodeRelationItem {
  id: string
  direction: 'out' | 'in'
  otherId: string
  otherLabel: string
  label: string
  color: string
}

const selectedNodeRelations = computed<NodeRelationItem[]>(() => {
  const cur = selectedNode.value
  if (!cur) return []
  const items: NodeRelationItem[] = []
  for (const e of props.edges) {
    if (e.source === cur.id) {
      const other = nodeById.value.get(e.target)
      if (!other) continue
      items.push({
        id: `out_${e.id}`,
        direction: 'out',
        otherId: other.id,
        otherLabel: other.label,
        label: e.label || '关联',
        color: edgeStrokeColor(e, '#2d6a5b'),
      })
    } else if (e.target === cur.id) {
      const other = nodeById.value.get(e.source)
      if (!other) continue
      items.push({
        id: `in_${e.id}`,
        direction: 'in',
        otherId: other.id,
        otherLabel: other.label,
        label: e.label || '关联',
        color: edgeStrokeColor(e, '#2d6a5b'),
      })
    }
  }
  return items
})

const showEdgeLegend = computed(() =>
  isSvgForm.value && (props.visualForm === 'network' || svgScene.value.links.some(l => l.arrow)),
)

function hasNodeExtra(node: TopicMapNode): boolean {
  return Boolean(node.summary?.trim() || node.evidence?.length)
}

function handleJumpQuote(ev: TopicMapEvidence) {
  if (ev.valid === false) return
  if (fullscreen.value) fullscreen.value = false
  emit('jumpQuote', ev)
}

const downloadMenuOpen = ref(false)
const downloading = ref(false)
const downloadTip = ref('')
let downloadTipTimer: number | null = null

function showDownloadTip(msg: string) {
  downloadTip.value = msg
  if (downloadTipTimer !== null) window.clearTimeout(downloadTipTimer)
  downloadTipTimer = window.setTimeout(() => {
    downloadTip.value = ''
    downloadTipTimer = null
  }, 2600)
}

function buildCurrentExportSvg() {
  const scene = svgScene.value
  return buildTopicMapExportSvg({
    title: props.title || '主题导图',
    visualForm: props.visualForm,
    isSvgForm: isSvgForm.value,
    svgScene: {
      ...scene,
      nodes: scene.nodes.map(n => ({
        ...n,
        roleBadge: cardRoleBadge(n.node) || undefined,
      })),
      links: scene.links.map(l => ({
        ...l,
        pillText: linkPillText(l) || undefined,
      })),
    },
    rootNode: rootNode.value,
    topLevelNodes: topLevelNodes.value,
    edges: props.edges,
    matrixGroups: matrixGroups.value,
    getDescendants: id => collectDescendants(id, false),
    getTone: node => toneFor(node),
    getTransitionLabel: (s, t) => transitionLabelBetween(s, t),
  })
}

async function handleDownload(fmt: 'png' | 'svg' | 'md') {
  downloadMenuOpen.value = false
  if (fmt === 'md') {
    emit('exportMarkdown')
    return
  }
  if (downloading.value) return
  downloading.value = true
  try {
    const { svg, width, height } = buildCurrentExportSvg()
    const baseName = (props.title || '主题导图').replace(/[\\/:*?"<>|]/g, '_').slice(0, 60) || '主题导图'
    if (fmt === 'svg') {
      const res = await saveTopicMapAsset('svg', svg, `${baseName}.svg`)
      if (!res.cancelled) showDownloadTip('已保存 SVG 矢量图')
    } else {
      const pngDataUrl = await rasterizeSvgToPngBase64(svg, width, height)
      const res = await saveTopicMapAsset('png', pngDataUrl, `${baseName}.png`)
      if (!res.cancelled) showDownloadTip('已保存高清 PNG 图片')
    }
  } catch (err) {
    showDownloadTip(err instanceof Error ? `下载失败：${err.message}` : '下载失败，请重试')
  } finally {
    downloading.value = false
  }
}

function onWindowClick(e: MouseEvent) {
  if (!downloadMenuOpen.value) return
  const target = e.target as HTMLElement | null
  if (!target?.closest('.tm-dl-wrap')) downloadMenuOpen.value = false
}

function onKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    if (downloadMenuOpen.value) {
      downloadMenuOpen.value = false
      return
    }
    if (props.selectedNodeId) {
      emit('selectNode', null)
      return
    }
    if (fullscreen.value) fullscreen.value = false
  }
}

watch(
  () => [props.visualForm, props.nodes.length, props.title],
  () => {
    resetRelFilter()
  },
)

watch(
  () => [props.visualForm, props.nodes.length, fullscreen.value],
  () => {
    userTouchedViewport = false
    nextTick(() => fitView())
  },
)

onMounted(() => {
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('click', onWindowClick)
  nextTick(() => {
    fitView()
    if (viewportRef.value && typeof ResizeObserver !== 'undefined') {
      resizeObs = new ResizeObserver(() => {
        if (!userTouchedViewport) fitView()
      })
      resizeObs.observe(viewportRef.value)
    }
  })
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('click', onWindowClick)
  if (downloadTipTimer !== null) window.clearTimeout(downloadTipTimer)
  resizeObs?.disconnect()
})
</script>

<template>
  <Teleport to="body" :disabled="!fullscreen">
    <div class="tm-canvas-shell" :class="{ 'is-fullscreen': fullscreen }">
      <!-- 画布顶部轻工具条 -->
      <div class="tm-canvas-bar">
        <div class="tm-canvas-bar-left">
          <span v-if="fullscreen" class="tm-fs-title">{{ title }}</span>
          <span class="tm-canvas-hint">
            <template v-if="isSvgForm">滚轮平移 · ⌘/Ctrl+滚轮缩放 · 点击节点看解析并直达原文</template>
            <template v-else>点击任意卡片查看原文依据，或直接点击原话徽章跳回正文高亮</template>
          </span>
        </div>
        <div class="tm-canvas-bar-actions">
          <span v-if="downloadTip" class="tm-dl-tip">{{ downloadTip }}</span>
          <template v-if="isSvgForm">
            <button type="button" class="tm-tool-btn" title="缩小" @click="zoomBy(-0.14)">
              <Minus aria-hidden="true" />
            </button>
            <span class="tm-zoom-pct">{{ Math.round(zoom * 100) }}%</span>
            <button type="button" class="tm-tool-btn" title="放大" @click="zoomBy(0.14)">
              <Plus aria-hidden="true" />
            </button>
            <button type="button" class="tm-tool-btn" title="居中适配画布" @click="fitView">
              <RotateCcw aria-hidden="true" />
            </button>
          </template>
          <div class="tm-dl-wrap">
            <button
              type="button"
              class="tm-tool-btn tm-dl-trigger"
              :class="{ 'is-open': downloadMenuOpen }"
              :disabled="downloading"
              title="下载导图（高清 PNG / 矢量 SVG / Markdown）"
              aria-haspopup="menu"
              :aria-expanded="downloadMenuOpen"
              @click.stop="downloadMenuOpen = !downloadMenuOpen"
            >
              <Download aria-hidden="true" />
              <span class="tm-dl-label">{{ downloading ? '导出中…' : '下载' }}</span>
              <ChevronDown class="tm-dl-caret" aria-hidden="true" />
            </button>
            <div v-if="downloadMenuOpen" class="tm-dl-menu" role="menu">
              <button type="button" class="tm-dl-item" role="menuitem" @click="handleDownload('png')">
                <ImageIcon aria-hidden="true" />
                <div class="tm-dl-item-text">
                  <strong>下载高清图片（PNG）</strong>
                  <span>2× 高清大图，适合分享与演示</span>
                </div>
              </button>
              <button type="button" class="tm-dl-item" role="menuitem" @click="handleDownload('svg')">
                <FileCode2 aria-hidden="true" />
                <div class="tm-dl-item-text">
                  <strong>下载矢量图（SVG）</strong>
                  <span>无限放大不失真，支持二次编辑</span>
                </div>
              </button>
              <button
                v-if="canExportMarkdown"
                type="button"
                class="tm-dl-item"
                role="menuitem"
                @click="handleDownload('md')"
              >
                <FileText aria-hidden="true" />
                <div class="tm-dl-item-text">
                  <strong>导出 Markdown（.md）</strong>
                  <span>含 Mermaid 代码与完整原著引文</span>
                </div>
              </button>
            </div>
          </div>
          <button
            type="button"
            class="tm-tool-btn"
            :title="fullscreen ? '退出全屏 (Esc)' : '全屏大图查看'"
            @click="fullscreen = !fullscreen"
          >
            <Minimize2 v-if="fullscreen" aria-hidden="true" />
            <Maximize2 v-else aria-hidden="true" />
          </button>
        </div>
      </div>

      <!-- 关系搜索与类型筛选条（仅在包含关系连线的空间图展示，实时高亮命中连线与人物） -->
      <div v-if="hasRelationSearch" class="tm-rel-filter-bar">
        <label class="tm-rel-search-box">
          <Search class="tm-rel-search-icon" aria-hidden="true" />
          <input
            v-model="relQuery"
            type="text"
            class="tm-rel-search-input"
            placeholder="搜关系条件或人物（如：二哥、冲突、暴力、师生…）"
            aria-label="搜索关系条件或人物"
          >
          <button
            v-if="relQuery"
            type="button"
            class="tm-rel-clear-btn"
            title="清空搜索词"
            aria-label="清空搜索词"
            @click="relQuery = ''"
          >
            <X aria-hidden="true" />
          </button>
        </label>

        <div class="tm-rel-kind-pills" role="group" aria-label="按关系性质筛选">
          <button
            type="button"
            class="tm-rel-pill"
            :class="{ 'is-active': relKindFilter === 'all' }"
            @click="relKindFilter = 'all'"
          >
            全部 <span>{{ relKindCounts.all }}</span>
          </button>
          <button
            v-if="relKindCounts.support > 0"
            type="button"
            class="tm-rel-pill"
            :class="{ 'is-active': relKindFilter === 'support' }"
            @click="relKindFilter = relKindFilter === 'support' ? 'all' : 'support'"
          >
            <i class="tm-legend-dot is-support" />支持/亲近 <span>{{ relKindCounts.support }}</span>
          </button>
          <button
            v-if="relKindCounts.tension > 0"
            type="button"
            class="tm-rel-pill"
            :class="{ 'is-active': relKindFilter === 'tension' }"
            @click="relKindFilter = relKindFilter === 'tension' ? 'all' : 'tension'"
          >
            <i class="tm-legend-dot is-tension" />冲突/控制 <span>{{ relKindCounts.tension }}</span>
          </button>
          <button
            v-if="relKindCounts.contrast > 0"
            type="button"
            class="tm-rel-pill"
            :class="{ 'is-active': relKindFilter === 'contrast' }"
            @click="relKindFilter = relKindFilter === 'contrast' ? 'all' : 'contrast'"
          >
            <i class="tm-legend-dot is-contrast" />对照/疏离 <span>{{ relKindCounts.contrast }}</span>
          </button>
        </div>

        <div v-if="filteredRelState" class="tm-rel-hit-meta">
          <span>命中 {{ filteredRelState.matchedLinks.length }} 条关系</span>
          <button type="button" class="tm-rel-reset-link" @click="resetRelFilter">重置</button>
        </div>
      </div>

      <!-- ── 模式组 A：7 种空间交互画布（统一 CSS 变换容器，彻底规避 WKWebView foreignObject 错位）── -->
      <div
        v-if="isSvgForm"
        ref="viewportRef"
        class="tm-svg-viewport"
        :class="{ 'is-dragging': dragging }"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointerleave="onPointerUp"
        @dblclick="fitView"
      >
        <div
          class="tm-stage-transform"
          :style="{
            width: `${svgScene.width}px`,
            height: `${svgScene.height}px`,
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          }"
        >
          <!-- 图层 1：原生 1:1 坐标 SVG 连线、聚落底盘与关系标签（显式内联宽高覆盖全局 svg{16px}） -->
          <svg
            class="tm-svg-layer"
            :width="svgScene.width"
            :height="svgScene.height"
            :style="{ width: `${svgScene.width}px`, height: `${svgScene.height}px` }"
            :viewBox="`0 0 ${svgScene.width} ${svgScene.height}`"
          >
            <defs>
              <marker
                v-for="mColor in arrowMarkerColors"
                :key="mColor"
                :id="markerIdFor(mColor)"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6.5"
                markerHeight="6.5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" :fill="mColor" />
              </marker>
            </defs>

            <!-- 辐射图同心导轨环 -->
            <g v-if="svgScene.guideRings?.length" class="tm-guide-rings">
              <circle
                v-for="(ring, rIdx) in svgScene.guideRings"
                :key="rIdx"
                :cx="ring.cx"
                :cy="ring.cy"
                :r="ring.r"
                fill="none"
                stroke="#2d6a5b"
                stroke-opacity="0.12"
                stroke-width="1.25"
                stroke-dasharray="4 6"
              />
            </g>

            <!-- 环状图闭环背景轨道 -->
            <g v-if="svgScene.cycleRing" class="tm-cycle-track">
              <ellipse
                :cx="svgScene.cycleRing.cx"
                :cy="svgScene.cycleRing.cy"
                :rx="svgScene.cycleRing.rx"
                :ry="svgScene.cycleRing.ry"
                fill="none"
                stroke="#2d6a5b"
                stroke-opacity="0.16"
                stroke-width="2"
                stroke-dasharray="6 6"
              />
            </g>

            <!-- 网状语义聚落底盘 -->
            <g v-for="h in svgScene.halos" :key="h.id" class="tm-halo-group">
              <circle
                :cx="h.cx"
                :cy="h.cy"
                :r="h.r"
                :fill="h.tone.bg"
                :stroke="h.tone.stroke"
                stroke-opacity="0.24"
                stroke-width="1.4"
                stroke-dasharray="5 5"
              />
              <text
                :x="h.cx"
                :y="h.cy - h.r + 24"
                text-anchor="middle"
                class="tm-halo-label"
                :fill="h.tone.stroke"
              >
                {{ h.label }}
              </text>
            </g>

            <!-- 鱼骨图中心脊椎 -->
            <g v-if="svgScene.spinePath">
              <path
                :d="svgScene.spinePath"
                stroke="#2d6a5b"
                stroke-width="3.2"
                fill="none"
                :marker-end="`url(#${markerIdFor('#2d6a5b')})`"
              />
            </g>

            <!-- 连线与箭头（底层 SVG，位于卡片下方不遮挡文字） -->
            <g v-for="link in svgScene.links" :key="link.id">
              <path
                :d="link.path"
                fill="none"
                :stroke="link.stroke"
                :stroke-width="isLinkHighlighted(link) && (hasActiveRelFilter || activeFocusId) ? 2.8 : (link.arrow ? 2.1 : 1.8)"
                :stroke-dasharray="link.dashed ? '6 4' : undefined"
                :stroke-opacity="!isLinkHighlighted(link) ? 0.08 : (hasActiveRelFilter || activeFocusId ? 0.96 : 0.72)"
                :marker-end="link.arrow ? `url(#${markerIdFor(link.stroke)})` : undefined"
              />
            </g>
          </svg>

          <!-- 图层 2：极简高辨识标题卡片（附加简介/关系明细/原文出处点击弹窗按需加载） -->
          <div class="tm-nodes-layer" :data-form="visualForm">
            <div
              v-for="item in svgScene.nodes"
              :key="item.node.id"
              data-node-card="true"
              class="tm-node-card tm-node-abs"
              :class="{
                'is-root': item.isRoot,
                'is-depth-1': item.depth === 1,
                'is-selected': selectedNodeId === item.node.id,
                'is-dimmed': isNodeDimmed(item.node.id),
                'has-extra': hasNodeExtra(item.node),
              }"
              :style="{
                left: `${item.x}px`,
                top: `${item.y}px`,
                width: `${item.w}px`,
                height: `${item.h}px`,
                '--tm-accent': item.tone.stroke,
                '--tm-tint': item.tone.bg,
                '--tm-badge-bg': item.tone.badgeBg,
              }"
              :title="`${item.node.label}${cardRoleBadge(item.node) ? `（${cardRoleBadge(item.node)}）` : ''}${item.node.summary ? ' — 点击查看详情与原文' : ''}`"
              @click.stop="emit('selectNode', item.node.id)"
              @mouseenter="hoveredNodeId = item.node.id"
              @mouseleave="hoveredNodeId = null"
            >
              <div class="tm-node-head">
                <span v-if="item.stepBadge" class="tm-step-badge">{{ item.stepBadge }}</span>
                <span class="tm-node-title">{{ item.node.label }}</span>
              </div>

              <div
                v-if="cardRoleBadge(item.node) || item.node.evidence?.length || (item.isRoot && hasNodeExtra(item.node))"
                class="tm-node-meta"
              >
                <span v-if="cardRoleBadge(item.node)" class="tm-node-role-tag">
                  {{ cardRoleBadge(item.node) }}
                </span>
                <span v-if="item.node.evidence?.length" class="tm-ev-dot" :title="`已锚定 ${item.node.evidence.length} 处原著引文，点击弹窗查看`">
                  <BookOpen aria-hidden="true" />{{ item.node.evidence.length }}
                </span>
                <span v-else-if="hasNodeExtra(item.node)" class="tm-more-hint">详情</span>
              </div>

              <!-- 环状模式内嵌子节点胶囊，点击可直看子节点详情与原文 -->
              <div v-if="item.inlineChildren?.length" class="tm-cycle-kids">
                <button
                  v-for="kid in item.inlineChildren"
                  :key="kid.id"
                  type="button"
                  class="tm-cycle-kid-chip"
                  :class="{ 'is-selected': selectedNodeId === kid.id }"
                  @click.stop="emit('selectNode', kid.id)"
                >
                  {{ kid.label }}
                </button>
              </div>

              <!-- 树状/层级/辐射/流程折叠按钮 -->
              <button
                v-if="!item.isRoot && hasChildren(item.node.id) && ['tree', 'radial', 'org', 'flowchart'].includes(visualForm)"
                type="button"
                class="tm-collapse-pill"
                :class="{ 'is-bottom': visualForm === 'org' || visualForm === 'flowchart' }"
                :title="collapsedIds.has(item.node.id) ? '展开子节点' : '收起子节点'"
                @click="toggleCollapse(item.node.id, $event)"
              >
                <template v-if="collapsedIds.has(item.node.id)">+{{ childCount(item.node.id) }}</template>
                <ChevronRight v-else-if="visualForm === 'tree'" aria-hidden="true" />
                <ChevronDown v-else aria-hidden="true" />
              </button>
            </div>
          </div>

          <!-- 图层 3：位于卡片之上的独立关系标签浮层（显式内联宽高，确保每条关系词永不被卡片压住） -->
          <svg
            class="tm-svg-labels-layer"
            :width="svgScene.width"
            :height="svgScene.height"
            :style="{ width: `${svgScene.width}px`, height: `${svgScene.height}px` }"
            :viewBox="`0 0 ${svgScene.width} ${svgScene.height}`"
          >
            <g
              v-for="link in svgScene.links"
              :key="`lbl_${link.id}`"
              :opacity="!isLinkHighlighted(link) ? 0.08 : 1"
            >
              <g v-if="link.label && link.labelX !== undefined && link.labelY !== undefined">
                <title>{{ link.label }}</title>
                <rect
                  :x="link.labelX - Math.max(24, linkPillText(link).length * 5.8 + 10)"
                  :y="link.labelY - 10.5"
                  :width="Math.max(48, linkPillText(link).length * 11.6 + 20)"
                  height="21"
                  rx="10.5"
                  class="tm-edge-pill-bg"
                  :stroke="link.stroke"
                  stroke-width="1.15"
                  stroke-opacity="0.52"
                />
                <text
                  :x="link.labelX"
                  :y="link.labelY + 3.5"
                  text-anchor="middle"
                  class="tm-edge-pill-text"
                  :fill="link.stroke"
                >
                  {{ linkPillText(link) }}
                </text>
              </g>
            </g>
          </svg>
        </div>

        <!-- 命中关系悬浮结果清单（筛选/搜索激活时自动浮现，点任意一条可直看对应节点详情） -->
        <aside v-if="filteredRelState" class="tm-match-tray" :class="{ 'is-collapsed': matchTrayCollapsed }">
          <div class="tm-match-tray-head">
            <strong>匹配关系（{{ filteredRelState.matchedLinks.length }}）</strong>
            <button
              type="button"
              class="tm-match-tray-toggle"
              @click="matchTrayCollapsed = !matchTrayCollapsed"
            >
              {{ matchTrayCollapsed ? '展开' : '收起' }}
            </button>
          </div>
          <div v-if="!matchTrayCollapsed" class="tm-match-tray-list">
            <div v-if="!filteredRelState.matchedLinks.length" class="tm-match-empty">
              未找到匹配的关系，试试换个关键词或点「重置」。
            </div>
            <button
              v-for="mLink in filteredRelState.matchedLinks"
              :key="mLink.id"
              type="button"
              class="tm-match-row"
              @click="emit('selectNode', mLink.targetId === rootNode?.id ? mLink.sourceId : mLink.targetId)"
              @mouseenter="hoveredNodeId = mLink.targetId === rootNode?.id ? mLink.sourceId : mLink.targetId"
              @mouseleave="hoveredNodeId = null"
            >
              <span class="tm-detail-rel-dot" :style="{ background: mLink.stroke }" />
              <span class="tm-match-pair">
                {{ nodeById.get(mLink.sourceId)?.label || mLink.sourceId }}
                →
                {{ nodeById.get(mLink.targetId)?.label || mLink.targetId }}
              </span>
              <span class="tm-match-desc" :style="{ color: mLink.stroke }">{{ mLink.label || '关联' }}</span>
            </button>
          </div>
        </aside>

        <!-- 左下角极简关系图例（仅在未显示筛选条但有关系箭头时展示） -->
        <div v-if="showEdgeLegend && !hasRelationSearch" class="tm-legend-bar" aria-label="关系连线图例">
          <span class="tm-legend-item"><i class="tm-legend-dot is-support" />支持/亲近</span>
          <span class="tm-legend-item"><i class="tm-legend-dot is-tension" />冲突/控制</span>
          <span class="tm-legend-item"><i class="tm-legend-dot is-contrast" />对照/疏离</span>
        </div>
      </div>

      <!-- ── 模式 B1：线状 · 叙事时间轴（Timeline）── -->
      <div v-else-if="visualForm === 'timeline'" class="tm-flow-scroll">
        <div class="tm-timeline-wrap">
          <div
            v-if="rootNode"
            class="tm-editorial-hero"
            :class="{ 'is-selected': selectedNodeId === rootNode.id }"
            @click="emit('selectNode', rootNode.id)"
          >
            <span class="tm-hero-kicker">叙事主轴</span>
            <h3>{{ rootNode.label }}</h3>
            <p v-if="rootNode.summary">{{ rootNode.summary }}</p>
          </div>

          <div class="tm-timeline-spine">
            <div v-for="(stage, idx) in topLevelNodes" :key="stage.id" class="tm-tl-stage-block">
              <div
                class="tm-tl-card"
                :class="{ 'is-selected': selectedNodeId === stage.id }"
                :style="{ '--tm-accent': toneFor(stage).stroke, '--tm-tint': toneFor(stage).bg }"
                @click="emit('selectNode', stage.id)"
              >
                <div class="tm-tl-marker">{{ String(idx + 1).padStart(2, '0') }}</div>
                <div class="tm-tl-body">
                  <div class="tm-tl-top">
                    <h4>{{ stage.label }}</h4>
                    <span v-if="stage.tag" class="tm-mini-tag">{{ stage.tag }}</span>
                    <button
                      v-if="stage.evidence?.[0]?.valid"
                      type="button"
                      class="tm-quote-jump"
                      @click.stop="emit('jumpQuote', stage.evidence[0])"
                    >
                      <BookOpen aria-hidden="true" />{{ stage.evidence[0].chapter_title || '跳转原文' }}
                    </button>
                  </div>
                  <p class="tm-tl-summary">{{ stage.summary }}</p>

                  <div v-if="collectDescendants(stage.id).length" class="tm-tl-children">
                    <div
                      v-for="sub in collectDescendants(stage.id)"
                      :key="sub.id"
                      class="tm-tl-sub"
                      :class="{ 'is-selected': selectedNodeId === sub.id }"
                      @click.stop="emit('selectNode', sub.id)"
                    >
                      <div class="tm-tl-sub-head">
                        <strong>{{ sub.label }}</strong>
                        <span v-if="sub.tag" class="tm-mini-tag">{{ sub.tag }}</span>
                        <button
                          v-if="sub.evidence?.[0]?.valid"
                          type="button"
                          class="tm-quote-jump is-subtle"
                          @click.stop="emit('jumpQuote', sub.evidence[0])"
                        >
                          <BookOpen aria-hidden="true" />原文
                        </button>
                      </div>
                      <p v-if="sub.summary">{{ sub.summary }}</p>
                    </div>
                  </div>
                </div>
              </div>

              <div v-if="idx < topLevelNodes.length - 1" class="tm-tl-connector">
                <span v-if="transitionLabelBetween(stage.id, topLevelNodes[idx + 1].id)" class="tm-tl-trans">
                  {{ transitionLabelBetween(stage.id, topLevelNodes[idx + 1].id) }}
                </span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- ── 模式 B2：金字塔 · 逐层递进图（Pyramid）── -->
      <div v-else-if="visualForm === 'pyramid'" class="tm-flow-scroll">
        <div class="tm-pyramid-wrap">
          <div
            v-if="rootNode"
            class="tm-editorial-hero"
            :class="{ 'is-selected': selectedNodeId === rootNode.id }"
            @click="emit('selectNode', rootNode.id)"
          >
            <span class="tm-hero-kicker">逐层纵深剖析</span>
            <h3>{{ rootNode.label }}</h3>
            <p v-if="rootNode.summary">{{ rootNode.summary }}</p>
          </div>

          <div class="tm-pyramid-rows">
            <div
              v-for="(tier, idx) in topLevelNodes"
              :key="tier.id"
              class="tm-pyr-row"
              :style="{ '--tm-accent': toneFor(tier).stroke, '--tm-tint': toneFor(tier).bg }"
            >
              <div class="tm-pyr-visual">
                <button
                  type="button"
                  class="tm-pyr-block"
                  :class="{ 'is-selected': selectedNodeId === tier.id, 'is-apex': idx === 0 }"
                  :style="{
                    width: `${Math.min(100, 44 + (idx * 56) / Math.max(1, topLevelNodes.length - 1))}%`,
                  }"
                  @click="emit('selectNode', tier.id)"
                >
                  <span class="tm-pyr-lv">L{{ idx + 1 }}</span>
                  <strong>{{ tier.label }}</strong>
                </button>
              </div>
              <div class="tm-pyr-detail" :class="{ 'is-selected': selectedNodeId === tier.id }" @click="emit('selectNode', tier.id)">
                <p class="tm-pyr-summary">{{ tier.summary }}</p>
                <div v-if="collectDescendants(tier.id).length" class="tm-pyr-chips">
                  <button
                    v-for="sub in collectDescendants(tier.id)"
                    :key="sub.id"
                    type="button"
                    class="tm-pyr-chip"
                    :class="{ 'is-selected': selectedNodeId === sub.id }"
                    @click.stop="emit('selectNode', sub.id)"
                  >
                    <span>{{ sub.label }}</span>
                    <BookOpen v-if="sub.evidence?.length" aria-hidden="true" />
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- ── 模式 B3：面状 · 板块/象限对照（Matrix）── -->
      <div v-else class="tm-flow-scroll">
        <div class="tm-matrix-wrap">
          <div
            v-if="rootNode"
            class="tm-editorial-hero"
            :class="{ 'is-selected': selectedNodeId === rootNode.id }"
            @click="emit('selectNode', rootNode.id)"
          >
            <span class="tm-hero-kicker">空间板块对照</span>
            <h3>{{ rootNode.label }}</h3>
            <p v-if="rootNode.summary">{{ rootNode.summary }}</p>
          </div>

          <div
            class="tm-matrix-grid"
            :class="{ 'is-two-col': matrixGroups.length === 2 || matrixGroups.length === 4 }"
          >
            <section
              v-for="zone in matrixGroups"
              :key="zone.id"
              class="tm-matrix-zone"
              :class="{ 'is-selected': selectedNodeId === zone.head.id }"
              :style="{ '--tm-accent': zone.tone.stroke, '--tm-tint': zone.tone.bg }"
              @click="emit('selectNode', zone.head.id)"
            >
              <header class="tm-zone-head">
                <span class="tm-zone-idx">0{{ zone.index }}</span>
                <div class="tm-zone-titles">
                  <h4>{{ zone.head.label }}</h4>
                  <p v-if="zone.head.summary">{{ zone.head.summary }}</p>
                </div>
              </header>

              <div class="tm-zone-items">
                <article
                  v-for="sub in zone.children"
                  :key="sub.id"
                  class="tm-zone-card"
                  :class="{ 'is-selected': selectedNodeId === sub.id }"
                  @click.stop="emit('selectNode', sub.id)"
                >
                  <div class="tm-zone-card-top">
                    <strong>{{ sub.label }}</strong>
                    <span v-if="sub.tag" class="tm-mini-tag">{{ sub.tag }}</span>
                  </div>
                  <p v-if="sub.summary">{{ sub.summary }}</p>
                  <div v-if="sub.evidence?.[0]?.valid" class="tm-zone-quote">
                    <button type="button" class="tm-quote-jump is-subtle" @click.stop="emit('jumpQuote', sub.evidence[0])">
                      <BookOpen aria-hidden="true" />「{{ sub.evidence[0].quote.slice(0, 26) }}{{ sub.evidence[0].quote.length > 26 ? '…' : '' }}」
                    </button>
                  </div>
                </article>

                <button
                  type="button"
                  class="tm-zone-expand-btn"
                  @click.stop="emit('expandNode', zone.head.id)"
                >
                  <Sparkles aria-hidden="true" />AI 深入补充这一板块
                </button>
              </div>
            </section>
          </div>
        </div>
      </div>
      <!-- 按需弹出的节点详情弹窗（侧栏与全屏模式通用，点击节点标题卡片加载附加简介、关联关系与原著引文） -->
      <div
        v-if="selectedNode"
        class="tm-detail-backdrop"
        @click.self="emit('selectNode', null)"
      >
        <div
          class="tm-detail-modal"
          role="dialog"
          :aria-label="`${selectedNode.label} 详情`"
          :style="{
            '--tm-accent': toneFor(selectedNode).stroke,
            '--tm-tint': toneFor(selectedNode).bg,
            '--tm-badge-bg': toneFor(selectedNode).badgeBg,
          }"
        >
          <header class="tm-detail-head">
            <div class="tm-detail-title-group">
              <div class="tm-detail-badges">
                <span class="tm-detail-claim">{{ CLAIM_LABELS[selectedNode.claim_type] || '主题解读' }}</span>
                <span
                  v-if="inferKinshipRole(selectedNode)"
                  class="tm-detail-role"
                >
                  {{ inferKinshipRole(selectedNode) }}
                </span>
                <span
                  v-if="selectedNode.group && selectedNode.group !== selectedNode.label && selectedNode.group !== inferKinshipRole(selectedNode) && selectedNode.group !== '核心主题'"
                  class="tm-detail-group"
                >
                  {{ selectedNode.group }}
                </span>
              </div>
              <h4 class="tm-detail-title">{{ selectedNode.label }}</h4>
            </div>
            <button
              type="button"
              class="tm-detail-close"
              title="关闭弹窗 (Esc)"
              aria-label="关闭节点详情弹窗"
              @click="emit('selectNode', null)"
            >
              <X aria-hidden="true" />
            </button>
          </header>

          <div class="tm-detail-body">
            <p v-if="selectedNode.summary" class="tm-detail-summary">
              {{ selectedNode.summary }}
            </p>
            <p v-else class="tm-detail-empty">
              暂无额外文字说明，可查看下方关联关系或原著依据。
            </p>

            <section v-if="selectedNodeRelations.length" class="tm-detail-section">
              <div class="tm-detail-sec-title">关联关系（{{ selectedNodeRelations.length }}）</div>
              <div class="tm-detail-rel-list">
                <button
                  v-for="rel in selectedNodeRelations"
                  :key="rel.id"
                  type="button"
                  class="tm-detail-rel-row"
                  @click="emit('selectNode', rel.otherId)"
                >
                  <span class="tm-detail-rel-dot" :style="{ background: rel.color }" />
                  <ArrowRight v-if="rel.direction === 'out'" class="tm-detail-rel-dir" aria-hidden="true" />
                  <ArrowLeft v-else class="tm-detail-rel-dir" aria-hidden="true" />
                  <strong class="tm-detail-rel-other">{{ rel.otherLabel }}</strong>
                  <span class="tm-detail-rel-label" :style="{ color: rel.color }">{{ rel.label }}</span>
                </button>
              </div>
            </section>

            <section v-if="selectedNode.evidence?.length" class="tm-detail-section">
              <div class="tm-detail-sec-title">引用依据（{{ selectedNode.evidence.length }} 处）</div>
              <div class="tm-detail-ev-list">
                <button
                  v-for="(ev, idx) in selectedNode.evidence"
                  :key="idx"
                  type="button"
                  class="tm-detail-ev-btn"
                  :disabled="ev.valid === false"
                  @click="handleJumpQuote(ev)"
                >
                  <div class="tm-detail-ev-top">
                    <BookOpen aria-hidden="true" />
                    <span class="tm-detail-ev-ch">{{ ev.source_kind === 'reference' ? (ev.work_title || '外部考据') : (ev.chapter_title || '原文片段') }}</span>
                  </div>
                  <span class="tm-detail-ev-quote">「{{ ev.quote }}」</span>
                </button>
              </div>
            </section>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.tm-canvas-shell {
  position: relative;
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
  background: var(--bg-canvas);
  border: 1px solid var(--border);
  border-radius: 14px;
  overflow: hidden;
}

.tm-canvas-shell.is-fullscreen {
  position: fixed;
  inset: 16px;
  z-index: 1200;
  box-shadow: var(--shadow-lg);
  border-radius: 16px;
}

.tm-canvas-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-surface);
  flex-shrink: 0;
}

.tm-canvas-bar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.tm-fs-title {
  font-weight: 600;
  font-size: 13.5px;
  color: var(--ink);
  white-space: nowrap;
}

.tm-canvas-hint {
  font-size: 12px;
  color: var(--ink-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tm-canvas-bar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.tm-zoom-pct {
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  color: var(--ink-secondary);
  min-width: 38px;
  text-align: center;
}

.tm-tool-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--ink-secondary);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.tm-tool-btn:hover {
  background: var(--bg-hover);
  color: var(--ink);
}

.tm-tool-btn svg {
  width: 14px;
  height: 14px;
}

/* ── 导图下载下拉菜单 ── */
.tm-dl-tip {
  font-size: 11px;
  font-weight: 600;
  color: var(--accent);
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--accent-soft);
  white-space: nowrap;
}

.tm-dl-wrap {
  position: relative;
}

.tm-dl-trigger {
  width: auto;
  padding: 0 8px;
  gap: 4px;
  font-size: 11.5px;
  font-weight: 600;
}

.tm-dl-trigger.is-open {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.tm-dl-label {
  white-space: nowrap;
}

.tm-dl-caret {
  width: 11px !important;
  height: 11px !important;
  opacity: 0.72;
}

.tm-dl-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 40;
  width: 224px;
  padding: 5px;
  border-radius: 11px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  box-shadow: 0 12px 28px rgba(15, 20, 18, 0.16);
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.tm-dl-item {
  width: 100%;
  text-align: left;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 8px;
  background: transparent;
  color: var(--ink);
  cursor: pointer;
  transition: background 0.14s ease;
}

.tm-dl-item:hover {
  background: var(--accent-soft);
}

.tm-dl-item svg {
  width: 15px;
  height: 15px;
  margin-top: 2px;
  color: var(--accent);
  flex-shrink: 0;
}

.tm-dl-item-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.tm-dl-item-text strong {
  font-size: 12px;
  font-weight: 650;
  color: var(--ink);
}

.tm-dl-item-text span {
  font-size: 10.5px;
  color: var(--ink-muted);
}

/* ── 关系搜索与类型筛选条 ── */
.tm-rel-filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  padding: 6px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-rail);
  flex-shrink: 0;
}

.tm-rel-search-box {
  position: relative;
  display: flex;
  align-items: center;
  flex: 1 1 180px;
  min-width: 150px;
  max-width: 320px;
  height: 27px;
  padding: 0 8px;
  gap: 5px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  transition: border-color 0.14s ease;
}

.tm-rel-search-box:focus-within {
  border-color: var(--accent);
}

.tm-rel-search-icon {
  width: 12.5px;
  height: 12.5px;
  color: var(--ink-muted);
  flex-shrink: 0;
}

.tm-rel-search-input {
  flex: 1 1 auto;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  font-size: 11.5px;
  color: var(--ink);
}

.tm-rel-search-input::placeholder {
  color: var(--ink-muted);
}

.tm-rel-clear-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border-radius: 999px;
  color: var(--ink-muted);
  cursor: pointer;
}

.tm-rel-clear-btn:hover {
  background: var(--bg-subtle);
  color: var(--ink);
}

.tm-rel-clear-btn svg {
  width: 11px;
  height: 11px;
}

.tm-rel-kind-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.tm-rel-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--ink-secondary);
  font-size: 11px;
  cursor: pointer;
  transition: border-color 0.14s ease, background 0.14s ease, color 0.14s ease;
}

.tm-rel-pill span {
  font-size: 10px;
  color: var(--ink-muted);
  font-variant-numeric: tabular-nums;
}

.tm-rel-pill:hover {
  border-color: var(--border-strong);
  color: var(--ink);
}

.tm-rel-pill.is-active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.tm-rel-pill.is-active span {
  color: var(--accent);
}

.tm-rel-hit-meta {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--ink-secondary);
}

.tm-rel-reset-link {
  font-size: 11px;
  color: var(--accent);
  font-weight: 600;
  cursor: pointer;
}

.tm-rel-reset-link:hover {
  text-decoration: underline;
}

.tm-match-tray {
  position: absolute;
  left: 12px;
  top: 12px;
  z-index: 8;
  width: min(310px, calc(100% - 24px));
  max-height: calc(100% - 24px);
  display: flex;
  flex-direction: column;
  border-radius: 11px;
  background: color-mix(in srgb, var(--bg-surface) 95%, transparent);
  border: 1px solid var(--border-strong);
  box-shadow: 0 8px 24px rgba(15, 20, 18, 0.12);
  backdrop-filter: blur(8px);
  overflow: hidden;
}

.tm-match-tray-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 10px;
  border-bottom: 1px solid var(--border);
  font-size: 11.5px;
  color: var(--ink);
}

.tm-match-tray.is-collapsed .tm-match-tray-head {
  border-bottom: none;
}

.tm-match-tray-toggle {
  font-size: 11px;
  color: var(--accent);
  cursor: pointer;
}

.tm-match-tray-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
  overflow-y: auto;
  max-height: 240px;
}

.tm-match-empty {
  padding: 10px 6px;
  font-size: 11.5px;
  color: var(--ink-muted);
  text-align: center;
}

.tm-match-row {
  width: 100%;
  text-align: left;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-canvas);
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color 0.14s ease, background 0.14s ease;
}

.tm-match-row:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.tm-match-pair {
  font-weight: 650;
  color: var(--ink);
}

.tm-match-desc {
  width: 100%;
  padding-left: 13px;
  font-size: 11px;
  line-height: 1.35;
}

/* ── SVG 空间画布 ── */
.tm-svg-viewport {
  flex: 1 1 auto;
  min-height: 420px;
  position: relative;
  overflow: hidden;
  cursor: grab;
  user-select: none;
  background-image: radial-gradient(color-mix(in srgb, var(--border-strong) 75%, transparent) 1px, transparent 1px);
  background-size: 22px 22px;
}

.tm-svg-viewport.is-dragging {
  cursor: grabbing;
}

.tm-stage-transform {
  position: absolute;
  left: 0;
  top: 0;
  transform-origin: 0 0;
  will-change: transform;
}

.tm-svg-layer {
  position: absolute;
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  stroke-width: initial;
  display: block;
  pointer-events: none;
  overflow: visible;
  z-index: 1;
}

.tm-nodes-layer {
  position: absolute;
  inset: 0;
  z-index: 2;
}

.tm-svg-labels-layer {
  position: absolute;
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  stroke-width: initial;
  display: block;
  pointer-events: none;
  overflow: visible;
  z-index: 4;
}

.tm-node-abs {
  position: absolute !important;
}

.tm-halo-label {
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
  opacity: 0.85;
}

.tm-edge-pill-bg {
  fill: color-mix(in srgb, var(--bg-surface) 94%, transparent);
  filter: drop-shadow(0 1px 2px rgba(20, 24, 22, 0.1));
}

.tm-edge-pill-text {
  font-size: 10.5px;
  font-weight: 650;
}

.tm-legend-bar {
  position: absolute;
  left: 12px;
  bottom: 10px;
  z-index: 6;
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 4px 10px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--bg-surface) 88%, transparent);
  border: 1px solid var(--border);
  backdrop-filter: blur(6px);
  font-size: 11px;
  color: var(--ink-secondary);
  pointer-events: none;
}

.tm-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.tm-legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  display: inline-block;
}

.tm-legend-dot.is-support {
  background: #2d6a5b;
}

.tm-legend-dot.is-tension {
  background: #a14b57;
}

.tm-legend-dot.is-contrast {
  background: #9c6b22;
}

.tm-node-card {
  position: relative;
  width: 100%;
  height: 100%;
  box-sizing: border-box;
  padding: 7px 11px 7px 12px;
  border-radius: 10px;
  background: var(--bg-surface);
  border: 1px solid color-mix(in srgb, var(--tm-accent) 34%, var(--border-strong));
  border-left: 3.5px solid var(--tm-accent);
  box-shadow: 0 2px 6px rgba(20, 24, 22, 0.06);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 3px;
  transition: transform 0.14s ease, box-shadow 0.14s ease, border-color 0.14s ease, opacity 0.18s ease;
}

.tm-node-card:hover {
  border-color: var(--tm-accent);
  box-shadow: 0 5px 14px color-mix(in srgb, var(--tm-accent) 16%, rgba(20, 24, 22, 0.08));
  transform: translateY(-1px);
}

.tm-node-card.is-root {
  padding: 9px 14px;
  border-radius: 13px;
  background: linear-gradient(
    180deg,
    color-mix(in srgb, var(--tm-accent) 13%, var(--bg-surface)),
    color-mix(in srgb, var(--tm-accent) 7%, var(--bg-surface))
  );
  border: 2px solid var(--tm-accent);
  box-shadow: 0 0 0 5px color-mix(in srgb, var(--tm-accent) 11%, transparent), 0 6px 16px rgba(20, 24, 22, 0.08);
  text-align: center;
}

.tm-nodes-layer[data-form='fishbone'] .tm-node-card.is-depth-1 {
  border-left-width: 1px;
  border-top: 3px solid var(--tm-accent);
  background: color-mix(in srgb, var(--tm-accent) 7%, var(--bg-surface));
}

.tm-node-meta {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.tm-node-card.is-root .tm-node-meta {
  justify-content: center;
}

.tm-node-role-tag {
  flex: 0 1 auto;
  min-width: 0;
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--tm-badge-bg);
  color: var(--tm-accent);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tm-more-hint {
  margin-left: auto;
  font-size: 9.5px;
  color: var(--ink-muted);
}

.tm-node-card.is-root .tm-more-hint,
.tm-node-card.is-root .tm-ev-dot {
  margin-left: 0;
}

.tm-node-card.is-selected {
  border-color: var(--tm-accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--tm-accent) 24%, transparent);
}

.tm-node-card.is-dimmed {
  opacity: 0.24;
}

.tm-node-head {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.tm-node-card.is-root .tm-node-head {
  justify-content: center;
}

.tm-step-badge {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--tm-badge-bg);
  color: var(--tm-accent);
  font-variant-numeric: tabular-nums;
}

.tm-node-title {
  font-size: 12.5px;
  font-weight: 650;
  line-height: 1.25;
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tm-node-card.is-root .tm-node-title {
  font-size: 14.5px;
  font-family: var(--font-serif);
  white-space: nowrap;
}

.tm-ev-dot {
  margin-left: auto;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 10px;
  font-weight: 600;
  padding: 0 5px;
  height: 16px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--tm-accent) 10%, transparent);
  color: var(--tm-accent);
}

.tm-ev-dot svg {
  width: 9.5px;
  height: 9.5px;
}

/* ── 按需加载的节点详情弹窗 ── */
.tm-detail-backdrop {
  position: absolute;
  inset: 0;
  z-index: 30;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  background: rgba(18, 22, 20, 0.28);
  backdrop-filter: blur(2px);
}

.tm-detail-modal {
  width: min(440px, 100%);
  max-height: 100%;
  display: flex;
  flex-direction: column;
  border-radius: 14px;
  background: var(--bg-surface);
  border: 1px solid color-mix(in srgb, var(--tm-accent) 36%, var(--border-strong));
  border-top: 3.5px solid var(--tm-accent);
  box-shadow: 0 18px 42px rgba(15, 20, 18, 0.22);
  overflow: hidden;
  animation: tm-pop-in 0.14s ease-out;
}

@keyframes tm-pop-in {
  from { opacity: 0; transform: translateY(6px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}

.tm-detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px 10px;
  border-bottom: 1px solid var(--border);
  background: color-mix(in srgb, var(--tm-accent) 5%, var(--bg-surface));
  flex-shrink: 0;
}

.tm-detail-title-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.tm-detail-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.tm-detail-claim {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--tm-badge-bg);
  color: var(--tm-accent);
}

.tm-detail-role {
  font-size: 10px;
  font-weight: 650;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--tm-accent) 40%, transparent);
  background: var(--tm-tint);
  color: var(--tm-accent);
}

.tm-detail-group {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--ink-secondary);
}

.tm-detail-title {
  margin: 0;
  font-size: 15.5px;
  font-family: var(--font-serif);
  color: var(--ink);
  line-height: 1.3;
}

.tm-detail-close {
  flex-shrink: 0;
  width: 26px;
  height: 26px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--ink-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.tm-detail-close:hover {
  background: var(--bg-hover);
  color: var(--ink);
}

.tm-detail-close svg {
  width: 14px;
  height: 14px;
}

.tm-detail-body {
  padding: 12px 14px 14px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.tm-detail-summary {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--ink);
}

.tm-detail-empty {
  margin: 0;
  font-size: 12px;
  color: var(--ink-muted);
}

.tm-detail-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tm-detail-sec-title {
  font-size: 11px;
  font-weight: 650;
  color: var(--ink-muted);
  letter-spacing: 0.02em;
}

.tm-detail-rel-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.tm-detail-rel-row {
  width: 100%;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 9px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-subtle);
  color: var(--ink);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.14s ease, background 0.14s ease;
}

.tm-detail-rel-row:hover {
  border-color: var(--tm-accent);
  background: var(--tm-tint);
}

.tm-detail-rel-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  flex-shrink: 0;
}

.tm-detail-rel-dir {
  width: 12px;
  height: 12px;
  color: var(--ink-muted);
  flex-shrink: 0;
}

.tm-detail-rel-other {
  font-weight: 650;
  color: var(--ink);
  flex-shrink: 0;
}

.tm-detail-rel-label {
  font-size: 11.5px;
  line-height: 1.35;
  min-width: 0;
  flex: 1 1 auto;
}

.tm-detail-ev-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tm-detail-ev-btn {
  width: 100%;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid var(--accent-border);
  background: var(--bg-canvas);
  color: var(--ink);
  cursor: pointer;
  transition: background 0.14s ease, border-color 0.14s ease;
}

.tm-detail-ev-btn:hover:not(:disabled) {
  background: var(--accent-soft);
  border-color: var(--accent);
}

.tm-detail-ev-top {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  font-weight: 600;
  color: var(--accent);
}

.tm-detail-ev-top svg {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
}

.tm-detail-ev-ch {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tm-detail-ev-quote {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-secondary);
}

.tm-collapse-pill {
  position: absolute;
  right: -11px;
  top: 50%;
  transform: translateY(-50%);
  width: 22px;
  height: 22px;
  border-radius: 999px;
  border: 1.5px solid var(--tm-accent);
  background: var(--bg-surface);
  color: var(--tm-accent);
  font-size: 10px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  padding: 0;
}

.tm-collapse-pill.is-bottom {
  right: auto;
  top: auto;
  left: 50%;
  bottom: -11px;
  transform: translateX(-50%);
}

.tm-collapse-pill svg {
  width: 12px;
  height: 12px;
}

.tm-cycle-kids {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}

.tm-cycle-kid-chip {
  font-size: 10px;
  padding: 2px 6px;
  border-radius: 6px;
  border: 1px solid color-mix(in srgb, var(--tm-accent) 28%, var(--border));
  background: var(--tm-tint);
  color: var(--ink);
  cursor: pointer;
  max-width: 100%;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tm-cycle-kid-chip:hover,
.tm-cycle-kid-chip.is-selected {
  border-color: var(--tm-accent);
  background: var(--tm-badge-bg);
}

/* ── 阅读流形态（时间轴 / 金字塔 / 面状对照）── */
.tm-flow-scroll {
  flex: 1 1 auto;
  overflow-y: auto;
  padding: 18px 18px 34px;
  container-type: inline-size;
}

.tm-editorial-hero {
  max-width: 820px;
  margin: 0 auto 24px;
  padding: 18px 22px;
  border-radius: 14px;
  background: var(--bg-surface);
  border: 1.5px solid var(--border);
  box-shadow: var(--shadow-xs);
  cursor: pointer;
  transition: border-color 0.15s ease;
}

.tm-editorial-hero.is-selected,
.tm-editorial-hero:hover {
  border-color: var(--accent);
}

.tm-hero-kicker {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--accent);
  margin-bottom: 6px;
}

.tm-editorial-hero h3 {
  margin: 0 0 6px;
  font-size: 18px;
  font-family: var(--font-serif);
  color: var(--ink);
}

.tm-editorial-hero p {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--ink-secondary);
}

/* 线状时间轴 */
.tm-timeline-wrap {
  max-width: 820px;
  margin: 0 auto;
}

.tm-timeline-spine {
  display: flex;
  flex-direction: column;
}

.tm-tl-card {
  position: relative;
  display: flex;
  gap: 16px;
  padding: 16px 18px;
  border-radius: 13px;
  background: var(--bg-surface);
  border: 1.5px solid color-mix(in srgb, var(--tm-accent) 28%, var(--border));
  box-shadow: var(--shadow-xs);
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.tm-tl-card.is-selected,
.tm-tl-card:hover {
  border-color: var(--tm-accent);
  box-shadow: var(--shadow-sm);
}

.tm-tl-marker {
  flex-shrink: 0;
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: var(--tm-tint);
  color: var(--tm-accent);
  border: 1px solid color-mix(in srgb, var(--tm-accent) 35%, transparent);
  font-weight: 700;
  font-size: 13px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-variant-numeric: tabular-nums;
}

.tm-tl-body {
  flex: 1 1 auto;
  min-width: 0;
}

.tm-tl-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}

.tm-tl-top h4 {
  margin: 0;
  font-size: 15px;
  color: var(--ink);
}

.tm-tl-summary {
  margin: 0 0 10px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-secondary);
}

.tm-tl-children {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px;
}

.tm-tl-sub {
  padding: 10px 12px;
  border-radius: 9px;
  background: var(--bg-subtle);
  border: 1px solid var(--border);
  cursor: pointer;
}

.tm-tl-sub.is-selected,
.tm-tl-sub:hover {
  border-color: var(--tm-accent);
}

.tm-tl-sub-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
  font-size: 12.5px;
  color: var(--ink);
}

.tm-tl-sub p {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-secondary);
}

.tm-tl-connector {
  position: relative;
  height: 32px;
  display: flex;
  align-items: center;
  padding-left: 34px;
}

.tm-tl-connector::before {
  content: '';
  position: absolute;
  left: 34px;
  top: 0;
  bottom: 0;
  width: 2px;
  background: var(--border-strong);
}

.tm-tl-trans {
  margin-left: 16px;
  font-size: 11px;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  color: var(--ink-muted);
}

/* 金字塔逐层递进 */
.tm-pyramid-wrap {
  max-width: 920px;
  margin: 0 auto;
}

.tm-pyramid-rows {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.tm-pyr-row {
  display: grid;
  grid-template-columns: minmax(260px, 1fr) minmax(300px, 1.25fr);
  gap: 16px;
  align-items: stretch;
}

.tm-pyr-visual {
  display: flex;
  align-items: center;
  justify-content: center;
}

.tm-pyr-block {
  min-height: 66px;
  padding: 12px 22px;
  border-radius: 8px;
  clip-path: polygon(6% 0%, 94% 0%, 100% 100%, 0% 100%);
  border: none;
  box-shadow: inset 0 0 0 1.5px var(--tm-accent);
  background: color-mix(in srgb, var(--tm-accent) 14%, var(--bg-surface));
  color: var(--ink);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  text-align: center;
  transition: transform 0.14s ease, filter 0.14s ease;
}

.tm-pyr-block.is-apex {
  clip-path: polygon(16% 0%, 84% 0%, 100% 100%, 0% 100%);
}

.tm-pyr-block.is-selected,
.tm-pyr-block:hover {
  transform: translateY(-1px);
  box-shadow: 0 6px 16px color-mix(in srgb, var(--tm-accent) 22%, transparent);
}

.tm-pyr-lv {
  font-size: 10.5px;
  font-weight: 700;
  color: var(--tm-accent);
  letter-spacing: 0.06em;
}

.tm-pyr-block strong {
  font-size: 13.5px;
}

.tm-pyr-detail {
  padding: 12px 16px;
  border-radius: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 8px;
}

.tm-pyr-detail.is-selected,
.tm-pyr-detail:hover {
  border-color: var(--tm-accent);
}

.tm-pyr-summary {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--ink-secondary);
}

.tm-pyr-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.tm-pyr-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--tm-accent) 32%, var(--border));
  background: var(--bg-subtle);
  color: var(--ink);
  font-size: 12px;
  cursor: pointer;
}

.tm-pyr-chip.is-selected,
.tm-pyr-chip:hover {
  border-color: var(--tm-accent);
  background: var(--tm-tint);
}

.tm-pyr-chip svg {
  width: 11px;
  height: 11px;
  color: var(--tm-accent);
}

/* 面状板块对照 */
.tm-matrix-wrap {
  max-width: 1080px;
  margin: 0 auto;
}

.tm-matrix-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
  gap: 16px;
}

.tm-matrix-grid.is-two-col {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.tm-matrix-zone {
  border-radius: 14px;
  background: var(--bg-surface);
  border: 1.5px solid color-mix(in srgb, var(--tm-accent) 30%, var(--border));
  border-top: 4px solid var(--tm-accent);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  box-shadow: var(--shadow-xs);
  cursor: pointer;
}

.tm-matrix-zone.is-selected {
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--tm-accent) 22%, transparent);
}

.tm-zone-head {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}

.tm-zone-idx {
  flex-shrink: 0;
  font-size: 11px;
  font-weight: 700;
  padding: 3px 7px;
  border-radius: 7px;
  background: var(--tm-tint);
  color: var(--tm-accent);
}

.tm-zone-titles h4 {
  margin: 0 0 4px;
  font-size: 15px;
  color: var(--ink);
}

.tm-zone-titles p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--ink-secondary);
}

.tm-zone-items {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.tm-zone-card {
  padding: 11px 12px;
  border-radius: 10px;
  background: var(--tm-tint);
  border: 1px solid color-mix(in srgb, var(--tm-accent) 18%, var(--border));
  cursor: pointer;
}

.tm-zone-card.is-selected,
.tm-zone-card:hover {
  border-color: var(--tm-accent);
}

.tm-zone-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 4px;
  font-size: 13px;
  color: var(--ink);
}

.tm-zone-card p {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--ink-secondary);
}

.tm-zone-quote {
  margin-top: 6px;
}

.tm-zone-expand-btn {
  margin-top: 2px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px dashed color-mix(in srgb, var(--tm-accent) 40%, var(--border));
  background: transparent;
  color: var(--tm-accent);
  font-size: 12px;
  cursor: pointer;
}

.tm-zone-expand-btn:hover {
  background: var(--tm-tint);
}

.tm-zone-expand-btn svg {
  width: 13px;
  height: 13px;
}

.tm-mini-tag {
  font-size: 10.5px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--ink-secondary);
}

.tm-quote-jump {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--accent-border);
  background: transparent;
  color: var(--accent);
  font-size: 11px;
  cursor: pointer;
  margin-left: auto;
}

.tm-quote-jump.is-subtle {
  margin-left: 0;
  border-color: transparent;
  background: color-mix(in srgb, var(--bg-surface) 84%, transparent);
}

.tm-quote-jump:hover {
  background: var(--accent-soft);
}

.tm-quote-jump svg {
  width: 11px;
  height: 11px;
}

@container (max-width: 580px) {
  .tm-pyr-row,
  .tm-matrix-grid,
  .tm-matrix-grid.is-two-col {
    grid-template-columns: 1fr;
  }
  .tm-tl-card {
    flex-direction: column;
    gap: 10px;
  }
}

@media (max-width: 760px) {
  .tm-pyr-row,
  .tm-matrix-grid.is-two-col {
    grid-template-columns: 1fr;
  }
}
</style>
