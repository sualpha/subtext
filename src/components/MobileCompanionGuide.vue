<script setup lang="ts">
import {
  ArrowLeftRight, BookOpen, Highlighter, Maximize2, PanelBottomOpen, Smartphone, X,
} from '@lucide/vue'
import { onBeforeUnmount, onMounted } from 'vue'

const emit = defineEmits<{
  close: []
  openReadingSettings: []
}>()

const tips = [
  {
    icon: ArrowLeftRight,
    title: '左右滑动切段，反滑回到原处',
    body: '滚动模式下左滑进入下一段/章、右滑回到上一段/章；滑走查看其他内容后再向反方向滑回，会自动精准回到刚才读到的位置。翻页模式下左右滑动直接翻页。',
  },
  {
    icon: PanelBottomOpen,
    title: '轻点屏幕底部或上拉唤出导航',
    body: '轻点阅读屏底部区域、单击底部短横条或上拉短横条，即可展开「书库 · 精读 · AI 研究」三个选择；轻点正文其余区域自动收起。',
  },
  {
    icon: Highlighter,
    title: '长按划词查字典与批注',
    body: '长按选中正文中的字词，屏幕底部会出现「查词 · 百科 · AI 语境 · 四色高亮 · 批注」操作条，可离线查中文词典并随时记录批注。',
  },
  {
    icon: Maximize2,
    title: '双击切换沉浸全屏',
    body: '双击正文左右留白、工具栏空白处，或点右上角全屏图标，隐藏顶部栏专注精读。',
  },
  {
    icon: Smartphone,
    title: '屏幕旋转锁定与离线续读',
    body: '可在「阅读设置」里切换方向锁定（iPhone 因系统限制请从右上角下滑控制中心开启方向锁定）。已打开的页面会自动离线缓存，断网也能继续读。',
  },
]

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div class="mobile-guide-backdrop" role="dialog" aria-modal="true" aria-labelledby="mobile-guide-title" @click.self="emit('close')">
    <div class="mobile-guide-sheet">
      <header class="mobile-guide-head">
        <div class="mobile-guide-title-wrap">
          <span class="mobile-guide-badge"><BookOpen aria-hidden="true" />手机伴读操作指引</span>
          <h2 id="mobile-guide-title">常用手势与精读技巧</h2>
        </div>
        <button class="btn btn-icon-sm btn-ghost" type="button" aria-label="关闭指引" @click="emit('close')">
          <X aria-hidden="true" />
        </button>
      </header>

      <ul class="mobile-guide-list">
        <li v-for="item in tips" :key="item.title" class="mobile-guide-item">
          <span class="mobile-guide-icon" aria-hidden="true">
            <component :is="item.icon" />
          </span>
          <div class="mobile-guide-copy">
            <strong>{{ item.title }}</strong>
            <p>{{ item.body }}</p>
          </div>
        </li>
      </ul>

      <footer class="mobile-guide-foot">
        <button class="btn btn-sm btn-ghost" type="button" @click="emit('openReadingSettings')">
          打开阅读设置
        </button>
        <button class="btn btn-sm btn-primary" type="button" @click="emit('close')">
          知道了，开始阅读
        </button>
      </footer>
    </div>
  </div>
</template>
