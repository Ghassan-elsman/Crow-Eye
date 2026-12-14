import { useMemo } from 'react'
import { useTime } from '../timeContext.js'

// Severity -> bar colour. Matches ActivityMapView so the two views agree.
const SEV_COLOR = { 4: '#ff3b56', 3: '#ff3b56', 2: '#f0a93b', 1: '#4f8eff' }
const RAIL_H = 42
const MAX_DAYS = 800

function addDays(iso, n) {
  const d = new Date(iso + 'T00:00:00Z')
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

function dayLabel(iso) {
  const d = new Date(iso + 'T00:00:00Z')
  if (isNaN(d)) return iso
  return d.toLocaleDateString(undefined, {
    weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC',
  })
}

/**
 * One bar per day across the whole case, so a case spanning weeks can be
 * navigated instead of paged through. The storyline serves 200 events at a time
 * newest-first; on a 48-day case that is ~44 presses of "Show more" to reach the
 * beginning, with no way to land on a particular day.
 *
 * Built entirely from summary.heatmap, which the backend already returns.
 * Its cells are UTC hours; the rail draws the days of the zone the window
 * reads times in (the filter bar's Time choice), and a day picked is that
 * zone's midnight to midnight, sent as UTC (round MX42).
 */
export default function TimelineRail({ summary, filters, onChange }) {
  const time = useTime()
  const days = useMemo(() => {
    const cells = time.rebin((summary && summary.heatmap) || [])
    if (cells.length === 0) return []
    const totals = new Map()
    for (const c of cells) {
      const prev = totals.get(c.day) || { events: 0, max: 1 }
      totals.set(c.day, {
        events: prev.events + c.events,
        max: Math.max(prev.max, c.max_severity || 1),
      })
    }
    // Walk the calendar, not just the days that have data, so gaps in activity
    // are visible as gaps rather than silently closing up.
    //
    // At most MAX_DAYS, ending at the LAST active day. The walk used to start
    // at the first day and stop after 800: one artifact carrying a timestamp
    // years older than the case (a driver's build date, an installer's file
    // time) used up the whole budget on empty days, and the rail read
    // "800 days, 2 with activity" on a case with 28,000 events - none of them
    // reachable. What falls before the window is counted, not hidden.
    const keys = [...totals.keys()].sort()
    const last = keys[keys.length - 1]
    let start = addDays(last, -(MAX_DAYS - 1))
    if (keys[0] > start) start = keys[0]
    const out = []
    let cursor = start
    while (cursor <= last) {
      const hit = totals.get(cursor)
      out.push({ day: cursor, events: hit ? hit.events : 0, max: hit ? hit.max : 0 })
      cursor = addDays(cursor, 1)
    }
    const before = keys.filter((k) => k < start)
    out.earlier = {
      days: before.length,
      events: before.reduce((n, k) => n + totals.get(k).events, 0),
      first: before[0] || null,
    }
    return out
  }, [summary, time.pref, time.machine])

  if (days.length <= 1) return null

  const maxEvents = Math.max(1, ...days.map((d) => d.events))
  const active = days.filter((d) => d.events > 0).length
  // Square-root scale. A case usually has a few outlier days holding thousands
  // of events and a long tail holding a handful; on a linear scale the tail
  // rounds to nothing and the rail reads as empty even though those days are
  // exactly the ones worth finding.
  const barHeight = (n) => (n ? Math.max(4, Math.round(RAIL_H * Math.sqrt(n / maxEvents))) : 2)
  // Which day (if any) the current time filter has narrowed to.
  const selected = time.filterDay(filters)

  const pick = (day) => {
    if (selected === day) {
      return onChange({ ...filters, start: '', end: '' })   // toggle off
    }
    const b = time.dayRange(day)
    onChange({ ...filters, start: b.start, end: b.last })
  }

  const busiest = days.reduce((a, b) => (b.events > a.events ? b : a), days[0])

  return (
    <div className="rail">
      <div className="rail-head">
        <span className="rail-title">Jump to a day</span>
        <span className="rail-zone" title="Days are drawn in the zone the window reads times in">{time.words(`${days[days.length - 1].day} 12:00:00`)}</span>
        <span className="rail-hint">
          {days.length} days, {active} with activity · busiest {dayLabel(busiest.day)}
          {' '}({busiest.events.toLocaleString()})
          {days.earlier && days.earlier.days > 0 && (
            <> · {days.earlier.events.toLocaleString()} earlier event
              {days.earlier.events === 1 ? '' : 's'} on {days.earlier.days} day
              {days.earlier.days === 1 ? '' : 's'} from {dayLabel(days.earlier.first)}</>
          )}
          {selected && ` · showing ${dayLabel(selected)} only`}
        </span>
        {selected && (
          <button className="rail-clear" onClick={() => onChange({ ...filters, start: '', end: '' })}>
            Show all days
          </button>
        )}
      </div>
      <div className="rail-bars">
        {days.map((d) => {
          const height = barHeight(d.events)
          const color = d.events ? (SEV_COLOR[d.max] || '#4f8eff') : 'var(--border)'
          return (
            <button key={d.day} type="button"
              className={'rail-bar' + (selected === d.day ? ' on' : '')
                + (d.events === 0 ? ' empty' : '')}
              title={d.events
                ? `${dayLabel(d.day)} — ${d.events.toLocaleString()} activities`
                : `${dayLabel(d.day)} — no activity recorded`}
              aria-label={`${d.day}, ${d.events} activities`}
              onClick={() => pick(d.day)}>
              <span className="rail-fill" style={{ height, background: color }} />
            </button>
          )
        })}
      </div>
      <div className="rail-axis">
        <span>{dayLabel(days[0].day)}</span>
        <span>{dayLabel(days[days.length - 1].day)}</span>
      </div>
    </div>
  )
}
