<script setup lang="ts">
import { BookOpen, Check, RotateCcw, Search, Trash2, Upload } from '@lucide/vue'
import { computed, onMounted, ref, watch } from 'vue'
import { errorMessage } from '../library'
import {
  clearCustomLexicon, getCustomLexiconStatus, importCustomLexicon,
  type CustomLexiconStatus,
} from '../quickLookup'
import {
  defaultReadingPreferences, fontFamilies, fontSizes, lineSpacings, listSystemFonts,
  pageWidths, readingThemes, resolveReaderFontStack, saveReadingPreferences,
  type ReadingPreferences, type SystemFontInfo,
} from '../readingPreferences'
import DialogFrame from './DialogFrame.vue'

const props = defineProps<{ current: ReadingPreferences; loadFailed: boolean }>()
const emit = defineEmits<{ close: []; saved: [preferences: ReadingPreferences] }>()
const draft = ref<ReadingPreferences>({
  ...defaultReadingPreferences,
  ...props.current,
})
const saving = ref(false)
const error = ref('')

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

async function ensureSystemFonts() {
  if (fontsLoaded.value || fontsLoading.value) return
  fontsLoading.value = true
  fontsError.value = ''
  try {
    systemFonts.value = await listSystemFonts()
    fontsLoaded.value = true
    if (draft.value.font_family === 'system_custom' && !draft.value.custom_font_name && systemFonts.value[0]) {
      draft.value.custom_font_name = systemFonts.value[0].family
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
      // 保留当前已选中的西文字体可见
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

const previewFontStack = computed(() => resolveReaderFontStack(draft.value, systemFonts.value))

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
})

function reset() {
  draft.value = { ...defaultReadingPreferences }
  error.value = ''
}

function selectSystemFont(font: SystemFontInfo) {
  draft.value.font_family = 'system_custom'
  draft.value.custom_font_name = font.family
  error.value = ''
}

async function save() {
  if (saving.value) return
  if (draft.value.font_family === 'system_custom' && !draft.value.custom_font_name.trim()) {
    error.value = '请从列表中选择一款本机已安装的字体。'
    return
  }
  saving.value = true
  error.value = ''
  try {
    emit('saved', await saveReadingPreferences(draft.value))
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <DialogFrame title="阅读排版、字体与主题" :busy="saving" wide @close="emit('close')">
    <div v-if="loadFailed" class="callout callout-warn" role="status">未能读取此前保存的排版设置，当前显示默认值。</div>
    <form class="form-grid" @submit.prevent="save">
      <div class="field">
        <span class="field-label">正文字体（仅作用于原文阅读与引文，界面保持现代无衬线）</span>
        <div class="pill-group" style="flex-wrap: wrap;">
          <label
            v-for="option in fontFamilies"
            :key="option.value"
            class="pill-option"
            :title="option.hint"
          >
            <input v-model="draft.font_family" type="radio" name="reading-font-family" :value="option.value" :disabled="saving" />
            {{ option.label }}
          </label>
        </div>

        <div v-if="draft.font_family === 'system_custom'" class="system-font-picker">
          <div class="system-font-toolbar">
            <div class="system-font-search-wrap">
              <Search aria-hidden="true" />
              <input
                v-model="fontQuery"
                type="search"
                class="input system-font-search"
                placeholder="搜索本机字体名称（如 方正、思源、霞鹜、Songti）…"
                aria-label="搜索本机已安装字体"
                :disabled="saving || fontsLoading"
              />
            </div>
            <label class="system-font-cjk-toggle">
              <input v-model="showNonCjkFonts" type="checkbox" class="toggle-input" :disabled="saving" />
              显示西文字体
            </label>
          </div>

          <div v-if="missingCustomFont" class="callout callout-warn" style="margin: 0; padding: 7px 10px; font-size: 12px;">
            当前设备未安装「{{ draft.custom_font_name }}」，阅读器已自动优雅回退至书卷宋体；您也可以改选下方任意本机字体。
          </div>
          <div v-if="fontsError" class="callout callout-danger" style="margin: 0; padding: 7px 10px; font-size: 12px;">
            {{ fontsError }}
          </div>
          <p v-else-if="fontsLoading" class="muted" style="font-size: 12px; padding: 6px 2px;">正在扫描本机字库…</p>
          <p v-else-if="!filteredSystemFonts.length" class="muted" style="font-size: 12px; padding: 6px 2px;">
            未找到匹配的本机字体，可尝试勾选「显示西文字体」或更换关键词。
          </p>
          <div v-else class="system-font-list" role="listbox" aria-label="本机字体列表">
            <button
              v-for="item in filteredSystemFonts"
              :key="item.family"
              type="button"
              role="option"
              class="system-font-item"
              :class="{ active: draft.custom_font_name.toLowerCase() === item.family.toLowerCase() }"
              :aria-selected="draft.custom_font_name.toLowerCase() === item.family.toLowerCase()"
              :disabled="saving"
              @click="selectSystemFont(item)"
            >
              <span class="system-font-item-main">
                <span class="system-font-display" :style="{ fontFamily: `'${item.display_name}', '${item.family}', var(--font-serif)` }">
                  {{ item.display_name }}
                </span>
                <span v-if="item.display_name !== item.family" class="system-font-sub muted">{{ item.family }}</span>
              </span>
              <span class="system-font-meta">
                <span v-if="item.supports_cjk" class="badge badge-neutral" style="font-size: 10.5px;">中文</span>
                <Check v-if="draft.custom_font_name.toLowerCase() === item.family.toLowerCase()" aria-hidden="true" class="system-font-check" />
              </span>
            </button>
          </div>
        </div>
      </div>

      <div class="form-row-2col">
        <div class="field">
          <span class="field-label">正文字号</span>
          <div class="pill-group">
            <label v-for="option in fontSizes" :key="option.value" class="pill-option">
              <input v-model="draft.font_size" type="radio" name="reading-font-size" :value="option.value" :disabled="saving" />
              {{ option.label }}
            </label>
          </div>
        </div>

        <div class="field">
          <span class="field-label">正文行距</span>
          <div class="pill-group">
            <label v-for="option in lineSpacings" :key="option.value" class="pill-option">
              <input v-model="draft.line_spacing" type="radio" name="reading-line-spacing" :value="option.value" :disabled="saving" />
              {{ option.label }}
            </label>
          </div>
        </div>
      </div>

      <div class="form-row-2col">
        <div class="field">
          <span class="field-label">版心宽度</span>
          <div class="pill-group">
            <label v-for="option in pageWidths" :key="option.value" class="pill-option">
              <input v-model="draft.page_width" type="radio" name="reading-page-width" :value="option.value" :disabled="saving" />
              {{ option.label }}
            </label>
          </div>
        </div>

        <div class="field">
          <span class="field-label">界面与纸张主题</span>
          <div class="pill-group">
            <label v-for="option in readingThemes" :key="option.value" class="pill-option">
              <input v-model="draft.theme" type="radio" name="reading-theme" :value="option.value" :disabled="saving" />
              {{ option.label }}
            </label>
          </div>
        </div>
      </div>

      <div class="field">
        <span class="field-label">排版与字体实时预览</span>
        <div
          class="preview-box reading-text"
          aria-label="排版预览"
          :data-reading-theme="draft.theme"
          :data-reader-font="draft.font_size"
          :data-reader-spacing="draft.line_spacing"
          :style="{ '--reader-font-family': previewFontStack }"
        >
          窗外落着薄雪，远山沉在暮色里。<br />案头的灯照亮了半页书，墨字清晰而安静。「读书之乐何处寻？数点梅花天地心。」
        </div>
      </div>

      <div class="field">
        <span class="field-label">本机个人扩展词表（伴读气泡优先匹配）</span>
        <div class="callout callout-info" style="margin: 0;">
          <div class="callout-body" style="display: flex; flex-direction: column; gap: 6px;">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
              <span style="display: inline-flex; align-items: center; gap: 5px; font-size: 12.5px;">
                <BookOpen aria-hidden="true" style="width: 14px; height: 14px;" />
                当前已导入 <strong>{{ lexiconStatus.total_count }}</strong> 条个人词条（随工作区备份保留）
              </span>
              <div style="display: flex; gap: 6px;">
                <button
                  class="btn btn-xs btn-secondary"
                  type="button"
                  :disabled="saving || lexiconBusy"
                  @click="handleImportCustomLexicon"
                >
                  <Upload aria-hidden="true" />{{ lexiconBusy ? '处理中…' : '导入 .json / .tsv' }}
                </button>
                <button
                  v-if="lexiconStatus.total_count > 0"
                  class="btn btn-xs btn-ghost"
                  type="button"
                  :disabled="saving || lexiconBusy"
                  @click="handleClearCustomLexicon"
                >
                  <Trash2 aria-hidden="true" />清空
                </button>
              </div>
            </div>
            <span class="muted" style="font-size: 11.5px;">
              支持 UTF-8 <code>.tsv</code>（<code>词条[Tab]释义</code> 或 <code>词条[Tab]拼音[Tab]释义</code>）及 <code>.json</code>（数组或键值对象）。
            </span>
            <span v-if="lexiconNotice" style="font-size: 11.5px; color: var(--success-ink);">{{ lexiconNotice }}</span>
            <span v-if="lexiconError" style="font-size: 11.5px; color: var(--danger-ink);">{{ lexiconError }}</span>
          </div>
        </div>
      </div>

      <div v-if="error" class="callout callout-danger" role="alert">{{ error }}</div>
      <div class="dialog-actions" style="justify-content: space-between;">
        <button class="btn btn-ghost" type="button" :disabled="saving" @click="reset">
          <RotateCcw aria-hidden="true" />恢复默认
        </button>
        <button class="btn btn-primary" type="submit" :disabled="saving">
          {{ saving ? '正在保存…' : '保存排版设置' }}
        </button>
      </div>
    </form>
  </DialogFrame>
</template>
