<script setup lang="ts">
import { Cloud, Copy, Globe, RefreshCw, Wifi } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import DialogFrame from './DialogFrame.vue'
import { errorMessage } from '../library'
import { invoke } from '../utils/transport'

type GatewayMode = 'lan' | 'cloud' | 'custom'

interface CloudRuntimeStatus {
  state: string
  message: string
  origin: string
  active_tunnels?: number | null
  max_active_tunnels?: number | null
  idle_reclaim_days?: number | null
  binary_path?: string | null
}

interface CloudCapacity {
  active_tunnels: number
  max_active_tunnels: number
  remaining_tunnels: number
  idle_reclaim_days: number
}

interface GatewayStatus {
  enabled: boolean
  mode: GatewayMode
  port: number
  origin: string
  local_url: string
  lan_url?: string | null
  cloud_control_url: string
  cloud_status?: CloudRuntimeStatus | null
  keep_awake_supported: boolean
  keep_awake: boolean
  keep_awake_active: boolean
  pairing_days: number
  paired_devices: number
  startup_error?: string
  pairing_code?: string
  pairing_url?: string
  pairing_qr?: string
}

defineEmits<{ close: [] }>()

const status = ref<GatewayStatus>()
const mode = ref<GatewayMode>('lan')
const port = ref(17890)
const origin = ref('')
const keepAwake = ref(true)
const pairingDays = ref<number | ''>(30)
const busy = ref(false)
const error = ref('')
const copied = ref(false)
const cloudCapacity = ref<CloudCapacity | null>(null)
const capacityLoading = ref(false)
const capacityError = ref('')
let timer: number | undefined

const modeOptions: Array<{ id: GatewayMode; label: string; hint: string }> = [
  { id: 'lan', label: '局域网直连', hint: '同 Wi-Fi 扫码即连，免域名免登录' },
  { id: 'cloud', label: '云端一键伴读', hint: '自动隧道与固定 HTTPS，出门随时连' },
  { id: 'custom', label: '自定义域名', hint: '配合自有域名、Cloudflare / frp / Caddy' },
]

const modeDescription = computed(() => {
  if (mode.value === 'lan') {
    return '手机与电脑连接同一个 Wi-Fi 时直接扫码访问，零配置、速度最快，适合在家或办公室阅读。'
  }
  if (mode.value === 'cloud') {
    return '无需注册、无需买域名：点击开启后自动下载官方 cloudflared 并领取专属固定 HTTPS 伴读链接；超过 3 天闲置自动释放槽位，下次开机沿用原网址秒级恢复。'
  }
  return '填写你自己配置的 HTTPS 伴读域名（如自建 Cloudflare Tunnel + Access、Tailscale Funnel、Caddy 或 frp），本机仅监听回环地址。'
})

const effectiveCloudCapacity = computed<CloudCapacity | null>(() => {
  if (cloudCapacity.value) return cloudCapacity.value
  const cs = status.value?.cloud_status
  if (cs && cs.active_tunnels != null && cs.max_active_tunnels != null) {
    return {
      active_tunnels: cs.active_tunnels,
      max_active_tunnels: cs.max_active_tunnels,
      remaining_tunnels: Math.max(0, cs.max_active_tunnels - cs.active_tunnels),
      idle_reclaim_days: cs.idle_reclaim_days ?? 3,
    }
  }
  return null
})

const hasActiveCloudOrigin = computed(() => Boolean(
  status.value?.enabled && status.value.mode === 'cloud' && status.value.origin,
))

const cloudSlotsExhausted = computed(() => {
  if (mode.value !== 'cloud') return false
  if (hasActiveCloudOrigin.value) return false
  const cap = effectiveCloudCapacity.value
  if (cap && cap.remaining_tunnels === 0) return true
  return Boolean(status.value?.cloud_status?.message?.includes('槽位已满'))
})

const cloudStatusClass = computed(() => {
  const st = status.value?.cloud_status?.state
  if (st === 'error') return 'callout-danger'
  return 'callout-info'
})

const previewLanUrl = computed(() => {
  const raw = status.value?.lan_url
  if (!raw) return ''
  try {
    const parsed = new URL(raw)
    return `http://${parsed.hostname}:${status.value?.enabled ? status.value.port : port.value}`
  } catch {
    return raw
  }
})

const showPairingCard = computed(() => {
  if (!status.value?.enabled || !status.value.pairing_code) return false
  if (status.value.mode === 'cloud') {
    if (cloudSlotsExhausted.value) return false
    if (status.value.cloud_status?.state === 'error' && !status.value.pairing_url) return false
  }
  return true
})

const primaryEndpoint = computed(() => {
  if (!status.value) return ''
  if (status.value.mode === 'lan') return status.value.lan_url || status.value.local_url
  if (status.value.mode === 'cloud') return status.value.origin || '等待云端分配地址'
  return status.value.origin || status.value.local_url
})

async function refreshCloudCapacity() {
  if (capacityLoading.value) return
  capacityLoading.value = true
  capacityError.value = ''
  try {
    cloudCapacity.value = await invoke<CloudCapacity>('cloud_connect_capacity')
  } catch (cause) {
    capacityError.value = errorMessage(cause)
  } finally {
    capacityLoading.value = false
  }
}

async function refresh(initialize = false) {
  try {
    const next = await invoke<GatewayStatus>('companion_gateway_status')
    status.value = next
    if (initialize) {
      mode.value = next.mode
      port.value = next.port
      origin.value = next.mode === 'custom' ? next.origin : ''
      keepAwake.value = next.keep_awake
      pairingDays.value = next.pairing_days
      if (next.mode === 'cloud') void refreshCloudCapacity()
    }
    if (next.cloud_status?.active_tunnels != null && next.cloud_status.max_active_tunnels != null) {
      cloudCapacity.value = {
        active_tunnels: next.cloud_status.active_tunnels,
        max_active_tunnels: next.cloud_status.max_active_tunnels,
        remaining_tunnels: Math.max(0, next.cloud_status.max_active_tunnels - next.cloud_status.active_tunnels),
        idle_reclaim_days: next.cloud_status.idle_reclaim_days ?? 3,
      }
    }
  } catch (cause) {
    error.value = errorMessage(cause)
  }
}

async function update(enabled: boolean) {
  if (busy.value) return
  if (enabled && cloudSlotsExhausted.value) {
    error.value = '当前云端伴读槽位已满（剩余 0 个），暂不可开启配对，请稍后刷新重试。'
    return
  }
  busy.value = true
  error.value = ''
  copied.value = false
  try {
    const next = await invoke<GatewayStatus>('configure_companion_gateway', {
      enabled,
      mode: mode.value,
      port: port.value,
      origin: mode.value === 'custom' ? origin.value : '',
      pairingDays: enabled ? pairingDays.value : null,
      keepAwake: keepAwake.value,
    })
    status.value = next
    mode.value = next.mode
    if (next.mode === 'custom') origin.value = next.origin
    keepAwake.value = next.keep_awake
    pairingDays.value = next.pairing_days
    if (next.mode === 'cloud') void refreshCloudCapacity()
  } catch (cause) {
    error.value = errorMessage(cause)
    await refresh()
    if (mode.value === 'cloud') void refreshCloudCapacity()
  } finally {
    busy.value = false
  }
}

async function renew(revoke = false) {
  if (cloudSlotsExhausted.value) return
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

async function toggleKeepAwake() {
  if (status.value?.enabled) {
    await update(true)
  }
}

async function openMacMiniMode() {
  try {
    await invoke('open_external_url', { url: 'https://github.com/Pama-Lee/MacMiniMode' })
  } catch {
    // 忽略外部链接打开失败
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

watch(mode, next => {
  if (next === 'cloud' && !cloudCapacity.value) {
    void refreshCloudCapacity()
  }
})

onMounted(() => {
  void refresh(true)
  timer = window.setInterval(() => { if (!busy.value && status.value?.enabled) void refresh() }, 2000)
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <DialogFrame title="个人伴读网关" :busy @close="$emit('close')">
    <p class="field-help">让手机 Safari、iPad 或其他电脑浏览器连接这台电脑的 Subtext（同步书库、阅读进度并复用本机 AI）。</p>

    <div class="companion-mode-tabs" role="tablist" aria-label="连接方式">
      <button
        v-for="item in modeOptions"
        :key="item.id"
        type="button"
        role="tab"
        class="companion-mode-tab"
        :class="{ 'is-active': mode === item.id }"
        :aria-selected="mode === item.id"
        :disabled="busy || status?.enabled"
        @click="mode = item.id; error = ''"
      >
        <Wifi v-if="item.id === 'lan'" class="companion-mode-icon" aria-hidden="true" />
        <Cloud v-else-if="item.id === 'cloud'" class="companion-mode-icon" aria-hidden="true" />
        <Globe v-else class="companion-mode-icon" aria-hidden="true" />
        <span>{{ item.label }}</span>
      </button>
    </div>

    <p class="field-help companion-mode-desc">{{ modeDescription }}</p>

    <form class="companion-gateway-form" @submit.prevent="update(true)">
      <div class="companion-gateway-grid">
        <label class="field">
          <span class="field-label">{{ mode === 'lan' ? '局域网监听端口' : '本机回环端口' }}</span>
          <input v-model.number="port" class="input" type="number" min="1024" max="65535" required :disabled="busy || status?.enabled" />
        </label>

        <div class="field">
          <label class="field-label" for="companion-pairing-days">设备配对有效期（天）</label>
          <div class="companion-pairing-duration">
            <input
              id="companion-pairing-days"
              v-model.number="pairingDays"
              class="input"
              type="number"
              min="1"
              max="365"
              step="1"
              required
              :disabled="busy || !status"
              aria-describedby="companion-pairing-days-help"
            />
            <button
              v-if="status?.enabled"
              class="btn btn-secondary"
              type="submit"
              :disabled="busy || pairingDays === status.pairing_days"
            >保存有效期</button>
          </div>
          <span id="companion-pairing-days-help" class="field-help">从下次配对成功起算，1–365 天。</span>
        </div>
      </div>

      <div v-if="status?.keep_awake_supported" class="companion-keep-awake">
        <label class="companion-keep-awake-label">
          <input
            v-model="keepAwake"
            type="checkbox"
            :disabled="busy || !status"
            @change="toggleKeepAwake"
          />
          <span>伴读在线时防止 Mac 空闲休眠（允许熄屏）</span>
          <span v-if="status?.enabled && status.keep_awake_active" class="companion-awake-badge">防休眠中</span>
        </label>
        <p class="field-help companion-keep-awake-help">
          零管理员权限，屏幕可正常熄屏省电；MacBook 合盖仍受 macOS 系统限制会休眠，外出建议开盖熄屏，或插电搭配
          <button type="button" class="link-inline" @click="openMacMiniMode">MacMiniMode</button>
          使用。
        </p>
      </div>

      <template v-if="mode === 'lan'">
        <div class="callout callout-info">
          <template v-if="previewLanUrl">
            已探测局域网地址：<span class="mono">{{ previewLanUrl }}</span>
            <span class="companion-subhint">（Windows 若弹出防火墙提示，请允许专用网络访问）</span>
          </template>
          <template v-else>
            暂未检测到局域网 IPv4 地址，请确认电脑已连接 Wi-Fi 或路由器；仍可用本机地址 <span class="mono">{{ status?.local_url }}</span> 测试。
          </template>
        </div>
      </template>

      <template v-else-if="mode === 'cloud'">
        <div class="callout companion-capacity-bar" :class="cloudSlotsExhausted ? 'callout-danger' : 'callout-info'">
          <div class="companion-capacity-text">
            <template v-if="effectiveCloudCapacity">
              <span>
                云端剩余槽位：<strong class="mono">{{ effectiveCloudCapacity.remaining_tunnels }}</strong> / {{ effectiveCloudCapacity.max_active_tunnels }}
              </span>
              <span v-if="cloudSlotsExhausted" class="companion-subhint">
                当前云端槽位已满，暂不可开启新配对。请稍后刷新重试，或改用「局域网直连」/「自定义域名」。
              </span>
              <span v-else class="companion-subhint">
                已用 {{ effectiveCloudCapacity.active_tunnels }} 个 · 闲置 {{ effectiveCloudCapacity.idle_reclaim_days }} 天自动释放
              </span>
            </template>
            <template v-else-if="capacityLoading">
              <span>正在查询云端剩余槽位…</span>
            </template>
            <template v-else-if="capacityError">
              <span>暂无法获取云端槽位状态：{{ capacityError }}</span>
            </template>
            <template v-else>
              <span>点击右侧刷新查看当前云端剩余槽位。</span>
            </template>
          </div>
          <button
            type="button"
            class="btn btn-secondary btn-sm companion-capacity-refresh"
            :disabled="capacityLoading"
            @click="refreshCloudCapacity"
          >
            <RefreshCw :class="{ spin: capacityLoading }" aria-hidden="true" />刷新
          </button>
        </div>
      </template>

      <template v-else>
        <label class="field">
          <span class="field-label">自定义伴读 HTTPS 地址（可选）</span>
          <input
            v-model.trim="origin"
            class="input"
            type="url"
            placeholder="https://read.example.com"
            :disabled="busy || status?.enabled"
          />
          <span class="field-help">留空时仅允许本机回环调试；填写后可搭配你自己的 Cloudflare Tunnel、Tailscale、Caddy 或 frp 使用。</span>
        </label>
      </template>

      <p v-if="error || status?.startup_error" class="callout callout-danger" role="alert">{{ error || status?.startup_error }}</p>

      <div v-if="status?.enabled && status.mode === 'cloud' && status.cloud_status" class="callout" :class="cloudStatusClass">
        <strong>{{ status.cloud_status.message }}</strong>
        <div v-if="status.cloud_status.origin" class="companion-subhint">
          专属固定地址：<span class="mono">{{ status.cloud_status.origin }}</span>
          <template v-if="status.cloud_status.active_tunnels != null && status.cloud_status.max_active_tunnels != null">
            · 剩余槽位 {{ Math.max(0, status.cloud_status.max_active_tunnels - status.cloud_status.active_tunnels) }}/{{ status.cloud_status.max_active_tunnels }}
          </template>
          <template v-if="status.cloud_status.idle_reclaim_days">
            · 闲置 {{ status.cloud_status.idle_reclaim_days }} 天自动回收
          </template>
        </div>
      </div>

      <div v-if="status?.enabled" class="callout callout-info">
        已启用（{{ modeOptions.find(m => m.id === status?.mode)?.label }}）· 地址
        <span class="mono">{{ primaryEndpoint }}</span>
        · {{ status.paired_devices }} 台已配对
      </div>

      <div v-if="showPairingCard && status" class="companion-pair-details">
        <img v-if="status.pairing_qr" :src="status.pairing_qr" width="150" height="150" alt="一次性伴读配对二维码" />
        <div>
          <p class="field-help">一次性配对码，五分钟内有效</p>
          <strong class="mono companion-code">{{ status.pairing_code }}</strong>
          <label v-if="status.pairing_url" class="field">
            <span class="field-label">配对链接</span>
            <input class="input" :value="status.pairing_url" readonly />
          </label>
          <p v-else-if="status.mode === 'cloud'" class="field-help">正在等待云端分配专属伴读地址，稍后自动显示二维码与链接…</p>
          <button v-if="status.pairing_url" class="btn btn-secondary" type="button" @click="copyLink">
            <Copy aria-hidden="true" />{{ copied ? '已复制' : '复制链接' }}
          </button>
        </div>
      </div>

      <div class="dialog-actions">
        <template v-if="status?.enabled">
          <button class="btn btn-secondary" type="button" :disabled="busy" @click="update(false)">关闭网关</button>
          <button class="btn btn-secondary" type="button" :disabled="busy || !status.paired_devices" @click="renew(true)">撤销所有设备</button>
          <button class="btn btn-primary" type="button" :disabled="busy || cloudSlotsExhausted" @click="renew()">
            <RefreshCw aria-hidden="true" />生成新配对码
          </button>
        </template>
        <button v-else class="btn btn-primary" type="submit" :disabled="busy || !status || cloudSlotsExhausted">
          {{ mode === 'lan' ? '开启局域网伴读' : mode === 'cloud' ? (cloudSlotsExhausted ? '槽位已满，暂不可配对' : '开启云端伴读') : '开启自定义网关' }}
        </button>
      </div>
    </form>
  </DialogFrame>
</template>
