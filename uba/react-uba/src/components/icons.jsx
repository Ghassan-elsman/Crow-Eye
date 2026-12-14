/**
 * Inline SVG icon set (zero dependency). 24x24 stroke glyphs modeled on
 * lucide/feather. <Icon name="..." /> renders the matching glyph; activity
 * names are resolved through ALIASES; unknown names fall back to a file.
 */

import { activityIconMarkup } from './activityIcons.js'
import { groupOf } from '../styles/tokens.js'

const P = {
  login: <><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4" /><polyline points="10 17 15 12 10 7" /><line x1="15" y1="12" x2="3" y2="12" /></>,
  logout: <><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><polyline points="16 17 21 12 16 7" /><line x1="21" y1="12" x2="9" y2="12" /></>,
  unlock: <><rect x="3" y="11" width="18" height="11" rx="2" /><path d="M7 11V7a5 5 0 0 1 9.9-1" /></>,
  appWindow: <><rect x="2" y="4" width="20" height="16" rx="2" /><path d="M2 9h20" /><circle cx="5" cy="6.5" r=".6" /><circle cx="7.5" cy="6.5" r=".6" /></>,
  play: <><circle cx="12" cy="12" r="10" /><polygon points="10 8 16 12 10 16 10 8" /></>,
  run: <><rect x="2" y="4" width="20" height="15" rx="2" /><path d="M2 8h20" /><polygon points="9 11 14 13.5 9 16 9 11" /></>,
  terminal: <><rect x="2" y="4" width="20" height="16" rx="2" /><polyline points="6 9 9 12 6 15" /><line x1="12" y1="15" x2="16" y2="15" /></>,
  box: <><path d="M21 8v8a2 2 0 0 1-1 1.73l-7 4a2 2 0 0 1-2 0l-7-4A2 2 0 0 1 3 16V8a2 2 0 0 1 1-1.73l7-4a2 2 0 0 1 2 0l7 4A2 2 0 0 1 21 8z" /><polyline points="3.3 7 12 12 20.7 7" /><line x1="12" y1="22" x2="12" y2="12" /></>,
  download: <><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" /></>,
  upload: <><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="17 8 12 3 7 8" /><line x1="12" y1="3" x2="12" y2="15" /></>,
  folder: <><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" /></>,
  file: <><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /></>,
  filePlus: <><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="12" y1="12" x2="12" y2="18" /><line x1="9" y1="15" x2="15" y2="15" /></>,
  edit: <><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" /><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4z" /></>,
  copy: <><rect x="9" y="9" width="13" height="13" rx="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></>,
  trash: <><polyline points="3 6 5 6 21 6" /><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" /></>,
  usb: <><circle cx="10" cy="7" r="1" /><circle cx="4" cy="20" r="1" /><path d="M4.7 19.3 19 5" /><path d="m21 3-3 1 2 2 1-3z" /><path d="M9.26 7.68 5 12l2 5" /><path d="m10 14 5 2 3.5-3.5" /><path d="m18 12 1-1 1 1-1 1-1-1z" /></>,
  hardDrive: <><line x1="22" y1="12" x2="2" y2="12" /><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" /><line x1="6" y1="16" x2="6.01" y2="16" /><line x1="10" y1="16" x2="10.01" y2="16" /></>,
  globe: <><circle cx="12" cy="12" r="10" /><line x1="2" y1="12" x2="22" y2="12" /><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" /></>,
  search: <><circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></>,
  wifi: <><path d="M5 12.55a11 11 0 0 1 14.08 0" /><path d="M1.42 9a16 16 0 0 1 21.16 0" /><path d="M8.53 16.11a6 6 0 0 1 6.95 0" /><line x1="12" y1="20" x2="12.01" y2="20" /></>,
  settings: <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></>,
  chip: <><rect x="5" y="5" width="14" height="14" rx="2" /><rect x="9" y="9" width="6" height="6" /><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3" /></>,
  power: <><path d="M18.36 6.64a9 9 0 1 1-12.73 0" /><line x1="12" y1="2" x2="12" y2="12" /></>,
  zap: <><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" /></>,
  clock: <><circle cx="12" cy="12" r="10" /><polyline points="12 6 12 12 16 14" /></>,
  alert: <><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" /><line x1="12" y1="9" x2="12" y2="13" /><line x1="12" y1="17" x2="12.01" y2="17" /></>,
  shieldOff: <><path d="M19.7 14a10.94 10.94 0 0 0 .3-2V5l-8-3-3.2 1.2" /><path d="M4.7 4.7 4 5v7c0 6 8 10 8 10a20.3 20.3 0 0 0 5.6-4.4" /><line x1="2" y1="2" x2="22" y2="22" /></>,
  shield: <><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /></>,
  users: <><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" /></>,
  userCog: <><circle cx="9" cy="7" r="4" /><path d="M3 21v-2a4 4 0 0 1 4-4h4" /><circle cx="18" cy="16" r="3" /><path d="M18 12v1M18 19v1M22 16h-1M15 16h-1M20.5 13.5l-.7.7M16.2 17.8l-.7.7M20.5 18.5l-.7-.7M16.2 14.2l-.7-.7" /></>,
  refresh: <><polyline points="23 4 23 10 17 10" /><polyline points="1 20 1 14 7 14" /><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" /></>,
  eye: <><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" /><circle cx="12" cy="12" r="3" /></>,
  // Fact badges (FactBadges.jsx): what a number measures.
  keyboard: <><rect x="2" y="6" width="20" height="12" rx="2" /><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10" /></>,
  mouse: <><rect x="6" y="3" width="12" height="18" rx="6" /><path d="M12 7v4" /></>,
  message: <><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /></>,
  user: <><circle cx="12" cy="8" r="4" /><path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1" /></>,
  arrowUp: <><line x1="12" y1="19" x2="12" y2="5" /><polyline points="5 12 12 5 19 12" /></>,
  arrowDown: <><line x1="12" y1="5" x2="12" y2="19" /><polyline points="19 12 12 19 5 12" /></>,
}

const ALIASES = {
  // Browser activities reuse existing glyphs - no new art, per the
  // no-emoji / shared-icon-set rule.
  web_browsing: 'globe', file_download: 'download',
  application_state: 'power', configuration_change: 'settings',
  account_sync: 'refresh', extension_install: 'chip',
  credential_storage: 'shield', anti_forensics: 'alert',
  web_search: 'search', site_visit: 'globe', file_upload: 'upload',
  communication_app: 'users', crypto_wallet: 'chip', open_tabs: 'appWindow',
  media_playback: 'play', bookmark: 'globe', system_upkeep: 'settings',
  typed_address: 'search', top_sites: 'globe', reading_list: 'file', capability_use: 'chip',
  printer_added: 'chip', remote_desktop_out: 'appWindow', cloud_sync: 'refresh',
  usb_copy: 'usb', files_collected: 'folder',
  input: 'appWindow',
  ai_agent_session: 'users', ai_agent_command: 'terminal',
  logon: 'login', logoff: 'logout', failed_logon: 'alert',
  app_launch: 'appWindow', program_run: 'run',
  process_created: 'terminal', app_usage: 'appWindow', program_presence: 'box',
  app_installed: 'download', folder_browsing: 'folder', file_opened: 'file',
  file_created: 'filePlus', file_edited: 'edit', file_renamed: 'edit',
  file_copied: 'copy', file_deleted: 'trash', file_soft_deleted: 'trash',
  usb_connected: 'usb', device_present: 'hardDrive', web_browsing: 'globe',
  local_search: 'search', network_usage: 'wifi', network_changed: 'wifi',
  network_session: 'wifi', service_installed: 'settings', driver_present: 'chip',
  autostart: 'zap', boot_shutdown: 'power', time_changed: 'clock',
  log_cleared: 'shieldOff', privileged_logon: 'shield', runas: 'shield',
  account_enumeration: 'users', account_management: 'userCog',
  windows_update: 'refresh',
  program_first_seen: 'run', persistence_first_seen: 'zap',
}

export function Icon({ name, size = 18, color = 'currentColor', strokeWidth = 2, style }) {
  const key = P[name] ? name : (ALIASES[name] || 'file')
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke={color} strokeWidth={strokeWidth} strokeLinecap="round"
      strokeLinejoin="round" style={style} aria-hidden="true">
      {P[key]}
    </svg>
  )
}

// The drawing for a behaviour activity (2026-11-12): its bold white shape
// says what happened, its tile the action group's colour. The colours are
// the drawing's own, so no tint is applied; who acted is shown by the card's
// dot and actor pill. An analyst-created rule shows the rule glyph on its
// activity's group tile; a kind with no drawing its group's tile and a pulse.
export function ActivityIcon({ activity, userRule = false, size = 20, style }) {
  const markup = activityIconMarkup(activity, groupOf(activity), userRule)
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      style={style} aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: markup }} />
  )
}

export function iconForActivity(activity) {
  return ALIASES[activity] || 'file'
}
