<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  MessageSquarePlus,
  Pin, Sparkles, Trash2,
} from '@lucide/vue'
import {
  VISUAL_FORM_MAP, exportTopicMapMarkdown, getTopicMap,
  type TopicMapEdge, type TopicMapEvidence, type TopicMapNode,
  type TopicVisualForm,
} from '../topicMaps'
import TopicVisualCanvas from './TopicVisualCanvas.vue'
import DialogFrame from './DialogFrame.vue'

export interface TopicMapLike {
  map_id?: string
  diagram_id?: string
  document_id?: string
  title: string
  topic?: string
  visual_form?: TopicVisualForm
  ai_recommended_form?: TopicVisualForm
  form_reason?: string
  nodes: TopicMapNode[]
  edges: TopicMapEdge[]
}

const props = withDefaults(defineProps<{
  map: TopicMapLike
  documentId: string
  compact?: boolean
  showPin?: boolean
  showRefine?: boolean
  showDelete?: boolean
}>(), {
  compact: true,
  showPin: false,
  showRefine: false,
  showDelete: false,
})

const emit = defineEmits<{
  cite: [payload: { start_offset: number; end_offset: number; quote: string; documentId: string }]
  pinToLibrary: [mapId: string]
  refineInChat: [map: TopicMapLike]
  deleteMap: [mapId: string]
}>()

const selectedNodeId = ref<string | null>(null)
const exporting = ref(false)
const statusTip = ref('')
const referenceEvidence = ref<TopicMapEvidence>()

const resolvedForm = computed<TopicVisualForm>(
  () => (props.map.visual_form as TopicVisualForm) || 'tree',
)

watch(
  () => [props.map.map_id, props.map.diagram_id],
  () => {
    selectedNodeId.value = null
  },
)

const resolvedMapId = computed(() => props.map.map_id || props.map.diagram_id || '')

async function handleJump(ev: TopicMapEvidence) {
  if (ev.valid === false) return
  if (ev.source_kind === 'reference' && ev.ref_id) {
    const mapId = resolvedMapId.value
    if (!mapId) return
    try {
      const map = await getTopicMap(props.documentId, mapId)
      if (resolvedMapId.value !== mapId) return
      const match = map.nodes.flatMap(node => node.evidence).find(anchor =>
        anchor?.ref_id === ev.ref_id && anchor?.snapshot_hash === ev.snapshot_hash
        && anchor?.start_offset === ev.start_offset && anchor?.end_offset === ev.end_offset
        && anchor?.quote_hash === ev.quote_hash && anchor?.valid === true,
      )
      if (match) referenceEvidence.value = match
      else statusTip.value = '原资料快照或引文已不可用。'
    } catch {
      statusTip.value = '无法打开原资料引文。'
    }
    return
  }
  if (!ev.document_id) return
  emit('cite', {
    start_offset: ev.start_offset,
    end_offset: ev.end_offset,
    quote: ev.quote,
    documentId: ev.document_id,
  })
}

async function handleExport() {
  const mid = resolvedMapId.value
  if (!mid || !props.documentId) return
  exporting.value = true
  statusTip.value = ''
  try {
    const safeName = `${(props.map.title || '主题导图').replace(/[\\/:*?"<>|]/g, '_')}.md`
    const res = await exportTopicMapMarkdown(props.documentId, mid, safeName)
    if (!res.cancelled && res.path) {
      statusTip.value = '已导出 Markdown'
      window.setTimeout(() => { statusTip.value = '' }, 2600)
    }
  } catch {
    statusTip.value = '导出失败'
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <div class="itm-card" :class="{ 'is-compact': compact, 'is-fullheight': !compact }">
    <header class="itm-head">
      <div class="itm-title-wrap">
        <strong class="itm-title" :title="map.title">{{ map.title }}</strong>
        <span class="itm-badge" :title="map.form_reason || VISUAL_FORM_MAP[resolvedForm]?.desc || ''">
          <Sparkles aria-hidden="true" />{{ VISUAL_FORM_MAP[resolvedForm]?.short || resolvedForm }}
        </span>
      </div>

      <div class="itm-actions">
        <button
          v-if="showPin && resolvedMapId"
          type="button"
          class="itm-btn"
          title="切到「主题导图」栏目固定展示，方便边读原文边对照"
          @click="emit('pinToLibrary', resolvedMapId)"
        >
          <Pin aria-hidden="true" /><span>固定</span>
        </button>

        <button
          v-if="showRefine"
          type="button"
          class="itm-btn"
          title="回到 AI 研究对话补充调整，或让 AI 按另一种更合适的形式重新构图"
          @click="emit('refineInChat', map)"
        >
          <MessageSquarePlus aria-hidden="true" /><span>调整/重画</span>
        </button>

        <button
          v-if="showDelete && resolvedMapId"
          type="button"
          class="itm-btn is-icon is-danger"
          title="删除此导图"
          @click="emit('deleteMap', resolvedMapId)"
        >
          <Trash2 aria-hidden="true" />
        </button>
      </div>
    </header>

    <p v-if="map.form_reason" class="itm-reason" :title="map.form_reason">
      {{ map.form_reason }}
    </p>

    <div class="itm-canvas-box">
      <TopicVisualCanvas
        :title="map.title"
        :visual-form="resolvedForm"
        :nodes="map.nodes"
        :edges="map.edges"
        :selected-node-id="selectedNodeId"
        :can-export-markdown="Boolean(resolvedMapId)"
        @select-node="id => { selectedNodeId = !id || selectedNodeId === id ? null : id }"
        @jump-quote="handleJump"
        @expand-node="() => emit('refineInChat', map)"
        @export-markdown="handleExport"
      />
    </div>

    <div v-if="statusTip" class="itm-tip">{{ statusTip }}</div>
  </div>
</template>

<style scoped>
.itm-card {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  background: var(--bg-surface);
  overflow: hidden;
  box-shadow: var(--shadow-xs);
}

.itm-card.is-fullheight {
  flex: 1 1 auto;
  min-height: 0;
  border-radius: 10px;
}

.itm-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-rail);
  flex-shrink: 0;
}

.itm-title-wrap {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1 1 auto;
}

.itm-title {
  font-size: 13px;
  font-family: var(--font-serif);
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.itm-badge {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  background: var(--accent-soft);
  color: var(--accent);
}

.itm-badge svg {
  width: 10px;
  height: 10px;
}

.itm-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.itm-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 24px;
  padding: 0 7px;
  border-radius: 7px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  color: var(--ink-secondary);
  font-size: 11px;
  cursor: pointer;
}

.itm-btn.is-icon {
  padding: 0 6px;
}

.itm-btn:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.itm-btn.is-danger:hover {
  border-color: var(--danger-border);
  color: var(--danger-ink);
}

.itm-btn svg {
  width: 12px;
  height: 12px;
}

.itm-reason {
  margin: 0;
  padding: 6px 10px;
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--ink-secondary);
  border-bottom: 1px solid var(--border);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  flex-shrink: 0;
}

.itm-canvas-box {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.itm-card.is-compact .itm-canvas-box {
  height: 310px;
}

.itm-card.is-fullheight .itm-canvas-box {
  flex: 1 1 auto;
}

.itm-canvas-box :deep(.tm-canvas-shell) {
  border: none;
  border-radius: 0;
}

.itm-canvas-box :deep(.tm-svg-viewport) {
  min-height: 220px;
}

.itm-tip {
  padding: 4px 10px;
  font-size: 11px;
  color: var(--accent);
  background: var(--accent-soft);
  border-top: 1px solid var(--border);
}
</style>
