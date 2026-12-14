// THE TIME PREFERENCE (the filter bar's Time segments): which zone a time is
// READ in, and on which clock. Display only. Every time Crow-Eye stores and
// every time the bridge is sent stays UTC ('YYYY-MM-DD HH:MM:SS', from
// utils/time_utils); this module converts on the way to the screen, and a
// time typed in the chosen zone is converted back to UTC before it is sent.
//
//   zone   'utc'      UTC, as stored
//          'machine'  the evidence machine's own zone, from the case's
//                     registry (TimeZoneInformation, the bridge's
//                     getCaseTimeZone), its daylight-saving rule applied
//                     date by date; unknown -> UTC, and the words say so
//          'mine'     the investigator's own computer (this browser's zone)
//   clock  '24' | '12'
//
// Every converted time names its zone on screen (zoneWords): "UTC",
// "machine time, UTC+02:00", "your time, UTC+01:00". A time is never shown
// in a zone it does not name. Pure: test/timepref.test.mjs holds it.

export const ZONES = [
  { id: 'utc', words: 'UTC', title: 'Times as stored: UTC' },
  { id: 'machine', words: 'Machine', title: "The evidence machine's own time zone, from its registry" },
  { id: 'mine', words: 'Mine', title: "This computer's time zone (the investigator's)" },
]
export const CLOCKS = [
  { id: '24', words: '24h', title: '24-hour clock' },
  { id: '12', words: 'AM/PM', title: '12-hour clock, AM and PM' },
]
// The UBA window's one zone, for every view in it (the story, Replay, the
// Workday, Time in front and the AI agent page), starts at the evidence
// machine's own time (round D152-UBATIME3); a machine zone not known reads
// UTC and says so (offsetAt). The bridge keeps it under a new key, so a UTC
// saved by an older version never pins it (uba_bridge.getTimePref).
export const DEFAULT_PREF = { zone: 'machine', clock: '24' }
// The working day the "Working hours" preset selects, in the chosen zone.
export const WORK_HOURS = { from: 9, to: 17 }

// A preference as it may arrive from the saved setting: anything unknown is
// the default, so a hand-edited setting can never pick a zone that is not one.
export function normalisePref(raw) {
  const p = raw && typeof raw === 'object' ? raw : {}
  return {
    zone: ZONES.some((z) => z.id === p.zone) ? p.zone : DEFAULT_PREF.zone,
    clock: CLOCKS.some((c) => c.id === String(p.clock)) ? String(p.clock) : DEFAULT_PREF.clock,
  }
}

const TS = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/
const pad = (n) => String(n).padStart(2, '0')

// A stored UTC time ('YYYY-MM-DD HH:MM:SS', an ISO string, or a bare day) as
// epoch milliseconds; a number passes through. null for no time.
export function parseUtc(ts) {
  if (typeof ts === 'number') return Number.isFinite(ts) ? ts : null
  const m = TS.exec(String(ts || ''))
  if (!m) return null
  const ms = Date.UTC(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0))
  return Number.isFinite(ms) ? ms : null
}

// Epoch milliseconds as the store's own UTC shape.
export function utcString(ms) {
  const d = new Date(ms)
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} `
    + `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`
}

// ---- the machine's zone ----------------------------------------------------
// machine = getCaseTimeZone(): {known, offset_minutes (standard), name,
// dst: {start, end, delta_minutes} | null}. start is when daylight saving
// begins, in the zone's STANDARD time; end is when it ends, in its DAYLIGHT
// time (Windows' DaylightStart / StandardStart). A rule is {month, dow
// (0 Sunday), occurrence (1-4, 5 = the last), hour, minute, second}.

// The day of the month of the occurrence-th `dow` of a month (5 = the last).
function nthWeekday(year, month, dow, occurrence) {
  const first = new Date(Date.UTC(year, month - 1, 1)).getUTCDay()
  let day = 1 + ((dow - first + 7) % 7) + (Math.min(occurrence, 5) - 1) * 7
  const last = new Date(Date.UTC(year, month, 0)).getUTCDate()
  while (day > last) day -= 7
  return day
}

function ruleInstant(year, rule, offsetMin) {
  const day = nthWeekday(year, rule.month, rule.dow, rule.occurrence)
  return Date.UTC(year, rule.month - 1, day, rule.hour || 0, rule.minute || 0, rule.second || 0)
    - offsetMin * 60000
}

function validRule(r) {
  return r && r.month >= 1 && r.month <= 12 && r.dow >= 0 && r.dow <= 6
    && r.occurrence >= 1 && r.occurrence <= 5
}

// The machine's offset from UTC, in minutes, at instant `ms`; null when the
// machine's zone is not known.
// The rule in force in a calendar year: the year's own Dynamic DST entry
// (machine.years, from Windows' Time Zones\<zone>\Dynamic DST; a year
// outside first..last takes the nearest end's, as Windows does), else the
// static rule. {base, dst}.
export function machineRuleForYear(machine, year) {
  const years = machine && machine.years
  if (years && years.rules && Number.isFinite(Number(years.first)) && Number.isFinite(Number(years.last))) {
    const y = Math.min(Math.max(year, Number(years.first)), Number(years.last))
    const r = years.rules[String(y)]
    if (r && Number.isFinite(Number(r.offset_minutes))) return { base: Number(r.offset_minutes), dst: r.dst || null }
  }
  return { base: Number(machine.offset_minutes), dst: machine.dst }
}

export function machineOffsetAt(machine, ms) {
  if (!machine || !machine.known || !Number.isFinite(Number(machine.offset_minutes))) return null
  const year0 = Number.isFinite(ms) ? new Date(ms + Number(machine.offset_minutes) * 60000).getUTCFullYear() : null
  const { base, dst } = year0 === null ? { base: Number(machine.offset_minutes), dst: machine.dst }
    : machineRuleForYear(machine, year0)
  if (!dst || !validRule(dst.start) || !validRule(dst.end) || !Number.isFinite(ms)) return base
  const delta = Number.isFinite(Number(dst.delta_minutes)) ? Number(dst.delta_minutes) : 60
  const year = new Date(ms + base * 60000).getUTCFullYear()
  const on = ruleInstant(year, dst.start, base)
  const off = ruleInstant(year, dst.end, base + delta)
  const inDst = on < off ? (ms >= on && ms < off) : (ms >= on || ms < off)
  return inDst ? base + delta : base
}

// The zone a time is shown in at instant `ms`: {zone, minutes, fallback}.
// 'machine' with an unknown zone falls back to UTC, and says so (fallback).
export function offsetAt(pref, ms, machine) {
  const p = normalisePref(pref)
  if (p.zone === 'mine') {
    const at = Number.isFinite(ms) ? ms : Date.now()
    return { zone: 'mine', minutes: -new Date(at).getTimezoneOffset() || 0, fallback: false }
  }
  if (p.zone === 'machine') {
    const m = machineOffsetAt(machine, Number.isFinite(ms) ? ms : Date.now())
    if (m === null) return { zone: 'utc', minutes: 0, fallback: true }
    return { zone: 'machine', minutes: m, fallback: false }
  }
  return { zone: 'utc', minutes: 0, fallback: false }
}

// 'UTC+02:00', 'UTC-05:30', 'UTC+00:00'.
export function offsetWords(minutes) {
  const m = Math.round(Number(minutes) || 0)
  const a = Math.abs(m)
  return `UTC${m < 0 ? '-' : '+'}${pad(Math.floor(a / 60))}:${pad(a % 60)}`
}

// The zone in words, as every converted time on screen names it.
export function zoneWords(pref, machine, ms) {
  const o = offsetAt(pref, ms, machine)
  if (o.fallback) return 'UTC (machine zone not known)'
  if (o.zone === 'machine') return `machine time, ${offsetWords(o.minutes)}`
  if (o.zone === 'mine') return `your time, ${offsetWords(o.minutes)}`
  return 'UTC'
}

// The short tag a clock carries beside it: 'UTC', 'UTC+02:00'.
export function zoneTag(pref, machine, ms) {
  const o = offsetAt(pref, ms, machine)
  return o.zone === 'utc' ? 'UTC' : offsetWords(o.minutes)
}

// The wall clock in the chosen zone: {day, h, mi, s}.
export function localParts(ts, pref, machine) {
  const ms = parseUtc(ts)
  if (ms === null) return null
  const d = new Date(ms + offsetAt(pref, ms, machine).minutes * 60000)
  return {
    day: `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`,
    h: d.getUTCHours(), mi: d.getUTCMinutes(), s: d.getUTCSeconds(),
  }
}

// An hour and minute on the chosen clock: '14:03' or '2:03 PM' (noon is
// 12 PM, midnight 12 AM).
export function clockWords(h, mi, s, clock, seconds) {
  const tail = seconds ? `:${pad(s || 0)}` : ''
  if (String(clock) === '12') {
    const ap = h < 12 ? 'AM' : 'PM'
    const h12 = h % 12 === 0 ? 12 : h % 12
    return `${h12}:${pad(mi)}${tail} ${ap}`
  }
  return `${pad(h)}:${pad(mi)}${tail}`
}

// A stored UTC time's clock in the chosen zone and clock. '—' for no time.
// `machine` is getCaseTimeZone()'s answer; a bare number is taken as a
// fixed machine offset in minutes.
export function fmtClock(ts, pref, machine, opts) {
  const m = typeof machine === 'number' ? { known: true, offset_minutes: machine } : machine
  const p = localParts(ts, pref, m)
  if (!p) return '—'
  return clockWords(p.h, p.mi, p.s, normalisePref(pref).clock, opts && opts.seconds)
}

// The day a stored UTC time falls on in the chosen zone ('YYYY-MM-DD').
export function fmtDay(ts, pref, machine) {
  const p = localParts(ts, pref, machine)
  return p ? p.day : ''
}

// A day and clock: '2026-06-12 2:03 PM'.
export function fmtDateTime(ts, pref, machine, opts) {
  const p = localParts(ts, pref, machine)
  if (!p) return '—'
  return `${p.day} ${clockWords(p.h, p.mi, p.s, normalisePref(pref).clock, opts && opts.seconds)}`
}

// ---- the other way: a time typed in the chosen zone, sent as UTC ----------

const WALL = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?$/

// A wall-clock time in the chosen zone ('YYYY-MM-DD HH:MM[:SS]', or the
// datetime-local 'YYYY-MM-DDTHH:MM') as the store's UTC string; '' for
// nothing or a time that is not one. 'mine' asks this computer's zone (a time
// inside a spring-forward gap moves on by the gap, as the clock did); the
// machine's zone is solved against its own daylight-saving rule.
export function localToUtc(wall, pref, machine) {
  const m = WALL.exec(String(wall || '').trim())
  if (!m) return ''
  const [y, mo, d, h, mi, s] = [+m[1], +m[2], +m[3], +m[4], +m[5], +(m[6] || 0)]
  const p = normalisePref(pref)
  if (p.zone === 'mine') {
    const ms = new Date(y, mo - 1, d, h, mi, s).getTime()
    return Number.isFinite(ms) ? utcString(ms) : ''
  }
  const asUtc = Date.UTC(y, mo - 1, d, h, mi, s)
  if (!Number.isFinite(asUtc)) return ''
  if (p.zone === 'machine') {
    const base = machineOffsetAt(machine, asUtc)
    if (base === null) return utcString(asUtc)
    let ms = asUtc - base * 60000
    const again = machineOffsetAt(machine, ms)
    if (again !== base) ms = asUtc - again * 60000
    return utcString(ms)
  }
  return utcString(asUtc)
}

// A stored UTC time as a datetime-local input's value in the chosen zone.
export function utcToLocalInput(ts, pref, machine) {
  const p = localParts(ts, pref, machine)
  if (!p) return ''
  return `${p.day}T${pad(p.h)}:${pad(p.mi)}`
}

export function addDays(day, n) {
  const ms = parseUtc(day)
  if (ms === null) return day
  return utcString(ms + n * 86400000).slice(0, 10)
}

// One day of the chosen zone, midnight to midnight, as UTC: {start, end,
// startMs, endMs, last}. end is the next midnight (exclusive); `last` is the
// day's final second, for a filter's inclusive Until. A daylight-saving day
// is 23 or 25 hours long, and the bounds say so.
export function dayBoundsUtc(day, pref, machine) {
  const start = localToUtc(`${day} 00:00:00`, pref, machine)
  const end = localToUtc(`${addDays(day, 1)} 00:00:00`, pref, machine)
  const startMs = parseUtc(start)
  const endMs = parseUtc(end)
  return { start, end, startMs, endMs, last: utcString(endMs - 1000) }
}

// The working hours of one day in the chosen zone, as a UTC range for the
// filter (Until inclusive).
export function workingHoursUtc(day, pref, machine) {
  const start = localToUtc(`${day} ${pad(WORK_HOURS.from)}:00:00`, pref, machine)
  const endMs = parseUtc(localToUtc(`${day} ${pad(WORK_HOURS.to)}:00:00`, pref, machine))
  return { start, end: utcString(endMs - 1000) }
}

// ---- hour cells in the chosen zone (round MX42, LO3) -----------------------
// The summary's hour cells (heatmap, driver_heatmap) are UTC hours. A view
// that draws days and hours in the chosen zone moves each cell to the zone's
// day and hour of its first minute. With a whole-hour offset that is exact;
// with a half-hour one (UTC+05:30) a UTC hour straddles two zone hours and is
// drawn in the first.

// A UTC (day, hour) as the chosen zone's {day, hour}.
export function zoneHourOf(day, hour, pref, machine) {
  const ms = parseUtc(`${day} ${pad(hour)}:00:00`)
  const p = ms === null ? null : localParts(ms, pref, machine)
  return p ? { day: p.day, hour: p.h } : { day, hour }
}

// Cells {day, hour, events, max_severity?, ...} moved into the chosen zone;
// cells that land in the same zone hour (and the same keyOf, e.g. a driver)
// are added up. Pure.
export function rebinHours(cells, pref, machine, keyOf) {
  const by = new Map()
  for (const c of cells || []) {
    const z = zoneHourOf(c.day, Number(c.hour) || 0, pref, machine)
    const k = `${z.day}|${z.hour}|${keyOf ? keyOf(c) : ''}`
    const prev = by.get(k)
    if (prev) {
      prev.events += Number(c.events) || 0
      if (c.max_severity !== undefined) prev.max_severity = Math.max(prev.max_severity || 0, c.max_severity || 0)
    } else {
      by.set(k, { ...c, day: z.day, hour: z.hour, events: Number(c.events) || 0 })
    }
  }
  return [...by.values()]
}

// One hour of the chosen zone as a UTC range for the filter (Until inclusive).
export function hourRangeUtc(day, hour, pref, machine) {
  const start = localToUtc(`${day} ${pad(hour)}:00:00`, pref, machine)
  const ms = parseUtc(start)
  return { start, end: ms === null ? '' : utcString(ms + 3600000 - 1000) }
}

// The zone day that a filter's [start, end] covers exactly, or null.
export function filterDay(filters, pref, machine) {
  if (!filters || !filters.start || !filters.end) return null
  const day = fmtDay(filters.start, pref, machine)
  if (!day) return null
  const b = dayBoundsUtc(day, pref, machine)
  return b.start === filters.start && b.last === filters.end ? day : null
}
