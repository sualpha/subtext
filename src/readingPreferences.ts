import { invoke } from '@tauri-apps/api/core'

export const fontSizes = [
  { value: 'small', label: '小' },
  { value: 'standard', label: '标准' },
  { value: 'large', label: '大' },
  { value: 'extra-large', label: '特大' },
] as const

export const lineSpacings = [
  { value: 'compact', label: '紧凑' },
  { value: 'standard', label: '标准' },
  { value: 'relaxed', label: '宽松' },
] as const

export const readingThemes = [
  { value: 'paper', label: '纸色' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
] as const

export const fontFamilies = [
  { value: 'songti', label: '书卷宋体', hint: '传统文学首选' },
  { value: 'lxgw-wenkai', label: '霞鹜文楷', hint: '内置开源书卷体' },
  { value: 'heiti', label: '清朗黑体', hint: '现代专著护眼' },
  { value: 'kaiti', label: '系统楷体', hint: '诗词评点温润' },
  { value: 'fangsong', label: '古雅仿宋', hint: '史料纪实端庄' },
  { value: 'system_custom', label: '本机字体…', hint: '读取电脑已装字库' },
] as const

export const pageWidths = [
  { value: 'narrow', label: '专注窄栏' },
  { value: 'standard', label: '标准版心' },
  { value: 'wide', label: '舒展宽栏' },
] as const

export interface SystemFontInfo {
  family: string
  display_name: string
  supports_cjk: boolean
}

export interface ReadingPreferences {
  font_size: typeof fontSizes[number]['value']
  line_spacing: typeof lineSpacings[number]['value']
  theme: typeof readingThemes[number]['value']
  font_family: typeof fontFamilies[number]['value']
  custom_font_name: string
  page_width: typeof pageWidths[number]['value']
}

export const defaultReadingPreferences: ReadingPreferences = {
  font_size: 'standard',
  line_spacing: 'standard',
  theme: 'paper',
  font_family: 'songti',
  custom_font_name: '',
  page_width: 'standard',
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

export const loadReadingPreferences = () =>
  invoke<ReadingPreferences>('load_reading_preferences')

export const saveReadingPreferences = (preferences: ReadingPreferences) =>
  invoke<ReadingPreferences>('save_reading_preferences', { preferences })

export const listSystemFonts = () =>
  invoke<SystemFontInfo[]>('list_system_fonts')
