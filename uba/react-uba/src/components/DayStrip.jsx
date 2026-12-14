import { useMemo } from 'react'
import { ActivityIcon } from './icons.jsx'
import { SEVERITY_STYLE, ACTION_GROUPS, groupOf } from '../styles/tokens.js'
import { GROUP_TILE } from './activityIcons.js'
import { useTime } from '../timeContext.js'
import { localParts } from '../timepref.js'

// One day of the Activity Story on a 00-24 h line: each activity is its icon at
// its time in the chosen zone (round UBA-R4, revision 11, R11-2), stacked when
// several fall close together. A flagged activity is ringed in its severity
// colour; what the computer did on its own is dimmed. Clicking an icon scrolls
// to its card and opens it (2026-11-03). Each icon's shape says what happened
// and its tile the action group (2026-11-12); the legend under the line names
// the eight tile colours, so colour is never the only cue.
const BUCKET_MIN = 30          // activities within 30 minutes share a column (a 20 px tile fits at 1366)
const MAX_STACK = 4            // more than this in one column shows "+N"

// The minute of the day a stored time falls on, in the chosen zone, with its day.
function placeOf(ts, time) {
  const p = ts ? localParts(ts, time.pref, time.machine) : null
  return p ? { day: p.day, minute: p.h * 60 + p.mi } : null
}

export default function DayStrip({ items, onPick, partial }) {
  // The strip is drawn on the chosen zone's day the story groups by, and its
  // axis names that zone (time.tag), so no hour is misread.
  const time = useTime()
  const first = items.find((it) => it.ts_start)
  const zoneName = time.tag(first ? (first.story_ts || first.ts_start) : undefined)
  const columns = useMemo(() => {
    const by = new Map()
    for (const it of items) {
      const at = placeOf(it.story_ts || it.ts_start, time)
      if (at === null) continue
      const key = Math.floor(at.minute / BUCKET_MIN)
      if (!by.has(key)) by.set(key, [])
      by.get(key).push(it)
    }
    return [...by.entries()].sort((a, b) => a[0] - b[0])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items, time.pref, time.machine])
  // Stretches where keyboard or mouse input was recorded (input activities),
  // drawn behind the icons: activity inside a band had input at that time.
  const bands = useMemo(() => items.filter((it) => it.activity === 'input')
    .map((it) => {
      const a = placeOf(it.story_ts || it.ts_start, time)
      const b = placeOf(it.ts_end || it.ts_start, time)
      const end = a && b && b.day > a.day ? 1440 : (b ? b.minute : null)
      return { id: it.event_id, a: a ? a.minute : null, b: end, label: it.description }
    })
    .filter((x) => x.a !== null && x.b !== null && x.b >= x.a),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [items, time.pref, time.machine])
  if (columns.length === 0) return null
  return (
    <div className="day-strip" aria-label="This day's activity by time">
      <div className="ds-axis">
        {[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => (
          <span key={h} style={{ left: `${(h / 24) * 100}%` }}>
            {String(h).padStart(2, '0')}:00{h === 0 ? ' ' + zoneName : ''}
          </span>
        ))}
      </div>
      {partial && (
        <div className="ds-note">
          Showing the {items.length} activities loaded so far; load more below to fill the rest of the day.
        </div>
      )}
      <div className="ds-lane">
        {bands.map((band) => (
          <div key={'in' + band.id} className="ds-input"
            style={{ left: `${(band.a / 1440) * 100}%`, width: `${Math.max(0.3, ((band.b - band.a) / 1440) * 100)}%` }}
            title={band.label} />
        ))}
        {columns.map(([key, its]) => (
          <div key={key} className="ds-col"
            style={{ left: `${((key * BUCKET_MIN + BUCKET_MIN / 2) / 1440) * 100}%` }}>
            {its.slice(0, MAX_STACK).map((it) => {
              const id = it.kind === 'group' ? 'g' + it.event_ids[0] : it.event_id
              const sev = SEVERITY_STYLE[it.severity] || SEVERITY_STYLE.routine
              const flagged = it.severity === 'suspicious' || it.severity === 'critical'
                || it.severity === 'notable'
              const computer = it.actor === 'computer'
              const label = (it.kind === 'group' ? it.text : it.description) || ''
              return (
                <button key={id} className={'ds-dot' + (computer ? ' ds-computer' : '')}
                  title={`${time.clock(it.ts_start)} ${time.tag(it.ts_start)} - ${groupWords(it.activity)} - ${label}`}
                  style={flagged ? { boxShadow: `0 0 0 2px ${it.severity === 'critical' ? '#ff3b56' : sev.color}` } : null}
                  onClick={() => onPick(id)}>
                  <ActivityIcon activity={it.activity} userRule={Boolean(it.user_rule)} size={20} />
                  {it.kind === 'group' && <span className="ds-n">{it.count}</span>}
                </button>
              )
            })}
            {its.length > MAX_STACK && (
              <button className="ds-more" title={`${its.length - MAX_STACK} more in this ${BUCKET_MIN} minutes`}
                onClick={() => onPick(its[MAX_STACK].kind === 'group'
                  ? 'g' + its[MAX_STACK].event_ids[0] : its[MAX_STACK].event_id)}>
                +{its.length - MAX_STACK}
              </button>
            )}
          </div>
        ))}
      </div>
      <GroupLegend />
    </div>
  )
}

function groupWords(activity) {
  const g = ACTION_GROUPS.find((x) => x.id === groupOf(activity))
  return g ? g.words : 'Other'
}

// What the icon tiles' colours mean: one swatch per action group, named.
export function GroupLegend() {
  return (
    <div className="ds-legend" aria-label="What the icon colours mean">
      <span className="ds-legend-t">Tile colour:</span>
      {ACTION_GROUPS.map((g) => (
        <span key={g.id} className="ds-legend-i" data-group={g.id}>
          <i className="ds-legend-sw" style={{ background: GROUP_TILE[g.id] }} aria-hidden="true" />{g.words}
        </span>
      ))}
    </div>
  )
}
