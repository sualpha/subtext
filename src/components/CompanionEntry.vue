<script setup lang="ts">
import { Link2 } from '@lucide/vue'
import { onMounted, ref } from 'vue'
import App from '../App.vue'
import { errorMessage } from '../library'
import { bootstrapCompanion, companionAuthRequired, pairCompanion } from '../utils/transport'

const ready = ref(false)
const checking = ref(true)
const pairing = ref(false)
const secret = ref('')
const error = ref('')

async function submit(value: string) {
  if (!value.trim() || pairing.value) return
  pairing.value = true
  error.value = ''
  try {
    await pairCompanion(value)
    secret.value = ''
    ready.value = true
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    pairing.value = false
  }
}

onMounted(async () => {
  const token = new URLSearchParams(location.hash.slice(1)).get('pair')
  if (token) {
    history.replaceState(null, '', location.pathname + location.search)
    await submit(token)
  }
  if (!ready.value && !token) ready.value = await bootstrapCompanion()
  checking.value = false
  if (ready.value && 'serviceWorker' in navigator) {
    void navigator.serviceWorker.register('/companion-sw.js').catch(() => {})
  }
})

function enableOfflineShell() {
  if ('serviceWorker' in navigator) void navigator.serviceWorker.register('/companion-sw.js').catch(() => {})
}
</script>

<template>
  <App v-if="ready && !companionAuthRequired" />
  <main v-else class="companion-entry">
    <section class="companion-entry-card">
      <img src="/app-icon.png" alt="" width="48" height="48" />
      <h1>Subtext 伴读</h1>
      <p v-if="checking" role="status">正在连接桌面端…</p>
      <form v-else @submit.prevent="submit(secret).then(() => { if (ready) enableOfflineShell() })">
        <p>在桌面端 Subtext 打开「个人伴读网关」，输入当前的六位配对码（支持手机竖横屏与电脑网页端阅读）。</p>
        <label for="companion-code">配对码</label>
        <input id="companion-code" v-model.trim="secret" class="input mono" inputmode="numeric"
          autocomplete="one-time-code" maxlength="6" pattern="[0-9]{6}" required />
        <p v-if="error" class="callout callout-danger" role="alert">{{ error }}</p>
        <button class="btn btn-primary" :disabled="pairing || secret.length !== 6" type="submit">
          <Link2 aria-hidden="true" />{{ pairing ? '正在配对…' : '配对此设备' }}
        </button>
        <a v-if="companionAuthRequired" href="/">重新打开伴读地址</a>
      </form>
    </section>
  </main>
</template>
