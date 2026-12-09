<script setup lang="ts">
import { X } from '@lucide/vue'
import { onMounted, ref } from 'vue'

const props = defineProps<{ title: string; busy?: boolean; wide?: boolean }>()
defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)

onMounted(() => dialog.value?.showModal())

function onCancel(event: Event) {
  if (props.busy) event.preventDefault()
}
</script>

<template>
  <dialog
    ref="dialog"
    class="app-dialog"
    :class="{ 'dialog-wide': wide }"
    :aria-label="title"
    @close="$emit('close')"
    @cancel="onCancel"
  >
    <header class="dialog-heading">
      <h2>{{ title }}</h2>
      <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭" :disabled="busy" @click="dialog?.close()">
        <X aria-hidden="true" />
      </button>
    </header>
    <div class="dialog-content">
      <slot />
    </div>
  </dialog>
</template>
