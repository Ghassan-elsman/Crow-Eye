// The Workday panel's pure side (src/workday.js): the work-kind colours, the
// strip's window, the clock, and the copied text and printed page. The day
// itself is the engine's, on a public synthetic morning (uba/tests/fixtures/workday_public_day.json,
// `expected`; round D152-SLIM2, M3).
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  WORK_INK, WORK_OUTLINE, kindColours, clockAt, stripWindow, xOf, shareText, printHtml,
  workTimeMethod, GENERATED_BY,
} from '../src/workday.js'

const fixture = JSON.parse(readFileSync(new URL('../../tests/fixtures/workday_public_day.json', import.meta.url), 'utf8'))
const W = fixture.expected
const IDLE = /not working|idle|\bbreak|locked|lock screen|sign-in or lock|paused|\(time with|minutes with none/i

// OKLab distance x100, as the dataviz validator measures it.
function lab(hex) {
  const n = parseInt(hex.slice(1), 16)
  const c = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((x) => { x /= 255; return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4 })
  const l = Math.cbrt(0.4122214708 * c[0] + 0.5363325363 * c[1] + 0.0514459929 * c[2])
  const m = Math.cbrt(0.2119034982 * c[0] + 0.6806995451 * c[1] + 0.1073969566 * c[2])
  const s = Math.cbrt(0.0883024619 * c[0] + 0.2817188376 * c[1] + 0.6299787005 * c[2])
  return [0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s, 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s]
}
const dE = (a, b) => { const p = lab(a), q = lab(b); return 100 * Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]) }

// Chroma in OKLCH, x100: under 3 reads as grey (no hue to collide with).
const chroma = (hex) => { const p = lab(hex); return 100 * Math.hypot(p[1], p[2]) }

test('the work kinds take no hue: one neutral ink, the rows tell them apart', () => {
  const taken = ['#ff3b56', '#34e0a1', '#f0a93b', '#4f8eff', '#22d3ee', '#e879f9', '#525b72', '#2861eb', '#8b8cf8',
    '#b18334', '#8056a0', '#249e02', '#bb68bb', '#a74f21', '#00a084', '#8455f8', '#6e7604', '#9aa3b8']
  for (const mode of ['dark', 'light']) {
    assert.ok(chroma(WORK_INK[mode]) < 3, `${mode} ink ${WORK_INK[mode]} has a hue`)
    for (const t of taken) assert.ok(dE(WORK_INK[mode], t) >= 15, `${WORK_INK[mode]} vs ${t}`)
  }
  const c = kindColours([{ id: 'messaging' }, { id: 'web' }, { id: 'other' }], 'dark')
  assert.equal(c.messaging.color, WORK_INK.dark)
  assert.equal(c.web.color, WORK_INK.dark)
  assert.ok(c.other.outlined && c.other.color === WORK_OUTLINE.dark)
})

test('noon and midnight on the AM/PM clock, in the day\'s zone', () => {
  assert.equal(clockAt('2026-11-12 10:00:00', 120), '12:00 PM')
  assert.equal(clockAt('2026-11-11 22:00:00', 120), '12:00 AM')
  assert.equal(clockAt('2026-11-12 09:39:00', 120), '11:39 AM')
  assert.equal(clockAt('2026-11-12 22:05:00', 120, '24'), '00:05')
})

test('the strip spans the hour around the day\'s activity, in machine time', () => {
  const win = stripWindow(W)
  assert.equal(clockAt(win.startMs, 120), '7:00 AM')
  assert.equal(clockAt(win.endMs, 120), '1:00 PM')
  assert.equal(win.ticks[0].label, '7 AM')
  assert.ok(xOf(win, W.hours.first_active) > 0 && xOf(win, W.hours.last_active) < 1)
})

test('the copied text and the printed page carry the summary and where it came from, and no idle lines', () => {
  const text = shareText(W, '2026-11-12 4:05 PM (your time, UTC+02:00)')
  assert.ok(text.startsWith('Workday summary\nAnalyst on WORKSTATION-02, Thursday 12 November 2026'))
  // Re-taken 2026-12-13 (round D152-UBAFACTS, 90d519f): a sign-in is the person's act, so the
  // first activity is the 8:26 AM sign-in, before the first input at 8:31 AM
  assert.ok(text.includes('Actual work time: 51 min. First activity at 8:26 AM'))
  assert.ok(text.endsWith(`${GENERATED_BY}, 2026-11-12 4:05 PM (your time, UTC+02:00).`))
  assert.ok(!IDLE.test(text), text)
  const html = printHtml(W, 'now')
  for (const want of ['WORKSTATION-02', 'Analyst', 'Thursday 12 November 2026', 'computer time, Egypt, UTC+02:00',
    'Made now', GENERATED_BY, '<b>Actual work time:</b> 51 min.']) assert.ok(html.includes(want), want)
  assert.ok(!IDLE.test(html.replace(/<[^>]+>/g, ' ')))
  assert.ok(!html.includes('evidence_json') && !html.includes('event_ids'), 'no raw evidence')
})

test('the method is on the panel only', () => {
  assert.match(workTimeMethod(10), /10 minutes pass with none/)
  assert.ok(!printHtml(W, 'now').includes(workTimeMethod(10)))
})

test('the picker, its arrows and the title name the same day, in the zone shown', async () => {
  const { workdayDays, stepDay } = await import('../src/workday.js')
  const machine = { known: true, offset_minutes: 120, name: 'Egypt Standard Time' }
  // 23:00-23:59 UTC on the 11th is 1 AM on the 12th in machine time.
  const summary = { heatmap: [{ day: '2026-11-11', hour: 23, events: 4 }, { day: '2026-11-10', hour: 9, events: 2 }] }
  assert.deepEqual(workdayDays(summary, { zone: 'machine' }, machine), ['2026-11-12', '2026-11-10'])
  assert.deepEqual(workdayDays(summary, { zone: 'utc' }, machine), ['2026-11-11', '2026-11-10'])
  const days = workdayDays(summary, { zone: 'machine' }, machine)
  assert.equal(stepDay('2026-11-12', -1, days), '2026-11-11')
  assert.equal(stepDay('2026-11-12', 1, days), null)
  assert.equal(stepDay('2026-11-10', -1, days), null)
  // The fixture's answer is the machine day its title names.
  assert.equal(W.day, '2026-11-12')
  assert.equal(W.zone.kind, 'machine')
  assert.ok(W.date_words.startsWith('Thursday 12 November'))
})
