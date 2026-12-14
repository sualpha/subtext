import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { setImmediate as flush } from 'node:timers/promises'
import { createServer } from 'vite'
import { effectScope, ref } from 'vue'

// Exercise the production Vue composables and typed command wrappers without a
// desktop session, network requests, or access to the user's library.
const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, watch: null, hmr: false },
  optimizeDeps: { noDiscovery: true },
  plugins: [{
    name: 'fixture-transport',
    enforce: 'pre',
    load(id) {
      if (id.endsWith('/src/utils/transport.ts')) return `
        export const handlers = new Map()
        export const isTauriDesktop = () => true
        export const invoke = async (command, args) => handlers.get(command)(args)
      `
    },
  }],
})
after(() => server.close())
const { handlers } = await server.ssrLoadModule('/src/utils/transport.ts')
const { useBookSync } = await server.ssrLoadModule('/src/composables/useBookSync.ts')
const { useWikiCompile } = await server.ssrLoadModule('/src/composables/useWikiCompile.ts')
const {
  buildTurnCitationIndex,
  displayLabelForEvidence,
  formatCleanTurnText,
  parseInlineCitationSegments,
  stripInlineCitations,
} = await server.ssrLoadModule('/src/utils/inlineCitations.ts')
const { PagedWheelGesture } = await server.ssrLoadModule('/src/utils/wheelPaging.ts')

function workspace(t) {
  const scope = effectScope()
  t.after(() => {
    scope.stop()
    handlers.clear()
  })
  return scope
}

test('书源追更忽略前一任务迟到的失败，停止只发给当前任务', async t => {
  const scope = workspace(t)
  const previous = Promise.withResolvers()
  const cancelled = []
  const queries = []
  handlers.set('book_sync_status', ({ jobId }) => {
    queries.push(jobId)
    return jobId === 1 ? previous.promise : { state: 'running', progress: { downloaded: 3 } }
  })
  handlers.set('cancel_book_sync', ({ jobId }) => cancelled.push(jobId))
  const sync = scope.run(() => useBookSync(assert.fail, assert.fail))
  sync.handleBookSyncStarted(1)
  sync.handleBookSyncStarted(2)
  sync.handleBookSyncStarted(2)
  await flush()
  previous.reject(new Error('上个任务已结束'))
  await flush()
  assert.equal(sync.bgSync.value.progress.downloaded, 3)
  await sync.pauseBackgroundSync()
  await sync.pauseBackgroundSync()
  assert.deepEqual(cancelled, [2])
  assert.deepEqual(queries, [1, 2])
})

test('退出工作区后不处理晚到的下载完成事件', async t => {
  const scope = workspace(t)
  const response = Promise.withResolvers()
  handlers.set('active_book_sync', () => ({ state: 'running', job_id: 8 }))
  handlers.set('book_sync_status', () => response.promise)
  const events = []
  const sync = scope.run(() => useBookSync(doc => events.push(doc), message => events.push(message)))
  await sync.restoreBookSync()
  scope.stop()
  response.resolve({ state: 'finished', result: { document: {}, subscription: {} } })
  await flush()
  assert.deepEqual(events, [])
})

test('Wiki 确认后才启动，切书后取消和最终结果仍归原快照', async t => {
  const scope = workspace(t)
  const book = ref({ document_id: 'a', title: '甲' })
  const status = Promise.withResolvers()
  const starts = []
  const cancels = []
  let revisions = 0
  handlers.set('active_llm_wiki_compile', () => null)
  handlers.set('preview_llm_wiki_compile', () => ({ preview_id: 'preview', chapter_indices: [2, 4] }))
  handlers.set('start_llm_wiki_compile', args => { starts.push(args); return 7 })
  handlers.set('llm_wiki_compile_status', () => status.promise)
  handlers.set('cancel_llm_wiki_compile', ({ jobId }) => cancels.push(jobId))
  const wiki = scope.run(() => useWikiCompile(book, () => { revisions++ }))
  await wiki.startCurrentWikiCompile()
  assert.equal(starts.length, 0)
  await wiki.confirmWikiCompile()
  assert.deepEqual(starts, [{
    documentId: 'a', chapterIndices: [2, 4], previewId: 'preview',
    authorized: true, focusAspect: 'auto', resumeTaskId: null,
  }])
  book.value = { document_id: 'b', title: '乙' }
  await wiki.stopWorkspaceWikiCompile()
  await wiki.stopWorkspaceWikiCompile()
  assert.deepEqual(cancels, [7])
  assert.equal(wiki.wikiCompile.value.cancelling, true)
  status.resolve({ state: 'cancelled' })
  await flush()
  assert.equal(wiki.wikiCompile.value, undefined)
  assert.deepEqual(wiki.wikiCompileOutcome.value, { documentId: 'a', status: { state: 'cancelled' } })
  assert.equal(revisions, 1)
})

test('启动时获取的旧任务不会在新任务结束后恢复', async t => {
  const scope = workspace(t)
  const restore = Promise.withResolvers()
  const queries = []
  const messages = []
  handlers.set('active_book_sync', () => restore.promise)
  handlers.set('book_sync_status', ({ jobId }) => {
    queries.push(jobId)
    return { state: 'finished', result: { partial: true, subscription: {
      title: '甲', downloaded_chapters: 2, remote_chapters: 4,
    } } }
  })
  const sync = scope.run(() => useBookSync(assert.fail, message => messages.push(message)))
  const restoring = sync.restoreBookSync()
  sync.handleBookSyncStarted(2)
  await flush()
  restore.resolve({ state: 'running', job_id: 1 })
  await restoring
  assert.deepEqual(queries, [2])
  assert.equal(messages.length, 1)
  assert.match(messages[0], /已保存 2\/4 章/)
  assert.equal(sync.bgSync.value, null)
})

test('行内引文合并连续编码、按阅读顺序重新编号并清理多余空格', () => {
  const turn = {
    turn_id: 't1',
    session_id: 's1',
    document_id: 'doc1',
    snapshot_hash: 'h1',
    question: '测试',
    summary: '目标 [E274] [E276]、[E274] 。\n另见 [W12]。',
    limitations: '',
    points: [
      { evidence_id: 'E104', quote: '未在行内出现的摘录', chapter: '终章', claim_type: 'fact', start_offset: 30, end_offset: 40, quote_hash: 'q3', interpretation: '' },
      { evidence_id: 'E274', quote: '第一处原文', chapter: '第六卷', claim_type: 'fact', start_offset: 0, end_offset: 10, quote_hash: 'q1', interpretation: '' },
      { evidence_id: 'E276', quote: '第二处原文', chapter: '第六卷', claim_type: 'inference', start_offset: 10, end_offset: 20, quote_hash: 'q2', interpretation: '' },
    ],
    web_sources: [
      { evidence_id: 'W12', title: '外部史料', domain: 'example.org', source_label: '百科', url: 'https://example.org', snippet: '摘录', claim_category: 'era_context' },
    ],
    deliverable: {
      sections: [
        { heading: '补证', content: '这里单独引用 [E276]，以及未解析 [E999]。', evidence_ids: ['E276', 'E104'] },
      ],
    },
  }

  const index = buildTurnCitationIndex(turn)
  assert.equal(displayLabelForEvidence(index, 'E274'), '1')
  assert.equal(displayLabelForEvidence(index, 'E276'), '2')
  assert.equal(displayLabelForEvidence(index, 'E104'), '3')
  assert.equal(displayLabelForEvidence(index, 'W12'), '外1')

  const sumSegs = parseInlineCitationSegments(turn, turn.summary, index)
  assert.deepEqual(
    sumSegs.map(s => (s.kind === 'text' ? s.text : { label: s.label, ids: s.items.map(i => i.id), isWebOnly: s.isWebOnly })),
    [
      '目标',
      { label: '引2', ids: ['E274', 'E276'], isWebOnly: false },
      '。\n另见',
      { label: '外1', ids: ['W12'], isWebOnly: true },
      '。',
    ],
  )

  const secSegs = parseInlineCitationSegments(turn, turn.deliverable.sections[0].content, index)
  assert.deepEqual(
    secSegs.map(s => (s.kind === 'text' ? s.text : { label: s.label, ids: s.items.map(i => i.id) })),
    [
      '这里单独引用',
      { label: '2', ids: ['E276'] },
      '，以及未解析 [E999]。',
    ],
  )

  assert.equal(
    stripInlineCitations('与公主追求完整自埃鲁因的目标 [E274] [E276]、[E278] 。\nTiamat [E294] is ready [W12].'),
    '与公主追求完整自埃鲁因的目标。\nTiamat is ready.',
  )
  assert.equal(
    formatCleanTurnText(turn),
    '目标。\n另见。\n\n补证\n这里单独引用，以及未解析。',
  )
})

test('macOS 触控板单次惯性滑动仅翻 1 页，跨段加载与斜向抖动不提前解锁', () => {
  const pager = new PagedWheelGesture()
  const turns = []
  let t = 1000

  // 模拟一次 macOS 双指左滑 + 900ms 持续惯性衰减尾流（含跨段 loading 窗口与轻微斜向抖动）
  const flickDeltas = [
    14, 24, 34, 42, 38, 34, 30, 26, 22, 19, 16, 14, 12, 10, 9, 8,
    7, 6, 5, 5, 4, 4, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1,
  ]
  for (let i = 0; i < flickDeltas.length; i += 1) {
    t += 20
    const loading = i >= 3 && i <= 14 // 模拟跨 6000 字分段加载持续 240ms
    const jitterY = i % 5 === 0 ? -3 : 1
    const dir = pager.onWheel({ dx: flickDeltas[i], dy: jitterY, now: t, disabled: loading })
    if (dir) turns.push({ dir, i, t })
  }
  assert.deepEqual(turns.map(x => x.dir), ['next'])

  // 停顿超过空闲阈值后再滑一次，应正常翻下一页
  t += 220
  const second = []
  for (const dx of [20, 42, 30, 18, 9, 4, 2]) {
    t += 16
    const dir = pager.onWheel({ dx, dy: 0, now: t })
    if (dir) second.push(dir)
  }
  assert.deepEqual(second, ['next'])
})

test('分页滚轮在惯性衰减尾段主动再滑或反向滑动可顺畅触发', () => {
  const pager = new PagedWheelGesture()
  let t = 2000
  const results = []

  // 第 1 次轻滑翻页
  for (const dx of [30, 35]) {
    t += 16
    const dir = pager.onWheel({ dx, dy: 0, now: t })
    if (dir) results.push(dir)
  }
  assert.deepEqual(results, ['next'])

  // 惯性衰减至极小值（持续 > 340ms）
  for (const dx of [24, 18, 12, 8, 5, 4, 3, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1]) {
    t += 20
    assert.equal(pager.onWheel({ dx, dy: 0, now: t }), null)
  }

  // 用户在 1px 尾流尚未完全结束时主动再次同向滑动（幅度骤增）
  t += 20
  assert.equal(pager.onWheel({ dx: 26, dy: 0, now: t }), null)
  t += 16
  assert.equal(pager.onWheel({ dx: 36, dy: 0, now: t }), 'next')

  // 冷却期后主动反向滑动应立即回翻
  t += 300
  assert.equal(pager.onWheel({ dx: -25, dy: 0, now: t }), null)
  t += 16
  assert.equal(pager.onWheel({ dx: -38, dy: 0, now: t }), 'prev')
})
