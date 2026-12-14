/**
 * Loading screens that do not blink.
 *
 * A loading screen used to follow its request exactly: on at the call, off at
 * the answer. A cached answer comes back in a few milliseconds, so the screen
 * was up for one or two frames - a flash - and a view that loads in two steps
 * (the strip, then the day under it) switched it off and on again in between.
 * On a slow GPU path (QtWebEngine's Chromium under ANGLE, a VM, RDP) every one of those
 * flashes is a visible flicker.
 *
 * The gate decides when the screen shows, from whether anything is busy:
 *   - it shows only after SHOW_DELAY_MS of continuous busy, so a quick answer
 *     never shows it at all;
 *   - once shown it stays at least MIN_VISIBLE_MS, so it never flashes;
 *   - it goes only after busy has stayed false for SETTLE_MS (about one frame),
 *     so a hand-over from one request to the next keeps it up.
 *
 * No React and no imports: the same file is in react-timeline (src/utils) and
 * in every dashboard (visualizations/react-*\/src), and the tests check the
 * copies are identical.
 */

export const SHOW_DELAY_MS = 250
export const MIN_VISIBLE_MS = 400
export const SETTLE_MS = 34          // one frame, two at 60 Hz

/**
 * createLoadingGate(onChange, opts) -> { update(busy), hold(), visible, dispose() }
 *
 * `onChange(visible)` is called each time the screen should appear or go.
 * `opts.initiallyVisible` starts it shown (a view's first load, whose screen
 * is up from the first paint); the minimum time counts from then.
 */
export function createLoadingGate(onChange, opts = {}) {
  const showDelay = opts.showDelay ?? SHOW_DELAY_MS
  const minVisible = opts.minVisible ?? MIN_VISIBLE_MS
  const settle = opts.settle ?? SETTLE_MS
  const now = opts.now || (() => Date.now())

  let busy = false
  let visible = !!opts.initiallyVisible
  let shownAt = visible ? now() : 0
  let showTimer = null
  let hideTimer = null

  const set = (v) => {
    if (v === visible) return
    visible = v
    if (v) shownAt = now()
    onChange(v)
  }

  const armHide = () => {
    if (!visible || hideTimer) return
    const wait = Math.max(settle, minVisible - (now() - shownAt))
    hideTimer = setTimeout(() => {
      hideTimer = null
      if (!busy) set(false)
    }, wait)
  }

  return {
    get visible() { return visible },
    get busy() { return busy },
    update(next) {
      next = !!next
      if (next === busy) {
        // A first update(false) on a screen that starts shown still has to
        // take it down.
        if (!busy) armHide()
        return
      }
      busy = next
      if (busy) {
        clearTimeout(hideTimer); hideTimer = null
        if (!visible && !showTimer) {
          showTimer = setTimeout(() => {
            showTimer = null
            if (busy) set(true)
          }, showDelay)
        }
      } else {
        clearTimeout(showTimer); showTimer = null
        armHide()
      }
    },
    // Show it now, and count its minimum from now: a Retry clears the error
    // the overlay was showing, and the work it starts makes the view busy a
    // render later. Without this the overlay faded out with the error and the
    // gate brought it back 250 ms on - one blink per Retry.
    hold() {
      clearTimeout(showTimer); showTimer = null
      clearTimeout(hideTimer); hideTimer = null
      if (visible) shownAt = now()
      else set(true)
      if (!busy) armHide()
    },
    // Timers off. `busy` is forgotten so a later update(true) arms again
    // (React StrictMode runs an effect's cleanup and then the effect again).
    dispose() {
      clearTimeout(showTimer); clearTimeout(hideTimer)
      showTimer = hideTimer = null
      busy = false
    },
  }
}

/**
 * createPending(onChange) -> { begin(key), count, clear() }
 *
 * One count of what is in flight, in place of a loading flag per request.
 * `begin(key)` returns the matching `end()`; calling it twice is harmless.
 * A second begin with the same key replaces the first: a request that was
 * superseded (another day clicked, a filter typed) never settles - the
 * bridge's latest() leaves it pending on purpose - and must not hold the
 * screen up forever.
 */
export function createPending(onChange) {
  const live = new Map()
  let seq = 0
  const changed = () => { if (onChange) onChange(live.size) }
  return {
    begin(key) {
      const token = ++seq
      const k = key == null ? `#${token}` : key
      live.set(k, token)
      changed()
      return () => {
        if (live.get(k) !== token) return
        live.delete(k)
        changed()
      }
    },
    get count() { return live.size },
    clear() {
      if (!live.size) return
      live.clear()
      changed()
    },
  }
}

/**
 * createRetry({ onError, reloadMain, hold }) -> { fail(message, rerun), retry() }
 *
 * What Retry runs again. Retry used to reload the view's main data only, so
 * a failed side panel (a record's detail, a page of events, an hour) came
 * back empty after it.
 *
 *   fail(message)         a main load failed: Retry reloads the main data
 *   fail(message, rerun)  something else failed: Retry calls rerun()
 *   fail('')              clear the error and forget what had failed
 *
 * retry() holds the overlay up (`hold`, the gate's hold()), clears the error,
 * calls every rerun recorded since the last retry and reloads the main data if
 * a main load failed (or nothing else was recorded).
 */
export function createRetry({ onError, reloadMain, hold }) {
  let main = false
  let again = []
  return {
    fail(message, rerun) {
      if (!message) {
        main = false
        again = []
        onError('')
        return
      }
      if (typeof rerun === 'function') again.push(rerun)
      else main = true
      onError(String(message))
    },
    retry() {
      const reloadAll = main || !again.length
      const rerun = again
      main = false
      again = []
      if (hold) hold()
      onError('')
      rerun.forEach((fn) => fn())
      if (reloadAll && reloadMain) reloadMain()
    },
  }
}
