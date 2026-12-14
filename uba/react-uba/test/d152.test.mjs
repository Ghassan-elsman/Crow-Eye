/* D152 items 2(c) and 2(d): the Workday follows "Jump to a day", and Replay the day says one total.

   A test author's file, locked by correlation_engine/tests/D152-LOCK.sha256; the terms are
   correlation_engine/tests/D152-TEST-CONTRACT.md. The real components are rendered (react-dom/server) from a
   bundle rolldown builds of src/ - rolldown is vite's own bundler, already in node_modules; nothing
   is installed. In a worktree node_modules is a junction to the main checkout's.

   2(c) On the built 0.15.2 EXE, "Jump to a day" picked 14 Feb: the filter, the totals and the
   replay moved to 14 Feb, the Workday card stayed on 20 Nov (rel-0152 report, 06_uba_day.png).
   The rail sets the story's filter to one day of the STORY's zone; WorkdayPanel reads that range
   in ITS OWN zone (the machine's, by default) and, when the range does not fall on one machine
   day, falls back to the newest day.

   2(d) Replay the day, 15 Feb: "600 drawn of the 2,209 this day holds" in the header and "the
   first 600 of the 2,000 activities of this day" below it. The bridge sends at most 2,000
   activities (DAY_EVENTS_MAX) with `total` = 2,209; replayModel's cut counts what was read.

   Round UA (origin/ua) changes WorkdayPanel's numbers and replay.js's lanes, not the day the
   Workday shows nor the replay's totals; nothing here depends on lanes. */
import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rolldown } from 'rolldown'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
let M = null
let out = null

before(async () => {
  out = mkdtempSync(join(tmpdir(), 'd152-uba-'))
  const entry = join(out, 'entry.jsx')
  const src = (p) => JSON.stringify(join(root, 'src', p).replace(/\\/g, '/'))
  writeFileSync(entry, [
    `export { default as WorkdayPanel } from ${src('components/WorkdayPanel.jsx')}`,
    `export { DayReplay } from ${src('components/DayReplay.jsx')}`,
    `export { TimeContext } from ${src('timeContext.js')}`,
    `export { dayBoundsUtc } from ${src('timepref.js')}`,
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

const MACHINE = { known: true, offset_minutes: 120, name: 'Machine Standard Time' }
const cell = (day, hour, events) => ({ day, hour, events, max_severity: 1 })
const SUMMARY = {
  heatmap: [cell('2026-02-14', 9, 40), cell('2026-02-14', 15, 12), cell('2026-02-15', 13, 2209),
    cell('2026-11-20', 8, 9)],
}

function render(element, pref) {
  const { createElement, renderToStaticMarkup, TimeContext } = M
  return renderToStaticMarkup(createElement(TimeContext.Provider,
    { value: { pref, machine: MACHINE, setPref: () => {} } }, element))
}

// The day the Workday's picker shows: the <option> React marks selected.
function workdayDay(html) {
  const sel = /<select[^>]*aria-label="Day"[^>]*>([\s\S]*?)<\/select>/.exec(html)
  assert.ok(sel, 'the Workday has no day picker')
  const opt = /<option[^>]*selected=""[^>]*>([^<]*)<\/option>/.exec(sel[1])
    || /<option[^>]*value="([^"]*)"[^>]*selected/.exec(sel[1])
  assert.ok(opt, 'no day is selected in the Workday picker')
  return opt[1]
}

function workday(filters, pref) {
  const { createElement, WorkdayPanel } = M
  return workdayDay(render(createElement(WorkdayPanel, {
    filters, summary: SUMMARY, read: null, callBridge: null,
    onFilters: () => {}, onOpenEvidence: () => {}, onShowComputer: () => {},
  }), pref))
}

// What TimelineRail.pick(day) sets: the day's bounds in the story's zone.
function jumped(day, pref) {
  const b = M.dayBoundsUtc(day, pref, MACHINE)
  return { start: b.start, end: b.last }
}

test('2(c) control: with no day chosen the Workday opens on the newest day', () => {
  assert.equal(workday({}, { zone: 'utc', clock: '24' }), '2026-11-20')
})

test('2(c) control: a jump made in the machine zone moves the Workday (passes today)', () => {
  const pref = { zone: 'machine', clock: '24' }
  assert.equal(workday(jumped('2026-02-14', pref), pref), '2026-02-14')
})

test('2(c): a jump made in UTC (the story\'s default zone) moves the Workday to that day', () => {
  const pref = { zone: 'utc', clock: '24' }
  assert.equal(workday(jumped('2026-02-14', pref), pref), '2026-02-14',
    'the story jumped to 14 Feb (UTC); the Workday, reading in machine time (UTC+2), did not follow')
})

test('2(c): a jump made in the investigator\'s own zone moves the Workday too', () => {
  // The investigator's computer at UTC-5, the evidence machine at UTC+2.
  const saved = process.env.TZ
  process.env.TZ = 'America/New_York'
  try {
    const pref = { zone: 'mine', clock: '24' }
    assert.equal(workday(jumped('2026-02-14', pref), pref), '2026-02-14')
  } finally {
    if (saved === undefined) delete process.env.TZ
    else process.env.TZ = saved
  }
})

// ---------------------------------------------------------------- 2(d) --
function replayText(nRead, total) {
  const { createElement, DayReplay } = M
  const pref = { zone: 'utc', clock: '24' }
  const bounds = M.dayBoundsUtc('2026-02-15', pref, MACHINE)
  const events = []
  for (let i = 0; i < nRead; i++) {
    const s = 13 * 3600 + i
    const hh = String(Math.floor(s / 3600)).padStart(2, '0')
    const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0')
    const ss = String(s % 60).padStart(2, '0')
    events.push({
      event_id: 'e' + i, ts_start: `2026-02-15 ${hh}:${mm}:${ss}`, ts_end: null,
      activity: 'program_run', description: 'ran p' + i, severity: 'routine',
      actor_type: 'User', actor_name: 'analyst', operator: 'person', actor: 'person',
    })
  }
  const html = render(createElement(DayReplay, {
    day: '2026-02-15', days: ['2026-02-15'], onPickDay: () => {}, prevDay: null, nextDay: null,
    bounds, answer: { day: '2026-02-15', events, total }, sessions: [],
    onAt: () => {}, onOpen: () => {}, follow: false, onFollow: () => {}, onRange: null, missing: false,
  }), pref)
  return html.replace(/<[^>]+>/g, ' ').replace(/&#x27;/g, "'").replace(/\s+/g, ' ')
}

// Every "of the N" that is a day's total (not "of the N drawn").
function totalsSaid(text) {
  return [...text.matchAll(/of the ([\d,]+)(?! drawn)/g)].map((m) => Number(m[1].replace(/,/g, '')))
}

test('2(d): a day the bridge cut at 2,000 of 2,209 says one total, 2,209, everywhere', () => {
  const text = replayText(2000, 2209)
  const said = totalsSaid(text)
  assert.ok(said.length >= 1, 'the replay never says how many the day holds: ' + text.slice(0, 400))
  assert.deepEqual([...new Set(said)], [2209], 'the replay states different totals: ' + said.join(', '))
  assert.ok(!/\b2,000\b/.test(text), 'the replay still states 2,000 (the bridge\'s cap) as a total')
})

test('2(d) control: a day read whole says its own total once and consistently', () => {
  const said = totalsSaid(replayText(900, 900))
  assert.ok(said.every((n) => n === 900), said.join(', '))
})
