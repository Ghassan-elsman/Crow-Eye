// The User Behavior window's filter state, pure (round UA's re-review): what
// the window starts with, what each story tile and the drivers tab's opener
// set, the chips the filter bar shows, its count and Reset all. Kept apart
// from the components so a tile can never leave another tile's filter behind
// (Windows' lane, then the person's, used to keep own_kinds) and the rules
// are tested without a browser. The full edition's words for its lanes are
// its own (editionParts.js).
import { ACTOR_COLOR } from './styles/tokens.js'
import { word } from './editionParts.js'

// actor_sids: the person key (one SID matches every name that person had).
// own_kinds: Windows' own work ('windows') or an application's own ('app'),
// the store's own label (event_store own_kinds), never a class.
// lanes: the row's one lane (person, ai, computer, apps, undecided; the
// store's actor column, round 6), what every tile counts and opens.
export const EMPTY_FILTERS = Object.freeze({
  actors: [], actor_sids: [], apps: [], rules: [], classes: [], severities: [],
  activities: [], confidences: [], search: '', start: '', end: '',
  drivers: [], app_states: [], own_kinds: [], lanes: [],
  include_session_user: false, order: 'desc',
})

// The labels of work no person drove, as the filter bar and the tiles say them.
export const OWN_KIND_WORDS = { windows: word('windows_itself', 'Windows'), app: word('apps_by_themselves', 'Apps') }
// The lanes, as the filter bar says them. The AI lane holds only the AI
// tools' own session records (round 11, R11-9): its words say so.
// The held lane is its own key (round UBA-R4, revision 21, item 16).
export const LANE_WORDS = { person: word('a_person_did', 'Person'), ai: 'AI agents (own session records)',
  computer: word('windows_itself', 'Windows'), apps: word('apps_by_themselves', 'Apps'), undecided: 'Not decided',
  held: word('held_for_review', 'Held') }
// The slim edition's two lanes (edition.js, uba/edition.py SLIM_LANES): the
// AI agent's own session records, and everything else.
export const SLIM_LANE_WORDS = { ai: 'AI agent', other: 'Other' }

// The story's tiles, each counting exactly what its press opens: the row's
// LANE (the store's summary by_lane: the row's one lane), never its class
// or its label alone (round 6, R4 and one count), the same number the
// Workday and the console give. Every patch names classes, severities,
// own_kinds and lanes, so a press replaces all four.
export function statTiles(summary) {
  const s = summary || {}
  const bySev = Object.fromEntries((s.by_severity || []).map((x) => [x.severity, x.events]))
  const byLane = Object.fromEntries((s.by_lane || []).map((x) => [x.actor, x.events]))
  const total = (s.by_class || []).reduce((a, x) => a + (x.events || 0), 0)
  const flagged = (bySev.suspicious || 0) + (bySev.critical || 0)
  const none = { classes: [], severities: [], own_kinds: [], lanes: [] }
  return [
    { n: total, l: 'Total events', patch: { ...none } },
    { n: byLane.person || 0, l: LANE_WORDS.person, color: ACTOR_COLOR.people,
      patch: { ...none, lanes: ['person'] } },
    { n: byLane.computer || 0, l: LANE_WORDS.computer, color: ACTOR_COLOR.computer, icon: 'chip',
      patch: { ...none, lanes: ['computer'] } },
    { n: byLane.apps || 0, l: 'Programs and apps', color: ACTOR_COLOR.apps,
      patch: { classes: [], severities: [], own_kinds: [], lanes: ['apps'] } },
    { n: flagged, l: 'Needs review', color: flagged ? '#ff3b56' : undefined,
      patch: { ...none, severities: ['suspicious', 'critical'] } },
  ]
}

// The rows a summary holds that need review: its suspicious and critical
// ones. The slim edition draws its flag marks (the Needs review tile, the
// story's flagged legend, Replay the day's ring key) only when this is above 0.
export function flaggedCount(summary) {
  const bySev = Object.fromEntries(((summary || {}).by_severity || []).map((x) => [x.severity, x.events]))
  return (bySev.suspicious || 0) + (bySev.critical || 0)
}

// The slim edition's tiles (edition.js): the total, each of its two lanes
// (the summary's by_lane: 'ai' and 'other') and, when a row is flagged, what
// needs review, each opening what it counts.
export function slimStatTiles(summary) {
  const s = summary || {}
  const byLane = Object.fromEntries((s.by_lane || []).map((x) => [x.actor, x.events]))
  const total = (s.by_class || []).reduce((a, x) => a + (x.events || 0), 0)
  const flagged = flaggedCount(s)
  const none = { classes: [], severities: [], own_kinds: [], lanes: [] }
  return [
    { n: total, l: 'Total events', patch: { ...none } },
    { n: byLane.ai || 0, l: SLIM_LANE_WORDS.ai, color: ACTOR_COLOR.ai, patch: { ...none, lanes: ['ai'] } },
    { n: byLane.other || 0, l: SLIM_LANE_WORDS.other, patch: { ...none, lanes: ['other'] } },
    ...(flagged > 0 ? [{ n: flagged, l: 'Needs review', color: '#ff3b56',
      patch: { ...none, severities: ['suspicious', 'critical'] } }] : []),
  ]
}

// What a tile's press does to the filters.
export function applyPick(filters, patch) {
  return { ...filters, ...(patch || {}) }
}

// From the drivers tab: the story narrowed to what a tile, a bar or a
// cell counted - the drivers, the front-or-behind state and the label
// replaced, the reading order oldest first when a time range comes with it.
export function openDriversFilters(filters, patch) {
  const p = patch || {}
  return { ...filters, drivers: [], app_states: [], own_kinds: [], lanes: [], ...p, order: p.start ? 'asc' : filters.order }
}

const n = (v) => (Array.isArray(v) ? v.length : 0)

// The filters that narrow the view now, one chip each.
export function filterChips(filters) {
  const f = filters || {}
  const out = []
  const sids = (f.actor_sids || []).filter(Boolean)
  if (n(f.actors) || sids.length) out.push({ key: 'actors', label: 'People: ' + (n(f.actors) || sids.length) })
  if (n(f.activities)) out.push({ key: 'activities', label: 'Actions: ' + n(f.activities) })
  if (n(f.apps)) out.push({ key: 'apps', label: 'Programs: ' + n(f.apps) })
  if (n(f.rules)) out.push({ key: 'rules', label: 'Rules: ' + n(f.rules) })
  if (n(f.classes)) out.push({ key: 'classes', label: 'Kind: ' + f.classes.join(', ') })
  if (n(f.severities)) out.push({ key: 'severities', label: 'Severity: ' + f.severities.join(', ') })
  if (n(f.confidences)) out.push({ key: 'confidences', label: 'Certainty: ' + n(f.confidences) })
  if (n(f.drivers)) out.push({ key: 'drivers', label: word('driven_by', 'Drivers') + ': ' + n(f.drivers) })
  if (n(f.app_states)) out.push({ key: 'app_states', label: 'In front or behind: ' + n(f.app_states) })
  if (n(f.own_kinds)) {
    out.push({ key: 'own_kinds', label: word('by_itself', 'Own work') + ': ' + f.own_kinds.map((k) => OWN_KIND_WORDS[k] || k).join(', ') })
  }
  if (n(f.lanes)) {
    out.push({ key: 'lanes', label: 'Who: ' + f.lanes.map((k) => LANE_WORDS[k] || SLIM_LANE_WORDS[k] || k).join(', ') })
  }
  if (f.search) out.push({ key: 'search', label: 'Search: ' + f.search })
  if (f.start || f.end) out.push({ key: 'time', label: 'Time range' })
  return out
}

// How many filters narrow the view now (the filter bar's count).
export function activeCount(filters) {
  return filterChips(filters).length
}

// Reset all: every filter cleared, the reading order kept (a preference, not
// a filter).
export function resetFilters(filters) {
  return { ...EMPTY_FILTERS, order: (filters && filters.order) || EMPTY_FILTERS.order }
}
