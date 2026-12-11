<script setup lang="ts">
import {
  ChevronDown, ChevronUp, Compass, Loader2, RefreshCw, Sparkles, Quote, Zap,
} from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type {
  ChapterGuideItem, GuideCastReminder, GuideWatchAnchor, PartialChapterGuide,
} from '../chapterGuide'

const props = defineProps<{
  guide: ChapterGuideItem | null
  streamingGuide?: PartialChapterGuide | null
  localCast?: GuideCastReminder[]
  genreLabel?: string
  genreLensLabel?: string
  routeRole?: 'companion' | 'subagent' | 'primary'
  defaultCollapsed: boolean
  loading: boolean
  enabled: boolean
  needsReconfirm: boolean
  error: string
  pagedMode?: boolean
}>()

const emit = defineEmits<{
  regenerate: [] // 由阅读页重生成当前页。
  toggleDefaultCollapsed: [collapsed: boolean]
  locateQuote: [anchor: GuideWatchAnchor]
  reconfirmEndpoint: []
  configureFastModel: []
}>()

// 每页始终以单行微条起手（零跳动 CLS=0，兼容老书库历史行），仅用户主动点击时展开本页详情
const expanded = ref(false)
const cardEl = ref<HTMLElement | null>(null)

const lensCaption = computed(() => {
  const parts = [props.genreLabel, props.genreLensLabel].filter(Boolean)
  return parts.length ? parts.join(' · ') : '启发微导览'
})
const isFastChannel = computed(() => props.routeRole === 'companion' || props.routeRole === 'subagent')
const isStreamingActive = computed(() => Boolean(props.loading && props.streamingGuide))
const displayGuide = computed(() => {
  if (isStreamingActive.value && props.streamingGuide) return props.streamingGuide
  return props.guide
})

const mergedCast = computed<GuideCastReminder[]>(() => {
  const out: GuideCastReminder[] = []
  const seen = new Set<string>()
  for (const item of props.localCast ?? []) {
    const key = item.name.trim()
    if (!key || seen.has(key)) continue
    seen.add(key)
    out.push(item)
  }
  for (const item of displayGuide.value?.cast_reminders ?? []) {
    const key = item.name.trim()
    if (!key || seen.has(key)) continue
    seen.add(key)
    out.push(item)
  }
  return out.slice(0, 6)
})

const hookText = computed(() => displayGuide.value?.hook_or_bridge?.trim() ?? '')

const hasExpandableDetails = computed(() => Boolean(
  mergedCast.value.length
  || (displayGuide.value?.watch_points.length ?? 0) > 0
  || (props.pagedMode && hookText.value.length > 0)
  || props.error
  || (props.needsReconfirm && !props.guide),
))

const showBody = computed(() => {
  if (props.needsReconfirm && !props.guide) return true
  if (props.error && !props.needsReconfirm) return true
  // 流式生成期间绝不自动撑高，避免把下方正在阅读的正文往下顶推
  if (props.loading && !expanded.value) return false
  return expanded.value && hasExpandableDetails.value
})

function toggleCollapse() {
  if (!hasExpandableDetails.value) return
  expanded.value = !expanded.value
  emit('toggleDefaultCollapsed', !expanded.value)
}

function handleLocateQuote(anchor: GuideWatchAnchor) {
  if (props.pagedMode) expanded.value = false
  emit('locateQuote', anchor)
}

function handleOutsidePointerDown(event: PointerEvent) {
  if (!props.pagedMode || !expanded.value) return
  const target = event.target as Node | null
  if (target && cardEl.value?.contains(target)) return
  expanded.value = false
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.pagedMode && expanded.value) {
    expanded.value = false
  }
}

onMounted(() => {
  window.addEventListener('pointerdown', handleOutsidePointerDown)
  window.addEventListener('keydown', handleKeydown)
})

onBeforeUnmount(() => {
  window.removeEventListener('pointerdown', handleOutsidePointerDown)
  window.removeEventListener('keydown', handleKeydown)
})

defineExpose({
  collapse() {
    expanded.value = false
  },
})
</script>

<template>
  <aside
    ref="cardEl"
    class="chapter-guide-card is-micro"
    :class="{ 'is-collapsed': !showBody, 'is-loading': loading, 'is-paged-overlay': pagedMode }"
    data-non-corpus="true"
    contenteditable="false"
    aria-label="本页微导览"
  >
    <div class="chapter-guide-head">
      <button
        type="button"
        class="chapter-guide-title-btn"
        :class="{ 'is-clickable': hasExpandableDetails }"
        :aria-expanded="hasExpandableDetails ? showBody : undefined"
        :title="hasExpandableDetails ? (showBody ? '收起登场与细读提示' : '展开登场与细读提示') : lensCaption"
        @click="toggleCollapse"
      >
        <Sparkles class="chapter-guide-icon" aria-hidden="true" />
        <span v-if="hookText" class="chapter-guide-inline-hook">
          {{ hookText }}<span v-if="isStreamingActive" class="guide-stream-cursor" aria-hidden="true" />
        </span>
        <span v-else-if="loading" class="chapter-guide-inline-skel" role="status" aria-label="正在生成本页启发微导览">
          <Loader2 class="spin" aria-hidden="true" />
          <span class="guide-inline-pulse" />
        </span>
        <span v-else-if="needsReconfirm" class="chapter-guide-preview">
          模型端点已变更，请重新确认后继续导览
        </span>
        <span v-else-if="mergedCast.length" class="chapter-guide-preview">
          本页登场：{{ mergedCast.map(c => c.name).join('、') }}
        </span>
        <span v-else class="chapter-guide-preview">
          本页微导览尚未生成
        </span>
      </button>

      <div class="chapter-guide-actions">
        <button
          type="button"
          class="guide-fast-pill"
          :class="{ 'is-active': isFastChannel }"
          :title="isFastChannel ? '已启用伴读极速通道，点击修改模型' : '点击为导览与划词指定极速轻量模型'"
          @click="emit('configureFastModel')"
        >
          <Zap aria-hidden="true" />{{ isFastChannel ? '极速' : '切快模型' }}
        </button>

        <button
          v-if="enabled && (!needsReconfirm || guide)"
          type="button"
          class="btn btn-icon-sm btn-ghost"
          :disabled="loading"
          :title="guide ? '重新生成本页微导览' : '生成本页微导览'"
          aria-label="重新生成本页微导览"
          @click="emit('regenerate')"
        >
          <RefreshCw :class="{ spin: loading }" aria-hidden="true" />
        </button>

        <button
          v-if="hasExpandableDetails"
          type="button"
          class="btn btn-icon-sm btn-ghost"
          :title="showBody ? '收起详情' : '展开全文与登场提示'"
          :aria-label="showBody ? '收起详情' : '展开全文与登场提示'"
          @click="toggleCollapse"
        >
          <ChevronUp v-if="showBody" aria-hidden="true" />
          <ChevronDown v-else aria-hidden="true" />
        </button>
      </div>
    </div>

    <div v-if="showBody" class="chapter-guide-body">
      <div v-if="needsReconfirm && !guide" class="chapter-guide-notice">
        <span>请确认 AI 导览使用的模型端点。</span>
        <button type="button" class="btn btn-sm btn-primary" @click="emit('reconfirmEndpoint')">
          查看并确认
        </button>
      </div>

      <div v-if="error && !needsReconfirm" class="chapter-guide-notice is-error" role="alert">
        <span>{{ error }}</span>
        <button
          v-if="enabled"
          type="button"
          class="btn btn-sm btn-secondary"
          :disabled="loading"
          @click="emit('regenerate')"
        >
          重试
        </button>
      </div>

      <template v-if="displayGuide || mergedCast.length">
        <p v-if="pagedMode && hookText" class="chapter-guide-overlay-hook">{{ hookText }}</p>
        <div v-if="mergedCast.length" class="chapter-guide-cast">
          <span
            v-for="(item, idx) in mergedCast"
            :key="`${item.name}-${idx}`"
            class="guide-cast-chip"
            :title="item.note || item.name"
          >
            <strong>{{ item.name }}</strong>
            <em v-if="item.tag" class="guide-cast-tag">{{ item.tag }}</em>
            <span v-if="item.note" class="guide-cast-note">{{ item.note }}</span>
          </span>
        </div>

        <ul v-if="displayGuide?.watch_points.length" class="chapter-guide-points">
          <li v-for="(wp, idx) in displayGuide.watch_points" :key="idx" class="guide-watch-item">
            <Compass class="guide-point-bullet" aria-hidden="true" />
            <div class="guide-watch-content">
              <span>{{ wp.tip }}</span>
              <button
                v-if="wp.anchor && wp.anchor.verified_against_snapshot && wp.anchor.quote"
                type="button"
                class="guide-quote-pill"
                title="点击定位到本页对应原文"
                @click="handleLocateQuote(wp.anchor)"
              >
                <Quote aria-hidden="true" />「{{ wp.anchor.quote }}」
              </button>
            </div>
          </li>
        </ul>

        <footer class="chapter-guide-foot">
          <span v-if="isStreamingActive">正在流式生成（{{ lensCaption }}）…</span>
          <span v-else>{{ lensCaption }}</span>
          <span v-if="!isStreamingActive && guide?.model" class="mono">{{ guide.model }}</span>
        </footer>
      </template>
    </div>
  </aside>
</template>
