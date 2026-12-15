export type OrientationLockMode = 'unlocked' | 'portrait' | 'landscape'

export interface OrientationLockResult {
  ok: boolean
  mode: OrientationLockMode
  message: string
}

type LockableOrientation = ScreenOrientation & {
  lock?: (orientation: 'portrait' | 'landscape' | 'portrait-primary' | 'landscape-primary' | 'any') => Promise<void>
  unlock?: () => void
}

const STORAGE_KEY = 'subtext.mobile.orientationLock.v1'

export function isAppleTouchDevice(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  return /iPhone|iPad|iPod/i.test(ua)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
}

export function supportsOrientationLock(): boolean {
  if (typeof window === 'undefined' || typeof screen === 'undefined') return false
  // iPhone / iPad Safari 即使暴露 screen.orientation.lock 也会因系统策略拒绝锁定，不展示无效开关
  if (isAppleTouchDevice()) return false
  const orientation = screen.orientation as LockableOrientation | undefined
  return Boolean(orientation && typeof orientation.lock === 'function')
}

export function currentOrientationKind(): 'portrait' | 'landscape' {
  if (typeof window === 'undefined') return 'portrait'
  return window.innerWidth > window.innerHeight ? 'landscape' : 'portrait'
}

export function loadSavedOrientationLock(): OrientationLockMode {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw === 'portrait' || raw === 'landscape' || raw === 'unlocked') return raw
  } catch {
    // 浏览器禁用本地存储时按未锁定处理
  }
  return 'unlocked'
}

function saveOrientationLock(mode: OrientationLockMode) {
  try {
    localStorage.setItem(STORAGE_KEY, mode)
  } catch {
    // 忽略存储异常
  }
}

export async function applyOrientationLock(mode: OrientationLockMode): Promise<OrientationLockResult> {
  const orientation = (typeof screen !== 'undefined' ? screen.orientation : undefined) as LockableOrientation | undefined

  if (mode === 'unlocked') {
    saveOrientationLock('unlocked')
    try {
      orientation?.unlock?.()
    } catch {
      // 某些浏览器未锁定状态下调用 unlock 可能抛错，忽略即可
    }
    return { ok: true, mode: 'unlocked', message: '已恢复跟随系统自动旋转。' }
  }

  if (!orientation || typeof orientation.lock !== 'function') {
    saveOrientationLock('unlocked')
    return {
      ok: false,
      mode: 'unlocked',
      message: isAppleTouchDevice()
        ? 'iPhone / Safari 系统不支持网页直接锁定旋转，请从屏幕右上角下滑打开「控制中心」，开启系统「竖排方向锁定」。'
        : '当前浏览器不支持网页锁定屏幕方向，请在系统快捷面板中开启方向锁定。',
    }
  }

  try {
    await orientation.lock(mode)
    saveOrientationLock(mode)
    return {
      ok: true,
      mode,
      message: mode === 'portrait' ? '已锁定竖屏阅读。' : '已锁定横屏阅读。',
    }
  } catch {
    // 某些安卓浏览器仅在全屏模式下允许 orientation.lock，尝试一次后再回退提示
    if (document.fullscreenElement === null && document.documentElement.requestFullscreen) {
      try {
        await document.documentElement.requestFullscreen()
        await orientation.lock(mode)
        saveOrientationLock(mode)
        return {
          ok: true,
          mode,
          message: mode === 'portrait' ? '已进入全屏并锁定竖屏阅读。' : '已进入全屏并锁定横屏阅读。',
        }
      } catch {
        // 继续回退提示
      }
    }
    saveOrientationLock('unlocked')
    return {
      ok: false,
      mode: 'unlocked',
      message: isAppleTouchDevice()
        ? 'iPhone / Safari 限制网页接管旋转锁定，请从屏幕右上角下滑打开「控制中心」，点按「竖排方向锁定」。'
        : '当前浏览器环境暂不支持直接锁定旋转（安卓添加到主屏幕或全屏下支持），也可在系统快捷开关中锁定方向。',
    }
  }
}
