export type PageTurnDirection = 'prev' | 'next'

export interface WheelSample {
  dx: number
  dy: number
  now: number
  disabled?: boolean
}

export interface PagedWheelOptions {
  /** Accumulated delta (px) required to trigger one page turn. */
  triggerPx?: number
  /** Silence gap (ms) after which a wheel/inertia stream is treated as finished. */
  idleGapMs?: number
  /** Minimum cooldown (ms) after a turn before any new turn can unlock. */
  minCooldownMs?: number
  /** Minimum time (ms) after a turn before a sharp re-acceleration can unlock while tail is still decaying. */
  reaccelCooldownMs?: number
}

const DEFAULT_TRIGGER_PX = 55
const DEFAULT_IDLE_GAP_MS = 160
const DEFAULT_MIN_COOLDOWN_MS = 280
const DEFAULT_REACCEL_COOLDOWN_MS = 340
const REVERSE_UNLOCK_MIN_PX = 12
const DECAY_FLOOR_PX = 5
const DECAY_MIN_TICKS = 3
const REACCEL_MIN_PX = 20

/**
 * macOS trackpad inertia-aware wheel recognizer for paginated reading.
 *
 * A single trackpad flick produces a continuous stream of decaying momentum
 * wheel events for 500–1200ms after fingers lift. A naive fixed cooldown
 * (e.g. 300ms) lets the inertia tail trigger a second page turn.
 *
 * This recognizer locks for the lifetime of the active wheel stream (even while
 * the page is transiently loading) and only unlocks when:
 * 1. The wheel stream goes quiet for `idleGapMs` (after `minCooldownMs`), OR
 * 2. The user deliberately reverses direction with a clear delta after `minCooldownMs`, OR
 * 3. Inertia has clearly decayed to near-zero and then sharply surges again
 *    (a new deliberate finger flick before the 1px tail finishes).
 */
export class PagedWheelGesture {
  private readonly triggerPx: number
  private readonly idleGapMs: number
  private readonly minCooldownMs: number
  private readonly reaccelCooldownMs: number

  private accum = 0
  private locked = false
  private lockedDir: -1 | 0 | 1 = 0
  private lockedAxis: 'x' | 'y' | null = null
  private lockedAt = 0
  private lastEventAt = 0
  private lastAbsDelta = 0
  private minAbsAfterLock = Infinity
  private decayedTicks = 0

  constructor(options: PagedWheelOptions = {}) {
    this.triggerPx = options.triggerPx ?? DEFAULT_TRIGGER_PX
    this.idleGapMs = options.idleGapMs ?? DEFAULT_IDLE_GAP_MS
    this.minCooldownMs = options.minCooldownMs ?? DEFAULT_MIN_COOLDOWN_MS
    this.reaccelCooldownMs = options.reaccelCooldownMs ?? DEFAULT_REACCEL_COOLDOWN_MS
  }

  get isLocked(): boolean {
    return this.locked
  }

  /** Clear partial accumulation without releasing an active inertia lock. */
  clearAccumulation(): void {
    this.accum = 0
  }

  /** Full reset (e.g. switching books or unmounting). */
  reset(): void {
    this.accum = 0
    this.locked = false
    this.lockedDir = 0
    this.lockedAxis = null
    this.lockedAt = 0
    this.lastEventAt = 0
    this.lastAbsDelta = 0
    this.minAbsAfterLock = Infinity
    this.decayedTicks = 0
  }

  private unlock(): void {
    this.locked = false
    this.lockedDir = 0
    this.lockedAxis = null
    this.accum = 0
    this.lastAbsDelta = 0
    this.minAbsAfterLock = Infinity
    this.decayedTicks = 0
  }

  private pickAxisAndDelta(dx: number, dy: number): { axis: 'x' | 'y'; delta: number } {
    const absX = Math.abs(dx)
    const absY = Math.abs(dy)
    if (this.locked && this.lockedAxis) {
      if (this.lockedAxis === 'x') {
        if (absY >= 14 && absY > absX * 1.8) return { axis: 'y', delta: dy }
        return { axis: 'x', delta: dx }
      }
      if (absX >= 14 && absX > absY * 1.8) return { axis: 'x', delta: dx }
      return { axis: 'y', delta: dy }
    }
    return absX > absY * 1.15 ? { axis: 'x', delta: dx } : { axis: 'y', delta: dy }
  }

  onWheel(sample: WheelSample): PageTurnDirection | null {
    const { dx, dy, now, disabled = false } = sample
    const rawAbsMax = Math.max(Math.abs(dx), Math.abs(dy))
    if (rawAbsMax < 0.5) return null

    const gap = this.lastEventAt > 0 ? now - this.lastEventAt : Infinity
    this.lastEventAt = now

    if (gap >= this.idleGapMs) {
      this.accum = 0
      if (this.locked && now - this.lockedAt >= this.minCooldownMs) {
        this.unlock()
      }
    }

    const { axis, delta } = this.pickAxisAndDelta(dx, dy)
    const abs = Math.abs(delta)
    const dir = Math.sign(delta) as -1 | 0 | 1

    if (disabled) {
      if (this.locked) {
        this.recordLockedSample(abs)
      }
      return null
    }

    if (this.locked) {
      const elapsed = now - this.lockedAt
      if (elapsed < this.minCooldownMs) {
        this.recordLockedSample(abs)
        return null
      }

      // Case 1: Clear reversal in the opposite direction after cooldown.
      if (dir !== 0 && dir !== this.lockedDir && abs >= REVERSE_UNLOCK_MIN_PX) {
        this.unlock()
      } else if (
        // Case 2: Distinct new flick after inertia has clearly decayed to near-zero.
        elapsed >= this.reaccelCooldownMs &&
        this.minAbsAfterLock <= DECAY_FLOOR_PX &&
        this.decayedTicks >= DECAY_MIN_TICKS &&
        abs >= REACCEL_MIN_PX &&
        abs >= Math.max(this.lastAbsDelta * 2, this.minAbsAfterLock * 3)
      ) {
        this.unlock()
      } else {
        this.recordLockedSample(abs)
        return null
      }
    }

    if (dir === 0) return null
    if (this.accum !== 0 && Math.sign(this.accum) !== dir) {
      this.accum = 0
    }
    this.accum += delta

    if (Math.abs(this.accum) >= this.triggerPx) {
      const turnDir: PageTurnDirection = this.accum > 0 ? 'next' : 'prev'
      this.locked = true
      this.lockedDir = this.accum > 0 ? 1 : -1
      this.lockedAxis = axis
      this.lockedAt = now
      this.accum = 0
      this.lastAbsDelta = abs
      this.minAbsAfterLock = abs
      this.decayedTicks = 0
      return turnDir
    }

    return null
  }

  private recordLockedSample(abs: number): void {
    if (abs <= DECAY_FLOOR_PX) {
      this.decayedTicks += 1
    }
    if (abs < this.minAbsAfterLock) {
      this.minAbsAfterLock = abs
    }
    this.lastAbsDelta = abs
  }
}
