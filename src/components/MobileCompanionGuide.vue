<script setup lang="ts">
import {
  ArrowLeftRight, BookOpen, Highlighter, Maximize2, PanelBottomOpen, Smartphone, X,
} from '@lucide/vue'
import { onBeforeUnmount, onMounted } from 'vue'
import { supportsOrientationLock } from '../utils/orientationLock'

const emit = defineEmits<{
  close: []
  openReadingSettings: []
}>()

const tips = [
  {
    icon: ArrowLeftRight,
    title: '左滑下一段，右滑回到原处',
    body: '滚动模式下手指从右往左滑（←）进入下一段，从左往右滑（→）回到上次读到的位置或上一段；翻页模式下方向一致，直接左右翻页。',
  },
  {
    icon: PanelBottomOpen,
    title: '轻点屏幕显隐上下工具栏',
    body: '阅读时轻点屏幕一下，顶部工具栏与底部「书库 · 精读 · AI 研究」同步浮现；再次轻点、上下滑动或几秒未操作会自动隐藏，画面零跳动。',
  },
  {
    icon: Highlighter,
    title: '长按划词查字典、复制与批注',
    body: '长按正文中的字词直接触发专属蓝底选中（彻底告别系统黑条），可顺手拖动或微调起止蓝色水滴手柄；松手后底部浮现操作栏，上排「复制 · 查词 · 百科 · AI 语境 · 批注」，下排支持直线、波浪线与五色高亮。',
  },
  {
    icon: Maximize2,
    title: '双击切换沉浸全屏',
    body: '双击正文左右留白、工具栏空白处，或点右上角全屏图标，隐藏顶部栏专注精读。',
  },
  {
    icon: Smartphone,
    title: supportsOrientationLock() ? '屏幕旋转锁定与离线续读' : '方向锁定与离线续读',
    body: supportsOrientationLock()
      ? '可在「阅读设置」里切换方向锁定。已打开的页面会自动离线缓存，断网也能继续读。'
      : '如需锁定竖屏，请从屏幕右上角下滑打开系统「控制中心」开启竖排方向锁定。已打开的页面会自动离线缓存，断网也能继续读。',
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
