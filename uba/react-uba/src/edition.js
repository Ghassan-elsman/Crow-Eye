// THE EDITION (uba/edition.py, the bridge's getEdition): the full User
// Behavior window, or the desktop's slim one. The slim edition tells each
// session's story with two lanes, the AI agent's own session records and
// Other, and keeps the AI agent activity and the time in front; the full
// analysis is in Crow-Eye Sentinel (its one line, `note`, says so).
//
// The window starts full (the dev server, and a bridge without the slot) and
// is slim only when the bridge says so - or when the full edition's parts are
// not in this build (editionParts.js HAS_FULL): a copy built without them is
// the slim edition, whatever the bridge says.
import { createContext, useContext } from 'react'
import { ACTOR_COLOR } from './styles/tokens.js'
import { SLIM_LANE_WORDS } from './filters.js'
import { HAS_FULL } from './editionParts.js'

export const FULL = 'full'
export const SLIM = 'slim'

// The slim edition's lanes, in their order (uba/edition.py SLIM_LANES)
export const SLIM_LANES = [
  { key: 'ai', label: SLIM_LANE_WORDS.ai, color: ACTOR_COLOR.ai },
  { key: 'other', label: SLIM_LANE_WORDS.other, color: '#8c95ab' },
]

export const FULL_EDITION = Object.freeze({ edition: FULL, slim: false, note: '', lanes: null })
export const SLIM_EDITION = Object.freeze({ edition: SLIM, slim: true, note: '', lanes: SLIM_LANES })
// The edition the window starts in: full where its parts are built in
export const START_EDITION = HAS_FULL ? FULL_EDITION : SLIM_EDITION

// getEdition's answer as the window's edition; anything else is the full one
// where its parts are built in, else the slim one.
export function editionOf(answer) {
  if (!answer || answer.edition !== SLIM) {
    return HAS_FULL ? FULL_EDITION : { ...SLIM_EDITION, note: String((answer && answer.note) || '') }
  }
  const lanes = Array.isArray(answer.lanes) && answer.lanes.length
    ? answer.lanes.map((l) => ({ ...(SLIM_LANES.find((x) => x.key === l.key) || {}), ...l }))
    : SLIM_LANES
  return { edition: SLIM, slim: true, note: String(answer.note || ''), lanes }
}

// A row's slim lane: the store's own ('ai' or 'other'), else the AI agent's
// exactly when its rule is one of the agent's own records (uba/edition.py
// lane_of).
export function slimLaneOf(e) {
  const lane = e && (e.lane || e.actor)
  if (lane === 'ai' || lane === 'other') return lane
  return String((e && e.rule_id) || '').startsWith('ai_agent') ? 'ai' : 'other'
}

export const EditionContext = createContext(FULL_EDITION)
export const useEdition = () => useContext(EditionContext)
