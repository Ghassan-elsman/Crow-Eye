import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ActivityCard from './ActivityCard.jsx'
import TimelineRail from './TimelineRail.jsx'
import DayStrip from './DayStrip.jsx'
import StoryReplay from './DayReplay.jsx'
import WorkdayPanel from './WorkdayPanel.jsx'
import ActorLanes, { laneShows } from './ActorLanes.jsx'
import { statTiles, slimStatTiles, flaggedCount } from '../filters.js'
import { useEdition } from '../edition.js'
import { word } from '../editionParts.js'
import { useTime } from '../timeContext.js'
import { storyPlace, signInWords, nextTimelessPage } from '../story.js'
import { readOutcome } from '../opening.js'
import {
  END_BASIS_STYLE, END_BASIS_NOTE, logonTypeLabel, ACTOR_LANES, ACTOR_LANE_STYLE, ACTOR_COLOR, HELD_STYLE,
} from '../styles/tokens.js'

// A day's heading; a row with no date sits under "Without a time", never a
// blank day (round UBA-R4, revision 28, item 13)
function dayLabel(ts) {
  if (!ts) return 'Without a time'
  const d = new Date(ts.replace(' ', 'T') + 'Z')
  if (isNaN(d)) return ts.slice(0, 10)
  return d.toLocaleDateString(undefined, {
    weekday: 'long', year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC',
  })
}

export default function StorylineView({
  filters, summary, railSummary, sessions, callBridge, callAsync, onOpenEvidence, onFiltersChange,
  onOpenDrivers, onOpenDriversDay, opening, onOpened,
}) {
  // The story's pages and day cards run off Crow-Eye's GUI thread when the
  // bridge offers it (uba_bridge ASYNC_SLOTS); the mock has only callBridge.
  const read = callAsync || callBridge
  const [events, setEvents] = useState([])
  const [cursor, setCursor] = useState(null)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  // The window's opening (round D152-UBA6B): the Workday is read first and
  // the story's own reads wait for it - they share the event store's lock,
  // and the Workday is what the opening screen waits for. A story that has
  // read nothing yet never says that nothing matches.
  const [workdayIn, setWorkdayIn] = useState(false)
  const holdStory = Boolean(opening) && !workdayIn
  const [loadedOnce, setLoadedOnce] = useState(false)
  // the story's read failed (no answer): said, with Retry (round D152-UBA6B)
  const [storyFailed, setStoryFailed] = useState(false)
  const onWorkdaySettled = useCallback(() => setWorkdayIn(true), [])
  useEffect(() => {
    if (opening && workdayIn && onOpened) onOpened()
  }, [opening, workdayIn, onOpened])
  const [timelessPages, setTimelessPages] = useState(null)
  const timelessReq = useRef(0)
  const timeless = timelessPages ? timelessPages.events : []
  const timelessTotal = timelessPages ? Number(timelessPages.total || 0) : 0
  const [expandedIds, setExpandedIds] = useState(() => new Set())
  const [collapsedSessions, setCollapsedSessions] = useState(() => new Set())
  // People first: Windows' own work and the applications' own work are each
  // folded into a lane that says how much it holds (round UA; one switch for
  // "the computer" before, 2026-11-03).
  const [openLanes, setOpenLanes] = useState(() => new Set())
  const toggleLane = useCallback((key) => {
    setOpenLanes((prev) => {
      const next = new Set(prev)
      next.has(key) ? next.delete(key) : next.add(key)
      return next
    })
  }, [])
  // Replay the day: the activity its playhead stands on, and whether the
  // story scrolls to follow it.
  const [follow, setFollow] = useState(true)
  const [replayAt, setReplayAt] = useState(null)
  const [replayMissing, setReplayMissing] = useState(false)
  const time = useTime()
  // the slim edition (edition.js): two lanes, nothing folded
  const edition = useEdition()
  const reqId = useRef(0)
  // The Activity timeline folds some lanes by default (the full edition's),
  // so a single page can arrive with few visible rows. Pull more pages until at
  // least MIN_SHOWN activities are on screen, capped so a case that is almost
  // all system activity does not page forever.
  const MIN_SHOWN = 50
  const autoPages = useRef(0)

  const toggle = useCallback((id) => {
    setExpandedIds((prev) => {
      const next = new Set(prev)
      next.has(id) ? next.delete(id) : next.add(id)
      return next
    })
  }, [])

  // From the day strip: open the card (or folded line) and bring it into view.
  const pick = useCallback((id) => {
    setExpandedIds((prev) => new Set(prev).add(id))
    setTimeout(() => {
      const el = document.getElementById('story-' + id)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 50)
  }, [])

  const toggleSession = useCallback((key) => {
    setCollapsedSessions((prev) => {
      const next = new Set(prev)
      next.has(key) ? next.delete(key) : next.add(key)
      return next
    })
  }, [])

  // The folded lines' hours and days in the chosen zone, as the cards' clocks
  // (round UBA-R4, R4-9): the bridge reads the zone from the query.
  const zone = (time.pref && time.pref.zone) || 'utc'
  // the sentences' times on the chosen clock too (round UBA-R4, revision 17, H)
  const clock = String((time.pref && time.pref.clock) || '24')
  const load = useCallback(async (reset) => {
    const id = ++reqId.current
    setLoading(true)
    const query = { ...filters, page_size: 100, grouped: true, zone, clock }
    // 'mine': the reader's zone by its name, so each date reads at its own
    // offset (round UBA-R4, revision 5, ruling 13)
    if (zone === 'mine') {
      query.offset_minutes = -new Date().getTimezoneOffset() || 0
      try { query.tz_name = Intl.DateTimeFormat().resolvedOptions().timeZone || '' } catch (e) { /* no Intl */ }
    }
    if (!reset && cursor) query.cursor = cursor
    const res = await read('getBehaviorEvents', JSON.stringify(query))
    if (id !== reqId.current) return
    const got = readOutcome(res)
    if (got.state !== 'answer') {
      // pending: the analysis runs again and the story is read after it
      if (got.state === 'failed') setStoryFailed(true)
      setLoading(false)
      return
    }
    setStoryFailed(false)
    setLoadedOnce(true)
    setEvents((prev) => (reset ? res.events : [...prev, ...res.events]))
    setCursor(res.next_cursor)
    setTotal(res.total)
    setLoading(false)
  }, [filters, cursor, read, zone, clock])

  useEffect(() => {
    if (holdStory) return undefined
    autoPages.current = 0
    setCursor(null)
    load(true)
    let live = true
    // the rows without a time, the whole list: the first page here, "Show
    // more" asks for the next through the bridge's cursor (round UBA-R4,
    // revisions 27 L8 and 28 item 1)
    // a filter change bumps the guard, so an older page never lands (round
    // UBA-R4, revision 29, item 7)
    const timelessId = ++timelessReq.current
    nextTimelessPage(read, { ...filters, timeless: true }, null)
      .then((s) => { if (live && s && timelessId === timelessReq.current) setTimelessPages(s) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, zone, clock, holdStory])

  // "Show more": the next page after the last page's cursor, dropped when
  // the filter changed while it was asked for
  const showMoreTimeless = useCallback(() => {
    const asked = timelessReq.current
    nextTimelessPage(read, { ...filters, timeless: true }, timelessPages)
      .then((s) => {
        if (asked !== timelessReq.current) return
        if (s) setTimelessPages(s)
      })
  }, [read, filters, timelessPages])

  // Sessions sorted by start, so the covering session for a moment is the last
  // one that began at or before it. Sign-in sessions are context, never proof of
  // who acted — the band says "signed in", the cards keep their own attribution.
  const sessionList = useMemo(
    () => [...(sessions || [])].sort((a, b) => (a.start_ts < b.start_ts ? -1 : 1)),
    [sessions])

  const sessionFor = useCallback((ts) => {
    if (!ts || sessionList.length === 0) return null
    let found = null
    for (const s of sessionList) {
      if (s.start_ts > ts) break
      const end = s.end_ts || s.context_end_ts
      if (!end || end >= ts) found = s
    }
    return found
  }, [sessionList])

  const shown = useMemo(
    () => (edition.slim ? events : events.filter((e) => laneShows(e, openLanes))), [events, openLanes, edition.slim])

  // Keep the first view useful: while fewer than MIN_SHOWN activities are
  // visible and there are more pages, fetch the next one (up to the cap).
  useEffect(() => {
    if (!loading && cursor && shown.length < MIN_SHOWN && autoPages.current < 20) {
      autoPages.current += 1
      load(false)
    }
  }, [shown.length, cursor, loading, load])

  // Group by day - the chosen zone's day, so a card's clock and its day agree
  // (round UBA-R4, R4-9) - then by the session covering each run of events.
  // An activity that started before the filtered days sits on the filter's
  // first day, clipped to it, its line saying its real start (round UBA-R4,
  // revision 11, R11-1): no day outside the filter gets a section.
  // A carry-over (an activity that began before the filtered days) joins one
  // collapsed "Continuing from the day before" block at the top, never the
  // day's own cards pinned at 12:00 AM (round UBA-R4, revision 17, J2).
  const story = useMemo(() => {
    const out = []
    const carried = []
    let day = null
    let band = null
    for (const e of shown) {
      const place = storyPlace(e, filters, time.pref, time.machine)
      if (place.since) {
        carried.push({ ...e, since: place.since, story_ts: place.ts })
        continue
      }
      const d = place.day
      if (!day || day.day !== d) {
        day = { day: d, bands: [] }
        out.push(day)
        band = null
      }
      const session = sessionFor(place.ts)
      const key = session ? `${session.username}|${session.start_ts}` : ''
      if (!band || band.key !== key) {
        band = { key, session, items: [] }
        day.bands.push(band)
      }
      band.items.push(e)
    }
    return { days: out, carried }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shown, sessionFor, zone, time.machine, filters])
  const groups = story.days
  const carried = story.carried
  // A flagged carry-over is never hidden: the block opens when it holds a
  // suspicious or critical row (round UBA-R4, revision 18, item 7)
  const carriedFlagged = carried.some((e) => e.severity === 'suspicious' || e.severity === 'critical')

  const ascending = (filters.order || 'desc') === 'asc'

  // Where each activity's card is: its own (story-<id>), or the folded line
  // that stands for it (story-g<first id>). An activity the story has not
  // read yet has none.
  const cardOf = useMemo(() => {
    const m = new Map()
    for (const e of events) {
      if (e.kind === 'group') for (const id of e.event_ids || []) m.set(id, 'story-g' + e.event_ids[0])
      else m.set(e.event_id, 'story-' + e.event_id)
    }
    return m
  }, [events])

  // The story follows the replay: the card the playhead stands on is lit in
  // the selection blue and, while "The story follows" is on, brought into view.
  useEffect(() => {
    const domId = replayAt ? cardOf.get(replayAt) : null
    const el = domId ? document.getElementById(domId) : null
    document.querySelectorAll('.is-replay').forEach((n) => { if (n !== el) n.classList.remove('is-replay') })
    setReplayMissing(Boolean(replayAt) && !el)
    if (!el) return
    el.classList.add('is-replay')
    if (follow) {
      const still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
      el.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'center' })
    }
  }, [replayAt, cardOf, follow])

  // A mark pressed in the replay: its card when the story holds it, its
  // evidence otherwise - every mark opens something.
  const openFromReplay = useCallback((id) => {
    const domId = cardOf.get(id)
    if (domId) pick(domId.slice('story-'.length))
    else if (onOpenEvidence) onOpenEvidence(id)
  }, [cardOf, pick, onOpenEvidence])

  // A Workday sentence opens the story filter it stands for: its kinds, rules
  // or drivers in its time range, oldest first.
  const openWorkday = useCallback((f) => {
    if (!onFiltersChange || !f) return
    onFiltersChange({
      ...filters, activities: f.activities || [], rules: f.rules || [], classes: f.classes || [],
      drivers: f.drivers || [], severities: f.severities || [], apps: [], own_kinds: f.own_kinds || [],
      lanes: f.lanes || [],
      start: f.start || '', end: f.end || '', order: 'asc',
    })
  }, [filters, onFiltersChange])

  return (
    <div>
      {summary && (
        <WorkdayPanel filters={filters} summary={railSummary || summary} read={read} callBridge={callBridge}
          onSettled={onWorkdaySettled}
          onFilters={openWorkday} onOpenEvidence={onOpenEvidence}
          onShowComputer={() => setOpenLanes((prev) => new Set([...prev, 'computer', 'apps']))} />
      )}
      {summary && <StatTiles summary={summary} slim={edition.slim}
        onPick={(patch) => onFiltersChange && onFiltersChange({ ...filters, ...patch })} />}
      {railSummary && onFiltersChange && (
        <TimelineRail summary={railSummary} filters={filters} onChange={onFiltersChange} />
      )}
      {/* Replay the day is a smaller rail on the left of the story (round
          UBA-R4, R4-12; UBA-RP's rail): the story's cards beside it */}
      <div className="story-row">
      {summary && !holdStory && (
        <aside className="replay-rail">
        <StoryReplay filters={filters} summary={summary} sessions={sessions} read={read}
          onAt={setReplayAt} onOpen={openFromReplay} follow={follow} onFollow={setFollow} missing={replayMissing}
          onRange={onFiltersChange ? (start, end) => onFiltersChange({ ...filters, start, end, order: 'asc' }) : null} />
        </aside>
      )}
      <div className="story-main">
      {/* the slim edition draws the flagged entry only when a row is flagged */}
      <Legend onDrivers={onOpenDrivers} lanes={edition.slim ? edition.lanes : null}
        flagged={!edition.slim || flaggedCount(summary) > 0} />
      {events.length > 0 && !edition.slim && (
        <ActorLanes events={events} open={openLanes} onToggle={toggleLane}
          totals={summary && Array.isArray(summary.by_lane) ? summary.by_lane : null} />
      )}

      {events.length === 0 && !loading && loadedOnce && (
        <p className="empty-hint">No activity matches these filters.</p>
      )}
      {storyFailed && !loading && (
        <p className="empty-hint load-failed" data-ua="story-failed">
          The activity could not be read.
          <button type="button" className="retry-btn" onClick={() => load(true)}>Retry</button>
        </p>
      )}
      {!loadedOnce && !storyFailed && <p className="empty-hint">Reading the activity…</p>}

      {carried.length > 0 && (
        <details className="carry-over" open={carriedFlagged}>
          <summary>Continuing from the day before ({carried.length})</summary>
          <div className="timeline">
            {carried.map((e, idx) => (e.kind === 'group' ? (
              <GroupCard key={'g' + e.event_ids[0]} group={e}
                expanded={expandedIds.has('g' + e.event_ids[0])}
                onToggle={() => toggle('g' + e.event_ids[0])}
                expandedIds={expandedIds} onToggleMember={toggle}
                onOpenFull={onOpenEvidence} />
            ) : (
              <ActivityCard key={e.event_id} event={e}
                isLast={idx === carried.length - 1}
                expanded={expandedIds.has(e.event_id)}
                onToggle={toggle} onOpenFull={onOpenEvidence} />
            )))}
          </div>
        </details>
      )}

      {groups.map((g) => (
        <div key={g.day || 'unknown'}>
          <div className="day-header">
            {dayLabel(g.day)}
            <span className="day-zone" title="The story's days and each card's time are in the zone chosen above">
              {' '}· {time.tag(g.bands[0] && g.bands[0].items[0] ? g.bands[0].items[0].ts_start : undefined)}
            </span>
          </div>
          <DayStrip items={g.bands.flatMap((b) => b.items)} onPick={pick}
            partial={Boolean(cursor) && g === groups[groups.length - 1]} />
          {g.bands.map((b, bi) => (
            <SessionBand key={b.key || `none-${bi}`} band={b}
              collapsed={collapsedSessions.has(`${g.day}|${b.key}`)}
              onToggle={() => toggleSession(`${g.day}|${b.key}`)}>
              <div className="timeline">
                {b.items.map((e, idx) => (e.kind === 'group' ? (
                  <GroupCard key={'g' + e.event_ids[0]} group={e}
                    expanded={expandedIds.has('g' + e.event_ids[0])}
                    onToggle={() => toggle('g' + e.event_ids[0])}
                    expandedIds={expandedIds} onToggleMember={toggle}
                    onOpenFull={onOpenEvidence} />
                ) : (
                  <ActivityCard key={e.event_id} event={e}
                    isLast={idx === b.items.length - 1}
                    expanded={expandedIds.has(e.event_id)}
                    onToggle={toggle} onOpenFull={onOpenEvidence} />
                )))}
              </div>
            </SessionBand>
          ))}
        </div>
      ))}

      {cursor && (
        <button className="load-more" onClick={() => load(false)} disabled={loading}>
          {loading ? 'Loading…'
            : `Show ${ascending ? 'later' : 'earlier'} activity (${events.length} of ${total})`}
        </button>
      )}

      {timeless.length > 0 && (
        <details className="timeless">
          <summary>Activity without an exact time ({Math.max(timelessTotal, timeless.length)})</summary>
          <div className="timeline" style={{ marginTop: 10 }}>
            {timeless.map((e, idx) => (
              <ActivityCard key={e.event_id} event={e}
                isLast={idx === timeless.length - 1}
                expanded={expandedIds.has(e.event_id)}
                onToggle={toggle} onOpenFull={onOpenEvidence} />
            ))}
          </div>
          {timelessPages && timelessPages.cursor && (
            <button className="load-more" onClick={showMoreTimeless}>
              {`Show more (${timeless.length} of ${timelessTotal})`}
            </button>
          )}
        </details>
      )}
      </div>
      </div>
    </div>
  )
}

// "The day in short" was here; the Workday panel (WorkdayPanel.jsx) replaced it
// at the top of the story and keeps its numbers (round WD, 2026-11-12).

// Alike activity folded into one line; opening it shows every activity it
// stands for, each with its own proof.
function GroupCard({ group, expanded, onToggle, expandedIds, onToggleMember, onOpenFull }) {
  const lead = (group.members && group.members[0]) || {}
  const shown = { ...lead, event_id: 'g' + group.event_ids[0], description: group.text,
    severity: group.severity, aggregate_count: group.count, ts_start: group.ts_start,
    ts_end: group.ts_end, evidence: [], details: {} }
  return (
    <div className="group-card" id={'story-g' + group.event_ids[0]}>
      <div role="button" tabIndex={0} onClick={onToggle}
        onKeyDown={(e) => { if (e.key === 'Enter') onToggle() }}>
        <ActivityCard event={shown} expanded={false} onToggle={onToggle} onOpenFull={() => onToggle()} />
      </div>
      {expanded && (
        <div className="timeline group-members">
          {(group.members || []).map((m, idx) => (
            <ActivityCard key={m.event_id} event={m}
              isLast={idx === group.members.length - 1}
              expanded={expandedIds.has(m.event_id)}
              onToggle={onToggleMember} onOpenFull={onOpenFull} />
          ))}
        </div>
      )}
    </div>
  )
}

// A run of activity that happened while one account was signed in. Collapsible,
// because on a long case the band header is the fastest way to scan who was at
// the machine when.
function SessionBand({ band, collapsed, onToggle, children }) {
  const time = useTime()
  const s = band.session
  if (!s) {
    return (
      <div className="sb sb-none">
        <div className="sb-head plain">
          <span className="sb-dim">
            No sign-in session covers this activity — nobody is known to have been
            signed in at the time.
          </span>
        </div>
        {children}
      </div>
    )
  }
  const end = END_BASIS_STYLE[s.end_basis] || END_BASIS_STYLE.open
  return (
    <div className={'sb' + (s.is_open ? ' sb-open' : '')}>
      <div className="sb-head" role="button" tabIndex={0}
        onClick={onToggle}
        onKeyDown={(e) => { if (e.key === 'Enter') onToggle() }}>
        <span className="sb-chevron" style={{ transform: collapsed ? 'rotate(-90deg)' : 'none' }}>▾</span>
        {/* one spaced line in the chosen zone, an open sign-in said in words
            (round UBA-R4, revision 11, R11-3) */}
        <span className="sb-line" title={time.words(s.start_ts)}>{signInWords(s, time.pref, time.machine)}</span>
        <span className="pill" style={{ color: end.color, background: `${end.color}22` }}
          title={END_BASIS_NOTE[s.end_basis] || ''}>
          {end.label}
        </span>
        <span className="sb-dim sb-type">{logonTypeLabel(s.logon_type)}</span>
        {s.unlock_count > 0 && (
          <span className="count-pill" title="Times the screen was unlocked during this session">
            {s.unlock_count} unlock{s.unlock_count === 1 ? '' : 's'}
          </span>
        )}
        <span className="sb-count">{band.items.length} activities here</span>
      </div>
      {!collapsed && children}
    </div>
  )
}

// Each tile opens what it counts: the same class or severity filter.
function StatTiles({ summary, onPick, slim }) {
  // filters.js statTiles: each tile counts exactly what it opens (the row's
  // lane, by_lane: round 6), and every patch names own_kinds and lanes, so a
  // press replaces the last tile's
  // (the slim edition's: its two lanes, filters.js slimStatTiles)
  const tiles = slim ? slimStatTiles(summary) : statTiles(summary)
  // the held lane: the Not decided rows set apart for a closer look,
  // counted apart, so Not decided means missing evidence only (round
  // UBA-R4, revision 20, R16; the summary's count of those rows)
  // the held rows without a time count too: the Held list shows them
  // (revision 27, M5: the summary's held_without_time)
  const held = slim ? 0 : (summary && summary.held_for_review ? Number(summary.held_for_review.events || 0) : 0) +
    (summary ? Number(summary.held_without_time || 0) : 0)
  // the rows without a time (auto-starts, installs) are in no lane, counted
  // apart (round UBA-R4, revision 25, H4: the summary's without_time)
  const timeless = summary ? Number(summary.without_time || 0) : 0
  return (
    <div className="tiles">
      {tiles.map((t, i) => (
        <button className="tile tile-btn" key={i} disabled={!onPick || !t.n}
          onClick={() => onPick && onPick(t.patch)} title={t.n ? 'Show these ' + t.n.toLocaleString() : ''}>
          <div className="n" style={t.color ? { color: t.color } : null}>{t.n.toLocaleString()}</div>
          <div className="l">{t.icon ? <span className="tile-chip" data-ua-icon={t.icon} aria-hidden="true" /> : null}{t.l}</div>
        </button>
      ))}
      {held > 0 && (
        <button className="tile tile-btn" disabled={!onPick}
          onClick={() => onPick && onPick({ classes: [], severities: [], own_kinds: [], lanes: ['held'] })}
          title={'Show these ' + held.toLocaleString() + word('held_tile_title', ': held apart from Not decided')}>
          <div className="n">{held.toLocaleString()}</div>
          <div className="l">{HELD_STYLE.label}</div>
        </button>
      )}
      {timeless > 0 && (
        <div className="tile" data-ua-number="without_time"
          title="Rows that record no time (auto-starts, installs), counted apart from the lanes">
          <div className="n">{timeless.toLocaleString()}</div>
          <div className="l">Without a time</div>
        </div>
      )}
    </div>
  )
}

// The dots say who did a step, by its lane (round 7, R1); each opens that lane.
function Legend({ onDrivers, lanes, flagged = true }) {
  // One entry per lane, in its colour (tokens ACTOR_LANE_STYLE); the slim
  // edition's two lanes where it gives them (edition.js)
  const items = lanes
    ? lanes.map((l) => ({ key: l.key, label: l.label, color: l.color }))
    : ACTOR_LANES.map((k) => ({ key: k, label: ACTOR_LANE_STYLE[k].label, color: ACTOR_LANE_STYLE[k].color }))
  return (
    <div className="legend">
      {items.map((l) => (
        <button key={l.key} className="legend-item legend-btn" disabled={!onDrivers}
          onClick={() => onDrivers && onDrivers({ lanes: [l.key] })} title={'Show only: ' + l.label}>
          <span className="legend-dot" style={{ background: l.color }} />
          <span>{l.label}</span>
        </button>
      ))}
      {flagged && (
        <div className="legend-item">
          <span className="legend-dot" style={{ background: '#ff3b56' }} />
          <span>Flagged — needs analyst review</span>
        </div>
      )}
    </div>
  )
}
