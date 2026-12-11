import { invoke } from './utils/transport'

export const fontSizes = [
  { value: 'small', label: '小', px: 15.5 },
  { value: 'standard', label: '标准', px: 18 },
  { value: 'large', label: '大', px: 20.5 },
  { value: 'extra-large', label: '特大', px: 23.5 },
] as const

export const lineSpacings = [
  { value: 'compact', label: '紧凑', ratio: 1.65 },
  { value: 'standard', label: '标准', ratio: 1.9 },
  { value: 'relaxed', label: '宽松', ratio: 2.2 },
] as const

export const readingThemes = [
  { value: 'light', label: '素白', hint: '明亮清爽纯白纸面', swatch: '#ffffff', ring: '#d5dbe6', tone: 'light' },
  { value: 'paper', label: '宣纸', hint: '经典温和宣纸（默认）', swatch: '#faf6ec', ring: '#dcd2be', tone: 'light' },
  { value: 'parchment', label: '羊皮', hint: '古籍暖黄护眼纸面', swatch: '#f2e5c6', ring: '#d2bc8c', tone: 'light' },
  { value: 'celadon', label: '竹青', hint: '豆沙竹青柔光护眼', swatch: '#dfece0', ring: '#acc8b0', tone: 'light' },
  { value: 'slate', label: '夜青', hint: '深邃低眩光夜读青灰', swatch: '#222a34', ring: '#465466', tone: 'dark' },
  { value: 'dark', label: '墨韵', hint: '温润墨黑夜间纸面', swatch: '#151714', ring: '#3c403a', tone: 'dark' },
] as const

export type ReadingThemeValue = typeof readingThemes[number]['value']

export const fontFamilies = [
  { value: 'songti', label: '宋体', hint: '书卷宋体 · 传统文学首选' },
  { value: 'lxgw-wenkai', label: '文楷', hint: '霞鹜文楷 · 内置开源书卷体' },
  { value: 'heiti', label: '黑体', hint: '清朗黑体 · 现代专著护眼' },
  { value: 'kaiti', label: '楷体', hint: '系统楷体 · 诗词评点温润' },
  { value: 'fangsong', label: '仿宋', hint: '古雅仿宋 · 史料纪实端庄' },
  { value: 'system_custom', label: '本机…', hint: '读取电脑已装字库' },
] as const

export const pageWidths = [
  { value: 'narrow', label: '专注窄栏', shortLabel: '窄栏' },
  { value: 'standard', label: '标准版心', shortLabel: '适中' },
  { value: 'wide', label: '舒展宽栏', shortLabel: '宽栏' },
] as const

export const readingModes = [
  { value: 'scroll', label: '上下滚动', shortLabel: '滚动', hint: '长卷连续滚动阅读' },
  { value: 'paged-single', label: '单页翻页', shortLabel: '单页', hint: '仿纸书单栏左右翻页' },
  { value: 'paged-double', label: '双页书本', shortLabel: '双页', hint: '宽屏仿实体书双栏左右翻页（窄屏自动回退单页）' },
] as const

export type ReadingModeValue = typeof readingModes[number]['value']

export interface SystemFontInfo {
  family: string
  display_name: string
  supports_cjk: boolean
}

export interface ReadingPreferences {
  font_size: typeof fontSizes[number]['value']
  line_spacing: typeof lineSpacings[number]['value']
  theme: ReadingThemeValue
  font_family: typeof fontFamilies[number]['value']
  custom_font_name: string
  page_width: typeof pageWidths[number]['value']
  reading_mode: ReadingModeValue
  font_size_px: number
  line_height: number
  paragraph_spacing: number
  letter_spacing: number
}

export const FONT_SIZE_PX_MIN = 14
export const FONT_SIZE_PX_MAX = 28
export const FONT_SIZE_PX_STEP = 0.5
export const LINE_HEIGHT_MIN = 1.35
export const LINE_HEIGHT_MAX = 2.4
export const LINE_HEIGHT_STEP = 0.05
export const PARAGRAPH_SPACING_MIN = 0
export const PARAGRAPH_SPACING_MAX = 1.2
export const PARAGRAPH_SPACING_STEP = 0.1
export const LETTER_SPACING_MIN = 0
export const LETTER_SPACING_MAX = 0.1
export const LETTER_SPACING_STEP = 0.005

export const defaultReadingPreferences: ReadingPreferences = {
  font_size: 'standard',
  line_spacing: 'standard',
  theme: 'paper',
  font_family: 'songti',
  custom_font_name: '',
  page_width: 'standard',
  reading_mode: 'scroll',
  font_size_px: 18,
  line_height: 1.9,
  paragraph_spacing: 0.4,
  letter_spacing: 0.015,
}

export function isDarkTheme(theme: ReadingThemeValue): boolean {
  return theme === 'dark' || theme === 'slate'
}

export function getThemeMeta(theme: ReadingThemeValue) {
  return readingThemes.find(item => item.value === theme) ?? readingThemes[1]!
}

export function fontSizePxToPreset(px: number): ReadingPreferences['font_size'] {
  if (px <= 16.5) return 'small'
  if (px <= 19.25) return 'standard'
  if (px <= 22) return 'large'
  return 'extra-large'
}

export function lineHeightToPreset(ratio: number): ReadingPreferences['line_spacing'] {
  if (ratio <= 1.75) return 'compact'
  if (ratio <= 2.05) return 'standard'
  return 'relaxed'
}

export function normalizeReadingPreferences(raw: Partial<ReadingPreferences> | null | undefined): ReadingPreferences {
  const merged = { ...defaultReadingPreferences, ...(raw ?? {}) }
  const px = typeof raw?.font_size_px === 'number' && Number.isFinite(raw.font_size_px)
    ? Math.min(FONT_SIZE_PX_MAX, Math.max(FONT_SIZE_PX_MIN, Math.round(raw.font_size_px * 2) / 2))
    : (fontSizes.find(item => item.value === merged.font_size)?.px ?? defaultReadingPreferences.font_size_px)
  const lh = typeof raw?.line_height === 'number' && Number.isFinite(raw.line_height)
    ? Math.min(LINE_HEIGHT_MAX, Math.max(LINE_HEIGHT_MIN, Math.round(raw.line_height * 20) / 20))
    : (lineSpacings.find(item => item.value === merged.line_spacing)?.ratio ?? defaultReadingPreferences.line_height)
  const para = typeof raw?.paragraph_spacing === 'number' && Number.isFinite(raw.paragraph_spacing)
    ? Math.min(PARAGRAPH_SPACING_MAX, Math.max(PARAGRAPH_SPACING_MIN, Math.round(raw.paragraph_spacing * 20) / 20))
    : defaultReadingPreferences.paragraph_spacing
  const letter = typeof raw?.letter_spacing === 'number' && Number.isFinite(raw.letter_spacing)
    ? Math.min(LETTER_SPACING_MAX, Math.max(LETTER_SPACING_MIN, Math.round(raw.letter_spacing * 200) / 200))
    : defaultReadingPreferences.letter_spacing
  const validTheme = readingThemes.some(t => t.value === merged.theme) ? merged.theme : defaultReadingPreferences.theme
  const validReadingMode = readingModes.some(m => m.value === merged.reading_mode)
    ? merged.reading_mode
    : defaultReadingPreferences.reading_mode
  return {
    ...merged,
    theme: validTheme,
    reading_mode: validReadingMode,
    font_size_px: px,
    line_height: lh,
    paragraph_spacing: para,
    letter_spacing: letter,
    font_size: fontSizePxToPreset(px),
    line_spacing: lineHeightToPreset(lh),
  }
}

const PRESET_FONT_STACKS: Record<Exclude<ReadingPreferences['font_family'], 'system_custom'>, string> = {
  songti: '"Songti SC", "Source Han Serif SC", "Noto Serif CJK SC", "STSong", "SimSun", Georgia, serif',
  'lxgw-wenkai': '"Subtext LXGW WenKai", "LXGW WenKai Screen", "LXGW WenKai", "Kaiti SC", "STKaiti", "KaiTi", var(--font-serif)',
  heiti: '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif',
  kaiti: '"Kaiti SC", "STKaiti", "KaiTi", "Subtext LXGW WenKai", var(--font-serif)',
  fangsong: '"FangSong", "STFangsong", "Subtext LXGW WenKai", var(--font-serif)',
}

export function sanitizeCssFontName(raw: string): string {
  const cleaned = raw.replace(/[;\n\r\0{}\\"'<>]/g, '').trim().slice(0, 128)
  if (!cleaned || /^[.@#]/.test(cleaned)) return ''
  return cleaned
}

export function resolveReaderFontStack(
  prefs: Pick<ReadingPreferences, 'font_family' | 'custom_font_name'>,
  systemFonts?: SystemFontInfo[],
): string {
  if (prefs.font_family !== 'system_custom') {
    return PRESET_FONT_STACKS[prefs.font_family] ?? PRESET_FONT_STACKS.songti
  }
  const safeCustom = sanitizeCssFontName(prefs.custom_font_name)
  if (!safeCustom) return PRESET_FONT_STACKS.songti
  const matched = systemFonts?.find(
    f => f.family.toLowerCase() === safeCustom.toLowerCase()
      || f.display_name.toLowerCase() === safeCustom.toLowerCase(),
  )
  if (matched) {
    const fam = sanitizeCssFontName(matched.family)
    const disp = sanitizeCssFontName(matched.display_name)
    if (fam && disp && fam.toLowerCase() !== disp.toLowerCase()) {
      return `"${disp}", "${fam}", var(--font-serif)`
    }
    if (fam) return `"${fam}", var(--font-serif)`
  }
  return `"${safeCustom}", var(--font-serif)`
}

export const loadReadingPreferences = async () =>
  normalizeReadingPreferences(await invoke<ReadingPreferences>('load_reading_preferences'))

let readingPreferencesWrites: Promise<unknown> = Promise.resolve()

export function saveReadingPreferences(preferences: ReadingPreferences) {
  const snapshot = normalizeReadingPreferences(preferences)
  const write = readingPreferencesWrites.then(async () =>
    normalizeReadingPreferences(await invoke<ReadingPreferences>('save_reading_preferences', { preferences: snapshot })),
  )
  readingPreferencesWrites = write.catch(() => {})
  return write
}

export const listSystemFonts = () =>
  invoke<SystemFontInfo[]>('list_system_fonts')

export const toggleWindowFullscreen = () =>
  invoke<boolean>('toggle_window_fullscreen')

export const isWindowFullscreen = () =>
  invoke<boolean>('is_window_fullscreen')
