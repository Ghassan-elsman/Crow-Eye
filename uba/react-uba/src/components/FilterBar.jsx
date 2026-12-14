import { useEffect, useMemo, useRef, useState } from 'react'
import {
  CLASS_STYLE, SEVERITY_STYLE, CONFIDENCE_TIER, APP_STATE_STYLE, DRIVER_GROUPS, chipStyle,
  laneGroupOn, toggleLane, HELD_STYLE,
  ACTION_GROUPS, kindsOfGroups, groupsOn, groupOf, activityLabel, ACTOR_COLOR,
} from '../styles/tokens.js'
import { activeCount, resetFilters } from '../filters.js'
import {
  ZONES, CLOCKS, WORK_HOURS, localToUtc, utcToLocalInput, dayBoundsUtc, workingHoursUtc, fmtDay,
} from '../timepref.js'
import { useTime } from '../timeContext.js'
import { useEdition } from '../edition.js'
import { word } from '../editionParts.js'

const CLASSES = ['user', 'application', 'system']
const SEVERITIES = ['routine', 'notable', 'suspicious', 'critical']
const CONFIDENCES = ['corroborated', 'log-only', 'artifact-only', 'presence', 'inference']

function toggle(list, value) {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value]
}

// 'YYYY-MM-DD HH:MM:SS' (store, UTC) <-> 'YYYY-MM-DDTHH:MM' (datetime-local
// input, in the chosen zone). The input shows and takes the chosen zone's wall
// clock; what is stored and sent is UTC (timepref.localToUtc).
function toInput(store, pref, machine) {
  if (!store) return ''
  return utcToLocalInput(store, pref, machine)
}
function fromInput(val, endOfMinute, pref, machine) {
  if (!val) return ''
  return localToUtc(val + (endOfMinute ? ':59' : ':00'), pref, machine)
}

// How many activities of the whole case each action group holds.
function groupCounts(seenRows) {
  const out = {}
  for (const g of ACTION_GROUPS) out[g.id] = 0
  for (const r of seenRows || []) {
    const id = groupOf(r.activity)
    if (id) out[id] += r.events || 0
  }
  return out
}

// The two lanes of work no person drove (round UA; round 7, R8): each chip
// opens its lane (the store's `actor`, event_store lanes), never a label alone.
// Their words are the full edition's (editionParts.js).
const OWN_KINDS = [
  { key: 'computer', label: word('windows_itself', 'Windows'), color: ACTOR_COLOR.computer,
    title: word('windows_lane_title', 'Windows Update, Defender, the search indexer, the NTFS files') },
  { key: 'apps', label: word('apps_by_themselves', 'Apps'), color: ACTOR_COLOR.apps,
    title: "An installed program's own work: updaters, sync clients, vendor helpers, scheduled tasks" },
]

export default function FilterBar({
  filters, onChange, users, apps, rules, summary, caseSummary, origin, onClearOrigin,
}) {
  const [search, setSearch] = useState(filters.search)
  const time = useTime()
  const edition = useEdition()
  const { pref, machine } = time

  // The search box is applied 300 ms after the last key, merged into the
  // filters as they are THEN: it captured them as they were at the key, so
  // a chip pressed meanwhile was lost, and a box cleared just before Reset
  // all put the old filters back after it (round D152-DAYBARS). Reset all
  // cancels a search still waiting.
  const latest = useRef(filters)
  latest.current = filters
  const pending = useRef(null)
  useEffect(() => {
    const t = setTimeout(() => {
      pending.current = null
      const now = latest.current
      if (search !== now.search) onChange({ ...now, search })
    }, 300)
    pending.current = t
    return () => { clearTimeout(t); if (pending.current === t) pending.current = null }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search])

  // A person by the account name the evidence gave them; the SID (the person
  // key) in the tooltip, and as the name only where no name was resolved.
  const actorOptions = [
    ...users.map((u) => ({ value: u.username, label: u.username || u.sid, sid: u.sid })),
    { value: '', label: 'Unattributed' },
  ]
  // A person is picked by name or, from an initial filter, by SID (the person
  // key). Turning a SID-picked chip off drops both.
  const sids = filters.actor_sids || []
  const actorOn = (a) => filters.actors.includes(a.value) || (a.sid && sids.includes(a.sid))
  const toggleActor = (a) => {
    if (a.sid && sids.includes(a.sid)) {
      onChange({ ...filters, actor_sids: sids.filter((s) => s !== a.sid),
        actors: filters.actors.filter((n) => n !== a.value) })
    } else {
      onChange({ ...filters, actors: toggle(filters.actors, a.value) })
    }
  }

  const clearTime = () => onChange({ ...filters, start: '', end: '' })

  // Quick time presets derived from the case's overall span. A day is the
  // chosen zone's midnight to midnight, sent as UTC.
  const span = summary && summary.time_span
  const dayRange = (d) => {
    const b = dayBoundsUtc(d, pref, machine)
    return { start: b.start, end: b.last }
  }
  // The day the range is on now, when it is one day of the chosen zone.
  const rangeDay = filters.start && filters.end
    && fmtDay(filters.start, pref, machine) === fmtDay(filters.end, pref, machine)
    ? fmtDay(filters.start, pref, machine) : ''
  const applyPreset = (val) => {
    if (!val || !span || !span.start || !span.end) { clearTime(); return }
    if (val === 'all') return clearTime()
    if (val === 'first') return onChange({ ...filters, ...dayRange(fmtDay(span.start, pref, machine)) })
    if (val === 'last') return onChange({ ...filters, ...dayRange(fmtDay(span.end, pref, machine)) })
    if (val === 'work') {
      // The working hours of the day on screen, or of the last day of activity.
      const d = rangeDay || fmtDay(span.end, pref, machine)
      return onChange({ ...filters, ...workingHoursUtc(d, pref, machine), order: 'asc' })
    }
    if (val === 'lasthour') {
      const end = span.end
      const dt = new Date(end.replace(' ', 'T') + 'Z')
      dt.setUTCHours(dt.getUTCHours() - 1)
      const start = dt.toISOString().slice(0, 19).replace('T', ' ')
      return onChange({ ...filters, start, end })
    }
  }
  const presetValue = !filters.start && !filters.end ? 'all' : 'custom'

  // Windows' lane and the applications' own lane, counted by the row's lane
  // (summary by_lane), so a chip's number is what it shows (round 7, R8)
  const laneCounts = Object.fromEntries(((caseSummary || summary || {}).by_lane || [])
    .map((c) => [c.actor, c.events]))
  // How many filters narrow the view now; Reset all clears them (the reading
  // order is a preference, not a filter, and stays).
  // (filters.js filterChips: own_kinds among them, so a label picked from a
  // tile shows and counts here)
  const active = activeCount(filters)
  const resetAll = () => {
    if (pending.current) { clearTimeout(pending.current); pending.current = null }
    setSearch('')
    onChange(resetFilters(latest.current))
  }

  return (
    <div className="filterbar">
      {/* ---- 1. Search, time and order ---- */}
      <div className="fb-row">
        {origin && (
          <span className="origin-chip"
            title="This window was opened filtered to this person and time range. Clear to see the whole case.">
            From {origin}
            <span className="origin-clear" role="button" tabIndex={0} onClick={onClearOrigin}
              onKeyDown={(e) => { if (e.key === 'Enter') onClearOrigin() }}>Clear</span>
          </span>
        )}
        <label className="fb-search">
          <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true">
            <circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" strokeWidth="2" />
            <path d="M20 20l-4.2-4.2" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
          <input type="search" placeholder="Search activities, people, programs…" value={search}
            onChange={(e) => setSearch(e.target.value)} />
        </label>
        <div className="fb-field">
          <span className="filter-label">Time</span>
          <select className="preset-select" value={presetValue}
            onChange={(e) => applyPreset(e.target.value)} title="Quick time range" aria-label="Quick time range">
            <option value="all">All time</option>
            {presetValue === 'custom' && <option value="custom">Custom range</option>}
            <option value="first">First day</option>
            <option value="last">Last day</option>
            <option value="lasthour">Last hour of activity</option>
            <option value="work">Working hours ({String(WORK_HOURS.from).padStart(2, '0')}:00 to {WORK_HOURS.to}:00)</option>
          </select>
          <input type="datetime-local" value={toInput(filters.start, pref, machine)}
            title={'From, in ' + time.words(filters.start)} aria-label={'From, in ' + time.words(filters.start)}
            onChange={(e) => onChange({ ...filters, start: fromInput(e.target.value, false, pref, machine) })} />
          <span className="range-sep">→</span>
          <input type="datetime-local" value={toInput(filters.end, pref, machine)}
            title={'Until, in ' + time.words(filters.end)} aria-label={'Until, in ' + time.words(filters.end)}
            onChange={(e) => onChange({ ...filters, end: fromInput(e.target.value, true, pref, machine) })} />
          <span className="fb-zone" title="The range is typed and shown in this zone, and sent as UTC">
            {time.words(filters.start || filters.end || (span && span.end))}
          </span>
          {(filters.start || filters.end) && (
            <button type="button" className="fb-mini" onClick={clearTime} title="Clear time range">Clear</button>
          )}
        </div>
        <div className="fb-spacer" />
        <span className={'fb-count' + (active ? ' on' : '')}>
          {active ? `${active} filter${active === 1 ? '' : 's'} on` : 'Showing everything'}
        </span>
        <button type="button" className="fb-reset" disabled={!active} onClick={resetAll}
          title="Clear every filter (the reading order stays)">Reset all</button>
      </div>

      {/* ---- 2. Which actions: the action groups ---- */}
      <ActionsRow filters={filters} onChange={onChange} caseSummary={caseSummary || summary}>
        <div className="fb-field fb-order">
          <span className="filter-label">Order</span>
          <select className="preset-select" value={filters.order || 'desc'}
            title="Read the story newest-first or oldest-first" aria-label="Reading order"
            onChange={(e) => onChange({ ...filters, order: e.target.value })}>
            <option value="desc">Newest first</option>
            <option value="asc">Oldest first</option>
          </select>
        </div>
        <TimeSegments time={time} />
      </ActionsRow>

      {/* ---- 3. What drove it, its kind, how serious ---- */}
      <div className="fb-row">
        {/* the slim edition's two lanes (edition.js): one shows only its own */}
        {edition.slim && (
          <div className="fb-seg" role="group" aria-label="Lane">
            <span className="fb-seg-label">Lane</span>
            {(edition.lanes || []).map((l) => {
              const on = (filters.lanes || []).length === 1 && filters.lanes[0] === l.key
              return (
                <button key={l.key} type="button" className={'tgl' + (on ? ' on' : '')} aria-pressed={on}
                  style={chipStyle(l.color, on)} data-lane-filter={l.key}
                  title={(on ? 'Show everything again' : 'Show only: ') + l.label}
                  onClick={() => onChange({ ...filters, lanes: on ? [] : [l.key] })}>
                  <span className="tgl-dot" />{l.label}
                </button>
              )
            })}
          </div>
        )}
        {!edition.slim && (
        <div className="fb-seg">
          <span className="fb-seg-label">{word('driven_by', 'Lanes')}</span>
          {DRIVER_GROUPS.map((g) => {
            /* a toggle hides its lane (round 7, R1), never a driver word */
            const on = laneGroupOn(filters.lanes || [], g.key)
            return (
              <button key={g.key} type="button" className={'tgl' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(g.color, on)} title={(on ? 'Hide: ' : 'Show: ') + g.title}
                onClick={() => onChange({ ...filters, lanes: toggleLane(filters.lanes || [], g.key) })}>
                <span className="tgl-dot" />{g.label}
              </button>
            )
          })}
          {/* the held lane: its own toggle, a lane key of its own (round
              UBA-R4, revision 21, item 5) */}
          {(() => {
            const on = laneGroupOn(filters.lanes || [], 'held')
            return (
              <button key="held" type="button" className={'tgl' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(HELD_STYLE.color, on)} title={(on ? 'Hide: ' : 'Show: ') + HELD_STYLE.title}
                onClick={() => onChange({ ...filters, lanes: toggleLane(filters.lanes || [], 'held') })}>
                <span className="tgl-dot" />{HELD_STYLE.label}
              </button>
            )
          })()}
        </div>
        )}
        {!edition.slim && (
        <div className="fb-seg">
          <span className="fb-seg-label">{word('by_itself', 'Own work')}</span>
          {OWN_KINDS.map((k) => {
            const on = (filters.lanes || []).length === 1 && filters.lanes[0] === k.key
            const n = laneCounts[k.key]
            return (
              <button key={k.key} type="button" className={'chip dot' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(k.color, on)} data-own-kind={k.key}
                title={(on ? 'Show everything again' : 'Show only: ') + k.title}
                onClick={() => onChange({ ...filters, lanes: on ? [] : [k.key] })}>
                {k.label}{n !== undefined ? <span className="chip-n">{n.toLocaleString()}</span> : null}
              </button>
            )
          })}
        </div>
        )}
        <div className="fb-seg">
          <span className="fb-seg-label">Kind</span>
          {CLASSES.map((c) => {
            const on = filters.classes.includes(c)
            return (
              <button key={c} type="button" className={'chip dot' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(CLASS_STYLE[c].color, on)}
                onClick={() => onChange({ ...filters, classes: toggle(filters.classes, c) })}>
                {CLASS_STYLE[c].label}
              </button>
            )
          })}
        </div>
        <div className="fb-seg">
          <span className="fb-seg-label">Severity</span>
          {SEVERITIES.map((s) => {
            const on = filters.severities.includes(s)
            return (
              <button key={s} type="button" className={'chip dot' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(SEVERITY_STYLE[s].color, on)}
                onClick={() => onChange({ ...filters, severities: toggle(filters.severities, s) })}>
                {SEVERITY_STYLE[s].label}
              </button>
            )
          })}
        </div>
      </div>

      {/* ---- 4. Whose, which program, which rule, how sure ---- */}
      <div className="fb-row">
        <div className="fb-seg">
          <span className="fb-seg-label">Certainty</span>
          {CONFIDENCES.map((c) => {
            const tier = CONFIDENCE_TIER[c] || { label: c, color: '#8c95ab' }
            const on = filters.confidences.includes(c)
            return (
              <button key={c} type="button" className={'chip dot' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(tier.color, on)}
                title={`Show only activities whose evidence is ${tier.label.toLowerCase()}`}
                onClick={() => onChange({ ...filters, confidences: toggle(filters.confidences, c) })}>
                {tier.label}
              </button>
            )
          })}
        </div>
        <div className="fb-seg">
          <span className="fb-seg-label">User</span>
          {actorOptions.map((a) => {
            const on = actorOn(a)
            return (
              <button key={a.value || 'none'} type="button" className={'chip dot' + (on ? ' on' : '')} aria-pressed={on}
                style={chipStyle(a.value ? '#4f8eff' : '#8c95ab', on)}
                title={a.sid ? `Account: ${a.label}\nSID: ${a.sid}` : 'Activity no account is named for'}
                onClick={() => toggleActor(a)}>
                {a.label}
              </button>
            )
          })}
          {filters.actors.length > 0 && (
            <button type="button" className={'chip' + (filters.include_session_user ? ' on' : '')}
              style={chipStyle('#8b8cf8', filters.include_session_user)}
              title="Also include activity that happened while the selected person was signed in (labelled, not proven)"
              onClick={() => onChange({ ...filters, include_session_user: !filters.include_session_user })}>
              {filters.include_session_user ? '✓ ' : ''}incl. signed-in time
            </button>
          )}
        </div>
        <div className="fb-seg">
          <span className="fb-seg-label">App</span>
          <AppMultiSelect apps={apps}
            selected={filters.apps}
            onChange={(next) => onChange({ ...filters, apps: next })} />
        </div>
        <div className="fb-seg">
          <span className="fb-seg-label">Rules</span>
          <RuleSelect rules={rules}
            selected={filters.rules}
            onChange={(next) => onChange({ ...filters, rules: next })} />
        </div>
        {(filters.app_states || []).length > 0 && (
          <span className="origin-chip driver-chip">
            {(filters.app_states || []).map((k) => (
              <span key={k} className="driver-chip-k">{(APP_STATE_STYLE[k] || { label: k }).label}</span>
            ))}
            <span className="origin-clear" role="button" tabIndex={0}
              onClick={() => onChange({ ...filters, app_states: [] })}
              onKeyDown={(e) => { if (e.key === 'Enter') onChange({ ...filters, app_states: [] }) }}>Clear</span>
          </span>
        )}
      </div>
    </div>
  )
}

// The Actions row: Sign-ins, Devices, Browser... Each chip drives the
// `activities` filter with every kind its group stands for (tokens.js
// ACTION_GROUPS), the case's own kinds included. Counts are the whole case's,
// so a chip that is off still says what it would show.
function ActionsRow({ filters, onChange, caseSummary, children }) {
  const seenRows = (caseSummary && caseSummary.by_activity) || []
  const seen = seenRows.map((r) => r.activity)
  const counts = groupCounts(seenRows)
  const acts = filters.activities || []
  const on = groupsOn(acts, seen)
  const loose = acts.length > 0 && on.length === 0
  const toggleGroup = (id) => {
    const next = on.includes(id) ? on.filter((g) => g !== id) : [...on, id]
    onChange({ ...filters, activities: kindsOfGroups(next, seen) })
  }
  return (
    <div className="fb-row">
      <div className="fb-seg fb-actions" role="group" aria-label="Actions">
        <span className="fb-seg-label">Actions</span>
        {ACTION_GROUPS.map((g) => {
          const isOn = on.includes(g.id)
          const kinds = kindsOfGroups([g.id], seen)
          const words = [...new Set(kinds.map((k) => activityLabel(k)))].join(', ')
          const n = counts[g.id] || 0
          return (
            <button key={g.id} type="button" className={'chip sel' + (isOn ? ' on' : '') + (n ? '' : ' zero')}
              aria-pressed={isOn} data-group={g.id}
              title={`${isOn ? 'Showing' : 'Show only'} ${g.words}: ${words}`}
              onClick={() => toggleGroup(g.id)}>
              {g.words}<span className="chip-n">{n.toLocaleString()}</span>
            </button>
          )
        })}
        {(on.length > 0 || loose) && (
          <button type="button" className="fb-mini" onClick={() => onChange({ ...filters, activities: [] })}
            title="Show every kind of action again">
            {loose ? `${acts.length} kind${acts.length === 1 ? '' : 's'} picked: clear` : 'All actions'}
          </button>
        )}
      </div>
      {children}
    </div>
  )
}

// The zone times are read in (UTC, the machine's, mine) and the clock (24h,
// AM/PM). Display only: what is stored and sent stays UTC. Saved with the
// bridge's setTimePref, so the window opens the way it was left.
function TimeSegments({ time }) {
  const { pref, machine, setPref } = time
  const unknown = !machine || !machine.known
  const zoneTitle = (z) => {
    if (z.id !== 'machine') return z.title
    if (unknown) {
      return "The evidence machine's time zone is not known"
        + (machine && machine.reason ? ': ' + machine.reason : '.') + ' Times stay in UTC.'
    }
    return `${z.title}: ${machine.name || 'its zone'}, `
      + (machine.years ? machine.dst_note : machine.dst ? 'daylight saving applied date by date' : (machine.dst_note || 'no daylight-saving rule'))
  }
  return (
    <div className="fb-seg fb-time" role="group" aria-label="Time zone and clock">
      <span className="fb-seg-label">Zone</span>
      <span className="seg" role="radiogroup" aria-label="Time zone">
        {ZONES.map((z) => {
          const on = pref.zone === z.id
          return (
            <button key={z.id} type="button" role="radio" aria-checked={on}
              className={'seg-opt' + (on ? ' on' : '')}
              title={zoneTitle(z)} onClick={() => setPref({ ...pref, zone: z.id })}>
              {z.words}
            </button>
          )
        })}
      </span>
      <span className="seg" role="radiogroup" aria-label="Clock">
        {CLOCKS.map((c) => {
          const on = pref.clock === c.id
          return (
            <button key={c.id} type="button" role="radio" aria-checked={on}
              className={'seg-opt' + (on ? ' on' : '')} title={c.title}
              onClick={() => setPref({ ...pref, clock: c.id })}>{c.words}</button>
          )
        })}
      </span>
    </div>
  )
}

// Detection-rule picker. Same popover shape as AppMultiSelect below, so it
// inherits the existing styling rather than introducing a second pattern.
//
// Each rule shows its event count, which is how a rule that is reported as
// WORKING but found nothing becomes visible — a distinct statement from "no
// data for this rule", and one nothing else in the UI makes.
function RuleSelect({ rules, selected, onChange }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const ref = useRef(null)

  useEffect(() => {
    const onDoc = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [])

  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const list = (rules || []).filter((r) => !needle
      || r.title.toLowerCase().includes(needle)
      || r.rule_id.toLowerCase().includes(needle))
    const by = new Map()
    for (const r of list) {
      const key = CLASS_STYLE[r.behavior_class] ? r.behavior_class : 'system'
      if (!by.has(key)) by.set(key, [])
      by.get(key).push(r)
    }
    return [...by.entries()]
  }, [rules, q])

  const withEvents = useMemo(
    () => (rules || []).filter((r) => r.event_count > 0).map((r) => r.rule_id),
    [rules])
  const flagged = useMemo(
    () => (rules || []).filter((r) => r.event_count > 0
      && (r.severity === 'suspicious' || r.severity === 'critical'))
      .map((r) => r.rule_id),
    [rules])

  const toggleRule = (id) => onChange(
    selected.includes(id) ? selected.filter((r) => r !== id) : [...selected, id])

  const label = selected.length === 0
    ? `All rules (${withEvents.length} with activity)`
    : `${selected.length} rule${selected.length === 1 ? '' : 's'}`

  return (
    <div className="app-select rule-select" ref={ref}>
      <div className="app-select-box" onClick={() => setOpen((v) => !v)}>
        {selected.length === 0
          ? <span style={{ color: '#64748B' }}>{label}</span>
          : <span className="chip on">{label}</span>}
        <span style={{ marginLeft: 'auto', color: '#64748B' }}>▾</span>
      </div>
      {open && (
        <div className="app-select-pop rule-pop">
          <input autoFocus type="search" placeholder="Filter rules…" value={q}
            onChange={(e) => setQ(e.target.value)} />
          <div className="rule-actions">
            <button onClick={() => onChange([])}>All</button>
            <button onClick={() => onChange(withEvents)}
              title="Only the rules that actually found something in this case">
              With activity
            </button>
            <button onClick={() => onChange(flagged)} disabled={flagged.length === 0}
              title="Only rules whose findings need analyst review">
              Needs review
            </button>
          </div>
          <div className="app-select-list">
            {groups.map(([cls, items]) => (
              <div key={cls}>
                <div className="rule-group">{CLASS_STYLE[cls].label}</div>
                {items.map((r) => (
                  <label key={r.rule_id}
                    className={'app-opt rule-opt' + (r.event_count === 0 ? ' dim' : '')}
                    title={`${r.how || r.title}${r.note ? `\n\n${r.note}` : ''}`}>
                    <input type="checkbox" checked={selected.includes(r.rule_id)}
                      onChange={() => toggleRule(r.rule_id)} />
                    <span className="app-opt-name">{r.title}</span>
                    {r.status !== 'active' && (
                      <span className={'rule-status ' + r.status}>
                        {r.status === 'degraded' ? 'limited' : 'no data'}
                      </span>
                    )}
                    <span className="app-opt-count">{r.event_count.toLocaleString()}</span>
                  </label>
                ))}
              </div>
            ))}
            {groups.length === 0 && <div className="app-opt-empty">No rules match.</div>}
          </div>
        </div>
      )}
    </div>
  )
}

// Searchable multi-select for the (long) app list. Native, no dependencies.
function AppMultiSelect({ apps, selected, onChange }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const ref = useRef(null)

  useEffect(() => {
    const onDoc = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [])

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const list = needle ? apps.filter((a) => a.app.toLowerCase().includes(needle)) : apps
    return list.slice(0, 200)
  }, [apps, q])

  const toggleApp = (app) => onChange(
    selected.includes(app) ? selected.filter((a) => a !== app) : [...selected, app])

  return (
    <div className="app-select" ref={ref}>
      <div className="app-select-box" onClick={() => setOpen((v) => !v)}>
        {selected.length === 0
          ? <span style={{ color: '#64748B' }}>All apps ({apps.length})</span>
          : selected.map((a) => (
            <span key={a} className="chip on" onClick={(e) => { e.stopPropagation(); toggleApp(a) }}>
              {a} ✕
            </span>
          ))}
        <span style={{ marginLeft: 'auto', color: '#64748B' }}>▾</span>
      </div>
      {open && (
        <div className="app-select-pop">
          <input autoFocus type="search" placeholder="Filter apps…" value={q}
            onChange={(e) => setQ(e.target.value)} />
          <div className="app-select-list">
            {filtered.map((a) => (
              <label key={a.app} className="app-opt">
                <input type="checkbox" checked={selected.includes(a.app)}
                  onChange={() => toggleApp(a.app)} />
                <span className="app-opt-name">{a.app}</span>
                <span className="app-opt-count">{a.event_count}</span>
              </label>
            ))}
            {filtered.length === 0 && <div className="app-opt-empty">No apps match.</div>}
          </div>
        </div>
      )}
    </div>
  )
}
