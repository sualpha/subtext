<script setup lang="ts">
import { computed } from 'vue'
import { formatTokenCount } from '../utils/formatTokenCount'

const props = defineProps<{ value?: number | null }>()
const display = computed(() => formatTokenCount(props.value))
const exact = computed(() => formatTokenCount(props.value, true))
</script>

<template>
  <span :title="display === exact ? undefined : exact">{{ display }}</span>
</template>
