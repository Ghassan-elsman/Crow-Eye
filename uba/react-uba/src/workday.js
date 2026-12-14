// THE WORKDAY PANEL's pure side (round WD, 2026-11-12): the work-kind colours,
// the strip's geometry, and the shared text (copy) and printed page (PDF /
// print). The words themselves come from the engine (uba/engine/workday.py,
// the bridge's getWorkday); nothing here writes a sentence about the person.
// test/workday.test.mjs holds it.
import { fmtDay, addDays, offsetAt, dayBoundsUtc, utcString } from './timepref.js'
import { part } from './editionParts.js'

// WORK KINDS ARE TOLD APART BY THEIR ROWS, NOT BY HUE. The strip is faceted:
// one labelled row per kind of work, in one neutral work ink, and "Other
// programs" as an outline. A categorical palette was searched with the
// dataviz validator (validate_palette.js, both modes): no four hues - nor
// three - stay clear of the 18 colours that already mean something in this
// window (red, the status colours, the four actor colours, violet, the
// selection blue and the eight action-group tile colours of activityIcons.js)
// while passing the validator; the best pair still sat beside red. So hue is
// left to what it already means, and the kinds are read from their labels
// and their rows (the dataviz rule: past what a palette carries, facet).
// The ink is the window's value white: work time is a measure, and a measure
// carries no hue (tokens.js MEASURE_COLOR); it is not the computer's grey.
export const WORK_INK = { dark: '#e9ecf4', light: '#2b2f36' }
export const WORK_OUTLINE = { dark: '#8c95ab', light: '#52514e' }

// {kindId: {color, outlined}} for the day's kinds (getWorkday's `kinds`).
// Every kind wears the work ink; "other" is an outline.
export function kindColours(kinds, mode = 'dark') {
  const out = {}
  for (const k of kinds || []) {
    out[k.id] = k.id === 'other'
      ? { color: WORK_OUTLINE[mode] || WORK_OUTLINE.dark, outlined: true }
      : { color: WORK_INK[mode] || WORK_INK.dark, outlined: false }
  }
  return out
}

// The days the Workday offers, IN THE ZONE IT SHOWS (its own preference:
// machine by default, or UTC or the reader's own), newest first: every day of
// that zone the case's summary holds activity on. The picker, its arrows and
// the title therefore name the same day.
export function workdayDays(summary, pref, machine) {
  const days = new Set()
  for (const c of (summary && summary.heatmap) || []) {
    if (!c.events) continue
    const h = String(c.hour).padStart(2, '0')
    days.add(fmtDay(`${c.day} ${h}:00:00`, pref, machine))
    days.add(fmtDay(`${c.day} ${h}:59:59`, pref, machine))
  }
  days.delete('')
  return [...days].sort().reverse()
}

// One day before (n = -1) or after (n = 1) in the zone's calendar, within the
// case's first and last day; null past either end.
export function stepDay(day, n, days) {
  if (!day || !(days || []).length) return null
  const next = addDays(day, n)
  const newest = days[0]
  const oldest = days[days.length - 1]
  return next < oldest || next > newest ? null : next
}

const TS = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/
export function utcMs(ts) {
  const m = TS.exec(String(ts || ''))
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0)) : null
}

// A UTC instant's clock in the Workday's zone (a fixed offset for the day):
// '9:00 AM', '12:00 PM', '12:00 AM'; or '09:00'.
export function clockAt(ts, offsetMinutes, clock = '12') {
  const ms = typeof ts === 'number' ? ts : utcMs(ts)
  if (ms === null || !Number.isFinite(ms)) return ''
  const d = new Date(ms + (Number(offsetMinutes) || 0) * 60000)
  const h = d.getUTCHours()
  const mi = String(d.getUTCMinutes()).padStart(2, '0')
  if (String(clock) === '24') return `${String(h).padStart(2, '0')}:${mi}`
  return `${h % 12 === 0 ? 12 : h % 12}:${mi} ${h < 12 ? 'AM' : 'PM'}`
}

// The strip's window: from the hour before the first activity to the hour
// after the last (whole hours of the zone), clipped to the day; the whole day
// when there is nothing. {startMs, endMs, ticks: [{ms, label}]}.
export function stripWindow(w) {
  const lo = utcMs(w && w.bounds && w.bounds.start)
  const hi = utcMs(w && w.bounds && w.bounds.end)
  if (lo === null || hi === null) return null
  const off = Number(w.zone && w.zone.offset_minutes) || 0
  const clock = (w.zone && w.zone.clock) || '12'
  const marks = []
  const h = w.hours || {}
  for (const t of [h.first_active, h.last_active, h.last_record]) if (utcMs(t) !== null) marks.push(utcMs(t))
  for (const s of w.sessions || []) {
    if (utcMs(s.start) !== null) marks.push(Math.max(lo, utcMs(s.start)))
  }
  const HOUR = 3600000
  let start = lo
  let end = hi
  if (marks.length) {
    start = Math.max(lo, lo + Math.floor((Math.min(...marks) - lo) / HOUR) * HOUR - HOUR)
    end = Math.min(hi, lo + Math.ceil((Math.max(...marks) - lo) / HOUR) * HOUR + HOUR)
  }
  const span = end - start
  const step = span > 12 * HOUR ? 3 * HOUR : span > 6 * HOUR ? 2 * HOUR : HOUR
  const ticks = []
  for (let t = start; t <= end; t += step) {
    const label = clockAt(t, off, clock)
    ticks.push({ ms: t, label: String(clock) === '24' ? label : label.replace(':00', '') })
  }
  return { startMs: start, endMs: end, ticks }
}

// x of an instant in [0, 1] across the window (clamped).
export function xOf(win, ts) {
  const ms = typeof ts === 'number' ? ts : utcMs(ts)
  if (!win || ms === null) return 0
  return Math.max(0, Math.min(1, (ms - win.startMs) / (win.endMs - win.startMs)))
}

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ESC[c])

// When the summary was made, on the reader's own clock, said as such.
export function generatedWords(date = new Date()) {
  const p = (n) => String(n).padStart(2, '0')
  const off = -date.getTimezoneOffset()
  const a = Math.abs(off)
  const zone = `UTC${off < 0 ? '-' : '+'}${p(Math.floor(a / 60))}:${p(a % 60)}`
  const h = date.getHours()
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())} `
    + `${h % 12 === 0 ? 12 : h % 12}:${p(date.getMinutes())} ${h < 12 ? 'AM' : 'PM'} (your time, ${zone})`
}

// Where the summary came from when the answer does not say (the engine's
// answer carries its own words: uba_bridge.py getWorkday generated_by)
export const GENERATED_BY = "Generated by Crow-Eye from the machine's records"
const generatedBy = (w) => (w && w.generated_by) || GENERATED_BY

// The plain text "Copy summary" puts on the clipboard: the engine's own text
// and the line saying where it came from. No raw evidence.
export function shareText(w, when) {
  return `${(w && w.text) || ''}\n\n${generatedBy(w)}, ${when || generatedWords()}.`
}

// The one-page printed view (Save as PDF / Print): the summary only - the
// machine, the account, the date, the zone, the generation time and where it
// came from. Light ink on white; plain HTML Qt's QTextDocument prints.
// an item's why line: the full edition's (editionParts.js), none in a copy without it
function whyHtml(why) {
  const f = part('workdayWhyHtml')
  return f ? f(why, esc) : ''
}

export function printHtml(w, when) {
  if (!w) return ''
  const lines = (w.lines || []).map((l) => {
    const t = String(l.text || '')
    const body = t.startsWith(l.label) ? t.slice(String(l.label).length).replace(/^:\s*/, '') : t
    return `<p><b>${esc(l.label)}:</b> ${esc(body)}</p>`
  }).join('\n')
  const worth = (w.worth_a_look || []).map((i) => `<li><b>${esc(i.family_label)}:</b> ${esc(i.text)}`
    + whyHtml(i.why)
    + ((i.steps || []).length ? `<br/>${(i.steps || []).map((s) => `${esc(s.clock)} ${esc(s.text)}`).join('<br/>')}` : '')
    + '</li>').join('\n')
  return `<html><head><meta charset="utf-8"><title>Workday summary</title></head>
<body style="font-family: 'Segoe UI', Arial, sans-serif; font-size: 10.5pt; color: #0b0b0b;">
<h2 style="margin: 0 0 4px 0;">Workday summary</h2>
<p style="margin: 0; color: #52514e;">${esc(w.account || 'The account')}${w.machine ? ' on ' + esc(w.machine) : ''}, ${esc(w.date_words || w.day)}<br/>
Times: ${esc(w.zone && w.zone.words)}<br/>Made ${esc(when || generatedWords())}</p>
<hr/>
${lines}
${worth ? `<h3 style="margin: 10px 0 4px 0;">Worth a look</h3><ul>${worth}</ul>` : ''}
${w.computer ? `<p><b>The computer itself:</b> ${esc(w.computer.text)}</p>` : ''}
<hr/>
<p style="color: #52514e; font-size: 9pt;">${esc(generatedBy(w))}.</p>
</body></html>`
}

// What the "?" beside the work time says (the method, uba/docs/WORKDAY.md);
// shown on the panel only, never in the report.
export function workTimeMethod(idleMinutes = 10) {
  return `Actual work time is the time with keyboard or mouse input. It stops at the last input once `
    + `${idleMinutes} minutes pass with none, and starts again at the next input. Windows records input per `
    + `program in stretches, not per key: a stretch counts whole only when no ${idleMinutes}-minute gap could `
    + `fit inside it, otherwise only its seconds of input count. A locked screen or a sign-out is not work.`
}

// When an app's calls were, for its Time in front row (round D152-UBATIME3):
// 'about 9:05–11:40 AM', each call its own range ('about 9:05–10:30 AM and
// 11:00–11:40 AM'). `calls` is the engine's [{start, end}] in UTC, placed as the
// Workday places them (workday.call_spans); `clock(ts)` reads a UTC time in
// the window's one zone (useTime().clock). '' when there is no call.
export function callRanges(calls, clock) {
  const ranges = (calls || []).filter((c) => c && c.start && c.end).map((c) => {
    const a = String(clock(c.start)), b = String(clock(c.end))
    const am = / (AM|PM)$/.exec(a), bm = / (AM|PM)$/.exec(b)
    const from = am && bm && am[1] === bm[1] ? a.slice(0, -3) : a
    return a === b ? a : `${from}–${b}`
  })
  if (!ranges.length) return ''
  const all = ranges.length > 1
    ? `${ranges.slice(0, -1).join(', ')} and ${ranges[ranges.length - 1]}` : ranges[0]
  return `about ${all}`
}

// The account a day view is about (round D152-UBATIME3, M1): the person the
// filter names (a SID first, else a name), '' for none. The Workday and Time
// in front ask for the same one, so their figures are the same account's.
export function workdayPerson(filters) {
  const f = filters || {}
  return (f.actor_sids && f.actor_sids[0]) || (f.actors && f.actors[0]) || ''
}

// The reader's own zone through one day, for the Workday's request (round
// D152-UBATIME3, L3): the offset at the day's midnight and each change within
// the day, found to the minute, so a daylight-saving day is read as Time in
// front reads it (dayBoundsUtc, the browser's own conversion).
export function mineZone(day, machine) {
  const pref = { zone: 'mine' }
  const at = (ms) => offsetAt(pref, ms, machine).minutes
  const b = dayBoundsUtc(day, pref, machine)
  const out = { offset_minutes: at(b.startMs), offset_changes: [] }
  if (!Number.isFinite(b.startMs) || !Number.isFinite(b.endMs)) return out
  let prev = out.offset_minutes
  for (let t = b.startMs; t < b.endMs; t += 3600000) {
    const t1 = Math.min(t + 3600000, b.endMs - 1)
    if (at(t1) === prev) continue
    let lo = t, hi = t1                     // prev at lo, a new offset at hi
    while (hi - lo > 60000) {
      const mid = lo + Math.floor((hi - lo) / 120000) * 60000
      if (mid <= lo) break
      if (at(mid) === prev) lo = mid
      else hi = mid
    }
    prev = at(hi)
    out.offset_changes.push({ at: utcString(hi), minutes: prev })
  }
  return out
}

// The engine's own words for a length of time (uba/engine/workday.py), so the
// day card's bars say exactly what its text says (round D152-DAYBARS): the
// bars had their own minutes, "1 min" for 31 s and "not active" under 30 s.

// Python's round(): to the nearest whole number, a half to the even one.
function roundHalfEven(x) {
  const f = Math.floor(x)
  const d = x - f
  if (d > 0.5) return f + 1
  if (d < 0.5) return f
  return f % 2 === 0 ? f : f + 1
}

function seconds(s) {
  const n = Number(s)
  return Number.isFinite(n) && n > 0 ? n : 0
}

// workday.py duration_words: 'under a minute', '37 min', '2 h', '2 h 50 min'
// (to the nearest minute, a half up).
export function durationWords(s) {
  const m = Math.floor(seconds(s) / 60 + 0.5)
  if (m < 1) return 'under a minute'
  if (m < 60) return `${m} min`
  const h = Math.floor(m / 60)
  const mm = m % 60
  return mm ? `${h} h ${mm} min` : `${h} h`
}

// workday.py seconds_words: whole seconds (Python's round) under a minute
// ('34 s'), durationWords from there.
export function secondsWords(s) {
  const n = roundHalfEven(seconds(s))
  return n < 60 ? `${n} s` : durationWords(n)
}

// workday.py _app_words' active phrase: '<secondsWords> active', and
// 'not active' only when there was no active use at all.
export function appActiveWords(s) {
  return roundHalfEven(seconds(s)) > 0 ? `${secondsWords(s)} active` : 'not active'
}
