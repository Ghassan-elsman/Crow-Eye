import logo from '../assets/crow-eye-logo.png'
import { useEdition } from '../edition.js'
import { word } from '../editionParts.js'

// The full edition's views; its drivers tab is named in its own words
// (editionParts.js) and shown only where its view is built in (App.jsx)
const VIEWS = [
  { id: 'storyline', label: 'Activity Story' },
  { id: 'drivers', label: word('driver_tab', 'Drivers') },
  { id: 'map', label: 'Activity Map' },
  { id: 'signins', label: 'Sign-ins' },
  { id: 'coverage', label: 'What we can see' },
  { id: 'rules', label: 'Rules' },
]
// The slim edition's views (edition.js): the story, the AI agent activity
// and the time in front, then the views both editions keep
const SLIM_VIEWS = [
  { id: 'storyline', label: 'Activity Story' },
  { id: 'agents', label: 'AI agent activity' },
  { id: 'in_front', label: 'Time in front' },
  { id: 'map', label: 'Activity Map' },
  { id: 'signins', label: 'Sign-ins' },
  { id: 'coverage', label: 'What we can see' },
  { id: 'rules', label: 'Rules' },
]

export default function TopBar({ view, setView, summary, coverage, sessionsReport }) {
  const edition = useEdition()
  const views = edition.slim ? SLIM_VIEWS : VIEWS
  // Rules turned off in Settings: a count, in slate - a choice, not a gap.
  const rulesOff = coverage && coverage.counts ? (coverage.counts.off || 0) : 0
  const total = summary
    ? (summary.by_class || []).reduce((a, c) => a + c.events, 0)
    : 0
  const gaps = coverage ? coverage.counts.degraded + coverage.counts.unavailable : 0
  const sessionCount = sessionsReport ? (sessionsReport.sessions || []).length : 0

  return (
    <div className="topbar">
      <div className="tb-brand">
        <span className="logo-badge">
          <img src={logo} alt="Crow-Eye" />
        </span>
        <div className="tb-titles">
          <h1><span className="eye">Crow-Eye</span> UBA</h1>
          <div className="tb-sub">{edition.slim
            ? "User behavior: each session's story, the AI agent activity and the time in front"
            : 'User behavior — what the person did, and what the computer did'}</div>
        </div>
      </div>

      <div className="viewswitch">
        {views.map((v) => (
          <button key={v.id} className={view === v.id ? 'active' : ''} data-view={v.id}
            onClick={() => setView(v.id)}>
            {v.label}
            {v.id === 'coverage' && gaps > 0 && (
              <span className="tab-badge">{gaps}</span>
            )}
            {v.id === 'signins' && sessionCount > 0 && (
              <span className="tab-badge">{sessionCount}</span>
            )}
            {v.id === 'rules' && rulesOff > 0 && (
              <span className="tab-badge muted" title="Rules turned off in Settings">
                {rulesOff} off
              </span>
            )}
          </button>
        ))}
      </div>

      <div className="tb-right">
        {summary && (
          <span className="tb-stat">
            <strong>{total.toLocaleString()}</strong> events
          </span>
        )}
      </div>
    </div>
  )
}
