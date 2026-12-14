/**
 * QWebChannel bridge to the Python VizBridge.
 *
 * Mirrors eye/ui/react/src/bridge.ts: waits for qt.webChannelTransport, builds
 * the channel and resolves with `channel.objects.bridge`. In a plain browser
 * (no Qt) it resolves with a mock so the UI can be developed standalone.
 */

let bridgePromise = null

function mockBridge() {
  // Deterministic sample data for standalone/browser development.
  const days = []
  const today = new Date()
  for (let i = 59; i >= 0; i--) {
    const d = new Date(today)
    d.setDate(d.getDate() - i)
    const day = d.toISOString().slice(0, 10)
    const base = Math.max(0, Math.round(2000 * Math.abs(Math.sin(i / 5)) + (Math.random() * 800 - 200)))
    days.push({
      day, value: base, execWindows: base, execApps: 40 + (i % 120),
      netBytes: base * 1e6, presenceSecs: Math.round(base * 20), topApp: 'svchost.exe',
    })
  }
  return {
    getSrumBounds: () => Promise.resolve(JSON.stringify({
      hasData: true, minDate: days[0].day, maxDate: days[days.length - 1].day,
      providers: { application_usage: 1, network_data: 1, network_connectivity: 1, energy: 1, app_timeline: 1 },
    })),
    getSrumHeatmaps: () => {
      const keys = ['application_usage', 'network_data', 'network_connectivity', 'energy', 'app_timeline']
      const providers = {}; const combinedMap = {}
      keys.forEach((k, ki) => {
        const dd = days.map(d => ({ day: d.day, value: Math.round(d.value * (0.25 + (ki + 1) * 0.14) * (0.5 + Math.random())) }))
        providers[k] = { days: dd, max: Math.max(1, ...dd.map(x => x.value)) }
        dd.forEach(x => { combinedMap[x.day] = (combinedMap[x.day] || 0) + x.value })
      })
      const combined = Object.entries(combinedMap).map(([day, value]) => ({ day, value })).sort((a, b) => a.day < b.day ? -1 : 1)
      return Promise.resolve(JSON.stringify({ providers, combined }))
    },
    getSrumDayDetail: (argsJson) => {
      const a = JSON.parse(argsJson || '{}')
      const keys = ['application_usage', 'network_data', 'network_connectivity', 'energy', 'app_timeline']
      const hourly = Array.from({ length: 24 }, (_, h) => Math.round(200 * Math.abs(Math.sin(h / 3))))
      const hourlyByProvider = {}
      keys.forEach((k, ki) => { hourlyByProvider[k] = Array.from({ length: 24 }, (_, h) => Math.round(90 * Math.abs(Math.sin((h + ki) / 3)))) })
      const topAppsByProvider = ['svchost.exe', 'chrome.exe', 'edge.exe', 'System', 'Teams.exe', 'powershell.exe'].map(app => {
        const counts = Object.fromEntries(keys.map((k, ki) => [k, Math.round(Math.random() * 200 * (ki === 0 ? 3 : 1))]))
        return { app, total: Object.values(counts).reduce((x, y) => x + y, 0), counts }
      })
      return Promise.resolve(JSON.stringify({
        day: a.day, hourly, hourlyByProvider, topAppsByProvider,
        topApps: [{ app: 'svchost.exe', windows: 737, cycles: 1e9 }, { app: 'chrome.exe', windows: 120, cycles: 5e8 }],
        perProvider: { application_usage: 4728, network_data: 910, network_connectivity: 120, energy: 57, app_timeline: 320 },
        presence: { keyboard: 240, mouse: 120, focus: 3600 },
      }))
    },
    getSrumDayActivity: (argsJson) => {
      const a = JSON.parse(argsJson || '{}')
      const apps = ['svchost.exe', 'chrome.exe', 'edge.exe', 'System', 'WhatsApp.exe', 'nvcontainer.exe', 'powershell.exe', 'Teams.exe']
      const usersL = ['PC\\Ann', 'PC\\Bob', 'NT AUTHORITY\\SYSTEM', 'NT AUTHORITY\\NETWORK SERVICE']
      const points = []; const ranges = {}
      for (let ai = 0; ai < apps.length; ai++) {
        for (let h = 0; h < 24; h++) {
          if (Math.random() < 0.55) continue
          const u = usersL[(ai + h) % usersL.length]
          points.push({ app: apps[ai], user: u, userSid: 'S', h, hour: `${a.day}T${String(h).padStart(2, '0')}:00`,
            bytesSent: Math.round(Math.random() * 5e7 * (ai % 3 === 0 ? 4 : 1)),
            bytesReceived: Math.round(Math.random() * 9e7),
            cpu: Math.round(Math.random() * 5e9), disk: Math.round(Math.random() * 2e7),
            battery: 60 + Math.round(Math.random() * 40), focusS: Math.round(Math.random() * 3000), keyboardS: Math.round(Math.random() * 600) })
          const r = ranges[apps[ai]] || (ranges[apps[ai]] = { min: h, max: h })
          if (h < r.min) r.min = h; if (h > r.max) r.max = h
        }
      }
      return Promise.resolve(JSON.stringify({ day: a.day, apps, users: usersL, points, ranges }))
    },
    getSrumOverview: () => {
      const keys = ['application_usage', 'network_data', 'network_connectivity', 'energy', 'app_timeline']
      const counts = (scale) => Object.fromEntries(keys.map((k, ki) => [k, Math.round(scale * (ki === 0 ? 4 : 1) * (0.4 + Math.random()))]))
      const networkByDay = days.map(d => ({ day: d.day, sent: Math.round(d.value * 1.2e6 * (0.5 + Math.random())), received: Math.round(d.value * 2.4e6 * (0.5 + Math.random())) }))
      const topNetworkApps = ['chrome.exe', 'edge.exe', 'svchost.exe', 'Teams.exe', 'WhatsApp.exe', 'OneDrive.exe']
        .map((app, i) => ({ app, sent: Math.round((6 - i) * 5e8 * (0.5 + Math.random())), received: Math.round((6 - i) * 1.1e9 * (0.5 + Math.random())) }))
      return Promise.resolve(JSON.stringify({
        totals: { bytesSent: 4.2e9, bytesReceived: 8.9e9, cpu: 5.6e14, disk: 3.1e9, presenceSecs: 176400, apps: 214, activeDays: 58 },
        topApps: ['svchost.exe', 'chrome.exe', 'System', 'Teams.exe', 'edge.exe', 'WhatsApp.exe'].map((app, i) => ({ app, total: 0, counts: counts(3000 - i * 400) })),
        byUser: [{ user: 'PC\\Ann' }, { user: 'NT AUTHORITY\\SYSTEM' }, { user: 'PC\\Bob' }].map((u, i) => ({ ...u, counts: counts(4000 - i * 900) })),
        providerTotals: { application_usage: 220563, network_data: 52265, network_connectivity: 5319, energy: 2766, app_timeline: 50374 },
        networkByDay, topNetworkApps,
      }))
    },
    getSrumAppDetail: (argsJson) => {
      const a = JSON.parse(argsJson || '{}')
      const hourly = Array.from({ length: 18 }, (_, i) => ({
        hour: new Date(Date.now() - (17 - i) * 3600000).toISOString().slice(0, 13) + ':00',
        bytesSent: Math.round(Math.random() * 5e6), bytesReceived: Math.round(Math.random() * 9e6),
        cpu: Math.round(Math.random() * 5e8), disk: Math.round(Math.random() * 2e6),
        battery: 60 + Math.round(Math.random() * 40), focusS: Math.round(Math.random() * 500), keyboardS: 0,
      }))
      return Promise.resolve(JSON.stringify({
        app: a.app, hourly,
        byUser: [{ user: 'PC\\Ann', hours: 12, cpu: 4e9, bytes: 8e7 }, { user: 'PC\\Bob', hours: 6, cpu: 1e9, bytes: 2e7 }],
        totals: { bytesSent: 4e7, bytesReceived: 9e7, cpu: 5e9, disk: 2e7, focusS: 5000, keyboardS: 900, hours: 18, first: hourly[0].hour, last: hourly.at(-1).hour },
        radar: { cpu: 42, disk: 20, netOut: 15, netIn: 30, presence: 8 },
      }))
    },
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
        console.warn('[viz] QWebChannel not available - using mock data')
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
