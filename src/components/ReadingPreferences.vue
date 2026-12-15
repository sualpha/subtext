<script setup lang="ts">
import {
  AlignJustify, BookOpen, Check, ChevronDown, HelpCircle, Lock, Palette, RotateCcw, Search, Trash2, Type, Upload, X,
} from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { errorMessage } from '../library'
import {
  clearCustomLexicon, getCustomLexiconStatus, importCustomLexicon,
  type CustomLexiconStatus,
} from '../quickLookup'
import {
  defaultReadingPreferences, FONT_SIZE_PX_MAX, FONT_SIZE_PX_MIN, FONT_SIZE_PX_STEP,
  fontFamilies, fontSizePxToPreset, isDarkTheme, LETTER_SPACING_MAX, LETTER_SPACING_MIN,
  LETTER_SPACING_STEP, LINE_HEIGHT_MAX, LINE_HEIGHT_MIN, LINE_HEIGHT_STEP,
  lineHeightToPreset, listSystemFonts, normalizeReadingPreferences, pageWidths,
  PARAGRAPH_SPACING_MAX, PARAGRAPH_SPACING_MIN, PARAGRAPH_SPACING_STEP,
  readingModes, readingThemes, resolveReaderFontStack, saveReadingPreferences,
  type ReadingModeValue, type ReadingPreferences, type ReadingThemeValue, type SystemFontInfo,
} from '../readingPreferences'
import {
  applyOrientationLock, loadSavedOrientationLock, supportsOrientationLock, type OrientationLockMode,
} from '../utils/orientationLock'

const props = defineProps<{ current: ReadingPreferences; loadFailed: boolean; mobile?: boolean }>()
const emit = defineEmits<{
  close: []
  preview: [preferences: ReadingPreferences, fontStack?: string]
  openMobileGuide: []
}>()

const drawerEl = ref<HTMLElement | null>(null)
const draft = ref<ReadingPreferences>(normalizeReadingPreferences(props.current))
const saving = ref(false)
const saveState = ref<'idle' | 'pending' | 'saving' | 'saved' | 'error'>('idle')
const error = ref('')
let saveTimer: number | undefined
let savedHintTimer: number | undefined
let saveSeq = 0
let dirty = false

const systemFonts = ref<SystemFontInfo[]>([])
const fontsLoading = ref(false)
const fontsLoaded = ref(false)
const fontsError = ref('')
const fontQuery = ref('')
const showNonCjkFonts = ref(false)

const lexiconStatus = ref<CustomLexiconStatus>({ total_count: 0, sources: [] })
const lexiconBusy = ref(false)
const lexiconNotice = ref('')
const lexiconError = ref('')

const canLockOrientation = computed(() => Boolean(props.mobile) && supportsOrientationLock())
const orientationMode = ref<OrientationLockMode>(loadSavedOrientationLock())
const orientationHint = ref('')
const orientationHintIsWarn = ref(false)
const orientationBusy = ref(false)

const orientationOptions: { value: OrientationLockMode; label: string }[] = [
  { value: 'unlocked', label: '跟随系统' },
  { value: 'portrait', label: '锁定竖屏' },
  { value: 'landscape', label: '锁定横屏' },
]

async function selectOrientationLock(mode: OrientationLockMode) {
  if (orientationBusy.value) return
  orientationBusy.value = true
  try {
    const res = await applyOrientationLock(mode)
    orientationMode.value = res.mode
    orientationHint.value = res.message
    orientationHintIsWarn.value = !res.ok
  } finally {
    orientationBusy.value = false
  }
}

// 当外部（例如命令面板或顶栏切换主题）更新偏好时同步抽屉内部状态
watch(() => props.current, next => {
  const normalized = normalizeReadingPreferences(next)
  if ((Object.keys(normalized) as (keyof ReadingPreferences)[]).every(key => normalized[key] === draft.value[key])) return
  clearTimers()
  saveSeq += 1
  dirty = false
  saving.value = false
  saveState.value = 'idle'
  draft.value = normalized
}, { deep: true })

function pct(value: number, min: number, max: number): string {
  const ratio = max > min ? ((value - min) / (max - min)) * 100 : 0
  return `${Math.max(0, Math.min(100, ratio)).toFixed(1)}%`
}

const fontSizePct = computed(() => pct(draft.value.font_size_px, FONT_SIZE_PX_MIN, FONT_SIZE_PX_MAX))
const lineHeightPct = computed(() => pct(draft.value.line_height, LINE_HEIGHT_MIN, LINE_HEIGHT_MAX))
const paraGapPct = computed(() => pct(draft.value.paragraph_spacing, PARAGRAPH_SPACING_MIN, PARAGRAPH_SPACING_MAX))
const letterGapPct = computed(() => pct(draft.value.letter_spacing, LETTER_SPACING_MIN, LETTER_SPACING_MAX))

const formattedFontSize = computed(() => {
  const v = draft.value.font_size_px
  return Number.isInteger(v) ? `${v}px` : `${v.toFixed(1)}px`
})
const formattedLineHeight = computed(() => draft.value.line_height.toFixed(2))
const formattedParaGap = computed(() =>
  draft.value.paragraph_spacing <= 0.001 ? '0' : `${draft.value.paragraph_spacing.toFixed(1)}em`,
)
const formattedLetterGap = computed(() =>
  draft.value.letter_spacing <= 0.0005 ? '0' : `${Number(draft.value.letter_spacing.toFixed(3))}em`,
)

async function ensureSystemFonts() {
  if (fontsLoaded.value || fontsLoading.value) return
  fontsLoading.value = true
  fontsError.value = ''
  try {
    systemFonts.value = await listSystemFonts()
    fontsLoaded.value = true
    if (draft.value.font_family === 'system_custom' && !draft.value.custom_font_name && systemFonts.value[0]) {
      applyChange({ custom_font_name: systemFonts.value[0].family })
    }
  } catch (cause) {
    fontsError.value = errorMessage(cause)
  } finally {
    fontsLoading.value = false
  }
}

watch(() => draft.value.font_family, family => {
  if (family === 'system_custom') {
    void ensureSystemFonts()
  }
}, { immediate: true })

const filteredSystemFonts = computed(() => {
  const q = fontQuery.value.trim().toLowerCase()
  return systemFonts.value.filter(item => {
    if (!showNonCjkFonts.value && !item.supports_cjk) {
      if (item.family.toLowerCase() !== draft.value.custom_font_name.toLowerCase()) return false
    }
    if (!q) return true
    return item.display_name.toLowerCase().includes(q) || item.family.toLowerCase().includes(q)
  })
})

const missingCustomFont = computed(() => {
  if (draft.value.font_family !== 'system_custom' || !draft.value.custom_font_name || !fontsLoaded.value) {
    return false
  }
  const target = draft.value.custom_font_name.toLowerCase()
  return !systemFonts.value.some(
    f => f.family.toLowerCase() === target || f.display_name.toLowerCase() === target,
  )
})

function clearTimers() {
  if (saveTimer !== undefined) {
    window.clearTimeout(saveTimer)
    saveTimer = undefined
  }
  if (savedHintTimer !== undefined) {
    window.clearTimeout(savedHintTimer)
    savedHintTimer = undefined
  }
}

async function persistNow() {
  clearTimers()
  if (draft.value.font_family === 'system_custom' && !draft.value.custom_font_name.trim()) {
    error.value = '请从下方列表中选择一款本机已安装的字体。'
    saveState.value = 'error'
    return
  }
  const snapshot = normalizeReadingPreferences(draft.value)
  const seq = ++saveSeq
  saving.value = true
  saveState.value = 'saving'
  error.value = ''
  dirty = false
  try {
    await saveReadingPreferences(snapshot)
    if (seq !== saveSeq) return
    saveState.value = 'saved'
    savedHintTimer = window.setTimeout(() => {
      if (saveState.value === 'saved') saveState.value = 'idle'
    }, 1800)
  } catch (cause) {
    if (seq !== saveSeq) return
    error.value = errorMessage(cause)
    saveState.value = 'error'
    dirty = true
  } finally {
    if (seq === saveSeq) saving.value = false
  }
}

function scheduleSave(immediate = false) {
  saveSeq += 1
  if (saveTimer !== undefined) window.clearTimeout(saveTimer)
  dirty = true
  saveState.value = 'pending'
  if (immediate) {
    void persistNow()
    return
  }
  saveTimer = window.setTimeout(() => {
    saveTimer = undefined
    void persistNow()
  }, 280)
}

function applyChange(patch: Partial<ReadingPreferences>, immediate = false) {
  const next = normalizeReadingPreferences({ ...draft.value, ...patch })
  next.font_size = fontSizePxToPreset(next.font_size_px)
  next.line_spacing = lineHeightToPreset(next.line_height)
  draft.value = next
  error.value = ''
  emit('preview', next, resolveReaderFontStack(next, systemFonts.value))
  if (next.font_family === 'system_custom' && !next.custom_font_name.trim()) {
    return
  }
  scheduleSave(immediate)
}

function selectTheme(theme: ReadingThemeValue) {
  applyChange({ theme }, true)
}

function selectFontFamily(family: ReadingPreferences['font_family']) {
  if (family === 'system_custom') {
    draft.value = { ...draft.value, font_family: family }
    void ensureSystemFonts()
    if (draft.value.custom_font_name.trim()) {
      applyChange({ font_family: family }, true)
    }
    return
  }
  applyChange({ font_family: family }, true)
}

function selectSystemFont(font: SystemFontInfo) {
  applyChange({ font_family: 'system_custom', custom_font_name: font.family }, true)
}

function stepFontSize(delta: number) {
  const next = Math.min(FONT_SIZE_PX_MAX, Math.max(FONT_SIZE_PX_MIN, Math.round((draft.value.font_size_px + delta) * 2) / 2))
  applyChange({ font_size_px: next })
}

function onFontSizeInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value)
  if (Number.isFinite(value)) applyChange({ font_size_px: value })
}

function onLineHeightInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value)
  if (Number.isFinite(value)) applyChange({ line_height: value })
}

function onParaGapInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value)
  if (Number.isFinite(value)) applyChange({ paragraph_spacing: value })
}

function onLetterGapInput(event: Event) {
  const value = Number((event.target as HTMLInputElement).value)
  if (Number.isFinite(value)) applyChange({ letter_spacing: value })
}

function selectPageWidth(width: ReadingPreferences['page_width']) {
  applyChange({ page_width: width }, true)
}

function selectReadingMode(mode: ReadingModeValue) {
  applyChange({ reading_mode: mode }, true)
}

const activeReadingModeHint = computed(() =>
  readingModes.find(m => m.value === draft.value.reading_mode)?.hint ?? '',
)

function reset() {
  applyChange({ ...defaultReadingPreferences }, true)
}

function handleClose() {
  if (dirty) void persistNow()
  emit('close')
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    handleClose()
  }
}

function handlePointerDownOutside(event: PointerEvent) {
  const target = event.target as HTMLElement | null
  if (!target) return
  if (drawerEl.value?.contains(target)) return
  if (target.closest('[data-prefs-trigger="true"]')) return
  handleClose()
}

async function loadLexiconStatus() {
  try {
    lexiconStatus.value = await getCustomLexiconStatus()
  } catch {
    // 忽略初次加载异常
  }
}

async function handleImportCustomLexicon() {
  if (lexiconBusy.value) return
  lexiconBusy.value = true
  lexiconError.value = ''
  lexiconNotice.value = ''
  try {
    const res = await importCustomLexicon()
    if (res) {
      lexiconStatus.value = res
      lexiconNotice.value = `已从「${res.source_name || '所选文件'}」导入 ${res.imported_count ?? 0} 条个人词条（本机共 ${res.total_count} 条）。`
    }
  } catch (cause) {
    lexiconError.value = errorMessage(cause)
  } finally {
    lexiconBusy.value = false
  }
}

async function handleClearCustomLexicon() {
  if (lexiconBusy.value || !lexiconStatus.value.total_count) return
  lexiconBusy.value = true
  lexiconError.value = ''
  lexiconNotice.value = ''
  try {
    lexiconStatus.value = await clearCustomLexicon()
    lexiconNotice.value = '已清空本机个人词表（内置 31 万条中文词典不受影响）。'
  } catch (cause) {
    lexiconError.value = errorMessage(cause)
  } finally {
    lexiconBusy.value = false
  }
}

onMounted(() => {
  void loadLexiconStatus()
  if (draft.value.font_family === 'system_custom') {
    void ensureSystemFonts()
  }
  window.addEventListener('keydown', handleKeydown, true)
  window.addEventListener('pointerdown', handlePointerDownOutside)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown, true)
  window.removeEventListener('pointerdown', handlePointerDownOutside)
  if (dirty) void persistNow()
  clearTimers()
})
</script>

<template>
  <aside
    ref="drawerEl"
    class="reading-prefs-drawer"
    role="dialog"
    aria-modal="false"
    aria-label="阅读排版与护眼设置"
  >
    <header class="prefs-drawer-head">
      <div class="prefs-drawer-title-wrap">
        <span class="prefs-drawer-title">排版</span>
        <span
          v-if="saveState === 'saving' || saveState === 'pending'"
          class="prefs-save-chip"
          role="status"
        >
          保存中…
        </span>
        <span
          v-else-if="saveState === 'saved'"
          class="prefs-save-chip is-saved"
          role="status"
        >
          已实时生效
        </span>
      </div>
      <div class="prefs-drawer-head-actions">
        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          title="恢复默认排版设置"
          aria-label="恢复默认排版设置"
          @click="reset"
        >
          <RotateCcw aria-hidden="true" />
        </button>
        <button
          class="btn btn-icon-sm btn-ghost"
          type="button"
          title="关闭排版面板（Esc）"
          aria-label="关闭排版面板"
          @click="handleClose"
        >
          <X aria-hidden="true" />
        </button>
      </div>
    </header>

    <div class="prefs-drawer-body">
      <div v-if="loadFailed" class="callout callout-warn" style="margin: 0; padding: 8px 10px; font-size: 12px;" role="status">
        未能读取此前保存的排版设置，当前显示默认值。
      </div>
      <div v-if="error" class="callout callout-danger" style="margin: 0; padding: 8px 10px; font-size: 12px;" role="alert">
        <div class="callout-body">{{ error }}</div>
        <button class="btn btn-xs btn-secondary" type="button" :disabled="saving" @click="persistNow">重试</button>
      </div>

      <section class="prefs-section" aria-label="翻页模式">
        <span class="prefs-section-label"><BookOpen aria-hidden="true" />翻页模式</span>
        <div class="prefs-width-seg" role="radiogroup" aria-label="翻页模式">
          <button
            v-for="option in readingModes"
            :key="option.value"
            type="button"
            role="radio"
            class="prefs-width-btn"
            :class="{ active: draft.reading_mode === option.value }"
            :aria-checked="draft.reading_mode === option.value"
            :title="option.hint"
            @click="selectReadingMode(option.value)"
          >
            {{ option.label }}
          </button>
        </div>
        <span v-if="activeReadingModeHint" class="muted" style="font-size: 11px; line-height: 1.45;">
          {{ activeReadingModeHint }}
        </span>
      </section>

      <!-- 1. 背景色卡 -->
      <section class="prefs-section" aria-label="背景纸张主题">
        <span class="prefs-section-label"><Palette aria-hidden="true" />背景</span>
        <div class="prefs-swatch-grid" role="radiogroup" aria-label="纸张护眼色卡">
          <button
            v-for="theme in readingThemes"
            :key="theme.value"
            type="button"
            role="radio"
            class="prefs-swatch-btn"
            :class="{ active: draft.theme === theme.value, 'is-dark-swatch': isDarkTheme(theme.value) }"
            :aria-checked="draft.theme === theme.value"
            :title="`${theme.label} · ${theme.hint}`"
            @click="selectTheme(theme.value)"
          >
            <span
              class="prefs-swatch-circle"
              :style="{ '--swatch-bg': theme.swatch, '--swatch-ring': theme.ring }"
            >
              <Check v-if="draft.theme === theme.value" aria-hidden="true" class="prefs-swatch-check" />
            </span>
            <span class="prefs-swatch-name">{{ theme.label }}</span>
          </button>
        </div>
      </section>

      <!-- 2. 字体与精细排版滑块 -->
      <section class="prefs-section" aria-label="正文字体与字距行距">
        <span class="prefs-section-label"><Type aria-hidden="true" />字体与排布</span>
        <div class="prefs-font-grid" role="radiogroup" aria-label="正文字体">
          <button
            v-for="option in fontFamilies"
            :key="option.value"
            type="button"
            role="radio"
            class="prefs-font-pill"
            :class="{ active: draft.font_family === option.value }"
            :aria-checked="draft.font_family === option.value"
            :title="option.hint"
            @click="selectFontFamily(option.value)"
          >
            {{ option.label }}
          </button>
        </div>

        <div v-if="draft.font_family === 'system_custom'" class="system-font-picker" style="margin-top: 2px;">
          <div class="system-font-toolbar">
            <div class="system-font-search-wrap">
              <Search aria-hidden="true" />
              <input
                v-model="fontQuery"
                type="search"
                class="input system-font-search"
                placeholder="搜索本机字体…"
                aria-label="搜索本机已安装字体"
                :disabled="fontsLoading"
              />
            </div>
            <label class="system-font-cjk-toggle">
              <input v-model="showNonCjkFonts" type="checkbox" class="toggle-input" />
              西文
            </label>
          </div>

          <div v-if="missingCustomFont" class="callout callout-warn" style="margin: 0; padding: 6px 8px; font-size: 11.5px;">
            本机未安装「{{ draft.custom_font_name }}」，已回退至书卷宋体。
          </div>
          <div v-if="fontsError" class="callout callout-danger" style="margin: 0; padding: 6px 8px; font-size: 11.5px;">
            {{ fontsError }}
          </div>
          <p v-else-if="fontsLoading" class="muted" style="font-size: 11.5px; padding: 4px 2px;">正在扫描本机字库…</p>
          <p v-else-if="!filteredSystemFonts.length" class="muted" style="font-size: 11.5px; padding: 4px 2px;">
            未找到匹配字体，可勾选「西文」或换个关键词。
          </p>
          <div v-else class="system-font-list" style="max-height: 156px;" role="listbox" aria-label="本机字体列表">
            <button
              v-for="item in filteredSystemFonts"
              :key="item.family"
              type="button"
              role="option"
              class="system-font-item"
              :class="{ active: draft.custom_font_name.toLowerCase() === item.family.toLowerCase() }"
              :aria-selected="draft.custom_font_name.toLowerCase() === item.family.toLowerCase()"
              @click="selectSystemFont(item)"
            >
              <span class="system-font-item-main">
                <span class="system-font-display" :style="{ fontFamily: `'${item.display_name}', '${item.family}', var(--font-serif)` }">
                  {{ item.display_name }}
                </span>
              </span>
              <span class="system-font-meta">
                <Check v-if="draft.custom_font_name.toLowerCase() === item.family.toLowerCase()" aria-hidden="true" class="system-font-check" />
              </span>
            </button>
          </div>
        </div>

        <div class="prefs-slider-group">
          <div class="prefs-slider-row">
            <label class="prefs-slider-label" for="pref-font-size">字号</label>
            <button
              type="button"
              class="prefs-step-btn"
              :disabled="draft.font_size_px <= FONT_SIZE_PX_MIN"
              aria-label="减小字号"
              @click="stepFontSize(-1)"
            >
              −
            </button>
            <input
              id="pref-font-size"
              class="prefs-range"
              type="range"
              :min="FONT_SIZE_PX_MIN"
              :max="FONT_SIZE_PX_MAX"
              :step="FONT_SIZE_PX_STEP"
              :value="draft.font_size_px"
              :style="{ '--slider-pct': fontSizePct }"
              aria-label="正文字号"
              @input="onFontSizeInput"
            />
            <button
              type="button"
              class="prefs-step-btn"
              :disabled="draft.font_size_px >= FONT_SIZE_PX_MAX"
              aria-label="增大字号"
              @click="stepFontSize(1)"
            >
              +
            </button>
            <span class="prefs-slider-val tabular">{{ formattedFontSize }}</span>
          </div>

          <div class="prefs-slider-row">
            <label class="prefs-slider-label" for="pref-line-height">行距</label>
            <input
              id="pref-line-height"
              class="prefs-range"
              type="range"
              :min="LINE_HEIGHT_MIN"
              :max="LINE_HEIGHT_MAX"
              :step="LINE_HEIGHT_STEP"
              :value="draft.line_height"
              :style="{ '--slider-pct': lineHeightPct }"
              aria-label="正文行距"
              @input="onLineHeightInput"
            />
            <span class="prefs-slider-val tabular">{{ formattedLineHeight }}</span>
          </div>

          <div class="prefs-slider-row">
            <label class="prefs-slider-label" for="pref-para-gap">段距</label>
            <input
              id="pref-para-gap"
              class="prefs-range"
              type="range"
              :min="PARAGRAPH_SPACING_MIN"
              :max="PARAGRAPH_SPACING_MAX"
              :step="PARAGRAPH_SPACING_STEP"
              :value="draft.paragraph_spacing"
              :style="{ '--slider-pct': paraGapPct }"
              aria-label="段落间距"
              @input="onParaGapInput"
            />
            <span class="prefs-slider-val tabular">{{ formattedParaGap }}</span>
          </div>

          <div class="prefs-slider-row">
            <label class="prefs-slider-label" for="pref-letter-gap">字距</label>
            <input
              id="pref-letter-gap"
              class="prefs-range"
              type="range"
              :min="LETTER_SPACING_MIN"
              :max="LETTER_SPACING_MAX"
              :step="LETTER_SPACING_STEP"
              :value="draft.letter_spacing"
              :style="{ '--slider-pct': letterGapPct }"
              aria-label="正文字符间距"
              @input="onLetterGapInput"
            />
            <span class="prefs-slider-val tabular">{{ formattedLetterGap }}</span>
          </div>
        </div>
      </section>

      <!-- 4. 版心宽度 -->
      <section class="prefs-section" aria-label="版心宽度">
        <span class="prefs-section-label"><AlignJustify aria-hidden="true" />版心宽度</span>
        <div class="prefs-width-seg" role="radiogroup" aria-label="版心宽度">
          <button
            v-for="option in pageWidths"
            :key="option.value"
            type="button"
            role="radio"
            class="prefs-width-btn"
            :class="{ active: draft.page_width === option.value }"
            :aria-checked="draft.page_width === option.value"
            :title="option.label"
            @click="selectPageWidth(option.value)"
          >
            {{ option.shortLabel }}
          </button>
        </div>
      </section>

      <!-- 手机端辅助：屏幕旋转锁定（仅支持的浏览器显示）与手势指引 -->
      <section v-if="mobile" class="prefs-section" :aria-label="canLockOrientation ? '屏幕旋转与手机手势' : '手机手势与操作指引'">
        <template v-if="canLockOrientation">
          <span class="prefs-section-label"><Lock aria-hidden="true" />屏幕方向锁定</span>
          <div class="prefs-width-seg" role="radiogroup" aria-label="屏幕方向锁定">
            <button
              v-for="option in orientationOptions"
              :key="option.value"
              type="button"
              role="radio"
              class="prefs-width-btn"
              :class="{ active: orientationMode === option.value }"
              :aria-checked="orientationMode === option.value"
              :disabled="orientationBusy"
              @click="selectOrientationLock(option.value)"
            >
              {{ option.label }}
            </button>
          </div>
          <p
            v-if="orientationHint"
            style="margin: 6px 0 0; font-size: 11.5px; line-height: 1.5;"
            :style="{ color: orientationHintIsWarn ? 'var(--warn-ink)' : 'var(--ink-secondary)' }"
            role="status"
          >
            {{ orientationHint }}
          </p>
        </template>
        <button
          class="btn btn-sm btn-secondary"
          type="button"
          :style="{ marginTop: canLockOrientation ? '8px' : '0', width: '100%', justifyContent: 'center' }"
          @click="emit('openMobileGuide')"
        >
          <HelpCircle aria-hidden="true" />查看手机手势与操作指引
        </button>
      </section>

      <!-- 4. 本机个人扩展词表（紧凑折叠，保留全部原有功能） -->
      <section class="prefs-section" aria-label="本机个人扩展词表">
        <details class="prefs-lexicon-details">
          <summary class="prefs-lexicon-summary">
            <span class="prefs-lexicon-summary-left">
              <BookOpen aria-hidden="true" />
              <span>个人扩展词表（{{ lexiconStatus.total_count }} 条）</span>
            </span>
            <ChevronDown aria-hidden="true" style="width: 13px; height: 13px; opacity: 0.65;" />
          </summary>
          <div class="prefs-lexicon-body">
            <span class="muted" style="font-size: 11.5px; line-height: 1.55;">
              划词伴读优先匹配本机词条，支持 UTF-8 <code>.tsv</code> 与 <code>.json</code>，随工作区备份保留。
            </span>
            <div style="display: flex; gap: 6px; flex-wrap: wrap;">
              <button
                class="btn btn-xs btn-secondary"
                type="button"
                :disabled="lexiconBusy"
                @click="handleImportCustomLexicon"
              >
                <Upload aria-hidden="true" />{{ lexiconBusy ? '处理中…' : '导入词表' }}
              </button>
              <button
                v-if="lexiconStatus.total_count > 0"
                class="btn btn-xs btn-ghost"
                type="button"
                :disabled="lexiconBusy"
                @click="handleClearCustomLexicon"
              >
                <Trash2 aria-hidden="true" />清空
              </button>
            </div>
            <span v-if="lexiconNotice" style="font-size: 11.5px; color: var(--success-ink);">{{ lexiconNotice }}</span>
            <span v-if="lexiconError" style="font-size: 11.5px; color: var(--danger-ink);">{{ lexiconError }}</span>
          </div>
        </details>
      </section>
    </div>
  </aside>
</template>
