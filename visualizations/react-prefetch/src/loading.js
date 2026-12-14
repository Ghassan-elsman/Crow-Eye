/**
 * The loading screens' React side, the same file in every dashboard.
 *
 * A dashboard used to drive its re-load overlay from three flags, each
 * cleared in its own .finally(): the strip and the overview answered, the
 * overlay went off, the default day's fetch started in a later effect, and it
 * came back on. Cached answers made each of those a one- or two-frame flash.
 *
 *   usePending()        one count of what is in flight (createPending)
 *   useLoadingGate()    when the overlay shows (createLoadingGate)
 *   useLoadingScreens() the first-load screen held until the first load,
 *                       default day included, is done - then the overlay
 *                       covers re-loads only
 *   useLoadError()      the error the overlay shows, and a Retry that runs
 *                       again what failed (createRetry)
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { createLoadingGate, createPending, createRetry } from './loadingGate.js'

function useGate(busy, opts) {
  const [visible, setVisible] = useState(() => !!(opts && opts.initiallyVisible))
  const gate = useRef(null)
  if (!gate.current) gate.current = createLoadingGate(setVisible, opts)
  useEffect(() => { gate.current.update(busy) }, [busy])
  useEffect(() => {
    const g = gate.current
    return () => g.dispose()
  }, [])
  return [visible, gate.current.hold]
}

export function useLoadingGate(busy, opts) {
  return useGate(busy, opts)[0]
}

/** [busy, begin]: begin(key) returns end(); see createPending. */
export function usePending() {
  const [count, setCount] = useState(0)
  const pending = useRef(null)
  if (!pending.current) pending.current = createPending(setCount)
  return [count > 0, pending.current.begin]
}

/**
 * { booting, overlay, hold } for a dashboard whose first payload is `ready`.
 *
 * `booting` stays true - the branded first-load screen - until that payload
 * is in AND nothing else is in flight (the default day loads under the same
 * screen), so the first load is one screen, not a screen and then an overlay.
 * After that `overlay` is the gated re-load overlay; `hold()` puts it up at
 * once (a Retry, see useLoadError).
 */
export function useLoadingScreens(busy, ready) {
  const [overlay, hold] = useGate(busy)
  const [booted, setBooted] = useState(false)
  useEffect(() => {
    if (!booted && ready && !busy && !overlay) setBooted(true)
  }, [booted, ready, busy, overlay])
  return { booting: !booted, overlay: booted && overlay, hold }
}

/**
 * [loadErr, setLoadErr, retry, reloadKey]
 *
 * setLoadErr(message) records a failed main load (Retry bumps reloadKey, which
 * the main effects depend on); setLoadErr(message, rerun) a failed side call
 * (Retry calls rerun); setLoadErr('') clears. retry() holds the overlay up
 * across the hand-over from the error to the work it starts.
 */
export function useLoadError(hold) {
  const [loadErr, setError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)
  const r = useRef(null)
  if (!r.current) {
    r.current = createRetry({
      onError: setError,
      reloadMain: () => setReloadKey((k) => k + 1),
      hold,
    })
  }
  const setLoadErr = useCallback((message, rerun) => r.current.fail(message, rerun), [])
  const retry = useCallback(() => r.current.retry(), [])
  return [loadErr, setLoadErr, retry, reloadKey]
}
