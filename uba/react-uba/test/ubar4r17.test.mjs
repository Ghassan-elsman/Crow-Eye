// Round UBA-R4, revision 17 (2026-12-03), the window's half of real data
// round 3 (J, display). Written by the round's test author, failing first
// against origin/ubar4's latest pushed head (b6c3622), before any fix; locked
// by uba/tests/UBAR4-LOCK.sha256; the terms are uba/tests/UBAR4-TEST-CONTRACT.md
// ("Revision 17"). Pure functions where the rule is logic; source checks for
// JSX and CSS (no DOM here). Synthetic values, the screenshots' shapes.
//   J1  the lane chips show the day's totals from the server
//   J2  carry-overs pinned at 12:00 AM are one collapsed "Continuing from the
//       day before (N)" block at the top
//   J3  a multi-day sign-in shows its dates; an empty logon type is hidden
//   J4  the Replay rail's chart is readable and no control is cut off
//   (the sentences' clock, J's third point, is test_ubar4r17.py's H)
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')
const STORY = read('../src/components/StorylineView.jsx')
const LANES = read('../src/components/ActorLanes.jsx')
const REPLAY = read('../src/components/DayReplay.jsx')
const CSS = read('../src/styles/app.css')

function code(src) {
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

function ruleBody(css, selector) {
  const esc = selector.replace(/[.\-]/g, (c) => '\\' + c)
  const all = [...css.matchAll(new RegExp('(?:^|[}\\s,])' + esc + '\\s*\\{([^}]*)\\}', 'g'))]
  return all.map((m) => m[1]).join(';')
}

const MACHINE = { known: true, offset_minutes: 120, name: 'Egypt Standard Time', dst: null }
const PM = { zone: 'machine', clock: '12' }

// ---- J1 ---------------------------------------------------------------------------------------------------------------

test('J1: the lane chips count the day from the server, never "the activities read so far"', () => {
  assert.ok(!/read so far/.test(code(LANES)), 'ActorLanes says "in the activities read so far"')
  const c = code(STORY)
  const at = c.indexOf('<ActorLanes')
  assert.ok(at > 0, 'ActorLanes is rendered')
  const tag = c.slice(at, c.indexOf('/>', at))
  assert.ok(/\b(summary|totals|byLane|by_lane|counts)=/.test(tag), 'ActorLanes is given the server\'s day totals: ' + tag)
})

// ---- J2 ---------------------------------------------------------------------------------------------------------------

test('J2: carry-overs are one collapsed "Continuing from the day before" block at the top', () => {
  const c = code(STORY)
  const at = c.indexOf('Continuing from the day before')
  assert.ok(at > 0, 'the story names the carry-over block')
  const around = c.slice(Math.max(0, at - 800), at + 200)
  assert.ok(/<details\b|collapsed|setCollapsed|open=\{false\}|aria-expanded/.test(around), 'the block is collapsed')
  const cards = c.indexOf('groups.map(')
  assert.ok(cards < 0 || c.indexOf('Continuing from the day before') < c.indexOf('b.items.map('),
    'the block comes before the day\'s own cards')
})

// ---- J3 ---------------------------------------------------------------------------------------------------------------

// Re-owned 2026-12-10 (the engine baseline round, test_d152_privacy): the sign-in's username is the synthetic 'alice',
// never the build machine's account; the words are the same for any name
test('J3: a sign-in over two days shows its dates', async () => {
  const { signInWords } = await import('../src/story.js')
  const w = signInWords({ username: 'alice', start_ts: '2026-12-01 12:17:00', end_ts: '2026-12-02 05:00:00',
    duration_seconds: 60180, end_basis: 'logoff', logon_type: '2' }, PM, MACHINE)
  assert.match(w, /1 Dec/, w)
  assert.match(w, /2 Dec/, w)
})

test('J3 guard: a sign-in inside one day needs no dates', async () => {
  const { signInWords } = await import('../src/story.js')
  const w = signInWords({ username: 'alice', start_ts: '2026-12-01 08:00:00', end_ts: '2026-12-01 10:00:00',
    duration_seconds: 7200, end_basis: 'logoff', logon_type: '2' }, PM, MACHINE)
  assert.match(w, /^alice was signed in 10:00 AM → 12:00 PM\b/, w)
})

test('J3: an empty logon type gives no label', async () => {
  const { logonTypeLabel } = await import('../src/styles/tokens.js')
  for (const t of ['', null, undefined]) {
    assert.equal(String(logonTypeLabel(t) || '').trim(), '', `logonTypeLabel(${JSON.stringify(t)})`)
  }
  assert.ok(logonTypeLabel('2'), 'a real type still has its label')
})

// ---- J4 ---------------------------------------------------------------------------------------------------------------

test('J4: the Replay chart is drawn at the rail\'s own width, so its lane labels are readable', () => {
  // The SVG's viewBox width W stays at W_DEFAULT (1000) unless the measured width passes a threshold; in the
  // 320 px rail (300 px inside) a 1000-wide chart draws its 12 px labels under 4 px.
  const c = code(REPLAY)
  const def = Number((c.match(/W_DEFAULT\s*=\s*(\d+)/) || [])[1] || 1000)
  const gate = c.match(/if\s*\(\s*w\s*>\s*(\d+)\s*\)\s*setW\(/)
  const railInner = 300
  const usesRail = !gate || Number(gate[1]) < railInner
  const label = Number((ruleBody(CSS, '.rp-lane-t').match(/font-size\s*:\s*([\d.]+)px/) || [])[1] || 0)
  const drawn = usesRail ? label : label * railInner / def
  assert.ok(drawn >= 9, `lane labels draw at ${drawn.toFixed(1)} px in the rail (threshold ${gate && gate[1]}, ` +
    `default width ${def})`)
})

test('J4: the speed choices wrap inside the rail instead of being cut off', () => {
  const seg = ruleBody(CSS, '.replay-rail .seg') + ';' + ruleBody(CSS, '.rp .seg') + ';' + ruleBody(CSS, '.seg')
  assert.ok(/flex-wrap\s*:\s*wrap/.test(seg), 'a .seg in the rail wraps: ' + seg)
})
