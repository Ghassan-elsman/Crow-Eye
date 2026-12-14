// Crow-Eye "Sentinel" palette (prototype). Dark navy base, crimson signal
// accent, green = high confidence, blue = the person, gray = the computer.
// The full edition's words for its lanes are its own (editionParts.js).
import { word, part } from '../editionParts.js'

export const COLORS = {
  bg: '#070911',
  panel: '#0d121f',
  panelHover: '#121a2b',
  border: '#1c2333',
  borderStrong: '#2a3349',
  text: '#e9ecf4',
  textDim: '#8c95ab',
  textFaint: '#525b72',
  red: '#ff3b56',
  green: '#34e0a1',
  blue: '#4f8eff',
  gray: '#9aa3b8',
  indigo: '#8b8cf8',
  amber: '#f0a93b',
}

// Whose account the evidence names (actor_type): a record's attribution,
// never who did it. The person blue is the person's lane's alone (round 7):
// an account names whose account it ran under, so it wears a neutral slate.
export const ACTOR_STYLE = {
  User: { color: '#8a93ab', bg: 'rgba(138,147,171,0.13)', label: 'User action' },
  Application: { color: '#9aa3b8', bg: 'rgba(154,163,184,0.13)', label: 'Program action' },
  System: { color: '#9aa3b8', bg: 'rgba(154,163,184,0.13)', label: 'System action' },
  '': { color: '#9aa3b8', bg: 'rgba(154,163,184,0.13)', label: 'Unattributed' },
}

// Behavior class -> friendly label (kept for filters). A class is a record
// kind, never who did it: no lane colour (round 7).
export const CLASS_STYLE = {
  user: { color: '#8a93ab', label: 'User' },
  application: { color: '#9aa3b8', label: 'Program' },
  system_app: { color: '#9aa3b8', label: 'System program' },
  system: { color: '#9aa3b8', label: 'System' },
  signal: { color: '#9aa3b8', label: 'Signal' },
}

export const SEVERITY_STYLE = {
  routine: { color: '#8c95ab', bg: 'rgba(154,163,184,0.12)', label: 'Routine' },
  notable: { color: '#f0a93b', bg: 'rgba(240,169,59,0.13)', label: 'Notable' },
  suspicious: { color: '#ff3b56', bg: 'rgba(255,59,86,0.13)', label: 'Suspicious' },
  critical: { color: '#ffffff', bg: '#ff3b56', label: 'Critical' },
}

// ACTOR COLOURS - what drove an activity, and nothing else (every card
// about people, AI agents or apps and automation wears its toggle's
// colour; the meaning is kept for later use). One hue per Driven-by toggle:
//   blue   #4f8eff  people: a person at the keyboard, or a person remotely
//   cyan   #22d3ee  AI agents: what an agent ran, from its own session record
//   dark orange #b45309 apps and automation: a program's own work, a script
//                  (fuchsia #e879f9 until round UA; the owner's choice, 2026-11-15:
//                  "application make it orange", then "it should be dark orange")
//   slate  #525b72  not decided by the evidence (no toggle)
// Never red (urgent) or amber (the "notable" severity); not violet either,
// which the Sentinel console uses for "waiting" and "held". An actor colour is
// a stripe, a dot, an outline or text - never a filled background (a blue
// fill means "selected" there). Agreed with Crow-Eye Sentinel's console,
// which uses the same values for its actor roles.
// MEASURE: a number's kind (bytes, seconds, counts) on a fact badge carries no
// hue - the icon in the unit grey, the value in white; what tells a measure is
// its icon and card, which keeps colour free for meaning. Agreed with Crow-Eye
// Sentinel's console (roles "unit" #A3A8B3 and "value").
export const MEASURE_COLOR = '#a3a8b3'
// COMPUTER: light blue (periwinkle) #b8c4ff is Windows' own work - its
// services, Defender, Windows Update, the indexer (round UA). It sits close to
// the people blue and the AI cyan, so it is never shown by colour alone: a
// chip icon, a hatched band, its lane's words and a lane of its own,
// never beside the person in one mark. An application's own work is
// apps' dark orange, with its own label and icon: it sits close to the Files
// activity tile (#a74f21), so the lane never stands on colour alone either.
export const ACTOR_COLOR = { people: '#4f8eff', ai: '#22d3ee', apps: '#b45309', unknown: '#525b72', computer: '#b8c4ff' }
export const OPERATOR_STYLE = {
  person: { label: 'Person at the keyboard', color: ACTOR_COLOR.people, bg: 'transparent' },
  remote_person: { label: 'Person, remotely', color: ACTOR_COLOR.people, bg: 'transparent' },
  program: { label: word('program_by_itself', 'Program'), color: ACTOR_COLOR.apps, bg: 'transparent' },
  automation: { label: 'Automation', color: ACTOR_COLOR.apps, bg: 'transparent' },
  ai_agent: { label: 'AI agent', color: ACTOR_COLOR.ai, bg: 'transparent' },
}
// Whether the program was the window in front, or running behind, at that moment.
export const APP_STATE_STYLE = {
  foreground: { label: 'In front', color: '#4f8eff', bg: 'rgba(79,142,255,0.10)' },
  background: { label: 'In the background', color: '#9aa3b8', bg: 'rgba(154,163,184,0.10)' },
}

// The same verdict as one key per activity (uba/engine/event_store.py
// DRIVER_SQL): the full edition's tab of drivers (its tiles, rows and bars), and the filter
// they open. The desktop names an AI agent only from the agent's own session
// record; cyan, not red - red is for what is urgent.
export const DRIVERS = ['person', 'remote', 'program', 'script', 'ai_agent', 'unknown']
// A driver word says what who-drove found, never whose lane a row is in
// (round 7, R1): "program" and "script" wear no lane colour and name no
// group; a row's colour is its lane's (actorOf, ACTOR_LANE_STYLE).
export const DRIVER_STYLE = {
  person: { label: 'Person at the keyboard', short: 'Person', color: ACTOR_COLOR.people, group: 'people' },
  remote: { label: 'Person, remotely', short: 'Remote', color: ACTOR_COLOR.people, group: 'people' },
  program: { label: word('program_by_itself', 'Program'), short: 'Program', color: ACTOR_COLOR.unknown, group: '' },
  script: { label: 'Script or automation', short: 'Script', color: ACTOR_COLOR.unknown, group: '' },
  ai_agent: { label: 'AI agent (its own session record)', short: 'AI agent', color: ACTOR_COLOR.ai, group: 'ai' },
  unknown: { label: 'Not decided by the evidence', short: 'Not decided', color: ACTOR_COLOR.unknown, group: '' },
}

// A colour at a given opacity, for a toggle's tinted fill (QtWebEngine's
// Chromium has no color-mix()).
export function tint(hex, a) {
  const h = String(hex || '#8b8cf8').replace('#', '')
  const n = parseInt(h.length === 3 ? h.split('').map((c) => c + c).join('') : h, 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`
}
// The style of a toggle chip in its own colour: on, a tinted fill and border.
export function chipStyle(color, on) {
  return { '--c': color, '--t': tint(color, on ? 0.16 : 0.08) }
}


// WHO IT WAS, IN LANES (round UA; the full edition's). The story keeps five
// lanes: the person, an AI agent, the applications' own work, Windows' own
// work, and what the evidence did not decide. The store says each activity's
// lane (event_store: `actor`, by the full edition's predicate); Windows' own
// and the applications' own work is folded by default, counted, and only what
// needs review is shown from it. Windows' lane is light blue, close to the
// people blue and the AI cyan, so it never stands on colour alone: a chip
// icon, a hatched band, its words and its own lane. Not decided is dashed.
// The lanes' words are the full edition's (editionParts.js).
export const ACTOR_LANES = ['person', 'ai', 'apps', 'computer', 'undecided']
export const ACTOR_LANE_STYLE = {
  person: { label: 'Person', color: ACTOR_COLOR.people, title: 'A person at the keyboard, or a person signed in remotely' },
  ai: { label: 'AI agent', color: ACTOR_COLOR.ai,
    title: "What an AI agent ran, as the AI tool's own session record (ai_agents.db) says" },
  apps: { label: word('apps_by_themselves', 'Apps'), color: ACTOR_COLOR.apps, text: '#d97a2b', folded: true,
    title: "An installed program's own work: updaters, sync clients, vendor helpers, scheduled tasks" },
  computer: { label: word('windows_itself', 'Windows'), color: ACTOR_COLOR.computer, folded: true, icon: 'chip', hatch: true,
    title: word('windows_lane_title', 'Windows Update, Defender, the search indexer, the NTFS files') },
  undecided: { label: 'Not decided', color: ACTOR_COLOR.unknown, text: '#8a93ab', dashed: true,
    title: 'Activities the evidence did not decide' },
}
// The held lane (round UBA-R4, revision 20, R16; revision 21, items 5 and
// 12): the rows set apart for a closer look, counted apart (the summary's
// by_lane "held" entry and its count of those rows), so Not decided means
// missing evidence only. It is a lane key of its own in the window's request (`held`), with
// its own toggle beside the five lanes; turning another lane off never hides
// it.
export const HELD_STYLE = { label: word('held_for_review', 'Held'), color: ACTOR_COLOR.unknown, text: '#8a93ab',
  title: word('held_title', 'Rows set apart for a closer look') }
// every key the window's `lanes` request can name: the five lanes and the
// held lane (revision 21, item 5)
export const FILTER_LANES = [...ACTOR_LANES, 'held']
// The filter bar's lane toggles (round 7, R1): the five lanes, each
// in its lane's colour, all on by default; turning one off hides its lane
// (the store's `lanes` filter), never a driver word. Not decided last.
export const DRIVER_GROUPS = ACTOR_LANES.map((k) => ({
  key: k, label: k === 'person' ? 'People' : k === 'ai' ? 'AI agents' : ACTOR_LANE_STYLE[k].label,
  color: ACTOR_LANE_STYLE[k].color, title: ACTOR_LANE_STYLE[k].title }))

// The lane toggles: a lane is on when no lane filter is set or it is in it. Off
// removes it; all on again clears the filter. The held lane is one of the
// keys (revision 21, item 5): turning another lane off keeps it in the
// request, so held rows stay shown until its own toggle hides them.
export function laneGroupOn(lanes, key) {
  return !(lanes || []).length || lanes.includes(key)
}
export function toggleLane(lanes, key) {
  const base = (lanes || []).length ? lanes : FILTER_LANES
  const next = base.includes(key) ? base.filter((k) => k !== key) : [...base, key]
  return FILTER_LANES.every((k) => next.includes(k)) ? [] : FILTER_LANES.filter((k) => next.includes(k))
}

// The AI tool's own session record (ai_agents.db: ai_agent_turn and its
// kin): the only row the desktop puts on the AI lane (round 11, R11-9:
// the record-based lane is kept). Nothing is inferred here: an
// agent's signals, a timer's rhythm or typing with no mouse are Sentinel's.
export function isAiRecord(event) {
  return String((event && event.rule_id) || '').startsWith('ai_agent')
}

// The lane of one activity: the store's own word and nothing else (round
// 11, R11-8). A row with no stored lane, or a word that is no lane, is Not
// decided: who-drove's stored verdict never makes it the person's (it may
// predate the case's rules, and the store's tiles count it Not decided, so
// the card, the drill-down and the replay must too). A row stored "ai" that
// is not the AI tool's own record is Not decided (R11-9), as the store's
// lane SQL reads it.
export function actorOf(event) {
  const lane = event && event.actor
  if (lane === 'ai') return isAiRecord(event) || isAgentNamed(event) ? 'ai' : 'undecided'
  return ACTOR_LANES.includes(lane) ? lane : 'undecided'
}

// A run, launch, foreground record or file change the AI agent's own session
// record names (round UBA-R4, revision 4, the lead's ruling A): the full edition's attribution
// stores operator_kind ai_agent with the record's basis. Record-based only:
// never a browser record (R11-5), never a stored "ai" without the basis.
// The basis's opening words: every basis the session record gives begins so.
// The basis is one of the full edition's fields (editionParts.js
// operatorBasis); a copy without it names no such row.
export const AGENT_RECORD_BASIS = "the agent's session"
export function isAgentNamed(event) {
  const rule = String((event && event.rule_id) || '')
  const basisOf = part('operatorBasis')
  return Boolean(event) && Boolean(basisOf) && event.operator_kind === 'ai_agent' && !rule.startsWith('browser_')
    && basisOf(event).startsWith(AGENT_RECORD_BASIS)
}

// The driver key of one activity: Python's own (event_store.DRIVER_SQL,
// sent by the day feed as `driver`) whenever the row carries it, as the lane
// is read (round UBA-R4, revision 6, ruling 6); else worked out as that SQL
// does: an AI agent only from the AI tool's own record, or a row it names.
const DRIVER_KEYS = ['ai_agent', 'script', 'person', 'remote', 'program', 'unknown']
const DRIVER_OPERATOR = { script: 'automation', person: 'person', remote: 'remote_person', program: 'program', unknown: 'unknown' }
export function driverOf(event) {
  if (event && DRIVER_KEYS.includes(event.driver)) return event.driver
  if (isAiRecord(event) || isAgentNamed(event)) return 'ai_agent'
  return { automation: 'script', person: 'person', remote_person: 'remote', program: 'program' }[event.operator] || 'unknown'
}

export function operatorLabel(event) {
  const driver = driverOf(event)
  if (driver === 'ai_agent') return { ...OPERATOR_STYLE.ai_agent, label: 'AI agent' }
  // the operator the driver stands for when Python sent one
  const op = event && DRIVER_KEYS.includes(event.driver) ? DRIVER_OPERATOR[driver] : event.operator
  const s = OPERATOR_STYLE[op]
  if (!s) return null
  if (op === 'automation' && event.operator_kind === 'script') return { ...s, label: 'Script or automation' }
  return s
}

// A "flagged" event needs analyst review.
export function isFlagged(event) {
  return event.severity === 'suspicious' || event.severity === 'critical'
}

// activity -> { label } for the category pill. Icon comes from icons.jsx.
export const ACTIVITY_META = {
  // 2026-11-03: printing, Remote Desktop out, cloud sync, USB copies, files gathered.
  printer_added: { label: 'Printer' },
  remote_desktop_out: { label: 'Remote Desktop' },
  cloud_sync: { label: 'Cloud sync' },
  usb_copy: { label: 'USB copy' },
  files_collected: { label: 'Files gathered' },
  input: { label: 'Keyboard & mouse' },
  // AI agent sessions (ai_agents.db): Claude Code, Gemini CLI, Codex.
  ai_agent_session: { label: 'AI agent session' },
  ai_agent_command: { label: 'AI agent commands' },
  // Browser databases (browser_analysis.db). web_browsing already existed for
  // the registry-typed-URL rule and is reused by the real history rule.
  file_download: { label: 'Download' },
  application_state: { label: 'App state' },
  configuration_change: { label: 'Setting changed' },
  account_sync: { label: 'Account sync' },
  extension_install: { label: 'Browser extension' },
  credential_storage: { label: 'Stored credentials' },
  anti_forensics: { label: 'Anti-forensics' },
  // Round 11: curated site categories (uba/config/site_categories.json).
  web_search: { label: 'Web search' },
  site_visit: { label: 'Site visit' },
  file_upload: { label: 'Upload (inferred)' },
  communication_app: { label: 'Chat app' },
  crypto_wallet: { label: 'Crypto wallet' },
  open_tabs: { label: 'Open tabs' },
  media_playback: { label: 'Media' },
  // 2026-11-12: the bookmarks no rule read.
  bookmark: { label: 'Bookmark' },
  // Round MX42: rules written as data (behavior_rules.json "data" blocks).
  typed_address: { label: 'Typed address' },
  top_sites: { label: 'Most-visited sites' },
  reading_list: { label: 'Reading list' },
  capability_use: { label: 'Camera, microphone or location' },
  // Files Windows writes on its own (windows_maintained_file).
  system_upkeep: { label: 'Windows upkeep' },
  logon: { label: 'Session' },
  logoff: { label: 'Session' },
  unlock: { label: 'Session' },
  failed_logon: { label: 'Failed sign-in' },
  app_launch: { label: 'App launch' },
  program_run: { label: 'App execution' },
  process_created: { label: 'Process start' },
  program_presence: { label: 'Program present' },
  app_usage: { label: 'App usage' },
  app_installed: { label: 'App install' },
  folder_browsing: { label: 'Navigation' },
  file_opened: { label: 'File open' },
  file_created: { label: 'File create' },
  file_edited: { label: 'File edit' },
  file_renamed: { label: 'File rename' },
  file_copied: { label: 'File copy' },
  file_deleted: { label: 'File delete' },
  file_soft_deleted: { label: 'Recycle Bin' },
  usb_connected: { label: 'Device' },
  device_present: { label: 'Device' },
  web_browsing: { label: 'Web' },
  local_search: { label: 'Search' },
  network_usage: { label: 'Network' },
  network_changed: { label: 'Network' },
  network_session: { label: 'Network' },
  service_installed: { label: 'Service' },
  driver_present: { label: 'Driver' },
  autostart: { label: 'Persistence' },
  boot_shutdown: { label: 'Power' },
  time_changed: { label: 'Time change' },
  log_cleared: { label: 'Log cleared' },
  privileged_logon: { label: 'Admin logon' },
  runas: { label: 'Credentials' },
  account_enumeration: { label: 'Account lookup' },
  account_management: { label: 'Account admin' },
  windows_update: { label: 'Update' },
  // Round CE48-2: signal rows (behavior_class "signal"), graded by a Behaviour Wing.
  program_first_seen: { label: 'First seen' },
  persistence_first_seen: { label: 'First seen (auto-start)' },
}

export function activityLabel(activity) {
  return (ACTIVITY_META[activity] && ACTIVITY_META[activity].label) || activity
}

// THE ACTION GROUPS (the filter bar's Actions row, the replay's "Next sign-in"
// and the rest): every activity kind in one group, as data. The ids, the
// words, the order AND the lists are the Crow-Eye Sentinel console's
// (its ACTION_GROUPS), so "Sign-ins" means
// the same thing on both. A kind is LISTED in one group's `kinds`;
// test/actiongroups.test.mjs reads uba/config/behavior_rules.json and fails
// when a rule's kind is in no list, so the lists are kept whole by hand. At
// run time a kind no list names (an analyst's own rule) falls to its
// family's prefix (file_, network_, ai_agent_), else to System, so no filter
// ever loses it.
export const ACTION_GROUPS = [
  { id: 'signins', words: 'Sign-ins', next: 'Next sign-in',
    kinds: ['logon', 'logoff', 'unlock', 'failed_logon', 'privileged_logon', 'runas'] },
  { id: 'devices', words: 'Devices', next: 'Next device',
    kinds: ['usb_connected', 'device_present', 'usb_copy', 'printer_added', 'device', 'capability_use'] },
  { id: 'browser', words: 'Browser', next: 'Next browser activity',
    kinds: ['web_browsing', 'site_visit', 'web_search', 'file_download', 'file_upload', 'extension_install',
      'application_state', 'configuration_change', 'account_sync', 'credential_storage', 'anti_forensics',
      'communication_app', 'crypto_wallet', 'open_tabs', 'media_playback', 'bookmark',
      'typed_address', 'top_sites', 'reading_list'] },
  { id: 'programs', words: 'Programs', next: 'Next program',
    kinds: ['program_run', 'process_created', 'app_launch', 'app_usage', 'app_installed', 'program_presence',
      'presence', 'app_error', 'input', 'program_first_seen'] },
  { id: 'files', words: 'Files', next: 'Next file activity', prefix: 'file_',
    kinds: ['file_opened', 'file_created', 'file_edited', 'file_renamed', 'file_copied', 'file_deleted',
      'file_soft_deleted', 'file_access', 'folder_browsing', 'local_search', 'files_collected'] },
  { id: 'network', words: 'Network', next: 'Next network activity', prefix: 'network_',
    kinds: ['network_session', 'network_share', 'network_usage', 'network_changed', 'remote_desktop_out', 'cloud_sync'] },
  { id: 'ai_agents', words: 'AI agents', next: 'Next AI agent activity', prefix: 'ai_agent_',
    kinds: ['ai_agent_session', 'ai_agent_command'] },
  { id: 'system', words: 'System', next: 'Next system activity',
    kinds: ['service_installed', 'autostart', 'autostart_service', 'service_state_changed', 'boot_shutdown', 'log_cleared',
      'time_changed', 'driver_present', 'windows_update', 'persistence', 'execution', 'defense_evasion',
      'configuration', 'account_enumeration', 'account_management', 'system_upkeep',
      'persistence_first_seen'] },
]

// The group a kind is LISTED in, or null: the test's question.
export function listedGroupOf(activity) {
  const a = String(activity || '')
  const g = ACTION_GROUPS.find((x) => x.kinds.includes(a))
  return g ? g.id : null
}

// The group an activity is filtered and stepped by: its list, else its
// family's prefix, else System (null for no kind at all).
export function groupOf(activity) {
  const a = String(activity || '')
  if (!a) return null
  const listed = listedGroupOf(a)
  if (listed) return listed
  const fam = ACTION_GROUPS.find((g) => g.prefix && a.startsWith(g.prefix))
  return fam ? fam.id : 'system'
}

// Every kind a set of groups stands for: the kinds they name, and every kind
// in `seen` (the case's own, summary.by_activity) that falls in them. Sorted,
// so the same groups always send the same filter.
export function kindsOfGroups(ids, seen) {
  const want = new Set(ids || [])
  const out = new Set()
  for (const g of ACTION_GROUPS) if (want.has(g.id)) g.kinds.forEach((k) => out.add(k))
  for (const k of seen || []) if (want.has(groupOf(k))) out.add(k)
  return [...out].sort()
}

// The groups an `activities` filter holds whole: a group is on when every
// kind it stands for is in the filter. [] for no filter.
export function groupsOn(activities, seen) {
  const have = new Set(activities || [])
  if (!have.size) return []
  return ACTION_GROUPS.filter((g) => {
    const ks = kindsOfGroups([g.id], seen)
    return ks.length > 0 && ks.every((k) => have.has(k))
  }).map((g) => g.id)
}

// The selection look (shared with Crow-Eye Sentinel): a chip or a
// segment that is ON, the replay's playhead and its current activity wear the
// selection blue - never a status or an actor colour.
export const SELECT_COLOR = '#2861eb'

// Confidence -> pill { label, color } (green = high, amber = qualified).
export const CONFIDENCE_TIER = {
  corroborated: { label: 'High confidence', color: '#34e0a1' },
  'log-only': { label: 'From event log', color: '#4f8eff' },
  'artifact-only': { label: 'From disk evidence', color: '#f0a93b' },
  presence: { label: 'Presence only', color: '#f0a93b' },
  inference: { label: 'Inferred', color: '#f0a93b' },
}

export const CONFIDENCE_LABEL = {
  corroborated: 'Confirmed by Windows event log',
  'artifact-only': 'From disk evidence',
  'log-only': 'From Windows event log',
  presence: 'Presence evidence only',
  inference: 'Inferred (not certain)',
}

// Friendly evidence-source names for the inline proof list, by (db, table).
const SOURCE_BY_TABLE = {
  browser_history: 'Browser — history',
  browser_gecko_history: 'Browser — history (Firefox)',
  browser_downloads: 'Browser — downloads',
  browser_preferences: 'Browser — profile preferences',
  browser_extensions: 'Browser — extensions',
  browser_credentials: 'Browser — saved logins',
  browser_gecko_credentials: 'Browser — saved logins (Firefox)',
  browser_payments: 'Browser — payment data',
  browser_addresses: 'Browser — saved addresses',
  browser_cookies: 'Browser — cookies',
  browser_dips: 'Browser — site engagement',
  browser_gecko_downloads: 'Browser — downloads (Firefox)',
  browser_gecko_cookies: 'Browser — cookies (Firefox)',
  browser_shortcuts: 'Browser — address-bar entries',
  browser_sessions: 'Browser — session (open tabs)',
  browser_gecko_sessions: 'Browser — session (Firefox)',
  browser_media_history: 'Browser — media history',
  browser_metadata: 'Browser — collected profiles',
  browser_files: 'Browser — collected profile files',
  browser_bookmarks: 'Browser — bookmarks',
  browser_network_predictor: 'Browser — typed address-bar text',
  browser_top_sites: 'Browser — most-visited sites',
  browser_reading_list: 'Browser — reading list',
  app_permissions: 'Registry — camera, microphone and location use',
  browser_gecko_bookmarks: 'Browser — bookmarks (Firefox)',
  cid_size_mru: 'Registry — programs that used an Open/Save window',
  partition_diagnostic: 'Event Log — storage drives connected (Partition)',
  SecurityLogs: 'Event Log — Security',
  SystemLogs: 'Event Log — System',
  ApplicationLogs: 'Event Log — Application',
  journal_events: 'USN Journal',
  mft_usn_correlated: 'MFT + USN (correlated)',
  UserAssist: 'UserAssist',
  BAM: 'Background Activity (BAM)',
  prefetch_data: 'Prefetch',
  shimcache_entries: 'ShimCache',
  Shellbags: 'ShellBags',
  LNK_Files: 'LNK Files',
  Automatic_JumpLists: 'Jump List',
  Custom_JumpLists: 'Jump List (custom)',
  recycle_bin_entries: 'Recycle Bin',
  srum_application_usage: 'SRUM — app usage',
  srum_network_data_usage: 'SRUM — network',
  srum_network_connectivity: 'SRUM — connectivity',
  InventoryApplication: 'AmCache — applications',
  InventoryApplicationFile: 'AmCache — files',
  InventoryApplicationShortcut: 'AmCache — shortcuts',
  InventoryDriverBinary: 'AmCache — drivers',
  InventoryDevicePnp: 'AmCache — devices',
  MUICache: 'MUICache',
  USBDevices: 'Registry — USB',
  USBStorageDevices: 'Registry — USB storage',
  InstalledSoftware: 'Registry — installed software',
  printer_connections: 'Registry — printers',
  RDPClientMRU: 'Registry — Remote Desktop history',
  srum_app_timeline: 'SRUM — keyboard, mouse and focus time',
  ai_agent_sessions: 'AI agent — sessions',
  ai_agent_steps: 'AI agent — prompts, commands and file changes',
  SystemServices: 'Registry — services',
  AutoStartPrograms: 'Registry — autostart',
  Network_list: 'Registry — networks',
  BrowserHistory: 'Registry — browser history',
  RecentDocs: 'Registry — recent docs',
  TimeZoneInfo: 'Registry — time zone',
}

export function evidenceSourceLabel(ref) {
  return SOURCE_BY_TABLE[ref.table] || ref.table || ref.db || 'Evidence'
}

export function evidenceDetail(ref) {
  const n = ref.count || (ref.rowids ? ref.rowids.length : 0)
  const noun = n === 1 ? 'record' : 'records'
  const role = ref.role === 'corroborating' ? ' (corroborating)' : ''
  return `${n.toLocaleString()} ${noun}${role}`
}

export function actorLabel(actorType, actorName) {
  if (!actorType && !actorName) return 'Unattributed'
  return actorName || actorType
}

// The one meaning of an actor_type, the same as the engine's
// models.is_user_type and the full edition's is_user_type (round UBA-R2, revision
// 13, L4): trim exactly the characters of the Unicode White_Space property
// (U+0009-000D, 0020, 0085, 00A0, 1680, 2000-200A, 2028, 2029, 202F, 205F,
// 3000; never String.prototype.trim, which also takes U+001C-001F and
// U+FEFF), then lower-case ASCII letters only (so 'u' + U+017F + 'er' and
// U+0130 + 'user' are no user).
const WHITE_SPACE = '\u0009-\u000d\x20\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000'
const WHITE_SPACE_EDGES = new RegExp(`^[${WHITE_SPACE}]+|[${WHITE_SPACE}]+$`, 'g')

// The one normaliser of an actor_type (round UBA-R2, revision 14, F8), the
// same as the engine's models.actor_type_key: 'User', 'System' or
// 'Application' when the value, trimmed and with its ASCII letters
// lower-cased, is 'user', 'system' or 'application'; null for anything else
// ('system' + U+001C, 'Service', 'constructor', '').
const ACTOR_TYPE_KEYS = new Map([['user', 'User'], ['system', 'System'], ['application', 'Application']])
export function actorTypeKey(actorType) {
  if (actorType === null || actorType === undefined) return null
  const folded = String(actorType)
    .replace(WHITE_SPACE_EDGES, '')
    .replace(/[A-Z]/g, (c) => c.toLowerCase())
  return ACTOR_TYPE_KEYS.get(folded) || null
}

// Whether a stored actor_type names a User.
export function isUserType(actorType) {
  return actorTypeKey(actorType) === 'User'
}

// ACTOR_STYLE's entry for an actor_type in any spelling (revision 13, L5):
// ' user ' is the User's, never 'Unattributed'.
export function actorStyleOf(actorType) {
  const key = actorTypeKey(actorType)
  return (key && ACTOR_STYLE[key]) || ACTOR_STYLE['']
}

// The user to display on an activity, with an explicit basis so a labelled
// (logged-in) user is never mistaken for a proven actor. System and
// Application are read through the same normaliser (revision 13, L5).
export function displayUser(event) {
  const kind = actorTypeKey(event.actor_type)
  if (kind === 'User' && event.actor_name) {
    return { text: event.actor_name, basis: 'definitive', definitive: true }
  }
  if (event.session_user) {
    return { text: `${event.session_user}`, basis: 'session', definitive: false }
  }
  if (kind === 'System') {
    return { text: 'System', basis: 'system', definitive: true }
  }
  if (kind === 'Application') {
    return { text: event.actor_name || 'Program', basis: 'app', definitive: true }
  }
  return { text: 'Unattributed', basis: 'none', definitive: false }
}

// Windows logon types, for the Sign-ins view. Mirrors
// uba/utils/log_parser.py::LOGON_TYPE_LABELS — keep the two in step.
export const LOGON_TYPE_LABEL = {
  2: 'At the keyboard', 3: 'Over the network', 4: 'Scheduled task',
  5: 'Windows service', 7: 'Unlocked the screen', 8: 'Network (cleartext)',
  9: 'Run as another user', 10: 'Remote Desktop', 11: 'Cached sign-in',
}

export function logonTypeLabel(type) {
  // an empty logon type names nothing: no label (round UBA-R4, revision 17, J3)
  if (type === null || type === undefined || String(type).trim() === '') return ''
  return LOGON_TYPE_LABEL[Number(type)] || `Logon type ${type}`
}

// How a session ended. 'open' must never read as a measured end — there is no
// evidence for one, so the UI says so instead of showing a duration.
export const END_BASIS_STYLE = {
  logoff: { label: 'Signed out', color: '#8c95ab' },
  signout: { label: 'Chose Sign out', color: '#34e0a1' },
  'same-second': { label: 'Same second', color: '#f0a93b' },
  // Windows' own sign-in record (System 7002) ended it: a real sign-out
  winlogon: { label: 'Signed out (System log)', color: '#8c95ab' },
  open: { label: 'No sign-out recorded', color: '#f0a93b' },
}

export const END_BASIS_NOTE = {
  logoff: 'Windows recorded the sign-out for this session.',
  signout: 'The person chose Sign out; Windows recorded it.',
  'same-second': 'Windows recorded the sign-out in the same second as the sign-in — '
    + 'typically the session being torn down at shutdown.',
  winlogon: "Windows' own sign-in record (Winlogon 7002 in the System log) recorded the sign-out; "
    + 'the Security log had none for this session.',
  open: 'No sign-out was recorded, so how long this session lasted is not known. '
    + 'The window below is only how far the evidence can place it.',
}

// Durations are only ever shown when the evidence supports one.
export function durationLabel(seconds) {
  if (seconds === null || seconds === undefined) return '—'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  const h = Math.floor(s / 3600)
  const m = Math.round((s % 3600) / 60)
  return m ? `${h}h ${m}m` : `${h}h`
}

export const USER_BASIS_NOTE = {
  session: 'was the signed-in user at this time (not proof they performed it)',
  definitive: 'named by the evidence itself',
  system: 'performed by Windows',
  app: 'performed by a program',
  none: 'no user could be determined from the evidence',
}
