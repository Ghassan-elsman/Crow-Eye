// REPLAY THE DAY: the places, orders and words the replay draws, pure, so
// test/replay.test.mjs holds what each motion MEANS without a page. Ported
// from Crow-Eye Sentinel's console (the day replay),
// for the desktop's own data: the activities of one day come from the bridge
// slot getDayEvents (the story's filters applied), the sign-ins from
// getSessions, and the keyboard and mouse band from the day's own `input`
// activities. The drawing is components/DayReplay.jsx.
//
// A "day" is the chosen zone's midnight to midnight (timepref.dayBoundsUtc),
// so it can be 23 or 25 hours long; every place on the axis is SECONDS SINCE
// THAT MIDNIGHT, and every clock on screen is the instant's own clock in the
// chosen zone, named.
//
// NOTHING IS COUNTED HERE. The replay places the activities it was sent and
// says how many it drew of how many the bridge counted.

import { DRIVER_GROUPS, ACTOR_COLOR, actorOf, groupOf, isFlagged, activityLabel, isUserType } from './styles/tokens.js'
import { parseUtc } from './timepref.js'

// Activities drawn in one day (round D152-UBAFACTS, #7): the whole day, never
// only its first hours. Every activity at notable severity or above is drawn;
// the routine ones are thinned evenly across the day, hour by hour, to about
// this many (at least REPLAY_MAX / 2 routine ones beside many notable ones),
// and the thinning is said. Every activity stays in the story.
export const REPLAY_MAX = 600
// The notable activities drawn at most (round D152-UBAFACTS review, 4): every
// suspicious and critical one is drawn; a day with more notable ones than
// this draws them evenly across its hours and says how many it left out.
export const REPLAY_NOTABLE_MAX = 1500
// The span each hour of thinning covers, in seconds of the day.
export const THIN_BUCKET_S = 3600
const SEVERITY_RANK = { routine: 0, notable: 1, suspicious: 2, critical: 3 }

// Whether an activity is at notable severity or above.
export function isNotable(e) {
  return (SEVERITY_RANK[e && e.severity] || 0) >= 1
}

// Whether an activity is suspicious or critical: always drawn.
export function isFlaggedSeverity(e) {
  return (SEVERITY_RANK[e && e.severity] || 0) >= 2
}

// Keep about `budget` of `list` (items with `t`, seconds of the day, in time
// order), the same share of every hour: each hour keeps its first item and
// then every `step`-th, with the smallest step that fits the budget.
// Returns {kept, step}; step 1 when everything fits.
export function thinEvenly(list, budget, bucketS = THIN_BUCKET_S) {
  const items = list || []
  if (items.length <= budget) return { kept: items.slice(), step: 1 }
  const per = new Map()
  for (const it of items) {
    const b = Math.floor((it.t || 0) / bucketS)
    per.set(b, (per.get(b) || 0) + 1)
  }
  const fits = (step) => {
    let n = 0
    for (const c of per.values()) n += Math.ceil(c / step)
    return n <= budget
  }
  let step = Math.max(2, Math.ceil(items.length / Math.max(1, budget)))
  while (!fits(step) && step < items.length) step += 1
  const seen = new Map()
  const kept = []
  for (const it of items) {
    const b = Math.floor((it.t || 0) / bucketS)
    const i = seen.get(b) || 0
    seen.set(b, i + 1)
    if (i % step === 0) kept.push(it)
  }
  return { kept, step }
}
// How fast the playhead sweeps the day, in seconds of the day per second.
export const REPLAY_SPEEDS = [
  { key: '15m', words: '15 min a second', perSecond: 900 },
  { key: '1h', words: '1 hour a second', perSecond: 3600 },
  { key: '4h', words: '4 hours a second', perSecond: 14400 },
]
export const REPLAY_SPEED = '1h'
// The narrowest span a drag zooms to, and the span Z zooms to.
export const ZOOM_MIN_S = 15 * 60
export const ZOOM_HOUR_S = 2 * 3600
// "Lanes: person": one lane per person, the busiest first, at most this many;
// the rest share "Other people".
export const PERSON_LANES_MAX = 8

// "Lanes: who did it": the five lanes in their order, "not decided" last
// (round 7, R1). Each lane's colour is its lane's - a mark, an outline or
// text, never a fill.
export const DRIVER_LANES = DRIVER_GROUPS.map((g) => ({ key: g.key, words: g.label, color: g.color }))

// The lane of an activity ('person', 'ai', 'apps', 'computer', 'undecided'):
// the store's own, the card's (tokens actorOf): no stored lane is not
// decided, and "ai" only on the AI tool's own session record (round 11).
// Where the feed carries the lane Python computed (getDayEvents' "lane",
// event_store.stored_lane), that lane is drawn as it is, never worked out
// again (round UBA-R4, revision 5, ruling 2).
export function driverLane(e) {
  const lane = e && e.lane
  if (typeof lane === 'string' && DRIVER_LANES.some((l) => l.key === lane)) return lane
  return actorOf(e || {})
}

// The person an activity names: the account the evidence itself names (an
// actor of type User). A signed-in account is context, never the person who
// acted, so it does not make a lane. {key, words, sid} or null.
export function personOf(e) {
  if (!e || !isUserType(e.actor_type) || !e.actor_name) return null
  const sid = e.actor_sid || ''
  return { key: sid ? 'sid:' + sid : 'name:' + e.actor_name, words: e.actor_name, sid }
}

// The lanes of "Lanes: person" for these activities: the PERSON_LANES_MAX
// people with the most activities (then by name), "Other people" for the
// rest, "No person named" for activities that name none.
export function personLanes(events) {
  const by = new Map()
  let none = 0
  for (const e of events || []) {
    const p = personOf(e)
    if (!p) { none += 1; continue }
    const cur = by.get(p.key) || { ...p, n: 0 }
    cur.n += 1
    by.set(p.key, cur)
  }
  const ranked = [...by.values()].sort((a, b) => (b.n - a.n) || a.words.localeCompare(b.words))
  const lanes = ranked.slice(0, PERSON_LANES_MAX).map((p) => ({
    key: p.key, words: p.words, sid: p.sid, color: ACTOR_COLOR.people,
  }))
  const rest = ranked.slice(PERSON_LANES_MAX)
  if (rest.length) {
    lanes.push({ key: 'others', words: `Other people (${rest.length})`, color: ACTOR_COLOR.people,
      members: rest.map((p) => p.words) })
  }
  if (none) lanes.push({ key: 'none', words: 'No person named', color: ACTOR_COLOR.unknown })
  return lanes
}

// One day ready to replay. `win` is {startMs, endMs} (the day's UTC bounds);
// opts: {mode: 'driver' | 'person', sessions, clockAt(ms) -> words with the
// zone, labelOf(e), total (the day's count from the bridge), routineTotal
// (the day's routine activities, the bridge's routine_total), and for the slim
// edition (edition.js) lanes: [{key, label, color}] with laneOf(e) -> key,
// which replace the lanes of who did it}. Returns {items, lanes, sessions,
// input, read, span, thinned: {step, routineTotal, routineShown} | null, cut}.
// An item is {id, t, end, lane, laneKey, actor, color, flagged, severity,
// group, label, words, e}; t and end are seconds since the day's midnight.
export function replayModel(events, win, opts) {
  const o = opts || {}
  const slim = Array.isArray(o.lanes) && o.lanes.length > 0 && typeof o.laneOf === 'function'
  const mode = !slim && o.mode === 'person' ? 'person' : 'driver'
  const LANES = slim ? o.lanes.map((l) => ({ key: l.key, words: l.label || l.words, color: l.color })) : DRIVER_LANES
  const laneOf = slim ? o.laneOf : driverLane
  const clockAt = o.clockAt || ((ms) => new Date(ms).toISOString().slice(11, 16) + ' UTC')
  const labelOf = o.labelOf || ((e) => activityLabel(e.activity))
  const startMs = win && win.startMs
  const endMs = win && win.endMs
  const span = Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs
    ? (endMs - startMs) / 1000 : 86400
  const inDay = (ms) => ms !== null && ms >= startMs && ms < endMs

  const input = []
  const timed = []
  for (const e of events || []) {
    const ms = parseUtc(e && e.ts_start)
    if (!inDay(ms)) continue
    const endAt = parseUtc(e.ts_end)
    const t = (ms - startMs) / 1000
    const end = endAt !== null && endAt > ms ? Math.min(span, (endAt - startMs) / 1000) : null
    if (e.activity === 'input') {
      input.push({ id: e.event_id, from: t, to: end === null ? t : end, words: e.description || 'Keyboard and mouse input' })
      continue
    }
    timed.push({ e, ms, t, end })
  }
  const lanes = mode === 'person' ? personLanes(timed.map((x) => x.e)) : LANES
  const laneIndex = new Map(lanes.map((l, i) => [l.key, i]))
  const named = new Set(lanes.filter((l) => l.key.startsWith('sid:') || l.key.startsWith('name:')).map((l) => l.key))

  const all = timed.map(({ e, ms, t, end }) => {
    const actor = laneOf(e)
    let laneKey = actor
    if (mode === 'person') {
      const p = personOf(e)
      laneKey = !p ? 'none' : named.has(p.key) ? p.key : 'others'
    }
    const flagged = isFlagged(e)
    const label = labelOf(e)
    const actorLane = LANES.find((l) => l.key === actor) || LANES[LANES.length - 1]
    const actorWords = actorLane.words
    return {
      id: e.event_id, t, end, lane: laneIndex.has(laneKey) ? laneIndex.get(laneKey) : lanes.length - 1,
      laneKey, actor, color: actorLane.color,
      flagged, severity: e.severity || null, group: groupOf(e.activity), label,
      words: `${clockAt(ms)}, ${label}: ${e.description || 'an activity'} (${actorWords}`
        + `${flagged ? ', needs review' : ''})`,
      e,
    }
  })
  const order = (a, b) => (a.t - b.t) || String(a.id).localeCompare(String(b.id))
  all.sort(order)
  // The whole day (round D152-UBAFACTS, #7 and its review): every suspicious
  // and critical activity, the notable ones (evenly, past
  // REPLAY_NOTABLE_MAX), and the routine ones thinned evenly across the
  // day's hours
  const flaggedRows = all.filter((i) => isFlaggedSeverity(i.e))
  const notableRows = all.filter((i) => isNotable(i.e) && !isFlaggedSeverity(i.e))
  const routine = all.filter((i) => !isNotable(i.e))
  const notableThin = thinEvenly(notableRows, REPLAY_NOTABLE_MAX)
  const notable = flaggedRows.concat(notableThin.kept)
  const budget = Math.max(REPLAY_MAX - notable.length, Math.floor(REPLAY_MAX / 2))
  const thin = thinEvenly(routine, budget)
  const items = thin.step > 1 || notableThin.step > 1 ? notable.concat(thin.kept).sort(order) : all

  const sessions = []
  for (const s of o.sessions || []) {
    const a = parseUtc(s && s.start_ts)
    if (a === null) continue
    const endTs = s.end_ts || s.context_end_ts
    const b = parseUtc(endTs)
    const from = Math.max(0, (a - startMs) / 1000)
    const to = b === null ? span : Math.min(span, (b - startMs) / 1000)
    if (a >= endMs || to <= from || (b !== null && b <= startMs)) continue
    sessions.push({ from, to, who: s.username || s.name || 'someone', open: !s.end_ts })
  }
  // The day's own count: the bridge sends every notable activity and the
  // routine ones thinned (uba_bridge.getDayEvents) with the day's `total`
  // (keyboard and mouse stretches included) and `routine_total`, so the cut
  // states that total, the same one the header states, not what was read.
  const told = Number(o.total)
  const dayTotal = Number.isFinite(told) ? Math.max(all.length, told - input.length) : all.length
  const toldRoutine = Number(o.routineTotal)
  const routineTotal = Number.isFinite(toldRoutine) && toldRoutine >= routine.length
    ? toldRoutine : Math.max(routine.length, dayTotal - flaggedRows.length - notableRows.length)
  const routineShown = items.length - notable.length
  const thinned = routineTotal > routineShown && routineShown > 0
    ? { step: Math.max(2, Math.round(routineTotal / routineShown)), routineTotal, routineShown }
    : null
  // the notable (and, past the bridge's ceiling, suspicious or critical)
  // activities of the day not drawn: the bridge's per-class totals when sent
  const atLeast = (v, read) => (Number.isFinite(Number(v)) && Number(v) >= read ? Number(v) : read)
  const notableMissing = atLeast(o.notableTotal, notableRows.length) - notableThin.kept.length
  const flaggedMissing = atLeast(o.flaggedTotal, flaggedRows.length) - flaggedRows.length
  const fmt = (n) => n.toLocaleString('en-US')
  const left = (flaggedMissing > 0 ? `${fmt(flaggedMissing)} suspicious or critical events not drawn; ` : '')
    + (notableMissing > 0 ? `${fmt(notableMissing)} notable events not drawn; ` : '')
  let cut = null
  if (thinned || left) {
    cut = `Drawn: ${fmt(items.length)} of the ${fmt(dayTotal)} activities of this day, across the whole day: `
      // never "every suspicious and critical one" when some were not sent
      // (the bridge spreads them over the day past its ceiling)
      + (flaggedMissing > 0
        ? `${fmt(flaggedRows.length)} suspicious or critical ones spread evenly over the day, `
          + 'and the notable and routine ones evenly'
        : left ? 'every suspicious and critical one, and the notable and routine ones evenly'
          : 'every notable one, and the routine ones evenly')
      + (thinned ? ` (routine events thinned: 1 in ${thinned.step} shown)` : '') + '. '
      + (left ? `${left.charAt(0).toUpperCase()}${left.slice(1)}see the event list. ` : '')
      + 'Every one is in the story below.'
  } else if (items.length < dayTotal) {
    cut = `Drawn: ${fmt(items.length)} of the ${fmt(dayTotal)} activities of this day; every one is in the story below.`
  }
  return { items, lanes, sessions, input, read: all.length, span, thinned, notableMissing, flaggedMissing, cut }
}

// The last item at or before second `t`, or -1 before the first: the
// activity the story follows.
export function replayIndex(items, t) {
  let lo = 0
  let hi = (items || []).length - 1
  let at = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (items[mid].t <= t) { at = mid; lo = mid + 1 } else hi = mid - 1
  }
  return at
}

// Where a step moves the playhead: to the next activity after `t`, or the
// one before the current; null when there is none that way.
export function stepTo(items, t, dir) {
  const list = items || []
  if (dir > 0) { const n = list.find((x) => x.t > t); return n ? n.t : null }
  const i = replayIndex(list, t)
  const cur = i >= 0 ? list[i] : null
  if (cur && cur.t < t) return cur.t
  for (let k = i - 1; k >= 0; k--) if (list[k].t < t) return list[k].t
  return null
}

// The next activity of an action group after `t` (Next sign-in, Next
// device, ...): its time, or null.
export function nextOfGroup(items, t, group) {
  const n = (items || []).find((x) => x.t > t && x.group === group)
  return n ? n.t : null
}

// The playhead after `ms` of play at `perSecond`, held at the range's end
// (`done` then).
export function advance(t, ms, perSecond, range) {
  const to = range && Number.isFinite(range.to) ? range.to : 86400
  const next = Math.min(to, t + (Math.max(0, ms) / 1000) * perSecond)
  return { t: next, done: next >= to }
}

// The ticks of an axis over [from, to]: every 3 h over a day, every hour over
// a few, every 15 min under three hours. `wordsAt(s)` names each in the
// chosen zone and clock.
export function replayTicks(range, wordsAt, span) {
  const from = (range && range.from) || 0
  const to = range && Number.isFinite(range.to) ? range.to : 86400
  const end = Number.isFinite(span) ? span : 86400
  const width = to - from
  const step = width > 8 * 3600 ? 3 * 3600 : width > 3 * 3600 ? 3600 : 900
  const out = []
  for (let s = Math.ceil(from / step) * step; s <= to && s <= end; s += step) {
    out.push({ s, words: wordsAt ? wordsAt(s) : String(s) })
  }
  return out
}

// The span a drag from a to b (shares of the axis) zooms to, or null for a
// click or a span under ZOOM_MIN_S.
export function brushSpan(range, a, b, span) {
  const from = (range && range.from) || 0
  const to = range && Number.isFinite(range.to) ? range.to : 86400
  const lo = Math.min(a, b)
  const hi = Math.max(a, b)
  const s = Math.round(from + lo * (to - from))
  const e = Math.round(from + hi * (to - from))
  if (e - s < ZOOM_MIN_S) return null
  return { from: Math.max(0, s), to: Math.min(Number.isFinite(span) ? span : 86400, e) }
}

// The two hours around second `t`, inside the day.
export function hourAround(t, span) {
  const end = Number.isFinite(span) ? span : 86400
  const from = Math.max(0, Math.min(end - ZOOM_HOUR_S, Math.round(t - ZOOM_HOUR_S / 2)))
  return { from, to: Math.min(end, from + ZOOM_HOUR_S) }
}

// What the readout says at the playhead. `clockAt(s)` names second s.
export function replayStatus(model, t, playing, clockAt) {
  const items = (model && model.items) || []
  const words = clockAt || ((s) => String(Math.round(s)))
  const i = replayIndex(items, t)
  const at = words(t)
  if (!items.length) return `${at}: no activity with a time on this day matches the filters.`
  if (i < 0) return `${at}: before the first activity of the day, at ${words(items[0].t)}.`
  return `${at}${playing ? ', playing' : ''}: activity ${i + 1} of the ${items.length} drawn. ${items[i].words}`
}
