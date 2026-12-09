<script setup lang="ts">
import { AlertTriangle, CheckCircle2, HardDriveDownload, HardDriveUpload, ShieldAlert } from '@lucide/vue'
import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import {
  confirmWorkspaceRestore, createWorkspaceBackup, discardWorkspaceRestore,
  inspectWorkspaceBackup, workspaceBackupStatus,
  type WorkspaceBackupInspection, type WorkspaceBackupResult, type WorkspaceBackupStatus,
} from '../backup'
import { errorMessage, formatBytes } from '../library'
import DialogFrame from './DialogFrame.vue'

const emit = defineEmits<{ close: []; restored: [] }>()

const status = ref<WorkspaceBackupStatus | null>(null)
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const created = ref<WorkspaceBackupResult | null>(null)
const inspection = shallowRef<WorkspaceBackupInspection | null>(null)
const restoredNotice = ref('')
let disposed = false

async function loadStatus() {
  loading.value = true
  error.value = ''
  try {
    status.value = await workspaceBackupStatus()
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

async function exportBackup() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  created.value = null
  restoredNotice.value = ''
  try {
    const result = await createWorkspaceBackup()
    if (result) created.value = result
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function chooseRestore() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  created.value = null
  restoredNotice.value = ''
  try {
    if (inspection.value) {
      await discardWorkspaceRestore(inspection.value.preview_id).catch(() => {})
      inspection.value = null
    }
    const preview = await inspectWorkspaceBackup()
    if (disposed) {
      if (preview) void discardWorkspaceRestore(preview.preview_id).catch(() => {})
      return
    }
    if (preview) inspection.value = preview
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function applyRestore() {
  const current = inspection.value
  if (!current || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await confirmWorkspaceRestore(current.preview_id)
    inspection.value = null
    restoredNotice.value = '研究空间已安全恢复。可在「AI 引擎」中按需配置本机凭据。'
    await loadStatus()
    emit('restored')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

function cancelInspection() {
  if (inspection.value) {
    void discardWorkspaceRestore(inspection.value.preview_id).catch(() => {})
    inspection.value = null
  }
}

onMounted(loadStatus)
onBeforeUnmount(() => {
  disposed = true
  if (inspection.value) void discardWorkspaceRestore(inspection.value.preview_id).catch(() => {})
})
</script>

<template>
  <DialogFrame title="本地研究空间备份与迁移" :busy wide @close="emit('close')">
    <p class="field-help">
      使用一致性 SQLite 快照与 SHA-256 校验清单打包全部原文快照、Unicode 坐标、研究会话、收藏解读、批注与书签，支持 macOS 与 Windows 跨平台迁移。
      备份不包含系统凭据或 API 密钥；可能包含私有明文，请妥善保管。
    </p>

    <div v-if="error" class="callout callout-danger" role="alert">
      <ShieldAlert aria-hidden="true" />
      <div class="callout-body">{{ error }}</div>
    </div>

    <div v-if="restoredNotice" class="callout callout-success" role="status">
      <CheckCircle2 aria-hidden="true" />
      <div class="callout-body">{{ restoredNotice }}</div>
    </div>

    <div v-if="created" class="callout callout-success" role="status">
      <CheckCircle2 aria-hidden="true" />
      <div class="callout-body">
        已导出一致性备份 <strong>{{ created.filename }}</strong>（{{ formatBytes(created.archive_bytes) }}）·
        包含 {{ created.manifest.counts.documents }} 部作品、{{ created.manifest.counts.studies }} 份收藏、{{ created.manifest.counts.sessions }} 个研究会话。
      </div>
    </div>

    <!-- Current workspace stats -->
    <template v-if="!inspection">
      <div v-if="loading" class="field-help">正在统计当前本地研究空间…</div>
      <dl v-else-if="status" class="meta-grid">
        <dt>当前书库大小</dt><dd class="tabular">{{ status.db_exists ? formatBytes(status.size_bytes) : '尚未初始化' }}</dd>
        <dt>原文快照</dt><dd class="tabular">{{ status.counts.documents }} 部作品</dd>
        <dt>研究会话与轮次</dt><dd class="tabular">{{ status.counts.sessions }} 个会话 · {{ status.counts.turns }} 轮研究</dd>
        <dt>收藏解读</dt><dd class="tabular">{{ status.counts.studies }} 份</dd>
        <dt>批注与书签</dt><dd class="tabular">{{ status.counts.annotations }} 条批注 · {{ status.counts.bookmarks }} 个书签</dd>
      </dl>

      <div style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px;">
        <button class="btn btn-primary btn-lg" type="button" :disabled="busy || !status?.db_exists" @click="exportBackup">
          <HardDriveDownload aria-hidden="true" />{{ busy ? '处理中…' : '导出完整备份 (.zip)' }}
        </button>
        <button class="btn btn-secondary btn-lg" type="button" :disabled="busy" @click="chooseRestore">
          <HardDriveUpload aria-hidden="true" />选择备份并校验恢复
        </button>
      </div>
    </template>

    <!-- Restore Inspection Preview -->
    <section v-else class="form-grid" aria-label="备份完整性检查与恢复预览">
      <div class="callout callout-info">
        <CheckCircle2 aria-hidden="true" />
        <div class="callout-body">
          <strong>SHA-256 与 SQLite 完整性校验已通过</strong> · 格式版本 v{{ inspection.format_version }} · 来源平台 {{ inspection.source_platform }}
        </div>
      </div>

      <dl class="meta-grid">
        <dt>备份文件</dt><dd class="mono">{{ inspection.filename }}</dd>
        <dt>备份时间（UTC）</dt><dd class="mono">{{ inspection.created_at }}</dd>
        <dt>备份内资产</dt>
        <dd class="tabular">
          {{ inspection.backup_counts.documents }} 部作品 · {{ inspection.backup_counts.sessions }} 个会话 ·
          {{ inspection.backup_counts.studies }} 份收藏 · {{ inspection.backup_counts.annotations }} 条批注 ·
          {{ inspection.backup_counts.bookmarks }} 个书签
        </dd>
        <dt>与当前书库对比</dt>
        <dd class="tabular">
          共同快照 {{ inspection.comparison.shared_documents }} 部 · 仅备份中 {{ inspection.comparison.only_in_backup }} 部 ·
          仅当前本机 {{ inspection.comparison.only_in_current }} 部
          <template v-if="inspection.comparison.hash_conflicts"> · 同 ID 哈希冲突 {{ inspection.comparison.hash_conflicts }} 部</template>
        </dd>
      </dl>

      <div class="callout callout-warn">
        <AlertTriangle aria-hidden="true" />
        <div class="callout-body">
          确认恢复后，将以该一致性快照替换当前本地研究空间（失败会自动回滚保留原数据）。
          备份不包含系统凭据。使用模型前请确认本机的引擎和凭据配置。
        </div>
      </div>

      <div class="dialog-actions">
        <button class="btn btn-ghost" type="button" :disabled="busy" @click="cancelInspection">取消</button>
        <button class="btn btn-primary" type="button" :disabled="busy" @click="applyRestore">
          {{ busy ? '正在校验并恢复…' : '确认替换并恢复研究空间' }}
        </button>
      </div>
    </section>
  </DialogFrame>
</template>
