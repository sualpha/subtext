<script setup lang="ts">
import { Copy, RefreshCw } from '@lucide/vue'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import DialogFrame from './DialogFrame.vue'
import { errorMessage } from '../library'
import { invoke } from '../utils/transport'

interface GatewayStatus {
  enabled: boolean
  port: number
  origin: string
  local_url: string
  pairing_days: number
  paired_devices: number
  startup_error?: string
  pairing_code?: string
  pairing_url?: string
  pairing_qr?: string
}

defineEmits<{ close: [] }>()

const status = ref<GatewayStatus>()
const port = ref(17890)
const origin = ref('')
const pairingDays = ref<number | ''>(30)
const busy = ref(false)
const error = ref('')
const copied = ref(false)
let timer: number | undefined

async function refresh(initialize = false) {
  try {
    const next = await invoke<GatewayStatus>('companion_gateway_status')
    status.value = next
    if (initialize) {
      port.value = next.port
      origin.value = next.origin
      pairingDays.value = next.pairing_days
    }
  } catch (cause) {
    error.value = errorMessage(cause)
  }
}

async function update(enabled: boolean) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    status.value = await invoke<GatewayStatus>('configure_companion_gateway', {
      enabled, port: port.value, origin: origin.value,
      pairingDays: enabled ? pairingDays.value : null,
    })
    origin.value = status.value.origin
    pairingDays.value = status.value.pairing_days
  } catch (cause) {
    error.value = errorMessage(cause)
    await refresh()
  } finally {
    busy.value = false
  }
}

async function renew(revoke = false) {
  busy.value = true
  error.value = ''
  copied.value = false
  try {
    status.value = await invoke<GatewayStatus>('renew_companion_pairing', { revoke })
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}

async function copyLink() {
  if (!status.value?.pairing_url) return
  try {
    await navigator.clipboard.writeText(status.value.pairing_url)
    copied.value = true
  } catch {
    error.value = '无法写入剪贴板，可直接选择配对链接复制。'
  }
}

onMounted(() => {
  void refresh(true)
  timer = window.setInterval(() => { if (!busy.value && status.value?.enabled) void refresh() }, 2000)
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <DialogFrame title="个人伴读网关" :busy @close="$emit('close')">
    <p class="field-help">让手机 Safari、iPad 或电脑浏览器连接此电脑的 Subtext（同步书库、阅读进度并复用本机 AI）。远程访问可配合 Cloudflare Access HTTPS 地址。</p>
    <form class="companion-gateway-form" @submit.prevent="update(true)">
      <label class="field">
        <span class="field-label">本机回环端口</span>
        <input v-model.number="port" class="input" type="number" min="1024" max="65535" required :disabled="busy || status?.enabled" />
      </label>
      <label class="field">
        <span class="field-label">伴读 HTTPS 地址（可选）</span>
        <input v-model.trim="origin" class="input" type="url" placeholder="https://read.example.com" :disabled="busy || status?.enabled" />
      </label>
      <div class="field">
        <label class="field-label" for="companion-pairing-days">设备配对有效期（天）</label>
        <div class="companion-pairing-duration">
          <input id="companion-pairing-days" v-model.number="pairingDays" class="input" type="number"
            min="1" max="365" step="1" required :disabled="busy || !status" aria-describedby="companion-pairing-days-help" />
          <button v-if="status?.enabled" class="btn btn-secondary" type="submit"
            :disabled="busy || pairingDays === status.pairing_days">保存有效期</button>
        </div>
        <span id="companion-pairing-days-help" class="field-help">从下次配对成功起算，可设为 1–365 天。</span>
      </div>
      <p v-if="error || status?.startup_error" class="callout callout-danger" role="alert">{{ error || status?.startup_error }}</p>
      <div v-if="status?.enabled" class="callout callout-info">
        已启用 · 本机网页 <span class="mono">{{ status.local_url }}</span> · {{ status.paired_devices }} 台已配对
      </div>
      <div v-if="status?.enabled && status.pairing_code" class="companion-pair-details">
        <img v-if="status.origin && status.pairing_qr" :src="status.pairing_qr" width="150" height="150" alt="一次性伴读配对二维码" />
        <div>
          <p class="field-help">一次性配对码，五分钟内有效</p>
          <strong class="mono companion-code">{{ status.pairing_code }}</strong>
          <label class="field">
            <span class="field-label">配对链接</span>
            <input class="input" :value="status.pairing_url" readonly />
          </label>
          <button class="btn btn-secondary" type="button" @click="copyLink">
            <Copy aria-hidden="true" />{{ copied ? '已复制' : '复制链接' }}
          </button>
        </div>
      </div>
      <div class="dialog-actions">
        <template v-if="status?.enabled">
          <button class="btn btn-secondary" type="button" :disabled="busy" @click="update(false)">关闭网关</button>
          <button class="btn btn-secondary" type="button" :disabled="busy || !status.paired_devices" @click="renew(true)">撤销所有设备</button>
          <button class="btn btn-primary" type="button" :disabled="busy" @click="renew()"><RefreshCw aria-hidden="true" />生成新配对码</button>
        </template>
        <button v-else class="btn btn-primary" type="submit" :disabled="busy || !status">开启网关</button>
      </div>
    </form>
  </DialogFrame>
</template>
