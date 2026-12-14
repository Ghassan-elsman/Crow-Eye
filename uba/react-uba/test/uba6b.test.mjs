/* Round D152-UBA6B: the window opens straight into the newest day under an
   opening screen that lifts when the Workday has its answer, when that read
   fails (a null answer included) and after a time limit; Time in front lists
   every program with a figure, finds any of the day's programs and folds the
   ones that only ran in the background. Run: node --test test/uba6b.test.mjs */
import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'
import {
  OPENING_MAX_MS, readOutcome, workdaySettled, gateHeld, newestOnly, readNewest, workdayRead, WORKDAY_IDLE,
} from '../src/opening.js'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
const source = (p) => readFileSync(join(root, 'src', p), 'utf8')
let M = null
let out = null

before(async () => {
  out = mkdtempSync(join(tmpdir(), 'd152uba6b-'))
  const entry = join(out, 'entry.jsx')
  const src = (p) => JSON.stringify(join(root, 'src', p).replace(/\\/g, '/'))
  writeFileSync(entry, `export { frontGroups, frontMatches, behindIsOpenFor } from ${src('components/AgentActivity.jsx')}\n`)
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

// ------------------------------------------------------------ Time in front
const prog = (app, o = {}) => ({ app, label: app, focus_s: 0, input_s: 0, active_s: 0, idle_s: 0, ...o })

test('a program with time in front, a call or the microphone is listed; the rest ran only behind', () => {
  const ps = [
    prog('Code.exe', { focus_s: 3000, active_s: 3000 }),
    prog('Zoom.exe', { call_s: 600 }),
    prog('Recorder.exe', { mic_s: 30 }),
    prog('svchost.exe'),
    prog('tiny.exe', { focus_s: 0.4, idle_s: 0.4 }),
  ]
  const { shown, behind } = M.frontGroups(ps)
  assert.deepEqual(shown.map((p) => p.app), ['Code.exe', 'Zoom.exe', 'Recorder.exe'])
  assert.deepEqual(behind.map((p) => p.app), ['svchost.exe', 'tiny.exe'])
  assert.deepEqual(M.frontGroups(null), { shown: [], behind: [] })
})

test('find matches the label, the file name or a recorded path, case ignored; no text matches all', () => {
  const p = { label: 'REDlauncher', app: 'REDlauncher.exe', paths: ['C:\\Games\\Cyberpunk\\REDprelauncher.exe'] }
  assert.ok(M.frontMatches(p, 'redlaunch'))
  assert.ok(M.frontMatches(p, 'CYBERPUNK'))
  assert.ok(M.frontMatches(p, '  '))
  assert.ok(!M.frontMatches(p, 'zoom'))
  assert.ok(!M.frontMatches({}, 'x'))
})

test('the background group: the reader\'s click wins, a search opens it until they click', () => {
  assert.equal(M.behindIsOpenFor(null, false, 0), false)
  assert.equal(M.behindIsOpenFor(null, true, 2), true)
  assert.equal(M.behindIsOpenFor(null, true, 0), false)
  // folded by hand while the search matches: stays folded
  assert.equal(M.behindIsOpenFor(false, true, 2), false)
  assert.equal(M.behindIsOpenFor(true, false, 0), true)
})

// ------------------------------------------------------------ opening screen
const day = '2026-12-12'
const zoneKind = 'machine'
const answer = { day, zone: { kind: zoneKind } }
const summary = { total_events: 10 }

test('a null answer is a failure, pending is not, an error is', () => {
  assert.equal(readOutcome(null).state, 'failed')
  assert.equal(readOutcome(undefined).state, 'failed')
  assert.equal(readOutcome({ pending: true }).state, 'pending')
  assert.deepEqual(readOutcome({ error: 'locked' }), { state: 'failed', error: 'locked' })
  assert.equal(readOutcome(answer).state, 'answer')
})

test('the Workday settles on its answer for the day and zone shown', () => {
  const base = { failed: false, summary, days: [day], day, zone: zoneKind }
  assert.equal(workdaySettled({ ...base, ans: answer }), true)
  assert.equal(workdaySettled({ ...base, ans: null }), false)
  assert.equal(workdaySettled({ ...base, ans: { ...answer, loading: true } }), false)
  assert.equal(workdaySettled({ ...base, ans: { ...answer, day: '2026-12-11' } }), false)
  assert.equal(workdaySettled({ ...base, ans: { ...answer, zone: { kind: 'utc' } } }), false)
})

test('the Workday settles when its read failed, a null answer included, and when there is no day', () => {
  const base = { ans: null, summary, days: [day], day, zone: zoneKind }
  assert.equal(workdaySettled({ ...base, failed: readOutcome(null).state === 'failed' }), true)
  assert.equal(workdaySettled({ ...base, failed: false, days: [] }), true)
  assert.equal(workdaySettled({ ...base, failed: false, summary: null, days: [] }), false)
})

test('the opening screen covers the story only, until it is opened', () => {
  assert.equal(gateHeld({ opened: false, view: 'storyline' }), true)
  assert.equal(gateHeld({ opened: true, view: 'storyline' }), false)
  assert.equal(gateHeld({ opened: false, view: 'agents' }), false)
})

test('the wiring: settled lifts it, a failed summary lifts it, the time limit lifts it', () => {
  const app = source('App.jsx')
  const story = source('components/StorylineView.jsx')
  const wd = source('components/WorkdayPanel.jsx')
  assert.equal(OPENING_MAX_MS, 15000)
  assert.match(app, /setTimeout\(\(\) => setOpened\(true\), OPENING_MAX_MS\)/)
  assert.match(app, /gateHeld\(\{ opened, view \}\)/)
  assert.match(app, /failed: \(\) => \{ setSummaryFailed\(true\); setOpened\(true\) \}/)
  assert.match(app, /readNewest\(summaryReads\.current, /)
  assert.match(app, /setOpened\(false\)\s+\/\/[^\n]*\n\s+if \(summaryReads\.current\) summaryReads\.current\.cancel\(\)/)
  assert.match(app, /opening=\{gated\} onOpened=\{markOpened\}/)
  assert.match(story, /onSettled=\{onWorkdaySettled\}/)
  assert.match(story, /if \(opening && workdayIn\)|opening && workdayIn/)
  assert.match(wd, /workdaySettled\(\{ ans, failed, summary, days, day, zone: pref\.zone \}\)/)
  assert.match(wd, /useReducer\(workdayRead, WORKDAY_IDLE\)/)
  assert.match(wd, /dispatch\(\{ type: 'start' \}\)/)
  assert.match(wd, /got\.state === 'failed'\) \{ dispatch\(\{ type: 'failed', error: got\.error \}\)/)
  assert.match(wd, /if \(settled && onSettled\) onSettled\(\)/)
})

test('a failed read is said in amber with Retry, on the Workday, the story and the overview', () => {
  const css = source('styles/app.css')
  assert.match(source('components/WorkdayPanel.jsx'), /data-ua="workday-failed"[\s\S]{0,200}className="retry-btn"/)
  assert.match(source('components/StorylineView.jsx'), /data-ua="story-failed"[\s\S]{0,200}className="retry-btn"/)
  assert.match(source('App.jsx'), /data-ua="summary-failed"[\s\S]{0,200}className="retry-btn"/)
  assert.match(css, /\.retry-btn \{[^}]*var\(--amber\)/)
  assert.match(css, /\.load-failed \{ color: var\(--amber\); \}/)
})

// ------------------------------------------------ round D152-UBA6C follow-ups
// a read the test answers by hand, in any order
const deferred = () => {
  let resolve
  const promise = new Promise((r) => { resolve = r })
  return { promise, resolve }
}

test('the newest read wins: an older read answering last never lands', async () => {
  const newest = newestOnly()
  const seen = []
  const on = { failed: () => seen.push('failed'), answer: (r) => seen.push(r.n) }
  const first = deferred()
  const second = deferred()
  const a = readNewest(newest, () => first.promise, on)
  const b = readNewest(newest, () => second.promise, on)
  second.resolve({ n: 2 })
  first.resolve(null)                  // the older read fails, last
  assert.equal(await b, 'answer')
  assert.equal(await a, 'stale')
  assert.deepEqual(seen, [2])
})

test('a Retry overtaken by a new analysis: its failure does not lift the reopen', async () => {
  // App: Retry starts a summary read; Rerun cancels the reads still out and
  // closes the opening screen; the Retry's read then fails.
  const newest = newestOnly()
  const app = { opened: true, failedShown: false }
  const on = { failed: () => { app.failedShown = true; app.opened = true } }
  const retry = deferred()
  const read = readNewest(newest, () => retry.promise, on)
  newest.cancel()                      // rerunAnalysis
  app.opened = false
  retry.resolve(null)
  assert.equal(await read, 'stale')
  assert.deepEqual(app, { opened: false, failedShown: false })
})

test('the newest read lands its answer or its failure, a throw and an error included', async () => {
  const newest = newestOnly()
  const seen = []
  const on = { failed: (e) => seen.push('failed:' + e), answer: (r) => seen.push('answer:' + r.total_events) }
  assert.equal(await readNewest(newest, () => Promise.resolve({ total_events: 5 }), on), 'answer')
  assert.equal(await readNewest(newest, () => Promise.resolve(null), on), 'failed')
  assert.equal(await readNewest(newest, () => Promise.resolve({ error: 'locked' }), on), 'failed')
  assert.equal(await readNewest(newest, () => { throw new Error('gone') }, on), 'failed')
  assert.equal(await readNewest(newest, () => Promise.reject(new Error('gone')), on), 'failed')
  assert.equal(await readNewest(newest, () => Promise.resolve({ pending: true }), on), 'pending')
  assert.deepEqual(seen, ['answer:5', 'failed:', 'failed:locked', 'failed:', 'failed:'])
})

test('a new Workday read clears an old failure as it starts', () => {
  let st = workdayRead(WORKDAY_IDLE, { type: 'failed', error: 'locked' })
  assert.deepEqual(st, { ans: null, failed: true, error: 'locked' })
  st = workdayRead(st, { type: 'start' })          // another day, zone or account
  assert.deepEqual(st, { ans: null, failed: false, error: '' })
  st = workdayRead(st, { type: 'answer', answer: answer })
  assert.deepEqual(st, { ans: answer, failed: false, error: '' })
})

test('a new Workday read keeps the answer on screen, marked loading, until the next one', () => {
  const shown = workdayRead(WORKDAY_IDLE, { type: 'answer', answer })
  const reading = workdayRead(shown, { type: 'start' })
  assert.deepEqual(reading, { ans: { ...answer, loading: true }, failed: false, error: '' })
  assert.equal(shown.ans.loading, undefined, 'the earlier state is not changed')
  // while it reads, the card is not settled on the old answer
  assert.equal(workdaySettled({ ans: reading.ans, failed: reading.failed, summary, days: [day], day, zone: zoneKind }), false)
  const failedAgain = workdayRead(reading, { type: 'failed' })
  assert.deepEqual(failedAgain, { ans: null, failed: true, error: '' })
  assert.equal(workdayRead(failedAgain, { type: 'unknown' }), failedAgain)
})
