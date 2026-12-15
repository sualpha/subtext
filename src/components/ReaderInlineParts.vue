<script setup lang="ts">
import { Image as ImageIcon, Loader2 } from '@lucide/vue'
import { mediaDisplayTitle, type EpubMediaItem } from '../epubMedia'
import type { ReadingAnnotation } from '../library'
import type { ReferenceLink } from '../quickLookup'

export type ReaderTextPart = {
  start: number
  end: number
  text: string
  active: boolean
  customSelected?: boolean
  annotation: ReadingAnnotation | null
  refLink: ReferenceLink | null
  mediaBefore: EpubMediaItem[]
  paraLeadBefore: boolean
  inlineClasses: string[]
}

defineProps<{
  parts: ReaderTextPart[]
  mediaBlobUrls?: Record<string, string>
}>()

const emit = defineEmits<{
  openMediaLightbox: [payload: { mediaId?: string; gallery?: boolean }]
  openReferencePopover: [link: ReferenceLink, event: Event]
  openAnnotationPopover: [note: ReadingAnnotation, event: MouseEvent]
}>()
</script>

<template><template v-for="part in parts" :key="part.start"><span v-for="media in part.mediaBefore" :key="media.media_id" class="reader-media-figure" data-non-corpus="true" role="button" tabindex="0" :title="`${mediaDisplayTitle(media)} — 点击放大查看原书插图`" @click="emit('openMediaLightbox', { mediaId: media.media_id })" @keydown.enter.prevent="emit('openMediaLightbox', { mediaId: media.media_id })"><span class="reader-media-frame" :style="media.width && media.height ? { aspectRatio: `${media.width} / ${media.height}` } : undefined"><img v-if="mediaBlobUrls?.[media.media_id]" :src="mediaBlobUrls[media.media_id]" :alt="mediaDisplayTitle(media)" class="reader-media-img" draggable="false" /><span v-else class="reader-media-placeholder"><Loader2 aria-hidden="true" class="spin-icon" /><span>正在读取原书插图…</span></span></span><span class="reader-media-caption"><ImageIcon aria-hidden="true" /><span>{{ mediaDisplayTitle(media) }}</span><span class="reader-media-hint">点击放大查看</span></span></span><span v-if="part.paraLeadBefore" class="corpus-para-lead" data-non-corpus="true" aria-hidden="true"></span><span v-if="part.refLink" class="corpus-ref-link" :class="[part.refLink.ref_kind === 'footnote' ? 'is-footnote' : 'is-chapter-ref', ...part.inlineClasses, { 'mobile-custom-selection': part.customSelected, 'active-passage': part.active, 'annotation-highlight': Boolean(part.annotation) && !part.active, 'has-note': Boolean(part.annotation?.body) }]" :data-ann-color="part.annotation?.color || undefined" :data-ann-style="part.annotation?.style || (part.annotation ? 'highlight' : undefined)" role="button" tabindex="0" :data-ref-id="part.refLink.ref_id" :title="part.refLink.target_label" @click="emit('openReferencePopover', part.refLink, $event)" @keydown.enter.prevent="emit('openReferencePopover', part.refLink, $event)" @keydown.space.prevent="emit('openReferencePopover', part.refLink, $event)">{{ part.text }}</span><mark v-else-if="part.active" class="active-passage" :class="[...part.inlineClasses, { 'mobile-custom-selection': part.customSelected, 'annotation-highlight': Boolean(part.annotation), 'has-note': Boolean(part.annotation?.body) }]" :data-ann-color="part.annotation?.color || undefined" :data-ann-style="part.annotation?.style || (part.annotation ? 'highlight' : undefined)" tabindex="-1" @click="part.annotation && emit('openAnnotationPopover', part.annotation, $event)">{{ part.text }}</mark><mark v-else-if="part.annotation" class="annotation-highlight is-interactive" :class="[...part.inlineClasses, { 'mobile-custom-selection': part.customSelected, 'has-note': Boolean(part.annotation.body) }]" :data-ann-color="part.annotation.color || 'jade'" :data-ann-style="part.annotation.style || 'highlight'" :title="part.annotation.body ? `个人批注：${part.annotation.body.slice(0, 60)}` : '点击查看或编辑划线与批注'" @click="emit('openAnnotationPopover', part.annotation, $event)">{{ part.text }}</mark><span v-else :class="[...part.inlineClasses, part.customSelected ? 'mobile-custom-selection' : ''].filter(Boolean)">{{ part.text }}</span></template></template>
