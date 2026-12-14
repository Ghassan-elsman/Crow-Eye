/**
 * D152-FLICKER for the SRUM dashboard: the loading screens do not blink, and
 * a failed or silent bridge ends in an error with Retry - never a loading
 * screen for good.
 *
 * The dashboards have no test runner of their own; react-timeline's runs
 * these (vitest globals, no DOM):
 *   node ../../timeline/react-timeline/node_modules/vitest/vitest.mjs run \
 *        --root . --globals --environment node
 */
import { createLoadingGate, createPending, createRetry } from './loadingGate.js'

function fakeChannel({ running = () => true, handshake = true } = {}) {
  const listeners = []
  const sent = []
  const bridge = {
    callAsync: (method, id, args) => sent.push({ method, id, args }),
    asyncResult: { connect: (fn) => listeners.push(fn) },
    asyncRunning: (id, cb) => { const r = running(id); if (r !== undefined) cb(r) },
    answer: (id, payload) => listeners.forEach((fn) => fn(id, payload)),
    sent,
  }
  globalThis.window = {
    qt: { webChannelTransport: {} },
    QWebChannel: function QWebChannel(transport, ready) {
      if (handshake) ready({ objects: { bridge } })
    },
  }
  return bridge
}

async function freshBridgeModule() {
  vi.resetModules()
  return import('./bridge.js')
}

async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve()
}

describe('the overlay gate', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('a cached answer (under 250 ms) shows nothing; a slow one shows at least 400 ms', () => {
    const seen = []
    const g = createLoadingGate((v) => seen.push(v))
    g.update(true); vi.advanceTimersByTime(120); g.update(false)
    vi.advanceTimersByTime(1000)
    expect(seen).toEqual([])
    g.update(true); vi.advanceTimersByTime(250)
    expect(seen).toEqual([true])
    g.update(false); vi.advanceTimersByTime(399)
    expect(g.visible).toBe(true)
    vi.advanceTimersByTime(1)
    expect(seen).toEqual([true, false])
  })
})

describe('Retry runs again what failed', () => {
  function setup() {
    const log = []
    const r = createRetry({
      onError: (m) => log.push(['error', m]),
      reloadMain: () => log.push(['main']),
      hold: () => log.push(['hold']),
    })
    return { r, log }
  }

  it('a failed side panel is called again, and the main loads are left alone', () => {
    const { r, log } = setup()
    const hour = vi.fn()
    r.fail("This view didn't load.", () => hour(14, 2))
    r.retry()
    expect(hour).toHaveBeenCalledWith(14, 2)
    expect(log.filter(([k]) => k === 'main')).toEqual([])
  })

  it('a failed main load reloads the main data', () => {
    const { r, log } = setup()
    r.fail("This view didn't load.")
    r.retry()
    expect(log.filter(([k]) => k === 'main')).toHaveLength(1)
  })

  it('both failed: both run again; each once', () => {
    const { r, log } = setup()
    const detail = vi.fn()
    r.fail('x', detail)
    r.fail('x')
    r.retry()
    r.retry()                                // nothing recorded since: main only
    expect(detail).toHaveBeenCalledTimes(1)
    expect(log.filter(([k]) => k === 'main')).toHaveLength(2)
  })

  it('holds the overlay before it clears the error, then starts the work', () => {
    const { r, log } = setup()
    const rerun = () => log.push(['rerun'])
    r.fail('x', rerun)
    log.length = 0
    r.retry()
    expect(log).toEqual([['hold'], ['error', ''], ['rerun']])
  })

  it("fail('') forgets what had failed", () => {
    const { r } = setup()
    const detail = vi.fn()
    r.fail('x', detail)
    r.fail('')
    r.retry()
    expect(detail).not.toHaveBeenCalled()
  })
})

describe('the overlay does not blink on Retry', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('stays up from the error, through the Retry, to the end of the work it started', () => {
    // As LoadingOverlay draws it: visible = gate || error.
    let error = ''
    let gateOn = false
    const frames = []
    const draw = () => frames.push(gateOn || !!error)
    const gate = createLoadingGate((v) => { gateOn = v; draw() })
    const r = createRetry({
      onError: (m) => { error = m; draw() },
      reloadMain: () => {},
      hold: gate.hold,
    })
    gate.update(true); vi.advanceTimersByTime(600)
    r.fail("This view didn't load.")         // the call failed...
    gate.update(false); vi.advanceTimersByTime(2000)   // ...and nothing is busy
    expect(gateOn).toBe(false)
    frames.length = 0
    r.retry()                                // error cleared, work not yet busy
    vi.advanceTimersByTime(16)               // a render later the effects begin it
    gate.update(true)
    vi.advanceTimersByTime(3000)
    gate.update(false)
    vi.advanceTimersByTime(1000)
    // up the whole way through, down once at the very end
    expect(frames.indexOf(false)).toBe(frames.length - 1)
    expect(frames.filter((v) => v === false)).toHaveLength(1)
  })

  it('a retried side call that is not counted as busy still gets the minimum, then goes', () => {
    let on = false
    const gate = createLoadingGate((v) => { on = v })
    gate.hold()
    expect(on).toBe(true)
    vi.advanceTimersByTime(399)
    expect(on).toBe(true)
    vi.advanceTimersByTime(1)
    expect(on).toBe(false)
  })
})

describe('one pending count for the strip, the overview and the day', () => {
  it('stays busy across the hand-over from the strip to the default day', () => {
    const counts = []
    const p = createPending((n) => counts.push(n))
    const endHeat = p.begin('heatmaps')
    const endOverview = p.begin('overview')
    p.begin('day')                         // the default day's placeholder
    endHeat(); endOverview()               // strip and overview answered
    expect(p.count).toBe(1)                // the day still holds it
    const endDay = p.begin('day')          // the day's own fetch replaces it
    endDay()
    expect(p.count).toBe(0)
    expect(counts.includes(0)).toBe(true)
    expect(counts.indexOf(0)).toBe(counts.length - 1)   // 0 only at the very end
  })
})

describe('bridge.js', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    delete globalThis.window
  })

  it('__asyncError rejects in plain words instead of returning null', async () => {
    const b = fakeChannel()
    const { call, BridgeError, NOT_LOADED } = await freshBridgeModule()
    const p = call('getSrumHeatmaps', '{}')
    const out = p.catch((e) => e)
    await flush()
    b.answer(b.sent[0].id, JSON.stringify({ __asyncError: 'OperationalError: locked' }))
    const err = await out
    expect(err).toBeInstanceOf(BridgeError)
    expect(err.message).toBe(NOT_LOADED)
    expect(err.message).not.toMatch(/OperationalError/)
  })

  it('a slow query Crow-Eye is still running is waited for (5 minutes)', async () => {
    const b = fakeChannel({ running: () => true })
    const { call, CALL_CHECK_MS } = await freshBridgeModule()
    const p = call('getSrumHeatmaps', '{}')
    let done = false
    p.then(() => { done = true }, () => { done = true })
    await vi.advanceTimersByTimeAsync(5 * CALL_CHECK_MS)
    expect(done).toBe(false)
    b.answer(b.sent[0].id, JSON.stringify({ combined: [] }))
    await expect(p).resolves.toEqual({ combined: [] })
  })

  it('a call Crow-Eye no longer runs fails after the first minute', async () => {
    fakeChannel({ running: () => false })
    const { call, CALL_CHECK_MS, NOT_ANSWERING } = await freshBridgeModule()
    const out = call('getSrumOverview', '{}').catch((e) => e)
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS)
    expect((await out).message).toBe(NOT_ANSWERING)
  })

  it('Crow-Eye too busy to answer the check: keeps waiting, and the late result lands', async () => {
    const b = fakeChannel({ running: () => undefined })   // the check is never answered
    const { call, CALL_CHECK_MS, PROBE_MS } = await freshBridgeModule()
    const p = call('getSrumDayDetail', '{}')
    let done = false
    p.then(() => { done = true }, () => { done = true })
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS + 2 * PROBE_MS)   // one check timed out
    expect(done).toBe(false)
    b.answer(b.sent[0].id, JSON.stringify({ day: 'late' }))
    await expect(p).resolves.toEqual({ day: 'late' })
  })

  it('three unanswered checks in a row fail the call', async () => {
    fakeChannel({ running: () => undefined })
    const { call, CALL_CHECK_MS, PROBE_MS, PROBE_MISSES, NOT_ANSWERING } = await freshBridgeModule()
    const out = call('getSrumDayDetail', '{}').catch((e) => e)
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS + PROBE_MISSES * PROBE_MS + (PROBE_MISSES - 1) * PROBE_MS)
    expect((await out).message).toBe(NOT_ANSWERING)
  })

  it('a handshake that never completes fails after 15 s; Retry waits on the same one', async () => {
    let finish = null
    const bridge = {   // a plain synchronous slot: the handshake is what is tested
      getSrumBounds: () => Promise.resolve(JSON.stringify({ hasData: true })),
    }
    let built = 0
    globalThis.window = {
      qt: { webChannelTransport: {} },
      QWebChannel: function QWebChannel(transport, ready) { built++; finish = () => ready({ objects: { bridge } }) },
    }
    const { call, HANDSHAKE_MS, NO_CHANNEL } = await freshBridgeModule()
    const first = call('getSrumBounds').catch((e) => e)
    await vi.advanceTimersByTimeAsync(HANDSHAKE_MS)
    expect((await first).message).toBe(NO_CHANNEL)
    const retry = call('getSrumBounds')    // Retry
    finish()                               // the channel finally answers
    await expect(retry).resolves.toEqual({ hasData: true })
    expect(built).toBe(1)                  // no second channel on one transport
  })

  it('latest(): a superseded call never settles, the newest does', async () => {
    const b = fakeChannel()
    const { latest } = await freshBridgeModule()
    const old = latest('getSrumDayDetail', '{"day":"a"}')
    let oldSettled = false
    old.then(() => { oldSettled = true }, () => { oldSettled = true })
    await flush()
    const now = latest('getSrumDayDetail', '{"day":"b"}')
    await flush()
    b.answer(b.sent[1].id, '{"day":"b"}')
    b.answer(b.sent[0].id, '{"day":"a"}')
    await expect(now).resolves.toEqual({ day: 'b' })
    await flush()
    expect(oldSettled).toBe(false)
  })
})
