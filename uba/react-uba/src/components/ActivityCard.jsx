import { ActivityIcon, Icon } from './icons.jsx'
import FactBadges from './FactBadges.jsx'
import { useTime } from '../timeContext.js'
import {
  actorStyleOf, SEVERITY_STYLE, CONFIDENCE_TIER, CONFIDENCE_LABEL,
  activityLabel, isFlagged, displayUser, USER_BASIS_NOTE,
  evidenceSourceLabel, evidenceDetail, APP_STATE_STYLE,
  actorOf, ACTOR_COLOR, ACTOR_LANE_STYLE,
} from '../styles/tokens.js'
import { useEdition, slimLaneOf } from '../edition.js'
import { word } from '../editionParts.js'
import { editionPart } from '../editionViews.js'

// The activity's clock in the chosen zone and clock (timeContext); a 12-hour
// clock's AM or PM sits under the time, so the rail keeps its width.
function RailTime({ ts }) {
  const time = useTime()
  const words = time.clock(ts)
  const [hm, ap] = words.split(' ')
  return (
    <span className="tl-railtime" title={ts ? `${time.clock(ts, { seconds: true })} ${time.words(ts)}` : 'No exact time'}>
      {hm}{ap && <i className="tl-ap">{ap}</i>}
    </span>
  )
}

// The full name history of a renamed file: oldest → … → current.
function RenameChain({ names, flagged }) {
  return (
    <div className="rename-chain" title="Name history (oldest to current)">
      {names.map((n, i) => (
        <span key={i}>
          <span className={'rn-name' + (i === names.length - 1 ? ' current' : '')}
            style={i === names.length - 1 && flagged ? { color: '#ff3b56' } : null}>
            {n}
          </span>
          {i < names.length - 1 && <span className="rn-arrow">→</span>}
        </span>
      ))}
    </div>
  )
}

// The lane's words on a card's pill (round 7, R1); the AI lane is the AI
// tool's own session record and nothing else (round 11, R11-9)
// (Windows' lane's words are the full edition's, editionParts.js)
const LANE_WORDS = { person: 'Person', ai: 'AI agent (own session record)', computer: word('windows_itself', 'Windows'),
  apps: word('app_by_itself', 'App'), undecided: 'Not decided' }

export default function ActivityCard({ event, isLast, expanded, onToggle, onOpenFull }) {
  const edition = useEdition()
  if (edition.slim) return <SlimCard event={event} isLast={isLast} expanded={expanded} onToggle={onToggle} onOpenFull={onOpenFull} />
  return <FullCard event={event} isLast={isLast} expanded={expanded} onToggle={onToggle} onOpenFull={onOpenFull} />
}

// The slim edition's card (edition.js): the same card, its lane the AI
// agent's own session record or Other, and no label of who did it.
function SlimCard(props) {
  const edition = useEdition()
  const lane = slimLaneOf(props.event)
  const style = (edition.lanes || []).find((l) => l.key === lane) || {}
  return <FullCard {...props} slimLane={{ key: lane, label: style.label || lane, color: style.color }} />
}

function FullCard({ event, isLast, expanded, onToggle, onOpenFull, slimLane }) {
  const DriverLines = editionPart('CardDriverLines')
  const driverTitle = editionPart('driverTitle')
  const flagged = isFlagged(event)
  // through the one actor_type normaliser (round UBA-R2, revision 13, L5)
  const actor = actorStyleOf(event.actor_type)
  // Who did it is the row's lane (round 7, R1): its dot, colour and pill come
  // from the lane the store keeps (actorOf), never from who-drove's driver
  // word; red only for what needs review.
  const lane = slimLane ? slimLane.key : actorOf(event)
  const own = !slimLane && (lane === 'computer' || lane === 'apps') ? ACTOR_LANE_STYLE[lane] : null
  const laneStyle = slimLane ? { color: slimLane.color } : (ACTOR_LANE_STYLE[lane] || ACTOR_LANE_STYLE.undecided)
  // the slim edition colours the AI agent's lane only
  const driverColor = slimLane ? (lane === 'ai' ? slimLane.color : null) : lane === 'undecided' ? null : laneStyle.color
  const dotColor = flagged ? '#ff3b56' : (driverColor || ACTOR_COLOR.unknown)
  const sev = SEVERITY_STYLE[event.severity] || SEVERITY_STYLE.routine
  const conf = CONFIDENCE_TIER[event.confidence] || { label: event.confidence, color: '#8c95ab' }
  const user = displayUser(event)
  // the slim edition's pill: the AI agent's own session record, and only it
  const op = slimLane
    ? (lane === 'ai' ? { label: LANE_WORDS.ai, color: slimLane.color, bg: 'transparent' } : null)
    : { label: LANE_WORDS[lane] || LANE_WORDS.undecided, color: laneStyle.text || laneStyle.color, bg: 'transparent' }

  return (
    <div className={'tl-row' + (isLast ? ' last' : '')} id={'story-' + event.event_id}
      data-ua-actor={slimLane ? lane : actorOf(event)}>
      <span className="tl-line" />
      <span className="tl-dot" style={{
        background: dotColor,
        boxShadow: flagged ? '0 0 0 4px rgba(255,59,86,0.18)' : 'none',
      }} />
      {/* the time rides the rail, next to its dot, so every time lines up in one column */}
      {/* an activity from before the filtered day sits at the day's start,
          its real start said in its line (round UBA-R4, revision 11, R11-1) */}
      <RailTime ts={event.story_ts || event.ts_start} />

      <div className={'tl-card' + (flagged ? ' flagged' : '') + (driverColor ? ' driven' : '')}
        style={driverColor ? { '--drv': driverColor } : null}
        role="button" tabIndex={0}
        title="Click for proof · double-click for full evidence"
        onClick={() => onToggle(event.event_id)}
        onDoubleClick={() => onOpenFull(event.event_id)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && e.shiftKey) onOpenFull(event.event_id)
          else if (e.key === 'Enter') onToggle(event.event_id)
        }}>
        {/* main row: icon · sentence · right meta cluster (uses the width) */}
        <div className="tl-main">
          <span className="tl-icon">
            <ActivityIcon activity={event.activity} userRule={Boolean(event.user_rule)} size={22} />
          </span>

          <div className="tl-center">
            <p className="tl-text">{event.description}
              {event.since ? <span className="tl-since"> ({event.since})</span> : null}</p>
            <FactBadges details={event.details} />
            {Array.isArray(event.details?.rename_chain) && event.details.rename_chain.length >= 2 && (
              <RenameChain names={event.details.rename_chain} flagged={flagged} />
            )}
            <div className="tl-chips">
              {/* what kind of action, on the left beside the user, where the eye starts */}
              <span className="pill cat">{activityLabel(event.activity)}</span>
              {APP_STATE_STYLE[event.app_state] && (
                <span className="pill operator" style={{ color: APP_STATE_STYLE[event.app_state].color, background: APP_STATE_STYLE[event.app_state].bg }}
                  title={event.app_state_basis || APP_STATE_STYLE[event.app_state].label}>
                  {APP_STATE_STYLE[event.app_state].label}
                </span>
              )}
              {op && (
                <span className="pill operator" style={{ color: op.color, background: op.bg }}
                  title={slimLane ? "From the AI agent's own session record"
                    : (driverTitle ? driverTitle(event, op) : op.label)}
                  data-ua-icon={own && lane === 'computer' && event.own_kind ? 'chip' : undefined}>
                  {own && lane === 'computer' && event.own_kind
                    ? <Icon name="chip" size={11} color={own.color} style={{ marginRight: 4, verticalAlign: -1 }} /> : null}
                  {op.label}
                </span>
              )}
              <span className="user-chip"
                title={user.definitive ? 'User named by the evidence' : 'Signed-in user at this time — not proof they performed it'}>
                <Icon name={user.definitive ? 'user' : 'clock'} size={11} strokeWidth={2.4}
                  style={{ verticalAlign: '-1px', marginRight: 4 }} />
                {user.text}{user.basis === 'session' ? ' · logged-in' : ''}
              </span>
              {/* Session context has always been in the payload and rendered
                  nowhere. It is an annotation, never attribution. */}
              {event.session_context && (
                <span className="session-chip"
                  title="Which sign-in session this moment falls inside — context, not proof of who acted">
                  {event.session_context}
                </span>
              )}
              {/* moved off the right edge so every tag sits on the left, in one row;
                  the account's pill only on the person's lane (round UBA-R4,
                  revision 11, R11-5) */}
              {lane === 'person' && (
                <span className="pill" style={{ color: actor.color, background: actor.bg }}>{actor.label}</span>
              )}
              {event.user_rule && (
                <span className="rule-badge" title="Found by a behaviour rule you created">Your rule</span>
              )}
              {flagged && (
                <span className="pill" style={{ color: sev.color, background: sev.bg }}>Needs review</span>
              )}
              {event.aggregate_count > 1 && (
                <span className="count-pill">{event.aggregate_count.toLocaleString()}×</span>
              )}
            </div>
          </div>

          <div className="tl-meta">
            <span className="chevron" style={{ transform: expanded ? 'rotate(180deg)' : 'none' }}>▾</span>
          </div>
        </div>

        {expanded && (
          <div className="tl-proof" onClick={(e) => e.stopPropagation()}>
            <div className="proof-head">
              <span className="proof-title">Forensic proof</span>
              <span className="pill" style={{ color: conf.color, background: `${conf.color}22` }}>
                {conf.label}
              </span>
            </div>
            <ul className="proof-list">
              {(event.evidence || []).map((ref, i) => (
                <li key={i}>
                  <span className="proof-src">{evidenceSourceLabel(ref)}</span>
                  <span className="proof-arrow">→</span>
                  <span className="proof-detail">{evidenceDetail(ref)}</span>
                </li>
              ))}
              {(!event.evidence || event.evidence.length === 0) && (
                <li className="proof-detail">{CONFIDENCE_LABEL[event.confidence] || event.confidence}</li>
              )}
            </ul>
            {event.caveat && <p className="proof-note caveat">⚠ {event.caveat}</p>}
            {flagged && (
              <p className="proof-note flag">This activity was flagged for analyst review ({sev.label.toLowerCase()}).</p>
            )}
            <p className="proof-note">
              <strong>User:</strong> {user.text} — {USER_BASIS_NOTE[user.basis]}
            </p>
            {APP_STATE_STYLE[event.app_state] && event.app_state_basis && (
              <p className="proof-note">
                <strong>{APP_STATE_STYLE[event.app_state].label}:</strong> {event.app_state_basis}
              </p>
            )}
            {/* no foreground or background decided: the reason, said plainly
                (an hourly record with no App Timeline row, round D152-UBATIME) */}
            {!APP_STATE_STYLE[event.app_state] && event.app_state_basis && (
              <p className="proof-note" data-ua="app-state-unknown">
                <strong>In front or behind:</strong> {event.app_state_basis}
              </p>
            )}
            {/* the full edition's own lines about the row (components/private,
                editionViews.js) */}
            {DriverLines && !slimLane && <DriverLines event={event} op={op} />}
            <button className="proof-btn" onClick={() => onOpenFull(event.event_id)}>
              View full evidence →
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
