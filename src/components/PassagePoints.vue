<script setup lang="ts">
import { BookMarked } from '@lucide/vue'
import type { PassagePoint, StudyPoint } from '../passage'

defineProps<{ points: StudyPoint[] }>()
const emit = defineEmits<{ cite: [point: PassagePoint] }>()

function cite(point: StudyPoint) {
  if (point.quote !== null) emit('cite', { ...point, quote: point.quote })
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 10px;">
    <article v-for="(point, index) in points" :key="index" class="point-card">
      <p class="point-interpretation">{{ point.interpretation }}</p>
      <button v-if="point.quote !== null" class="quote-pill-btn" type="button" @click="cite(point)">
        <BookMarked aria-hidden="true" />
        <span>回到原文「{{ point.quote }}」</span>
      </button>
      <p v-else class="field-help">引文对应的原文已不可用（原坐标 [{{ point.start_offset }}, {{ point.end_offset }})）。</p>
      <slot name="actions" :index="index" />
    </article>
  </div>
</template>
