<script setup lang="ts">
import {
  Activity, AlertCircle, BookOpen, CheckCircle2, Clock, Compass, GitBranch,
  Layers, Loader2, Pause, Play, Search, Sparkles, Trash2, // 逐条删除任务记录的操作图标。
} from '@lucide/vue'
import { computed, ref, watch } from 'vue' // 切换页签时清除尚未提交的删除确认。
import { isTauriDesktop } from '../utils/transport'
import { agentTaskLabels, type AgentSuggestion, type AgentTask, type AgentTaskState } from '../agentTasks'
import type { BookSyncProgress } from '../bookSources'
import type { Book } from '../library'
import { splitBookTitle } from '../libraryShelf'
import DialogFrame from './DialogFrame.vue'

type TaskTab = 'active' | 'attention' | 'history'

const desktop = isTauriDesktop()
const props = defineProps<{
  tasks: AgentTask[]
  suggestions: AgentSuggestion[]
  books: Book[]
  error: string
  now: number
  hideLegacyCards?: boolean
  bgSync?: { progress: BookSyncProgress; cancelling: boolean } | null
}>()

const emit = defineEmits<{ // 将确认后的操作发送到工作区。
  close: []
  cancel: [task: AgentTask]
  resume: [task: AgentTask]
  view: [task: AgentTask]
  deleteTask: [task: AgentTask] // 删除任务中心的一条待处理或历史记录。
  suggestion: [suggestion: AgentSuggestion, action: 'accepted' | 'dismissed' | 'mute']
  openBgSync: []
  pauseBgSync: []
}>()

const icons = {
  research_turn: Sparkles,
  cross_work: Layers,
  knowledge_build: GitBranch,
  topic_map: Compass,
  wiki_compile: BookOpen,
  passage: Activity,
  chapter_guide: Sparkles,
  book_sync: Compass,
  semantic_index: Search,
}

const states: Record<AgentTaskState, string> = {
  running: '运行中',
  queued: '排队中',
  interrupted: '已中断',
  partial: '部分结果',
  paused: '已暂停',
  done: '已完成',
  cancelled: '已取消',
  failed: '失败',
}

const phases: Record<string, string> = {
  exploring: '检索原文',
  generating: '生成回答',
  reviewing: '独立复核',
  saving: '保存结果',
  scanning: '扫描关系',
  compiling: '编译章节',
  downloading: '下载章节',
  rlm: '并行逐章精读',
  chunking: '切分语境片段',
  embedding: '编码语义向量',
  writing_fts: '写入 FTS5 与索引',
}

const activeTasks = computed(() =>
  props.tasks.filter(task => task.state === 'running' || task.state === 'queued'),
)

const resumableTasks = computed(() =>
  props.tasks.filter(task => ['interrupted', 'partial', 'paused'].includes(task.state) && task.resumable),
)

const historyTasks = computed(() =>
  props.tasks.filter(task =>
    task.state !== 'running'
    && task.state !== 'queued'
    && !(['interrupted', 'partial', 'paused'].includes(task.state) && task.resumable),
  ).slice(0, 24),
)

const legacyActiveCount = computed(() => {
  if (props.hideLegacyCards) return 0
  return props.bgSync ? 1 : 0
})

const totalActiveCount = computed(() => activeTasks.value.length + legacyActiveCount.value)
const totalAttentionCount = computed(() => resumableTasks.value.length + props.suggestions.length)

const initialTab: TaskTab = totalActiveCount.value > 0
  ? 'active'
  : totalAttentionCount.value > 0
    ? 'attention'
    : historyTasks.value.length > 0
      ? 'history'
      : 'active'

const tab = ref<TaskTab>(initialTab)
const pendingDelete = ref<AgentTask>() // 保存用户选择的待删除任务。
watch(tab, () => { pendingDelete.value = undefined }) // 离开页签后放弃尚未确认的删除。

function confirmDelete() { // 确认当前选中的单条记录。
  const task = pendingDelete.value // 读取这次确认所对应的任务。
  if (!task) return // 没有选中记录时不发送删除请求。
  pendingDelete.value = undefined // 确认后关闭提示。
  emit('deleteTask', task) // 由工作区提交并同步列表。
} // 此处仅负责界面确认。

function labelFor(id: string | null): string | undefined {
  const found = props.books.find(book => book.document_id === id)
  return found ? splitBookTitle(found.title).main : undefined
}

function elapsedText(task: AgentTask): string {
  if (!task.started_at) return ''
  const seconds = Math.max(0, Math.floor((props.now - Date.parse(task.started_at)) / 1000))
  if (seconds < 60) return `${seconds} 秒`
  const mins = Math.floor(seconds / 60)
  const rem = seconds % 60
  return rem ? `${mins} 分 ${rem} 秒` : `${mins} 分钟`
}

function badgeClass(state: AgentTaskState): string {
  if (state === 'running') return 'badge-accent'
  if (state === 'queued') return 'badge-info'
  if (state === 'done') return 'badge-success'
  if (state === 'failed') return 'badge-danger'
  if (state === 'interrupted' || state === 'partial' || state === 'paused') return 'badge-warn'
  return 'badge-neutral'
}

function progressPercent(task: AgentTask): number {
  const total = task.progress?.total ?? 0
  if (!total) return 0
  return Math.min(100, Math.round(((task.progress?.done ?? 0) / total) * 100))
}
</script>

<template>
  <DialogFrame title="任务中心" :wide="true" @close="$emit('close')">
    <div class="tc-shell">
      <div class="tc-header-bar">
        <div class="segmented" role="tablist" aria-label="任务分组">
          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="tab === 'active'"
            @click="tab = 'active'"
          >
            <Loader2 v-if="totalActiveCount > 0" class="spin" aria-hidden="true" />
            <Activity v-else aria-hidden="true" />
            <span>进行中</span>
            <span v-if="totalActiveCount" class="tc-tab-count tabular">{{ totalActiveCount }}</span>
          </button>

          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="tab === 'attention'"
            @click="tab = 'attention'"
          >
            <AlertCircle aria-hidden="true" />
            <span>待处理</span>
            <span v-if="totalAttentionCount" class="tc-tab-count is-warn tabular">{{ totalAttentionCount }}</span>
          </button>

          <button
            type="button"
            class="segmented-btn"
            role="tab"
            :aria-selected="tab === 'history'"
            @click="tab = 'history'"
          >
            <Clock aria-hidden="true" />
            <span>历史记录</span>
            <span v-if="historyTasks.length" class="tc-tab-count tabular">{{ historyTasks.length }}</span>
          </button>
        </div>

        <span class="tc-summary-hint">
          后台下载、主题导图、Wiki 预编译与研究任务均在此统一跟踪
        </span>
      </div>

      <div v-if="error" class="callout callout-danger" role="alert">
        <div class="callout-body">{{ error }}</div>
      </div>

      <!-- 统一确认待处理任务及历史记录的单条删除。 -->
      <div v-if="pendingDelete" class="callout callout-info" role="status">
        <div class="callout-body">
          <strong>删除「{{ agentTaskLabels[pendingDelete.kind] }}」记录？</strong>
          <span v-if="pendingDelete.resumable">删除后无法从这条记录续跑。</span>
        </div>
        <div class="callout-actions">
          <button type="button" class="btn btn-sm btn-ghost" @click="pendingDelete = undefined">取消</button>
          <button type="button" class="btn btn-sm btn-danger" @click="confirmDelete">确认删除</button>
        </div>
      </div>

      <!-- Active Tab -->
      <section v-if="tab === 'active'" class="tc-list" aria-label="进行中的任务">
        <!-- Legacy fallback cards when routerReady is false -->
        <article v-if="bgSync && !hideLegacyCards" class="tc-item is-running">
          <div class="tc-item-main">
            <div class="tc-item-top">
              <span class="tc-kind"><Compass aria-hidden="true" />书源下载</span>
              <span class="badge badge-accent">运行中</span>
              <span class="tc-book-name">
                {{ bgSync.progress.title ? `《${bgSync.progress.title}》` : '后台下载中' }}
              </span>
            </div>
            <div class="tc-item-meta">
              <span>{{ bgSync.progress.chapter_title || '正在获取目录' }}</span>
              <span v-if="bgSync.progress.total" class="tabular">
                · {{ bgSync.progress.downloaded }} / {{ bgSync.progress.total }} 章
              </span>
            </div>
            <div v-if="bgSync.progress.total > 0" class="tc-progress-track">
              <div
                class="tc-progress-fill"
                :style="{ width: `${Math.min(100, Math.round((bgSync.progress.downloaded / bgSync.progress.total) * 100))}%` }"
              />
            </div>
          </div>
          <div class="tc-item-actions">
            <button type="button" class="btn btn-sm btn-ghost" @click="$emit('openBgSync')">
              查看
            </button>
            <button
              type="button"
              class="btn btn-sm btn-secondary"
              :disabled="bgSync.cancelling"
              @click="$emit('pauseBgSync')"
            >
              <Pause aria-hidden="true" />{{ bgSync.cancelling ? '保存中…' : '暂停' }}
            </button>
          </div>
        </article>

        <article
          v-for="task in activeTasks"
          :key="task.task_id"
          class="tc-item"
          :class="{ 'is-running': task.state === 'running' }"
        >
          <div class="tc-item-main">
            <div class="tc-item-top">
              <span class="tc-kind">
                <component :is="icons[task.kind]" aria-hidden="true" />
                {{ agentTaskLabels[task.kind] }}
              </span>
              <span class="badge" :class="badgeClass(task.state)">{{ states[task.state] }}</span>
              <span v-if="task.document_id" class="tc-book-name">
                {{ labelFor(task.document_id) ?? '原作品快照' }}
              </span>
              <span v-if="task.snapshot_hash" class="mono tc-hash" :title="task.snapshot_hash">
                {{ task.snapshot_hash.slice(0, 8) }}
              </span>
            </div>

            <div v-if="!task.document_id && task.snapshots" class="tc-multi-books">
              <span v-for="(hash, id) in task.snapshots" :key="id" class="badge badge-neutral">
                {{ labelFor(id) ?? '原作品快照' }} · {{ hash.slice(0, 6) }}
              </span>
            </div>

            <div class="tc-item-meta">
              <span v-if="task.progress?.phase && phases[task.progress.phase]">
                {{ phases[task.progress.phase] }}
              </span>
              <span v-if="task.exit_reason === 'watchdog_stall'" class="tc-warn-text">
                长时间无响应或无进展
              </span>
              <span v-if="task.state === 'running' && elapsedText(task)" class="tabular">
                已运行 {{ elapsedText(task) }}
              </span>
              <span v-if="task.progress?.total" class="tabular">
                进度 {{ task.progress.done ?? 0 }} / {{ task.progress.total }}
              </span>
              <span v-if="task.progress?.verified_quotes !== undefined" class="tabular">
                已核验 {{ task.progress.verified_quotes }} 条引文
              </span>
            </div>

            <div v-if="task.progress?.total" class="tc-progress-track">
              <div
                class="tc-progress-fill"
                :style="{ width: `${progressPercent(task)}%` }"
                role="progressbar"
                :aria-valuenow="task.progress.done ?? 0"
                :aria-valuemax="task.progress.total"
                :aria-label="agentTaskLabels[task.kind] + '进度'"
              />
            </div>
          </div>

          <div class="tc-item-actions">
            <button
              v-if="task.document_id || task.snapshots || task.kind === 'book_sync'"
              type="button"
              class="btn btn-sm btn-ghost"
              @click="$emit('view', task)"
            >
              查看
            </button>
            <button
              type="button"
              class="btn btn-sm btn-secondary"
              @click="$emit('cancel', task)"
            >
              {{ ['knowledge_build', 'book_sync', 'wiki_compile'].includes(task.kind) ? '暂停' : '取消' }}
            </button>
          </div>
        </article>

        <div v-if="totalActiveCount === 0" class="tc-empty">
          <CheckCircle2 aria-hidden="true" />
          <p>当前没有正在运行或排队的后台任务。</p>
        </div>
      </section>

      <!-- Attention Tab (Resumable + Pending Suggestions) -->
      <section v-else-if="tab === 'attention'" class="tc-list" aria-label="待处理任务与建议">
        <template v-if="resumableTasks.length">
          <h3 class="tc-group-heading">断点待续跑（{{ resumableTasks.length }}）</h3>
          <article v-for="task in resumableTasks" :key="task.task_id" class="tc-item">
            <div class="tc-item-main">
              <div class="tc-item-top">
                <span class="tc-kind">
                  <component :is="icons[task.kind]" aria-hidden="true" />
                  {{ agentTaskLabels[task.kind] }}
                </span>
                <span class="badge" :class="badgeClass(task.state)">{{ states[task.state] }}</span>
                <span v-if="task.document_id" class="tc-book-name">
                  {{ labelFor(task.document_id) ?? '原作品快照' }}
                </span>
                <span v-if="task.snapshot_hash" class="mono tc-hash" :title="task.snapshot_hash">
                  {{ task.snapshot_hash.slice(0, 8) }}
                </span>
              </div>

              <div v-if="!task.document_id && task.snapshots" class="tc-multi-books">
                <span v-for="(hash, id) in task.snapshots" :key="id" class="badge badge-neutral">
                  {{ labelFor(id) ?? '原作品快照' }} · {{ hash.slice(0, 6) }}
                </span>
              </div>

              <div class="tc-item-meta">
                <span v-if="task.exit_reason === 'watchdog_stall'" class="tc-warn-text">
                  长时间无响应或无进展
                </span>
                <span v-if="task.progress?.phase && phases[task.progress.phase]">
                  {{ phases[task.progress.phase] }}
                </span>
                <span v-if="task.progress?.total" class="tabular">
                  已完成 {{ task.progress.done ?? 0 }} / {{ task.progress.total }}
                </span>
                <span v-if="task.progress?.verified_quotes !== undefined" class="tabular">
                  已核验 {{ task.progress.verified_quotes }} 条引文
                </span>
              </div>
            </div>

            <div class="tc-item-actions">
              <button
                v-if="task.document_id || task.snapshots || task.kind === 'book_sync'"
                type="button"
                class="btn btn-sm btn-ghost"
                @click="$emit('view', task)"
              >
                查看
              </button>
              <button
                type="button"
                class="btn btn-sm btn-primary"
                v-if="desktop"
                @click="$emit('resume', task)"
              >
                <Play aria-hidden="true" />续跑
              </button>
              <!-- 断点任务可从待处理列表逐条删除。 -->
              <button v-if="desktop" type="button" class="btn btn-sm btn-ghost" @click="pendingDelete = task">
                <Trash2 aria-hidden="true" />删除
              </button>
            </div>
          </article>
        </template>

        <template v-if="suggestions.length">
          <h3 class="tc-group-heading">待确认建议（{{ suggestions.length }}）</h3>
          <article v-for="item in suggestions" :key="item.suggestion_id" class="tc-item">
            <div class="tc-item-main">
              <div class="tc-item-top">
                <span class="tc-kind">{{ item.title }}</span>
                <span v-if="item.document_id" class="badge badge-neutral">
                  {{ labelFor(item.document_id) ?? '原作品快照' }}
                </span>
              </div>
              <p class="tc-suggestion-detail">{{ item.detail }}</p>
            </div>
            <div class="tc-item-actions">
              <button
                class="btn btn-sm btn-primary"
                type="button"
                @click="$emit('suggestion', item, 'accepted')"
              >
                去确认
              </button>
              <button
                class="btn btn-sm btn-ghost"
                type="button"
                @click="$emit('suggestion', item, 'dismissed')"
              >
                删除
              </button>
              <button
                v-if="item.document_id"
                class="btn btn-sm btn-ghost"
                type="button"
                @click="$emit('suggestion', item, 'mute')"
              >
                本书不再提示
              </button>
            </div>
          </article>
        </template>

        <div v-if="totalAttentionCount === 0" class="tc-empty">
          <CheckCircle2 aria-hidden="true" />
          <p>暂无需要续跑或确认的任务。</p>
        </div>
      </section>

      <!-- History Tab -->
      <section v-else class="tc-list" aria-label="最近任务记录">
        <article v-for="task in historyTasks" :key="task.task_id" class="tc-item">
          <div class="tc-item-main">
            <div class="tc-item-top">
              <span class="tc-kind">
                <component :is="icons[task.kind]" aria-hidden="true" />
                {{ agentTaskLabels[task.kind] }}
              </span>
              <span class="badge" :class="badgeClass(task.state)">{{ states[task.state] }}</span>
              <span v-if="task.document_id" class="tc-book-name">
                {{ labelFor(task.document_id) ?? '原作品快照' }}
              </span>
              <span v-if="task.snapshot_hash" class="mono tc-hash" :title="task.snapshot_hash">
                {{ task.snapshot_hash.slice(0, 8) }}
              </span>
            </div>

            <div v-if="!task.document_id && task.snapshots" class="tc-multi-books">
              <span v-for="(hash, id) in task.snapshots" :key="id" class="badge badge-neutral">
                {{ labelFor(id) ?? '原作品快照' }} · {{ hash.slice(0, 6) }}
              </span>
            </div>

            <div class="tc-item-meta">
              <span v-if="task.exit_reason === 'watchdog_stall'" class="tc-warn-text">
                长时间无响应或无进展
              </span>
              <span v-if="task.progress?.total" class="tabular">
                {{ task.progress.done ?? 0 }} / {{ task.progress.total }}
              </span>
              <span v-if="task.progress?.verified_quotes !== undefined" class="tabular">
                已核验 {{ task.progress.verified_quotes }} 条引文
              </span>
            </div>
          </div>

          <div class="tc-item-actions">
            <button
              v-if="task.document_id || task.snapshots || task.kind === 'book_sync'"
              type="button"
              class="btn btn-sm btn-ghost"
              @click="$emit('view', task)"
            >
              查看
            </button>
            <!-- 历史任务共用相同的删除确认。 -->
            <button v-if="desktop" type="button" class="btn btn-sm btn-ghost" @click="pendingDelete = task">
              <Trash2 aria-hidden="true" />删除
            </button>
          </div>
        </article>

        <div v-if="!historyTasks.length" class="tc-empty">
          <Clock aria-hidden="true" />
          <p>还没有最近完成或取消的任务记录。</p>
        </div>
      </section>
    </div>
  </DialogFrame>
</template>

<style scoped>
.tc-shell {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 280px;
}
.tc-header-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.tc-summary-hint {
  font-size: 12px;
  color: var(--ink-muted);
}
.tc-tab-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: var(--radius-pill);
  font-size: 11px;
  font-weight: 600;
  background: var(--bg-surface);
  color: var(--ink-secondary);
}
.tc-tab-count.is-warn {
  background: var(--warn-bg);
  color: var(--warn-ink);
}
.tc-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tc-group-heading {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-muted);
  letter-spacing: 0.04em;
  margin: 6px 0 2px;
}
.tc-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  background: var(--bg-canvas);
  border: 1px solid var(--border);
  transition: border-color var(--transition);
}
.tc-item.is-running {
  border-color: var(--accent-border);
  background: var(--bg-surface);
}
.tc-item-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tc-item-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}
.tc-kind {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}
.tc-kind svg {
  width: 14px;
  height: 14px;
  color: var(--accent);
}
.tc-book-name {
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 240px;
}
.tc-hash {
  font-size: 11px;
  color: var(--ink-muted);
}
.tc-multi-books {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.tc-item-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--ink-muted);
}
.tc-warn-text {
  color: var(--warn-ink);
}
.tc-suggestion-detail {
  font-size: 12.5px;
  color: var(--ink-secondary);
  line-height: 1.55;
}
.tc-progress-track {
  height: 5px;
  border-radius: var(--radius-pill);
  background: var(--bg-subtle);
  overflow: hidden;
}
.tc-progress-fill {
  height: 100%;
  background: var(--accent);
  border-radius: var(--radius-pill);
  transition: width 240ms var(--ease);
}
.tc-item-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.tc-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 40px 16px;
  color: var(--ink-muted);
  font-size: 13px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-md);
}
.tc-empty svg {
  width: 24px;
  height: 24px;
  opacity: 0.65;
}
@media (max-width: 640px) {
  .tc-item {
    flex-direction: column;
    align-items: stretch;
  }
  .tc-item-actions {
    justify-content: flex-end;
  }
}
</style>
