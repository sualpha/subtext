<script setup lang="ts">
import {
  ANNOTATION_COLORS, ANNOTATION_STYLES,
  type AnnotationColor, type AnnotationStyle,
} from '../library'
import MarkStyleIcon from './MarkStyleIcon.vue'

defineProps<{
  color: AnnotationColor
  styleMode: AnnotationStyle
  disabled?: boolean
  compact?: boolean
}>()

const emit = defineEmits<{
  selectStyle: [style: AnnotationStyle]
  selectColor: [color: AnnotationColor]
}>()
</script>

<template>
  <div class="mark-picker" :class="{ 'is-compact': compact }" :data-ann-color="color">
    <div class="mark-style-group" role="radiogroup" aria-label="选择标注样式">
      <button
        v-for="opt in ANNOTATION_STYLES"
        :key="opt.value"
        type="button"
        role="radio"
        class="mark-style-btn"
        :class="{ active: styleMode === opt.value }"
        :aria-checked="styleMode === opt.value"
        :title="opt.label"
        :aria-label="opt.label"
        :disabled="disabled"
        @pointerdown.prevent
        @click="emit('selectStyle', opt.value)"
      >
        <MarkStyleIcon :style-mode="opt.value" />
      </button>
    </div>

    <span class="mark-picker-sep" aria-hidden="true" />

    <div class="sel-color-dots" role="radiogroup" aria-label="选择标注颜色">
      <button
        v-for="opt in ANNOTATION_COLORS"
        :key="opt.value"
        type="button"
        role="radio"
        class="sel-color-dot-btn"
        :class="{ active: color === opt.value }"
        :data-ann-color="opt.value"
        :aria-checked="color === opt.value"
        :title="opt.label"
        :aria-label="opt.label"
        :disabled="disabled"
        @pointerdown.prevent
        @click="emit('selectColor', opt.value)"
      />
    </div>
  </div>
</template>
