import { Icon } from './icons.jsx'
import { ACTOR_LANES, ACTOR_LANE_STYLE, HELD_STYLE, actorOf, isFlagged } from '../styles/tokens.js'

// Who it was, in five lanes (round UA; the full edition's, its words its own,
// editionParts.js): the person, an AI agent, the applications' own work,
// Windows' own work, and what the evidence did not decide. Each lane
// says how many of the filter's activities are its own, as the server counts
// them (revision 17, J1). The apps' and
// Windows' lanes are folded by default: their activities stay out of the story
// except what needs review, and pressing the lane shows or folds them again.
// Windows' lane never stands on its light blue alone: the chip, the hatch and
// its words go with it. Not decided is dashed, its own lane, never under the
// person.
export function laneCounts(events) {
  const counts = Object.fromEntries(ACTOR_LANES.map((k) => [k, 0]))
  for (const e of events || []) {
    if (e.kind === 'group') {
      const lane = actorOf((e.members && e.members[0]) || e)
      counts[lane] += e.count || (e.event_ids || []).length || 1
    } else {
      counts[actorOf(e)] += 1
    }
  }
  return counts
}

// Whether an activity (or a folded repeat) is shown with these lanes open.
export function laneShows(e, open) {
  const lead = e.kind === 'group' ? ((e.members && e.members[0]) || e) : e
  const lane = actorOf(lead)
  if (!ACTOR_LANE_STYLE[lane].folded || open.has(lane)) return true
  return isFlagged(e) || isFlagged(lead)
}

// The lanes' totals as the server counts them for the whole filter (the
// summary's by_lane), never only the pages read so far (round UBA-R4,
// revision 17, J1). The held lane is counted once, under its own key, and
// never in the Not decided chip (revision 21, item 12).
export function totalsByLane(totals) {
  if (!Array.isArray(totals)) return null
  const counts = Object.fromEntries(ACTOR_LANES.map((k) => [k, 0]))
  counts.held = 0
  for (const t of totals) {
    const actor = t && t.actor
    const lane = actor === 'held' ? 'held' : ACTOR_LANES.includes(actor) ? actor : 'undecided'
    counts[lane] += Number((t && (t.events ?? t.records)) || 0)
  }
  return counts
}

// The held lane (revision 20, R16): the summary's by_lane "held" entry, the
// rows set apart for a closer look; its own chip beside the five lanes.
export function heldOf(totals) {
  if (!Array.isArray(totals)) return 0
  const t = totals.find((x) => x && x.actor === 'held')
  return t ? Number(t.events ?? t.records ?? 0) : 0
}

export default function ActorLanes({ events, open, onToggle, totals }) {
  const counts = totalsByLane(totals) || laneCounts(events)
  const held = heldOf(totals)
  return (
    <div className="ua-lanes" role="group" aria-label="Who it was">
      {ACTOR_LANES.map((key) => {
        const s = ACTOR_LANE_STYLE[key]
        const n = counts[key]
        const folded = s.folded && !open.has(key)
        const words = s.folded ? `${s.label}: ${n.toLocaleString()}` : s.label
        return (
          <button key={key} type="button" className={'ua-lane' + (folded ? ' is-folded' : '')}
            data-ua-lane={key} data-ua-count={n} style={{ '--actor': s.color, '--actor-text': s.text || s.color }}
            disabled={!s.folded || !n} aria-pressed={s.folded ? !folded : undefined}
            onClick={() => s.folded && onToggle(key)}
            title={s.title + (s.folded ? (folded
              ? ' - folded: only what needs review is shown. Press to show all of them.'
              : ' - shown in the story. Press to fold them again.') : '')}>
            {s.icon
              ? <span className="ua-lane-icon" data-ua-icon={s.icon}><Icon name={s.icon} size={14} color={s.color} /></span>
              : <span className="ua-lane-dot" />}
            <span className="ua-lane-words">{words}</span>
            {!s.folded && <span className="ua-lane-n">{n.toLocaleString()}</span>}
            {s.folded && <span className="ua-lane-state">{folded ? 'folded' : 'shown'}</span>}
          </button>
        )
      })}
      {held > 0 && (
        <span className="ua-lane ua-lane-held" data-ua-lane="held" data-ua-count={held}
          style={{ '--actor': HELD_STYLE.color, '--actor-text': HELD_STYLE.text }} title={HELD_STYLE.title}>
          <span className="ua-lane-dot" />
          <span className="ua-lane-words">{HELD_STYLE.label}</span>
          <span className="ua-lane-n">{held.toLocaleString()}</span>
        </span>
      )}
      <span className="ua-lanes-note">{totals ? 'in these filters' : 'in this story'}</span>
    </div>
  )
}
