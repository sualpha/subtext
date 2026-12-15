<script setup lang="ts">
import type { AnnotationStyle } from '../library'

defineProps<{
  styleMode: AnnotationStyle
}>()
</script>

<template>
  <svg v-if="styleMode === 'underline'" viewBox="0 0 18 18" fill="none" aria-hidden="true">
    <path d="M5.6 11.4L9 3.6l3.4 7.8M6.8 9h4.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
    <path d="M3 14.8h12" stroke="var(--ann-picker-stroke, currentColor)" stroke-width="2" stroke-linecap="round" />
  </svg>
  <svg v-else-if="styleMode === 'wave'" viewBox="0 0 18 18" fill="none" aria-hidden="true">
    <path d="M5.6 11L9 3.6l3.4 7.4M6.8 8.8h4.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
    <path
      d="M2.5 14.8c1.1-1.3 2.15-1.3 3.25 0s2.15 1.3 3.25 0 2.15-1.3 3.25 0 2.15 1.3 3.25 0"
      stroke="var(--ann-picker-stroke, currentColor)"
      stroke-width="1.8"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
  </svg>
  <svg v-else viewBox="0 0 18 18" fill="none" aria-hidden="true">
    <rect x="2.5" y="3.8" width="13" height="10.4" rx="2.5" fill="var(--ann-picker-bg, transparent)" stroke="var(--ann-picker-stroke, currentColor)" stroke-width="1.25" />
    <path d="M6.2 12L9 5.6 11.8 12M7.2 10h3.6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
  </svg>
</template>
