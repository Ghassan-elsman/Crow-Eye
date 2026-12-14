/**
 * QWebChannel bridge to the Python MftUsnBridge. Same shape as the SRUM app's
 * bridge: wait for qt.webChannelTransport, resolve with channel.objects.bridge;
 * in a plain browser resolve with a mock so the UI runs standalone.
 */
let bridgePromise = null

function mockBridge() {
  // Standalone `npm run dev` only: the shapes the Python bridge returns.
  const pad = (n) => String(n).padStart(2, '0')
  const days = []
  const start = new Date('2026-01-01')
  for (let i = 0; i < 280; i++) { const d = new Date(start); d.setDate(d.getDate() + i); days.push(d.toISOString().slice(0, 10)) }
  const flags = ['FILE_CREATE', 'FILE_DELETE', 'RENAME_NEW_NAME', 'DATA_EXTEND', 'BASIC_INFO_CHANGE', 'CLOSE']
  const series = {}
  const combined = {}
  const mk = (key, scale, from) => {
    const buckets = days.map((d, i) => ({ key: d, value: i < from ? 0 : Math.round(scale * Math.abs(Math.sin(i / 5)) * Math.random()) }))
    buckets.forEach(b => { combined[b.key] = (combined[b.key] || 0) + b.value })
    series[key] = { buckets, max: Math.max(1, ...buckets.map(b => b.value)) }
  }
  mk('mft_created', 120, 0); mk('mft_modified', 220, 0)
  flags.forEach((f, i) => mk(f, 300 / (i + 1), 250))
  const rows = [{ key: 'mft_created', label: 'Files created (MFT)', group: 'mft', total: 1 },
    { key: 'mft_modified', label: 'Files modified (MFT)', group: 'mft', total: 1 }]
    .concat(flags.map(f => ({ key: f, label: f.replace(/_/g, ' '), group: 'usn', total: 1 })))
  const ev = (i) => ({ id: `C:${1000 + i}:2`, rec: 1000 + i, name: `file${i}.tmp`,
    path: `Users/Ann/AppData/Local/Temp/dir${i % 7}/file${i}.tmp`, pathFrom: i % 3 ? 'journal' : 'mft',
    t: `2026-10-07 ${pad(i % 24)}:${pad(i % 60)}:00`, hour: i % 24, flags: [flags[i % flags.length], 'CLOSE'],
    cats: [], size: 1234, inMft: i % 3 === 0 })
  const byHour = Object.fromEntries(flags.map((f, j) => [f, Array.from({ length: 24 }, (_, h) => Math.round(50 * Math.abs(Math.sin((h + j) / 3))))]))
  const json = (o) => Promise.resolve(JSON.stringify(o))
  return {
    getMftUsnBounds: () => json({ hasData: true, min: days[0], max: days[days.length - 1],
      usnMin: days[250], usnMax: days[days.length - 1], mftMin: days[0], mftMax: days[days.length - 1],
      volumes: ['C'], hasVolume: true, hasAds: true }),
    getMftUsnTimelines: () => json({ rows, series,
      combined: days.map(d => ({ key: d, value: combined[d] || 0 })),
      totals: { usnEvents: 5000, mftCreated: 900, mftModified: 1800 } }),
    getMftUsnOverview: () => json({
      totals: { files: 200314, directories: 51372, usnEvents: 283585, withEvents: 52006, created: 160515, deletedEvents: 34311 },
      anomalies: { timestompCandidates: { count: 0, subjects: [] }, usnGaps: { count: 0, subjects: [] },
        deletedButPresent: { count: 0, subjects: [] }, ads: { count: 0, subjects: [] } },
      byFlag: Object.fromEntries(flags.map((f, i) => [f, 1000 * (i + 1)])),
      topDirs: [{ dir: 'Windows/System32', n: 900 }], topExts: [{ ext: 'dll', n: 400 }] }),
    getMftUsnWindowDetail: () => json({ events: Array.from({ length: 60 }, (_, i) => ev(i)), total: 1200, page: 0, pageSize: 500,
      byHour, byFlag: Object.fromEntries(flags.map(f => [f, 100])), topDirs: [{ dir: 'Windows/Temp', n: 300 }],
      topExts: [{ ext: 'tmp', n: 300 }],
      mft: { created: { total: 3, files: [{ id: 'C:5:5', name: 'a.txt', path: 'Users/Ann/a.txt', t: '2026-10-07 10:00:00' }] },
        modified: { total: 0, files: [] } } }),
    getMftUsnDayEvents: (a) => json({ events: Array.from({ length: 40 }, (_, i) => ev(i)), total: 1200,
      page: JSON.parse(a || '{}').page || 0, pageSize: 500 }),
    getMftUsnDayFiles: (a) => json({ total: 450, page: JSON.parse(a || '{}').page || 0, pageSize: 200,
      files: [{ id: 'C:6:1', name: 'b.txt', path: 'Users/Ann/b.txt', t: '2026-10-07 11:00:00' }] }),
    getMftUsnDayRenames: (a) => json({ total: 2, page: JSON.parse(a || '{}').page || 0, pageSize: 200,
      rows: [{ id: 'C:1000:2', t: '2026-10-07 10:00:00', old: 'draft.docx', new: 'report.docx',
        oldDir: 'Users/Ann/Documents', newDir: 'Users/Ann/Documents', move: false }] }),
    getMftUsnAll: (a) => json({ kind: JSON.parse(a || '{}').kind || 'events', total: 60, pageSize: 500,
      rows: Array.from({ length: 20 }, (_, i) => ev(i)) }),
    getMftUsnFileDetail: () => json({ id: 'C:1000:2', rec: 1000, seq: 2, volume: 'C', filename: 'report.docx',
      path: 'Users/Ann/Documents/report.docx', pathFrom: 'mft', names: ['report.docx'], inMft: true,
      isDir: 0, deleted: 0, size: 284219, si: {}, fnTimes: {}, flags: [], eventsTotal: 1,
      events: [{ t: '2026-10-07 10:00:00', flags: ['FILE_CREATE', 'CLOSE'], reason: 'FILE_CREATE | CLOSE' }] }),
    _mock: true,
  }
}

// Plain words for the screen; the technical reason goes to the log (the
// dialog's page forwards console messages to Crow-Eye's log).
export const NOT_LOADED = "This view didn't load."
export const NOT_ANSWERING = "This view didn't load. Crow-Eye stopped answering."
export const NO_CHANNEL = "This view couldn't connect to Crow-Eye."

export class BridgeError extends Error {
  constructor(message, detail) {
    super(message)
    this.name = 'BridgeError'
    this.detail = detail || ''
  }
}

// The channel handshake runs once. Each caller waits on it for HANDSHAKE_MS
// at most, so a handshake that never completes ends in an error and Retry
// instead of a loading screen for good - and Retry waits on the same
// handshake again rather than building a second channel on one transport.
export const HANDSHAKE_MS = 15000
let bridgeReady = null

function connect() {
  if (!bridgePromise) {
    bridgePromise = new Promise((resolve) => {
      if (window.qt && window.qt.webChannelTransport && window.QWebChannel) {
        new window.QWebChannel(window.qt.webChannelTransport, (channel) => resolve(channel.objects.bridge))
      } else {
        console.warn('[mftusn] QWebChannel not available - using mock data')
        resolve(mockBridge())
      }
    })
    bridgePromise.then((b) => { bridgeReady = b })
  }
  return bridgePromise
}

export function getBridge() {
  if (bridgeReady) return Promise.resolve(bridgeReady)
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      console.error('[bridge] no answer to the channel handshake')
      reject(new BridgeError(NO_CHANNEL, 'handshake'))
    }, HANDSHAKE_MS)
    connect().then((b) => { clearTimeout(timer); resolve(b) })
  })
}

// Data getters run off Crow-Eye's GUI thread when the bridge offers callAsync
// (visualizations/async_bridge.py): the answer comes back on asyncResult, so
// the window and the loading overlay keep painting during a long query.
// Anything else (dialog openers), the mock, and an older bridge stay plain
// synchronous calls. Same block in every dashboard and react-timeline.
let asyncSeq = 0
const asyncPending = new Map()
let asyncHooked = null

// A call is never given up for being slow: a big case legitimately takes
// minutes (an MFT/USN search 97 s, a timeline day 70 s). After CALL_CHECK_MS
// without an answer the page asks Crow-Eye whether it is still running the
// call (AsyncBridge.asyncRunning) and keeps waiting while it is.
//
// Only an explicit "no" fails the call. A check that gets no answer within
// PROBE_MS means nothing by itself: the question is answered on Crow-Eye's
// GUI thread, which can be busy for that long while the call itself is still
// running. It is asked again after PROBE_MS, and the call fails only after
// PROBE_MISSES unanswered checks in a row (about three minutes with no answer
// at all). A bridge without asyncRunning gets CALL_CEILING_MS in all.
export const CALL_CHECK_MS = 60000
export const PROBE_MS = 30000
export const PROBE_MISSES = 3
export const CALL_CEILING_MS = 10 * 60000

// 'yes' | 'no' | 'unknown' (the check went unanswered).
function stillRunning(bridge, id, startedAt) {
  return new Promise((resolve) => {
    if (typeof bridge.asyncRunning !== 'function') {
      resolve(Date.now() - startedAt < CALL_CEILING_MS ? 'yes' : 'no')
      return
    }
    let settled = false
    const answer = (state) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(state)
    }
    const timer = setTimeout(() => answer('unknown'), PROBE_MS)
    try {
      bridge.asyncRunning(id, (alive) => answer(alive ? 'yes' : 'no'))
    } catch (e) {
      answer('unknown')
    }
  })
}

function canCallAsync(bridge, method) {
  return !!(bridge && bridge.callAsync && bridge.asyncResult && /^get/.test(method))
}

function callViaAsync(bridge, method, args) {
  if (asyncHooked !== bridge) {
    asyncHooked = bridge
    bridge.asyncResult.connect((id, payload) => {
      const done = asyncPending.get(id)
      if (done) { asyncPending.delete(id); done(payload) }
    })
  }
  const id = `${method}#${++asyncSeq}`
  const startedAt = Date.now()
  return new Promise((resolve, reject) => {
    let timer = null
    let misses = 0
    const fail = (why) => {
      asyncPending.delete(id)
      console.error(`[bridge] ${method}: ${why}`)
      reject(new BridgeError(NOT_ANSWERING, why))
    }
    const check = () => {
      timer = null
      stillRunning(bridge, id, startedAt).then((state) => {
        if (!asyncPending.has(id)) return              // answered meanwhile
        if (state === 'yes') { misses = 0; timer = setTimeout(check, CALL_CHECK_MS); return }
        if (state === 'no') { fail('no answer, and Crow-Eye is not running it'); return }
        misses += 1
        if (misses >= PROBE_MISSES) { fail('Crow-Eye did not answer for minutes'); return }
        timer = setTimeout(check, PROBE_MS)
      })
    }
    asyncPending.set(id, (payload) => { clearTimeout(timer); resolve(payload) })
    timer = setTimeout(check, CALL_CHECK_MS)
    bridge.callAsync(method, id, JSON.stringify(args))
  })
}

// A slot that raised answers {"__asyncError": ...}. It used to become null,
// and a dashboard waiting for its first payload then showed its loading
// screen forever. It is now a failed call: logged, and the dashboard shows
// its error and Retry.
function parseAnswer(method, raw) {
  const out = JSON.parse(raw || 'null')
  if (out && typeof out === 'object' && out.__asyncError) {
    console.error(`[bridge] ${method}: ${out.__asyncError}`)
    throw new BridgeError(NOT_LOADED, out.__asyncError)
  }
  return out
}

/** Call a bridge slot and JSON-parse the string result. */
export async function call(method, arg) {
  const bridge = await getBridge()
  const args = arg === undefined ? [] : [arg]
  const raw = canCallAsync(bridge, method)
    ? await callViaAsync(bridge, method, args)
    : await bridge[method](...args)
  return parseAnswer(method, raw)
}

// The newest call per key wins. An earlier call still running when the same
// view asks again (another day clicked, a filter typed) never settles: its
// .then cannot overwrite the newer answer and its .finally cannot clear the
// loading overlay the newer call is showing. Calls now return out of order -
// they run on a thread pool - so this is needed, not cosmetic.
const latestSeq = new Map()
export function latest(method, arg, key = method) {
  const n = (latestSeq.get(key) || 0) + 1
  latestSeq.set(key, n)
  const settle = (fn) => (value) => (latestSeq.get(key) === n ? fn(value) : new Promise(() => {}))
  return call(method, arg).then(settle((v) => v), settle((e) => Promise.reject(e)))
}
