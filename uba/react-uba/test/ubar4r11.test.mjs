// Round UBA-R4, revision 11 (2026-12-03), display: the lead's read of the
// real-data screenshots of the desktop window (code d67ef1d). Written by the
// round's test author, failing first against 2d87f99, before any fix; locked
// by uba/tests/UBAR4-LOCK.sha256; the terms are uba/tests/UBAR4-TEST-CONTRACT.md
// ("Revision 11"). Pure functions where the rule is logic (src/story.js, a new
// module the coder adds); source checks where it is JSX or CSS (react-uba's
// tests have no DOM to mount in). Synthetic values, the screenshots' shapes.
//   R11-1  a single-day filter: an event that started the day before sits
//          under the filtered day only, clipped to it, its real start said
//          ("since 1 Dec 2:17 PM"); no day outside the filter gets a section
//   R11-2  the day strip's axis, and its positions, follow the chosen zone
//   R11-3  the sign-in strip's words are spaced and worded; never "?"
//   R11-5  the account badge ("User action") only on the person's lane
//   R11-6  the sticky day header leaves no see-through band above it
//   R11-7  tab counts are neutral; red is for flagged counts only
//   (R11-4, the AI session card's chips, is uba/tests/test_ubar4r11.py)
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8')
const STORY = read('../src/components/StorylineView.jsx')
const STRIP = read('../src/components/DayStrip.jsx')
const CARD = read('../src/components/ActivityCard.jsx')
const TOPBAR = read('../src/components/TopBar.jsx')
const CSS = read('../src/styles/app.css')

// the machine of the screenshots: UTC+02:00, no daylight saving
const MACHINE = { known: true, offset_minutes: 120, name: 'Egypt Standard Time', dst: null }
const PM = { zone: 'machine', clock: '12' }
const H24 = { zone: 'machine', clock: '24' }
// 2 Dec, machine time, as the filter bar sends it (UTC, Until inclusive)
const DEC2 = { start: '2026-12-01 22:00:00', end: '2026-12-02 21:59:59' }

function code(src) {
  // the source without its comments, so a comment's words never pass or fail a check
  return src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1').replace(/\{\s*\}/g, '')
}

function ruleBody(css, selector) {
  const esc = selector.replace(/[.\-]/g, (c) => '\\' + c)
  const all = [...css.matchAll(new RegExp('(?:^|[}\\s,])' + esc + '\\s*\\{([^}]*)\\}', 'g'))]
  return all.map((m) => m[1]).join(';')
}

function cssVar(css, name) {
  const m = css.match(new RegExp('--' + name + '\\s*:\\s*([^;]+);'))
  return m ? m[1].trim() : ''
}

function resolve(css, value) {
  const v = String(value || '').trim()
  const m = v.match(/^var\(\s*--([\w-]+)\s*(?:,[^)]*)?\)$/)
  return m ? cssVar(css, m[1]) : v
}

function isRed(css, value) {
  const v = resolve(css, value).toLowerCase().replace(/\s+/g, '')
  return v === '#ff3b56' || v.startsWith('rgba(255,59,86') || v.startsWith('rgb(255,59,86') || /var\(--red/.test(v)
}

function opaque(css, value) {
  const v = resolve(css, value).toLowerCase().replace(/\s+/g, '')
  if (!v || v === 'transparent' || v === 'none') return false
  if (/^#[0-9a-f]{3}$|^#[0-9a-f]{6}$/.test(v)) return true
  if (/^#[0-9a-f]{8}$/.test(v)) return v.slice(7) === 'ff'
  const m = v.match(/^rgba?\(([^)]*)\)$/)
  if (m) {
    const parts = m[1].split(',')
    return parts.length < 4 || Number(parts[3]) >= 1
  }
  return false
}

// ---- R11-1: an overlapping event in a filtered day ------------------------------------------------------------------

// The screenshot's AI session line: started 1 Dec 14:17 machine time, running into 2 Dec
const SINCE_DEC1 = { event_id: 'ai1', rule_id: 'ai_agent_session', ts_start: '2026-12-01 12:17:00',
  ts_end: '2026-12-02 01:00:00' }
const INSIDE = { event_id: 'in', rule_id: 'program_run', ts_start: '2026-12-02 08:00:00', ts_end: '2026-12-02 08:00:00' }

test('R11-1: in a filtered day an event that started the day before sits under the filtered day, clipped to it', async () => {
  const { storyPlace } = await import('../src/story.js')
  const p = storyPlace(SINCE_DEC1, DEC2, PM, MACHINE)
  assert.equal(p.day, '2026-12-02', JSON.stringify(p))
  assert.equal(p.ts, DEC2.start, 'clipped to the filtered day\'s start: ' + JSON.stringify(p))
})

test('R11-1: its line says its real start', async () => {
  const { storyPlace } = await import('../src/story.js')
  assert.match(storyPlace(SINCE_DEC1, DEC2, PM, MACHINE).since, /since 1 Dec,? 2:17 PM/)
  assert.match(storyPlace(SINCE_DEC1, DEC2, H24, MACHINE).since, /since 1 Dec,? 14:17/)
})

test('R11-1: a range of days never gets a section for a day before it', async () => {
  const { storyPlace } = await import('../src/story.js')
  const range = { start: '2026-11-30 22:00:00', end: '2026-12-03 21:59:59' }       // 1 to 3 Dec, machine time
  const early = { event_id: 'e', ts_start: '2026-11-30 21:00:00', ts_end: '2026-12-01 02:00:00' }   // 30 Nov 23:00
  const p = storyPlace(early, range, PM, MACHINE)
  assert.equal(p.day, '2026-12-01', JSON.stringify(p))
  assert.match(p.since, /since 30 Nov,? 11:00 PM/)
})

test('R11-1 guard: an event that starts inside the filter, or with no filter, keeps its own day and no "since"', async () => {
  const { storyPlace } = await import('../src/story.js')
  const inside = storyPlace(INSIDE, DEC2, PM, MACHINE)
  assert.deepEqual([inside.day, inside.ts, inside.since || ''], ['2026-12-02', INSIDE.ts_start, ''])
  const free = storyPlace(SINCE_DEC1, {}, PM, MACHINE)
  assert.deepEqual([free.day, free.ts, free.since || ''], ['2026-12-01', SINCE_DEC1.ts_start, ''])
})

test('R11-1: the story groups its days by storyPlace, never by an event\'s own start day', () => {
  const c = code(STORY)
  assert.ok(/storyPlace\(/.test(c), 'StorylineView places each event with storyPlace (src/story.js)')
  assert.ok(!/time\.day\(\s*e\.ts_start\s*\)/.test(c), 'no day section from an event\'s own start')
})

// ---- R11-2: the day strip in the chosen zone ------------------------------------------------------------------------

test('R11-2: the day strip names no fixed UTC on its axis or its marks', () => {
  const c = code(STRIP)
  assert.ok(!/['"`][^'"`]*\bUTC\b[^'"`]*['"`]/.test(c), 'DayStrip writes no literal "UTC": the axis says the chosen zone')
  assert.ok(/\.tag\(|zoneTag\(|zoneWords\(/.test(c), 'the axis names the chosen zone (time.tag / zoneTag)')
})

test('R11-2: the day strip places marks by the chosen zone\'s clock, never the stored UTC string', () => {
  const c = code(STRIP)
  assert.ok(!/\.slice\(\s*11\s*,\s*1[36]\s*\)|\.slice\(\s*14\s*,\s*16\s*\)/.test(c),
    'no minute read off the stored UTC text (ts.slice(11, 13) / (14, 16) / (11, 16))')
})

// ---- R11-3: the sign-in strip's words -------------------------------------------------------------------------------

// Re-owned 2026-12-10 (the engine baseline round, test_d152_privacy): the sign-in's username is the synthetic 'alice',
// never the build machine's account; the words are the same for any name
const OPEN = { username: 'alice', start_ts: '2026-12-01 12:17:00', end_ts: null, duration_seconds: 67380,
  end_basis: 'open', logon_type: '2', is_open: true }
const CLOSED = { ...OPEN, end_ts: '2026-12-01 20:00:00', duration_seconds: 27780, end_basis: 'logoff', is_open: false }

test('R11-3: an open sign-in reads in spaced words, with no sign-out recorded said in words', async () => {
  const { signInWords } = await import('../src/story.js')
  const w = signInWords(OPEN, PM, MACHINE)
  assert.match(w, /^alice was signed in 2:17 PM → /, w)
  assert.match(w, /no sign-out recorded/i, w)
  assert.match(w, /UTC\+02:00/, w)
  assert.match(w, /18 h 43 m/, w)
  assert.ok(!/\?/.test(w), '"?" is never an end time: ' + w)
  assert.ok(!/\S→|→\S/.test(w), 'the arrow stands between spaces: ' + w)
  assert.ok(!/[A-Za-z]UTC|UTC\+\d\d:\d\d\d/.test(w), 'the zone stands apart: ' + w)
})

test('R11-3: a closed sign-in names its end on the same clock', async () => {
  const { signInWords } = await import('../src/story.js')
  const w = signInWords(CLOSED, PM, MACHINE)
  assert.match(w, /^alice was signed in 2:17 PM → 10:00 PM\b/, w)
  assert.match(w, /7 h 43 m/, w)
})

test('R11-3: the strip renders those words and never a "?" end', () => {
  const c = code(STORY)
  assert.ok(/signInWords\(/.test(c), 'SessionBand writes its line with signInWords (src/story.js)')
  assert.ok(!/>\s*\?\s*</.test(c), 'no "?" in the sign-in strip')
})

// ---- R11-5: the account badge only on the person's lane -------------------------------------------------------------

test('R11-5: the "User action" badge is drawn only on the person\'s lane', () => {
  const c = code(CARD)
  const at = c.indexOf('{actor.label}')
  if (at < 0) return            // the badge is gone altogether: nothing to guard
  const before = c.slice(Math.max(0, at - 300), at)
  assert.ok(/lane\s*===\s*['"]person['"]|actorOf\(event\)\s*===\s*['"]person['"]/.test(before),
    'the account pill is guarded by the person\'s lane')
})

// ---- R11-6: the sticky day header ------------------------------------------------------------------------------------

function px(body, prop) {
  const m = body.match(new RegExp('(?:^|[;\\s])' + prop + '\\s*:\\s*(-?[\\d.]+)px'))
  return m ? Number(m[1]) : null
}

function padTop(body) {
  const t = px(body, 'padding-top')
  if (t !== null) return t
  const m = body.match(/(?:^|[;\s])padding\s*:\s*(-?[\d.]+)px/)
  return m ? Number(m[1]) : 0
}

test('R11-6: the sticky day header is opaque', () => {
  const body = ruleBody(CSS, '.day-header')
  assert.ok(/position\s*:\s*sticky/.test(body), body)
  const bg = (body.match(/(?:^|[;\s])background(?:-color)?\s*:\s*([^;]+)/) || [])[1]
  assert.ok(opaque(CSS, bg), 'an opaque background: ' + bg)
})

test('R11-6: stuck, the day header leaves no see-through band above it in the scrolling story', () => {
  // .main scrolls with a top padding; a sticky header at top: 0 sticks below that padding, and the cards
  // scroll through the band above it (the screenshot). The header sits at the scroll edge, or covers the band.
  const pad = padTop(ruleBody(CSS, '.main'))
  const top = px(ruleBody(CSS, '.day-header'), 'top')
  const cover = ruleBody(CSS, '.day-header::before')
  const covered = cover && /background/.test(cover) && px(cover, 'height') !== null
    && px(cover, 'height') >= pad + (top || 0)
  assert.ok(((top || 0) + pad) <= 0 || covered,
    `.main padding-top ${pad}px, .day-header top ${top}px: a ${pad + (top || 0)}px band shows the cards through`)
})

// ---- R11-7: tab counts ------------------------------------------------------------------------------------------------

test('R11-7: a tab\'s count is a neutral colour; red is never a plain count\'s', () => {
  const body = ruleBody(CSS, '.tab-badge')
  const bg = (body.match(/(?:^|[;\s])background(?:-color)?\s*:\s*([^;]+)/) || [])[1]
  assert.ok(!isRed(CSS, bg), '.tab-badge is red: ' + bg)
})

test('R11-7: the Sign-ins and What-we-can-see counts carry no red class', () => {
  const c = code(TOPBAR)
  for (const view of ['signins', 'coverage']) {
    const at = c.indexOf(`v.id === '${view}'`)
    assert.ok(at > 0, view + ' badge is rendered')
    const cls = (c.slice(at, at + 200).match(/className=["'{`]+([^"'`}]+)/) || [])[1] || ''
    for (const k of cls.split(/\s+/).filter(Boolean).filter((k) => k !== 'tab-badge')) {
      const kb = ruleBody(CSS, '.tab-badge.' + k) + ';' + ruleBody(CSS, '.' + k)
      const bg = (kb.match(/(?:^|[;\s])background(?:-color)?\s*:\s*([^;]+)/) || [])[1]
      assert.ok(!bg || !isRed(CSS, bg), `${view}'s badge class ${k} is red`)
    }
  }
})
