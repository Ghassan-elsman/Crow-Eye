// Round D152-UBATIME3: the UBA window's one zone. Every view of the window
// (the story, Replay, the Workday, Time in front and the AI agent page) reads
// times in the one zone the window's time preference holds; it starts at the
// evidence machine's own time, and the Workday's zone switch changes it for
// every view, never a zone of its own. Run: node --test test/ubatime3.test.mjs
import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { tmpdir } from 'node:os'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'
import { DEFAULT_PREF, normalisePref, offsetAt, zoneWords, fmtClock } from '../src/timepref.js'
import { callRanges } from '../src/workday.js'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
let M = null

before(async () => {
  const out = mkdtempSync(join(tmpdir(), 'ubatime3-'))
  const entry = join(out, 'entry.jsx')
  const src = (p) => JSON.stringify(join(root, 'src', p).replace(/\\/g, '/'))
  writeFileSync(entry, [
    `export { default as WorkdayPanel, appsWho } from ${src('components/WorkdayPanel.jsx')}`,
    `export { frontWho } from ${src('components/AgentActivity.jsx')}`,
    `export { TimeContext } from ${src('timeContext.js')}`,
    `export { createElement } from 'react'`,
    `export { renderToStaticMarkup } from 'react-dom/server'`,
  ].join('\n'))
  const bundle = await rolldown({
    input: entry, platform: 'node', cwd: root, logLevel: 'silent',
    resolve: { modules: [join(root, 'node_modules')] },
    transform: { jsx: 'react-jsx' },
  })
  await bundle.write({ file: join(out, 'bundle.mjs'), format: 'esm' })
  await bundle.close()
  M = await import(pathToFileURL(join(out, 'bundle.mjs')).href)
  process.on('exit', () => { try { rmSync(out, { recursive: true, force: true }) } catch (e) { /* */ } })
})

const MACHINE = { known: true, offset_minutes: 120, name: 'Egypt Standard Time' }
const SUMMARY = { heatmap: [{ day: '2026-12-12', hour: 9, events: 4, max_severity: 1 }] }

// The Workday rendered under the window's time preference; the zone button it marks on.
function workdayZoneOn(pref, setPref = () => {}) {
  const { createElement, renderToStaticMarkup, TimeContext, WorkdayPanel } = M
  const html = renderToStaticMarkup(createElement(TimeContext.Provider, { value: { pref, machine: MACHINE, setPref } },
    createElement(WorkdayPanel, { filters: {}, summary: SUMMARY, read: null, callBridge: null,
      onFilters: () => {}, onOpenEvidence: () => {}, onShowComputer: () => {} })))
  const zones = /<div[^>]*aria-label="Time zone"[^>]*>([\s\S]*?)<\/div>/.exec(html)
  assert.ok(zones, 'the Workday has no zone switch')
  const on = /<button[^>]*class="wkd-segb on"[^>]*>([^<]*)<\/button>/.exec(zones[1])
  return on && on[1]
}

test('the window starts at machine time, and a preference that is not one is machine time', () => {
  assert.equal(DEFAULT_PREF.zone, 'machine')
  assert.equal(normalisePref(undefined).zone, 'machine')
  assert.equal(normalisePref({ zone: 'Europe/Paris' }).zone, 'machine')
  // a saved choice is kept
  assert.equal(normalisePref({ zone: 'utc', clock: '24' }).zone, 'utc')
})

test('machine time with the machine zone not known reads UTC and says so', () => {
  const o = offsetAt(DEFAULT_PREF, Date.UTC(2026, 11, 12, 9), null)
  assert.deepEqual([o.zone, o.minutes, o.fallback], ['utc', 0, true])
  assert.equal(zoneWords(DEFAULT_PREF, null, Date.UTC(2026, 11, 12, 9)), 'UTC (machine zone not known)')
})

test("the Workday's zone is the window's zone, never one of its own", () => {
  assert.equal(workdayZoneOn({ zone: 'machine', clock: '24' }), 'Machine')
  assert.equal(workdayZoneOn({ zone: 'utc', clock: '24' }), 'UTC',
    'the window reads UTC: the Workday must show UTC too, not machine time of its own')
  assert.equal(workdayZoneOn({ zone: 'mine', clock: '12' }), 'Mine')
})

test("the Workday's zone switch sets the window's preference, so every view follows", () => {
  const panel = readFileSync(join(root, 'src', 'components', 'WorkdayPanel.jsx'), 'utf8')
  assert.doesNotMatch(panel, /useState\(\{\s*zone:/, 'the Workday holds no zone state of its own')
  assert.match(panel, /time\.setPref\(\{\s*\.\.\.time\.pref,\s*zone:/)
  // Time in front and the AI agent page read the window's preference (useTime), with no zone of their own
  const views = readFileSync(join(root, 'src', 'components', 'AgentActivity.jsx'), 'utf8')
  assert.match(views, /function useZoneDay\(day\) \{\s*const time = useTime\(\)/)
  assert.doesNotMatch(views, /zone:\s*'(utc|machine|mine)'/)
  // the window starts from the default, then the bridge's saved preference
  const app = readFileSync(join(root, 'src', 'App.jsx'), 'utf8')
  assert.match(app, /useState\(DEFAULT_PREF\)/)
})

// Time in front's row for an app in a call says when the call was (round
// D152-UBATIME3): the engine's placed calls (workday.call_spans, the Workday's
// own placement) read in the window's one zone, each call its own range.
test("Time in front's call says when it was, in the window's zone", () => {
  const zoom = [{ start: '2026-12-12 07:05:30', end: '2026-12-12 09:40:10', seconds: 9280 }]
  const at = (pref) => (ts) => fmtClock(ts, pref, MACHINE)
  assert.equal(callRanges(zoom, at({ zone: 'machine', clock: '12' })), 'about 9:05–11:40 AM')
  assert.equal(callRanges(zoom, at({ zone: 'machine', clock: '24' })), 'about 09:05–11:40')
  // the zone switch moves it with every other time in the window
  assert.equal(callRanges(zoom, at({ zone: 'utc', clock: '12' })), 'about 7:05–9:40 AM')
  // across noon both halves keep their own AM / PM
  assert.equal(callRanges([{ start: '2026-12-12 09:30:00', end: '2026-12-12 11:00:00' }],
    at({ zone: 'machine', clock: '12' })), 'about 11:30 AM–1:00 PM')
})

test('calls apart are listed apart, and no call says nothing', () => {
  const two = [{ start: '2026-12-12 07:05:00', end: '2026-12-12 08:30:00', seconds: 5100 },
    { start: '2026-12-12 09:00:00', end: '2026-12-12 09:40:00', seconds: 2400 }]
  const clock = (ts) => fmtClock(ts, { zone: 'machine', clock: '12' }, MACHINE)
  assert.equal(callRanges(two, clock), 'about 9:05–10:30 AM and 11:00–11:40 AM')
  const three = [...two, { start: '2026-12-12 13:00:00', end: '2026-12-12 13:30:00', seconds: 1800 }]
  assert.equal(callRanges(three, clock), 'about 9:05–10:30 AM, 11:00–11:40 AM and 3:00–3:30 PM')
  assert.equal(callRanges([], clock), '')
  assert.equal(callRanges(undefined, clock), '')
  // Time in front's row reads the engine's calls through the window's clock
  const views = readFileSync(join(root, 'src', 'components', 'AgentActivity.jsx'), 'utf8')
  assert.match(views, /data-ua="front-call">in a call \{dur\(p\.call_s\)\}\{p\.calls && p\.calls\.length \? `, \$\{callRanges\(p\.calls, time\.clock\)\}`/)
})

// Review M1: the two views say whose figures they are, and ask for the same account.
test('the Workday names its account, and says when it chose the busiest one on its own', () => {
  assert.equal(M.appsWho({ account: 'alice', account_picked: false }), "alice's account")
  assert.equal(M.appsWho({ account: 'alice', account_picked: true }),
    "alice's account, the busiest this day (Time in front counts every account until one is chosen)")
  assert.equal(M.appsWho({ account: '' }), 'Every account')
})

test('Time in front says all accounts, or the one account it was asked for', () => {
  assert.equal(M.frontWho('', { accounts: ['alice', 'bob'] }), 'All accounts.')
  assert.equal(M.frontWho('S-1-5-21-1-1001', { accounts: ['alice'] }), "alice's account only.")
  assert.equal(M.frontWho('alice', null), "alice's account only.")
  const views = readFileSync(join(root, 'src', 'components', 'AgentActivity.jsx'), 'utf8')
  assert.match(views, /const person = workdayPerson\(filters\)/)
  assert.match(views, /callAsync\('getInputLayer', JSON\.stringify\(\{ day, start: zd\.start, end: zd\.end, person \}\)\)/)
  const panel = readFileSync(join(root, 'src', 'components', 'WorkdayPanel.jsx'), 'utf8')
  assert.match(panel, /const person = workdayPerson\(filters\)/)
  assert.match(panel, /data-ua="workday-apps-who">\{appsWho\(w\)\}/)
  // the reader's zone through the day (mineZone), never one offset taken at noon
  assert.match(panel, /const z = mineZone\(day, machine\)/)
  assert.doesNotMatch(panel, /12 \* 3600000/)
})

// Re-review L1: a name two profiles share is both accounts, and both views say so.
test('a name two profiles share reads as N accounts named it, in both views', () => {
  assert.equal(M.appsWho({ account: 'alice', account_count: 2, account_picked: false }), '2 accounts named alice')
  assert.equal(M.frontWho('alice', { accounts: ['PC2\\alice', 'alice'], account_count: 2 }), '2 accounts named alice.')
  // one account stays one
  assert.equal(M.appsWho({ account: 'alice', account_count: 1 }), "alice's account")
  assert.equal(M.frontWho('S-1-5-21-1-1001', { accounts: ['alice'], account_count: 1 }), "alice's account only.")
})

// Final review L1: one SID asked that no record names is that SID, never "Every account".
test('a SID no record names is named by its SID', () => {
  assert.equal(M.appsWho({ account: '', account_sid: 'S-1-5-21-1-1003', account_picked: false }),
    "S-1-5-21-1-1003's account")
  assert.equal(M.appsWho({ account: '', account_sid: '' }), 'Every account')
})
