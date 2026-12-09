<script setup lang="ts">
import {
  ArrowLeft, ArrowRight, CheckCircle2, Compass, Cpu, FolderPlus, Type, X,
} from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

type Side = 'right' | 'left' | 'bottom' | 'top'

interface TourStep {
  id: string
  selectors: string[]
  preferredSide: Side
  kicker: string
  title: string
  body: string
  tip?: string
  action?: 'import' | 'discovery' | 'engines' | 'reading'
}

const props = defineProps<{
  bookCount: number
  engineConfigured: boolean
  engineLabel?: string
}>()

const emit = defineEmits<{
  prepareStep: [stepId: string]
  close: []
  openImport: []
  openDiscovery: []
  openEngines: []
  openReadingSettings: []
}>()

const isMac = computed(() =>
  typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent),
)
const modKey = computed(() => (isMac.value ? '⌘' : 'Ctrl'))

const steps = computed<TourStep[]>(() => [
  {
    id: 'import',
    selectors: ['[data-tour="import-actions"]', '.welcome-actions'],
    preferredSide: 'right',
    kicker: '第 1 步 · 导入与追更',
    title: '从这里导入书籍或书源追更',
    body: '点击「导入文档」可导入本地 UTF-8 TXT、无 DRM EPUB 或 Markdown；右侧指南针按钮支持 Legado 书源搜书与无损追更，后台静默建立离线语义索引。',
    tip: props.bookCount > 0 ? `当前书库已有 ${props.bookCount} 部作品，可随时继续添加` : '所有原文、批注与索引均保存在本机',
    action: 'import',
  },
  {
    id: 'shelf',
    selectors: ['[data-tour="shelf-entry"]', '[data-tour="import-actions"]'],
    preferredSide: 'right',
    kicker: '第 2 步 · 书架与后台任务',
    title: '实体书封书架、换封置顶与任务中心',
    body: '点击「全部书架」可按体裁浏览实体书封、悬停自定义换封或置顶常用书；左栏顶部太阳/月亮按钮可一键切换宣纸/素白/墨韵主题，左栏下方「任务中心」随时查看语义索引与预编译进度。',
  },
  {
    id: 'workspace',
    selectors: ['[data-tour="workspace-tabs"]', '.welcome-actions', '.workspace-topbar'],
    preferredSide: 'bottom',
    kicker: '第 3 步 · 三大主画布视图',
    title: '概览 · 原文精读 · 我的研究',
    body: '「概览」查看书目画像、本地索引与 Token 用量；「原文精读」专注沉浸阅读；「我的研究」统一沉淀本书复利 LLM-Wiki、收藏解读与批注导出。',
  },
  {
    id: 'reader-toolbar',
    selectors: ['[data-tour="reader-subbar"]', '[data-tour="workspace-tabs"]', '.welcome-actions'],
    preferredSide: 'bottom',
    kicker: '第 4 步 · 精读工具与伴读气泡',
    title: '目录、AI 微导览、插图图录与划词高亮',
    body: '这里可展开目录、开启页首单行 AI 微导览、管理书签/批注与查看 EPUB 原书插图。正文里划选任意字词即可唤出离线中文词典、百科、AI 语境与四色语义高亮，单击文内注码可先气泡预览。',
    tip: `快捷键：${modKey.value}+K 全局命令面板（# 跳章节 / @ 切书），${modKey.value}+D 划词查字典，←/→ 翻页`,
  },
  {
    id: 'companion',
    selectors: ['[data-tour="companion-tabs"]', '.companion-sidebar'],
    preferredSide: 'left',
    kicker: '第 5 步 · 右侧三合一伴读栏',
    title: '对话 · 导图 · 搜索一键切换',
    body: '右侧顶栏一层直达「对话」（AI 伴读研究）、「导图」（已生成的主题导图，边读原文边对照）与「搜索」（精确词法 + 本机 BGE 离线语义检索）；点任何搜索结果或引文都直跳左侧正文高亮。',
  },
  {
    id: 'research-scope',
    selectors: ['[data-tour="research-scope"]', '[data-tour="companion-tabs"]'],
    preferredSide: 'left',
    kicker: '第 6 步 · 多会话与防剧透范围',
    title: '新建会话、限章防剧透与多书联合提问',
    body: '这里可切换/新建/导出会话，并把 AI 查阅范围锁在「全书」或「限章」（阅读中防剧透）；书库 ≥2 本时，还可在下方输入框上方勾选「多本书一起问」。',
  },
  {
    id: 'composer-modes',
    selectors: ['[data-tour="composer-modes"]', '.research-composer', '[data-tour="companion-tabs"]'],
    preferredSide: 'left',
    kicker: '第 7 步 · 档位、画导图与史实考据',
    title: '快速/深度 · 十形态画导图 · 史实/原型',
    body: '①「快速｜深度」切换极速作答或跨章深挖；②点亮「画导图」让 AI 主动反问澄清、从 10 种形态择优专图专画并独立自检，点节点直达原文；③点亮「史实/原型」联动免费人文专库考据历史典故与现实原型。',
  },
  {
    id: 'settings',
    selectors: ['[data-tour="rail-settings"]'],
    preferredSide: 'right',
    kicker: '第 8 步 · 引擎、排版与安全备份',
    title: '配置 AI 模型、字体主题与一致性备份',
    body: '从左到右依次为：AI 引擎（OpenAI 兼容 / 本机 Ollama / Codex / WorkBuddy，API Key 仅存系统钥匙串）、工作区 .zip 备份迁移、阅读字体与版心设置，以及随时重开本引导的 ? 按钮。',
    tip: props.engineConfigured
      ? `当前已连接 AI 引擎：${props.engineLabel || '已就绪'}`
      : '不配 AI 引擎时，阅读、词典、高亮和本机离线检索依然全部可用',
    action: 'engines',
  },
])

const stepIndex = ref(0)
const currentStep = computed(() => steps.value[stepIndex.value] ?? steps.value[0]!)

interface RectBox {
  left: number
  top: number
  width: number
  height: number
}

const targetRect = ref<RectBox | null>(null)
const popoverEl = ref<HTMLElement | null>(null)
const popoverStyle = ref<{ left: number; top: number; side: Side | 'center'; arrowPos: number }>({
  left: 0,
  top: 0,
  side: 'center',
  arrowPos: 0,
})

const SPOT_PAD = 6
const GAP = 14
const MARGIN = 14
let settleTimer: number | null = null

function findVisibleTarget(selectors: string[]): HTMLElement | null {
  for (const sel of selectors) {
    const el = document.querySelector<HTMLElement>(sel)
    if (!el) continue
    const r = el.getBoundingClientRect()
    if (r.width > 4 && r.height > 4 && r.bottom > 0 && r.right > 0) {
      return el
    }
  }
  return null
}

function computePopoverPosition(rect: RectBox | null, preferred: Side) {
  const vw = window.innerWidth
  const vh = window.innerHeight
  const popW = popoverEl.value?.offsetWidth || 344
  const popH = popoverEl.value?.offsetHeight || 228

  if (!rect) {
    popoverStyle.value = {
      left: Math.max(MARGIN, Math.round((vw - popW) / 2)),
      top: Math.max(MARGIN, Math.round((vh - popH) / 2)),
      side: 'center',
      arrowPos: 0,
    }
    return
  }

  const sx = rect.left - SPOT_PAD
  const sy = rect.top - SPOT_PAD
  const sw = rect.width + SPOT_PAD * 2
  const sh = rect.height + SPOT_PAD * 2
  const cx = sx + sw / 2
  const cy = sy + sh / 2

  const fits: Record<Side, boolean> = {
    right: sx + sw + GAP + popW + MARGIN <= vw,
    left: sx - GAP - popW - MARGIN >= 0,
    bottom: sy + sh + GAP + popH + MARGIN <= vh,
    top: sy - GAP - popH - MARGIN >= 0,
  }

  const order: Side[] = [
    preferred,
    ...(['right', 'left', 'bottom', 'top'] as Side[]).filter(s => s !== preferred),
  ]
  const side = order.find(s => fits[s]) ?? preferred

  let left = MARGIN
  let top = MARGIN
  let arrowPos = 24

  if (side === 'right') {
    left = Math.min(vw - popW - MARGIN, sx + sw + GAP)
    top = Math.max(MARGIN, Math.min(vh - popH - MARGIN, cy - popH / 2))
    arrowPos = Math.max(20, Math.min(popH - 20, cy - top))
  } else if (side === 'left') {
    left = Math.max(MARGIN, sx - GAP - popW)
    top = Math.max(MARGIN, Math.min(vh - popH - MARGIN, cy - popH / 2))
    arrowPos = Math.max(20, Math.min(popH - 20, cy - top))
  } else if (side === 'bottom') {
    left = Math.max(MARGIN, Math.min(vw - popW - MARGIN, cx - popW / 2))
    top = Math.min(vh - popH - MARGIN, sy + sh + GAP)
    arrowPos = Math.max(24, Math.min(popW - 24, cx - left))
  } else {
    left = Math.max(MARGIN, Math.min(vw - popW - MARGIN, cx - popW / 2))
    top = Math.max(MARGIN, sy - GAP - popH)
    arrowPos = Math.max(24, Math.min(popW - 24, cx - left))
  }

  popoverStyle.value = {
    left: Math.round(left),
    top: Math.round(top),
    side,
    arrowPos: Math.round(arrowPos),
  }
}

function measureTarget() {
  const step = currentStep.value
  const el = findVisibleTarget(step.selectors)
  if (el) {
    const r = el.getBoundingClientRect()
    targetRect.value = { left: r.left, top: r.top, width: r.width, height: r.height }
  } else {
    targetRect.value = null
  }
  void nextTick(() => {
    computePopoverPosition(targetRect.value, step.preferredSide)
  })
}

function syncStep() {
  const step = currentStep.value
  emit('prepareStep', step.id)
  if (settleTimer !== null) window.clearTimeout(settleTimer)
  void nextTick(() => {
    measureTarget()
    // 面板展开有过渡动画，补测一次确保高亮框严丝合缝贴合元素
    settleTimer = window.setTimeout(() => {
      measureTarget()
    }, 260)
  })
}

function prevStep() {
  if (stepIndex.value > 0) stepIndex.value -= 1
}

function nextStep() {
  if (stepIndex.value < steps.value.length - 1) {
    stepIndex.value += 1
  } else {
    emit('close')
  }
}

function runQuickAction(kind: 'import' | 'discovery' | 'engines' | 'reading') {
  emit('close')
  if (kind === 'import') emit('openImport')
  else if (kind === 'discovery') emit('openDiscovery')
  else if (kind === 'engines') emit('openEngines')
  else emit('openReadingSettings')
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
  } else if (e.key === 'ArrowRight') {
    if (stepIndex.value < steps.value.length - 1) stepIndex.value += 1
  } else if (e.key === 'ArrowLeft') {
    if (stepIndex.value > 0) stepIndex.value -= 1
  }
}

watch(stepIndex, () => syncStep())

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('resize', measureTarget)
  window.addEventListener('scroll', measureTarget, true)
  syncStep()
})

onBeforeUnmount(() => {
  if (settleTimer !== null) window.clearTimeout(settleTimer)
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('resize', measureTarget)
  window.removeEventListener('scroll', measureTarget, true)
})
</script>

<template>
  <Teleport to="body">
    <div class="ob-tour-root" role="dialog" aria-modal="true" aria-label="Subtext 界面功能指引">
      <!-- 点击遮罩可退出引导 -->
      <div class="ob-click-catcher" @click="emit('close')" />

      <!-- 聚光灯镂空高亮框：真正圈住界面上的目标控件 -->
      <div
        v-if="targetRect"
        class="ob-spotlight"
        :style="{
          left: `${targetRect.left - SPOT_PAD}px`,
          top: `${targetRect.top - SPOT_PAD}px`,
          width: `${targetRect.width + SPOT_PAD * 2}px`,
          height: `${targetRect.height + SPOT_PAD * 2}px`,
        }"
      />
      <div v-else class="ob-dim-fallback" />

      <!-- 带精准指向箭头的浮动气泡卡 -->
      <div
        ref="popoverEl"
        class="ob-popover"
        :class="`is-${popoverStyle.side}`"
        :style="{
          left: `${popoverStyle.left}px`,
          top: `${popoverStyle.top}px`,
          '--ob-arrow-pos': `${popoverStyle.arrowPos}px`,
        }"
      >
        <span v-if="popoverStyle.side !== 'center'" class="ob-arrow" aria-hidden="true" />

        <div class="ob-pop-top">
          <span class="ob-kicker">{{ currentStep.kicker }}</span>
          <div class="ob-top-right">
            <span class="ob-counter tabular">{{ stepIndex + 1 }} / {{ steps.length }}</span>
            <button type="button" class="ob-close" aria-label="关闭引导" @click="emit('close')">
              <X aria-hidden="true" />
            </button>
          </div>
        </div>

        <h3 class="ob-title">{{ currentStep.title }}</h3>
        <p class="ob-body">{{ currentStep.body }}</p>

        <p v-if="currentStep.tip" class="ob-tip">
          <CheckCircle2
            v-if="(currentStep.id === 'import' && bookCount > 0) || (currentStep.id === 'settings' && engineConfigured)"
            aria-hidden="true"
          />
          <span>{{ currentStep.tip }}</span>
        </p>

        <div v-if="currentStep.action === 'import'" class="ob-quick-row">
          <button type="button" class="btn btn-primary btn-sm" @click="runQuickAction('import')">
            <FolderPlus aria-hidden="true" />立即导入书籍
          </button>
          <button type="button" class="btn btn-secondary btn-sm" @click="runQuickAction('discovery')">
            <Compass aria-hidden="true" />打开书源
          </button>
        </div>

        <div v-else-if="currentStep.action === 'engines'" class="ob-quick-row">
          <button type="button" class="btn btn-primary btn-sm" @click="runQuickAction('engines')">
            <Cpu aria-hidden="true" />{{ engineConfigured ? '查看 AI 引擎' : '配置 AI 引擎' }}
          </button>
          <button type="button" class="btn btn-secondary btn-sm" @click="runQuickAction('reading')">
            <Type aria-hidden="true" />阅读排版
          </button>
        </div>

        <footer class="ob-foot">
          <div class="ob-dots" aria-label="步骤进度">
            <button
              v-for="(s, idx) in steps"
              :key="s.id"
              type="button"
              class="ob-dot"
              :class="{ 'is-active': idx === stepIndex, 'is-done': idx < stepIndex }"
              :aria-label="`跳至第 ${idx + 1} 步：${s.title}`"
              @click="stepIndex = idx"
            />
          </div>

          <div class="ob-nav-btns">
            <button v-if="stepIndex === 0" type="button" class="btn btn-ghost btn-sm" @click="emit('close')">
              跳过
            </button>
            <button v-else type="button" class="btn btn-secondary btn-sm" @click="prevStep">
              <ArrowLeft aria-hidden="true" />上一步
            </button>
            <button type="button" class="btn btn-primary btn-sm" @click="nextStep">
              <span>{{ stepIndex === steps.length - 1 ? '完成引导' : '下一步' }}</span>
              <ArrowRight v-if="stepIndex < steps.length - 1" aria-hidden="true" />
            </button>
          </div>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.ob-tour-root {
  position: fixed;
  inset: 0;
  z-index: 1400;
  pointer-events: none;
}

.ob-click-catcher {
  position: fixed;
  inset: 0;
  pointer-events: auto;
  background: transparent;
}

.ob-dim-fallback {
  position: fixed;
  inset: 0;
  background: rgba(15, 20, 18, 0.52);
  pointer-events: none;
}

.ob-spotlight {
  position: fixed;
  border-radius: 11px;
  border: 2px solid var(--accent);
  box-shadow:
    0 0 0 9999px rgba(15, 20, 18, 0.54),
    0 0 0 5px color-mix(in srgb, var(--accent) 28%, transparent);
  pointer-events: none;
  transition:
    left 0.24s cubic-bezier(0.22, 1, 0.36, 1),
    top 0.24s cubic-bezier(0.22, 1, 0.36, 1),
    width 0.24s cubic-bezier(0.22, 1, 0.36, 1),
    height 0.24s cubic-bezier(0.22, 1, 0.36, 1);
  animation: ob-pulse 2.2s ease-in-out infinite;
}

@keyframes ob-pulse {
  0%, 100% {
    box-shadow:
      0 0 0 9999px rgba(15, 20, 18, 0.54),
      0 0 0 4px color-mix(in srgb, var(--accent) 28%, transparent);
  }
  50% {
    box-shadow:
      0 0 0 9999px rgba(15, 20, 18, 0.54),
      0 0 0 8px color-mix(in srgb, var(--accent) 14%, transparent);
  }
}

.ob-popover {
  position: fixed;
  width: min(352px, calc(100vw - 28px));
  padding: 15px 16px 13px;
  border-radius: 14px;
  background: var(--bg-surface);
  color: var(--ink);
  border: 1px solid var(--accent-border);
  box-shadow: var(--shadow-lg);
  pointer-events: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition:
    left 0.24s cubic-bezier(0.22, 1, 0.36, 1),
    top 0.24s cubic-bezier(0.22, 1, 0.36, 1);
}

/* 指向目标控件的精准小箭头 */
.ob-arrow {
  position: absolute;
  width: 12px;
  height: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--accent-border);
  transform: rotate(45deg);
}

.ob-popover.is-right .ob-arrow {
  left: -7px;
  top: calc(var(--ob-arrow-pos) - 6px);
  border-right: none;
  border-top: none;
}

.ob-popover.is-left .ob-arrow {
  right: -7px;
  top: calc(var(--ob-arrow-pos) - 6px);
  border-left: none;
  border-bottom: none;
}

.ob-popover.is-bottom .ob-arrow {
  top: -7px;
  left: calc(var(--ob-arrow-pos) - 6px);
  border-right: none;
  border-bottom: none;
}

.ob-popover.is-top .ob-arrow {
  bottom: -7px;
  left: calc(var(--ob-arrow-pos) - 6px);
  border-left: none;
  border-top: none;
}

.ob-pop-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ob-kicker {
  font-size: 11px;
  font-weight: 700;
  color: var(--accent);
  letter-spacing: 0.02em;
}

.ob-top-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.ob-counter {
  font-size: 11px;
  color: var(--ink-muted);
}

.ob-close {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: none;
  background: transparent;
  color: var(--ink-muted);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.ob-close:hover {
  background: var(--bg-hover);
  color: var(--ink);
}

.ob-close svg {
  width: 14px;
  height: 14px;
}

.ob-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--ink);
  line-height: 1.35;
}

.ob-body {
  margin: 0;
  font-size: 12.8px;
  line-height: 1.6;
  color: var(--ink-secondary);
}

.ob-tip {
  margin: 0;
  padding: 6px 9px;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11.5px;
  line-height: 1.45;
  display: flex;
  align-items: center;
  gap: 6px;
}

.ob-tip svg {
  width: 13px;
  height: 13px;
  flex-shrink: 0;
}

.ob-quick-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 2px;
}

.ob-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 4px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
}

.ob-dots {
  display: flex;
  align-items: center;
  gap: 5px;
}

.ob-dot {
  width: 7px;
  height: 7px;
  padding: 0;
  border-radius: 999px;
  border: none;
  background: var(--border-strong);
  cursor: pointer;
  transition: width 0.16s ease, background 0.16s ease;
}

.ob-dot.is-done {
  background: color-mix(in srgb, var(--accent) 45%, var(--border-strong));
}

.ob-dot.is-active {
  width: 18px;
  background: var(--accent);
}

.ob-nav-btns {
  display: flex;
  align-items: center;
  gap: 6px;
}
</style>
