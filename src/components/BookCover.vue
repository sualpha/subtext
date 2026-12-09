<script setup lang="ts">
import { ImagePlus, RotateCcw } from '@lucide/vue'
import { computed } from 'vue'
import type { BookCoverEntry } from '../bookCovers'
import { documentFormatName, formatCharCount, type Book } from '../library'
import { splitBookTitle } from '../libraryShelf'

const props = defineProps<{
  book: Book
  cover?: BookCoverEntry | null
  size?: 'mini' | 'card' | 'list' | 'hero'
  progressRatio?: number | null
  editable?: boolean
  busy?: boolean
}>()

const emit = defineEmits<{
  changeCover: []
  resetCover: []
}>()

interface BookPalette {
  bg: string
  bgAlt: string
  ink: string
  muted: string
  accent: string
  bandBg: string
  bandInk: string
  paperBg: string
  paperInk: string
}

const PALETTES: BookPalette[] = [
  // 1. 黛青宣纸
  { bg: '#25433e', bgAlt: '#1c3430', ink: '#f2ede1', muted: 'rgba(242,237,225,0.68)', accent: '#d6b87c', bandBg: '#1c3430', bandInk: '#e8d7b2', paperBg: '#f6f0e2', paperInk: '#22201c' },
  // 2. 宣纸朱印（浅色线装质感）
  { bg: '#efe7d6', bgAlt: '#e4d8c0', ink: '#25211c', muted: 'rgba(37,33,28,0.6)', accent: '#9b3a2b', bandBg: '#9b3a2b', bandInk: '#faf4ec', paperBg: '#fbf8f0', paperInk: '#25211c' },
  // 3. 绛朱精装
  { bg: '#682d2b', bgAlt: '#4f201e', ink: '#f7eee4', muted: 'rgba(247,238,228,0.68)', accent: '#e0be86', bandBg: '#4f201e', bandInk: '#ecd4a9', paperBg: '#f9f2e9', paperInk: '#2c1e1c' },
  // 4. 霁蓝靛青
  { bg: '#273c56', bgAlt: '#1d2e44', ink: '#eef2f7', muted: 'rgba(238,242,247,0.68)', accent: '#cfb684', bandBg: '#1d2e44', bandInk: '#dfd0af', paperBg: '#f4f6f9', paperInk: '#1c2633' },
  // 5. 赭石古卷
  { bg: '#6c472e', bgAlt: '#533520', ink: '#f8f0e5', muted: 'rgba(248,240,229,0.68)', accent: '#e2c391', bandBg: '#533520', bandInk: '#ecd8b4', paperBg: '#faf4ea', paperInk: '#2d2219' },
  // 6. 松烟墨灰
  { bg: '#2e3338', bgAlt: '#212529', ink: '#eceae4', muted: 'rgba(236,234,228,0.65)', accent: '#c9b896', bandBg: '#212529', bandInk: '#dcd0b7', paperBg: '#f4f3ef', paperInk: '#202225' },
  // 7. 苔绿雅布
  { bg: '#384c3a', bgAlt: '#293a2b', ink: '#f1f3ec', muted: 'rgba(241,243,236,0.66)', accent: '#d4c18c', bandBg: '#293a2b', bandInk: '#e3d6b0', paperBg: '#f4f6f0', paperInk: '#212a22' },
  // 8. 藕灰文库（浅雅留白）
  { bg: '#e8e2d7', bgAlt: '#dad2c4', ink: '#292622', muted: 'rgba(41,38,34,0.58)', accent: '#275a4c', bandBg: '#275a4c', bandInk: '#f4f8f6', paperBg: '#faf8f3', paperInk: '#252320' },
]

function stableHash(input: string): number {
  let h = 2166136261
  for (let i = 0; i < input.length; i += 1) {
    h ^= input.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return h >>> 0
}

const palette = computed<BookPalette>(() => {
  const key = splitBookTitle(props.book.title).main || props.book.title || props.book.document_id
  return PALETTES[stableHash(key) % PALETTES.length]!
})

const layoutVariant = computed<'classic' | 'academic' | 'chronicle' | 'bunko'>(() => {
  switch (props.book.primary_genre) {
    case 'philosophy_psychology':
      return 'academic'
    case 'biography_nonfiction':
      return 'chronicle'
    case 'mixed_literary':
      return 'bunko'
    default:
      return 'classic'
  }
})

const titleParts = computed(() => splitBookTitle(props.book.title))

const displayTitle = computed(() => {
  const main = titleParts.value.main || props.book.title
  const chars = Array.from(main)
  return chars.length > 22 ? `${chars.slice(0, 22).join('')}…` : main
})

const titleSizeClass = computed(() => {
  const len = Array.from(displayTitle.value).length
  if (len <= 4) return 'is-xl'
  if (len <= 9) return 'is-lg'
  if (len <= 15) return 'is-md'
  return 'is-sm'
})

const sealChar = computed(() => {
  const clean = displayTitle.value.replace(/^[\s《「【("']+/, '')
  return Array.from(clean)[0] || '书'
})

const clampedProgress = computed(() => {
  const ratio = props.progressRatio
  if (ratio == null || !Number.isFinite(ratio) || ratio <= 0) return 0
  return Math.min(100, Math.max(2, Math.round(ratio * 100)))
})

const coverStyle = computed(() => ({
  '--bc-bg': palette.value.bg,
  '--bc-bg-alt': palette.value.bgAlt,
  '--bc-ink': palette.value.ink,
  '--bc-muted': palette.value.muted,
  '--bc-accent': palette.value.accent,
  '--bc-band-bg': palette.value.bandBg,
  '--bc-band-ink': palette.value.bandInk,
  '--bc-paper-bg': palette.value.paperBg,
  '--bc-paper-ink': palette.value.paperInk,
}))
</script>

<template>
  <div
    class="book-cover"
    :class="[
      `is-size-${size || 'card'}`,
      cover?.url ? 'has-image' : `is-variant-${layoutVariant}`,
    ]"
    :style="coverStyle"
  >
    <!-- 实体书脊折痕与微高光层 -->
    <span class="book-cover-spine" aria-hidden="true" />

    <!-- 层 1：真实封面图片（EPUB 原书 / 书源缓存 / 自定义上传） -->
    <img
      v-if="cover?.url"
      :src="cover.url"
      :alt="`《${book.title}》封面`"
      class="book-cover-img"
      draggable="false"
    />

    <!-- 层 2：无图时的出版级四体裁装帧封面 -->
    <div v-else class="book-cover-design" aria-hidden="true">
      <!-- 迷你模式（左侧书库栏 24×34px）：只展示干净色块与单字印章 -->
      <template v-if="size === 'mini'">
        <span class="book-cover-mini-glyph">{{ sealChar }}</span>
      </template>

      <!-- 体裁 1：哲学/心理/思想专著（汉译学术名著 · 三段网格风） -->
      <template v-else-if="layoutVariant === 'academic'">
        <div class="bc-acad-top">
          <span class="bc-micro-tag">{{ book.short_genre_label || '思想专著' }}</span>
        </div>
        <div class="bc-acad-middle">
          <span class="bc-acad-rule" />
          <span class="bc-title" :class="titleSizeClass">{{ displayTitle }}</span>
          <span v-if="titleParts.subtitle && size !== 'list'" class="bc-sub">{{ titleParts.subtitle }}</span>
          <span class="bc-acad-rule" />
        </div>
        <div class="bc-acad-foot">
          <span>{{ documentFormatName(book.format) }}</span>
          <span v-if="size !== 'list'">{{ formatCharCount(book.char_count) }}</span>
        </div>
      </template>

      <!-- 体裁 2：传记/历史纪实（精装布面双细线档案风） -->
      <template v-else-if="layoutVariant === 'chronicle'">
        <div class="bc-chron-frame">
          <span class="bc-micro-tag">{{ book.short_genre_label || '传记纪实' }}</span>
          <span class="bc-title" :class="titleSizeClass">{{ displayTitle }}</span>
          <span v-if="titleParts.subtitle && size !== 'list'" class="bc-sub">{{ titleParts.subtitle }}</span>
          <span class="bc-chron-foot">{{ documentFormatName(book.format) }} · {{ formatCharCount(book.char_count) }}</span>
        </div>
      </template>

      <!-- 体裁 3：随笔/综合文集（日式文库留白印章风） -->
      <template v-else-if="layoutVariant === 'bunko'">
        <span class="bc-bunko-strip" />
        <div class="bc-bunko-inner">
          <span class="bc-bunko-seal">{{ sealChar }}</span>
          <div class="bc-bunko-titles">
            <span class="bc-title" :class="titleSizeClass">{{ displayTitle }}</span>
            <span v-if="titleParts.subtitle && size !== 'list'" class="bc-sub">{{ titleParts.subtitle }}</span>
          </div>
          <span class="bc-bunko-meta">{{ book.short_genre_label || '随笔文集' }} · {{ documentFormatName(book.format) }}</span>
        </div>
      </template>

      <!-- 体裁 4：古典名著/小说（传统线装题签风） -->
      <template v-else>
        <span class="bc-classic-stitches" />
        <div class="bc-classic-inner">
          <div class="bc-classic-label-card">
            <span class="bc-title" :class="titleSizeClass">{{ displayTitle }}</span>
            <span v-if="titleParts.subtitle && size !== 'list'" class="bc-sub">{{ titleParts.subtitle }}</span>
          </div>
          <span class="bc-classic-meta">
            {{ book.short_genre_label || '文学' }} · {{ documentFormatName(book.format) }}
          </span>
        </div>
      </template>
    </div>

    <!-- 底部阅读进度细线 -->
    <span
      v-if="clampedProgress > 0 && size !== 'mini'"
      class="book-cover-progress"
      :title="`已读约 ${clampedProgress}%`"
    >
      <span class="book-cover-progress-fill" :style="{ width: `${clampedProgress}%` }" />
    </span>

    <!-- 悬停换封操作层（概览页 & 支持换封处） -->
    <div v-if="editable" class="book-cover-overlay" @click.stop>
      <button
        type="button"
        class="book-cover-action-btn"
        :disabled="busy"
        title="从本机选择图片更换封面"
        @click="emit('changeCover')"
      >
        <ImagePlus aria-hidden="true" />
        <span>{{ busy ? '处理中…' : '更换封面' }}</span>
      </button>
      <button
        v-if="cover?.sourceKind === 'custom'"
        type="button"
        class="book-cover-action-btn is-subtle"
        :disabled="busy"
        title="恢复原书封面或默认装帧封面"
        @click="emit('resetCover')"
      >
        <RotateCcw aria-hidden="true" />
        <span>恢复默认</span>
      </button>
    </div>
  </div>
</template>
