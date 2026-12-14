// Where the story places an activity, and the sign-in strip's words (round
// UBA-R4, revision 11). Pure: test/ubar4r11.test.mjs holds it. Times arrive
// as stored UTC; `pref` and `machine` are the time preference and the
// machine's zone, as timepref.js takes them.
import { parseUtc, localParts, clockWords, normalisePref, zoneTag } from './timepref.js'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

// '1 Dec 2:17 PM' (or '1 Dec 14:17') for a stored UTC time in the chosen zone.
export function dayClockWords(ts, pref, machine) {
  const p = localParts(ts, pref, machine)
  if (!p) return ''
  const [, mo, d] = p.day.split('-').map(Number)
  return `${d} ${MONTHS[mo - 1]} ${clockWords(p.h, p.mi, p.s, normalisePref(pref).clock)}`
}

// Where an activity sits in the story: {day, ts, since}. With a filter whose
// start lies after the activity's own start (an activity that overlaps the
// filtered days from before them), it sits on the filter's first day,
// clipped to the filter's start, and `since` says its real start ("since
// 1 Dec 2:17 PM"); otherwise it keeps its own day and has no `since`. A day
// outside the filter never gets a section.
export function storyPlace(event, filters, pref, machine) {
  const e = event || {}
  const f = filters || {}
  const own = e.ts_start
  const ownMs = parseUtc(own)
  const startMs = parseUtc(f.start)
  if (ownMs !== null && startMs !== null && ownMs < startMs) {
    const p = localParts(f.start, pref, machine)
    return { day: p ? p.day : '', ts: f.start, since: 'since ' + dayClockWords(own, pref, machine) }
  }
  const p = localParts(own, pref, machine)
  return { day: p ? p.day : '', ts: own, since: '' }
}

// The rows without a time, one more page (round UBA-R4, revision 28, item 1):
// `read(name, json)` is the bridge call, `filters` the view's filter, `prev`
// the list so far ({events, cursor, total}) or null for the first page. Each
// page asks for `timeless: true` with the view's filter and the last page's
// cursor, and adds its rows; with no cursor left it asks nothing.
export const TIMELESS_PAGE = 500

export async function nextTimelessPage(read, filters, prev) {
  if (prev && !prev.cursor) return prev
  const query = { ...(filters || {}), timeless: true, page_size: TIMELESS_PAGE }
  if (prev && prev.cursor) query.cursor = prev.cursor
  const res = await read('getBehaviorEvents', JSON.stringify(query))
  const before = prev ? prev.events : []
  if (!res || res.pending) return prev || { events: [], cursor: null, total: 0 }
  const events = before.concat(res.events || [])
  return { events, cursor: res.next_cursor || null, total: Number(res.total || events.length) }
}

// '18 h 43 m', '43 m'.
function spanWords(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return h ? `${h} h ${m} m` : `${m} m`
}

// The sign-in strip's line: "alice was signed in 2:17 PM → 10:00 PM ·
// UTC+02:00 · 7 h 43 m". An open sign-in says "(no sign-out recorded)" in
// words, never "?". Every part stands between spaces.
export function signInWords(session, pref, machine) {
  const s = session || {}
  const start = s.start_ts
  const clock = normalisePref(pref).clock
  // a sign-in over two or more days says its dates (round UBA-R4, revision
  // 17, J3): '1 Dec 12:17 PM → 2 Dec 5:00 AM'
  const a0 = localParts(start, pref, machine)
  const b0 = s.end_ts ? localParts(s.end_ts, pref, machine) : null
  const dated = Boolean(a0 && b0 && a0.day !== b0.day)
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  const at = (ts) => {
    const p = localParts(ts, pref, machine)
    if (!p) return ''
    const t = clockWords(p.h, p.mi, p.s, clock)
    if (!dated) return t
    const [, mo, dd] = p.day.split('-')
    return `${Number(dd)} ${MONTHS[Number(mo) - 1]} ${t}`
  }
  const end = s.end_ts ? at(s.end_ts) : '(no sign-out recorded)'
  const parts = [`${s.username || 'Someone'} was signed in ${at(start)} → ${end}`]
  const ms = parseUtc(start)
  parts.push(zoneTag(pref, machine, ms === null ? undefined : ms))
  let seconds = s.duration_seconds
  if ((seconds === null || seconds === undefined) && s.end_ts) {
    const a = parseUtc(start)
    const b = parseUtc(s.end_ts)
    if (a !== null && b !== null) seconds = (b - a) / 1000
  }
  if (seconds !== null && seconds !== undefined && Number.isFinite(Number(seconds))) parts.push(spanWords(seconds))
  return parts.join(' · ')
}
