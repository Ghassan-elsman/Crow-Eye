/**
 * Formatters — Time, byte, and cycle value formatting utilities.
 */

/**
 * Format ISO timestamp to display string in strict UTC.
 * 
 * FIX: Bug 5 - Timezone Mismatch for Forensic Accuracy
 * Enforces strict UTC timezone for all timestamp formatting to maintain forensic integrity
 * Prevents local timezone conversion that would compromise evidence accuracy
 * 
 * CRITICAL: All forensic timestamps MUST display in UTC to maintain chain of custody
 * and forensic integrity. This function enforces UTC timezone for all formatting levels.
 * 
 * WARNING: Critical UTC timezone enforcement - DO NOT remove timeZone: 'UTC' from any formatting call
 * Removing UTC enforcement causes timestamps to display in examiner's local timezone, which:
 * - Compromises forensic accuracy and evidence integrity
 * - Breaks timeline correlation with target machine's actual event times
 * - Violates chain of custody requirements for digital forensics
 * - May cause legal/compliance issues with timestamp accuracy
 * All forensic analysis MUST use strict UTC to maintain evidence integrity
 * 
 * @param {string} iso - ISO timestamp string
 * @param {string} level - Format level: 'full', 'short', 'date', 'time'
 * @returns {string} Formatted timestamp in UTC
 * 
 * WARNING: Do NOT remove timeZone: 'UTC' from any formatting call. Local timezone
 * conversion compromises forensic accuracy and evidence integrity.
 */
/**
 * Internal helper to force a strictly UTC display string: YYYY-MM-DD HH:MM:SS
 */
function toUTCDisplayString(isoOrDate, level = 'full') {
  if (!isoOrDate) return '—';
  // A stored time with no zone is UTC. new Date() alone reads one as the
  // examiner's local time, so every tooltip was off by the examiner's offset
  // while the mark itself (parseForensicMs) sat at the right place.
  const d = new Date(typeof isoOrDate === 'string' ? cleanForensicDate(isoOrDate) : isoOrDate);
  if (isNaN(d.getTime())) return String(isoOrDate);

  const pad = (n) => String(n).padStart(2, '0');
  
  const Y = d.getUTCFullYear();
  const M = pad(d.getUTCMonth() + 1);
  const D = pad(d.getUTCDate());
  const h = pad(d.getUTCHours());
  const m = pad(d.getUTCMinutes());
  const s = pad(d.getUTCSeconds());

  if (level === 'date') return `${Y}-${M}-${D}`;
  if (level === 'time') return `${h}:${m}:${s}`;
  if (level === 'short') return `${M}-${D} ${h}:${m}`;
  return `${Y}-${M}-${D} ${h}:${m}:${s}`;
}

export function formatTime(iso, level = 'full') {
  return toUTCDisplayString(iso, level);
}

/** Format byte count to human-readable */
export function formatBytes(bytes) {
  if (bytes == null || isNaN(bytes)) return '—';
  if (bytes === 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(Math.abs(bytes)) / Math.log(1024));
  const idx = Math.min(i, units.length - 1);
  return (bytes / Math.pow(1024, idx)).toFixed(idx > 0 ? 1 : 0) + ' ' + units[idx];
}

/** Format a SRUM CPU cycle column: a COUNT of CPU cycles, never a length of
 * time (round UBA-R4, revision 5, ruling 9), with thousands separators. */
export function formatCycleTime(cycles) {
  if (cycles == null || isNaN(cycles) || Number(cycles) === 0) return '—';
  return `${Math.round(Number(cycles)).toLocaleString('en-US')} cycles`;
}

/** Format duration in seconds to human-readable */
export function formatDuration(seconds) {
  if (seconds == null || isNaN(seconds)) return '—';
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return `${h}h ${m}m`;
}

/** Format large numbers with K/M suffixes */
export function formatCount(n) {
  if (n == null || isNaN(n)) return '—';
  if (n < 1000) return String(n);
  if (n < 1_000_000) return (n / 1000).toFixed(1) + 'K';
  return (n / 1_000_000).toFixed(1) + 'M';
}

/** 
 * Convert ISO string to x-position on the SVG timeline.
 * Uses UTC time internally to ensure consistent positioning regardless of local timezone.
 * 
 * @param {string} iso - ISO timestamp (assumed UTC)
 * @param {string} rangeStart - Range start ISO (assumed UTC)
 * @param {number} pxPerHour - Pixels per hour
 * @returns {number} x position in pixels
 */
export function timeToX(iso, rangeStart, pxPerHour) {
  // Task 5.2.2: getTime() returns UTC milliseconds since epoch - safe for UTC calculations
  const t = new Date(iso).getTime();
  const s = new Date(rangeStart).getTime();
  const diffHours = (t - s) / (1000 * 60 * 60);
  return diffHours * pxPerHour;
}

/**
 * Convert x-position back to ISO timestamp.
 * Returns ISO string in UTC format.
 * 
 * @param {number} x - X position in pixels
 * @param {string} rangeStart - Range start ISO (assumed UTC)
 * @param {number} pxPerHour - Pixels per hour
 * @returns {string} ISO timestamp in UTC
 */
export function xToTime(x, rangeStart, pxPerHour) {
  // Task 5.2.2: getTime() and toISOString() both use UTC - safe
  const s = new Date(rangeStart).getTime();
  const ms = (x / pxPerHour) * 60 * 60 * 1000;
  return new Date(s + ms).toISOString();
}

/** Artifact type display configuration. `icon` is a name resolved by
 *  components/Icons.jsx `LaneIcon` (inline SVG), not an emoji. */
export const ARTIFACT_CONFIG = {
  sessions:   { label: 'Sessions / Power', color: '#06b6d4', icon: 'power' },
  srum_app:   { label: 'SRUM App Usage',   color: '#3b82f6', icon: 'barChart' },
  srum_net:   { label: 'SRUM Network',     color: '#8b5cf6', icon: 'globe' },
  mft_usn:    { label: 'MFT / USN',        color: '#ec4899', icon: 'files' },
  prefetch:   { label: 'Prefetch',         color: '#f59e0b', icon: 'refresh' },
  lnk:        { label: 'LNK / Jump Lists', color: '#2ecc71', icon: 'link' },
  bam:        { label: 'BAM',             color: '#e67e22', icon: 'gear' },
  registry:   { label: 'Registry',         color: '#9b59b6', icon: 'key' },
  amcache:    { label: 'AmCache',          color: '#10b981', icon: 'clipboard' },
  shimcache:  { label: 'ShimCache',        color: '#14b8a6', icon: 'archive' },
  // Warm grey: a deleted file, gone from where it was. Not red - red means
  // urgent, and a deletion on its own is not.
  recyclebin: { label: 'Recycle Bin',      color: '#a8a29e', icon: 'trash' },
  // Sand, a manila folder: evidence brought in from outside the case. Its
  // own colour; the slate it wore was Key times' too.
  imported:   { label: 'Imported Evidence', color: '#d4bf8a', icon: 'inbox' },
  // Registry KEY write times. Off by default: they are upper bounds,
  // not moments, and on a reference system there are ~2,200 of them,
  // most written once at install. Drawn hollow when switched on.
  key_times:  { label: 'Registry key times (<=)', color: '#64748b', icon: 'key' },
  // Windows Event Log. The curated set - process creation, service install,
  // log cleared, account change, RDP - is on; everything else is behind the
  // pill below, because one ID alone is half the log.
  event_logs: { label: 'Event Logs',       color: '#0ea5e9', icon: 'clipboard' },
  // Browser activity gets its own lane: it is the highest-volume artifact
  // set in the product and would otherwise bury the eight types that share
  // the unified artifacts lane.
  browser:    { label: 'Browser',          color: '#38bdf8', icon: 'globe' },
  // AI agent steps (Claude Code, Gemini CLI, Codex): the commands an agent
  // ran, the files it wrote or edited, and the person's prompts. Its own lane:
  // an agent's command is a different actor from a person's.
  ai_agents:  { label: 'AI Agents',        color: '#a3e635', icon: 'terminal' },
  // The live process snapshot (Process_Claw): when each running process
  // started and when each of its connections opened. Drawn in the artifacts
  // lane beside Prefetch and BAM, which place the same programs. Indigo and
  // a chip are its alone: no other pill, mark or style token uses them.
  processes:  { label: 'Live Processes',   color: '#818cf8', icon: 'process' },
  all_event_ids: { label: 'All event IDs', color: '#475569', icon: 'clipboard' },
};

/**
 * Robust identity resolution for forensic artifacts.
 * Handles Windows paths, device paths (\Device\...), and extensions.
 * 
 * IMPORTANT: This function is used for both:
 * - useLinks.js: ID generation for artifact correlation
 * - TimelineView.jsx: posMap key generation for link rendering
 * 
 * Any changes to this function MUST maintain consistency between both use cases.
 * 
 * Processing steps:
 * 1. Normalize path separators (/ → \)
 * 2. Extract last path component (filename)
 * 3. Strip parenthetical suffixes like "(LocalService)"
 * 4. Strip DOS 8.3 short-name tails like "~1"
 * 5. Remove file extension and convert to lowercase
 * 
 * @param {string} str - Raw artifact name/path from forensic data
 * @returns {string} Normalized name (lowercase, no extension, no path)
 * 
 * @example
 * normalizeForensicName("\\Device\\HarddiskVolume3\\Windows\\System32\\cmd.exe")
 * // Returns: "cmd"
 * 
 * @example
 * normalizeForensicName("C:\\Program Files\\App\\svchost.exe (LocalService)")
 * // Returns: "svchost"
 * 
 * @example
 * normalizeForensicName("PROGRA~1\\file.txt")
 * // Returns: "progra"
 */
export function normalizeForensicName(str) {
  if (!str || typeof str !== 'string') return 'unknown';

  let cleaned = str.trim();
  
  // 1. Normalize path separators and extract filename
  if (cleaned.includes('\\')) cleaned = cleaned.split('\\').pop();
  if (cleaned.includes('/')) cleaned = cleaned.split('/').pop();
  
  // 2. Strip parenthetical suffixes (e.g., "(LocalService)") and DOS 8.3 tails (~1)
  cleaned = cleaned.split('(')[0].split('~')[0].trim();
  
  // 3. Remove file extension and lowercase
  const lastDotIndex = cleaned.lastIndexOf('.');
  if (lastDotIndex > 0) {
    cleaned = cleaned.substring(0, lastDotIndex);
  }
  
  return cleaned.toLowerCase() || 'unknown';
}

/**
 * Extracts a human-readable name from a forensic artifact.
 */
export function getName(p) {
  if (!p) return 'Unknown';
  
  // Manifest-aligned priority naming fields
  const initialName = 
    p.fn_filename || p.file_name || p.Source_Name || p.executable_name || 
    p.original_filename || p.computer_name || p.display_name || p.app_name || 
    p.app_id || p.process_path || p.executable_path ||
    p.search_term || p.program_path || p.command || p.network_name || 
    p.application || p.filename || p.name || p.driver_name ||
    p.program_name || p.displayName || p.file_path || p.target_path ||
    p.path || p.friendly_name || p.value_name || p.app_path ||
    // Browser rows carry none of the file-ish names above. Without these
    // every browser marker reads "Unknown".
    p.url || p.title || p.page_url || p.origin_url || p.resource_url ||
    p.host_key || p.host || p.hostname || p.site || p.text ||
    p.short_name || p.field_name || p.device_name || p.original_path ||
    'Unknown';

  if (initialName === null || initialName === undefined) return 'Unknown';
  if (typeof initialName !== 'string') return String(initialName);
  
  // Clean up Registry/COM paths and Windows paths
  let cleaned = initialName;
  if (cleaned.includes('}')) cleaned = cleaned.split('}').pop();
  if (cleaned.includes('\\')) cleaned = cleaned.split('\\').pop();
  // Keep the last NON-EMPTY segment: a URL ending in '/' - which most site
  // roots do - otherwise cleans down to '' and the marker reads 'Unknown'
  // although the row carries a perfectly good address.
  if (cleaned.includes('/')) {
    const segs = cleaned.split('/').filter(Boolean);
    if (segs.length) cleaned = segs[segs.length - 1];
  }

  return cleaned || 'Unknown';
}

/**
 * Alias for getName for manifest compatibility.
 */
export function getForensicName(p) {
  return getName(p);
}

/**
 * Exhaustive list of all forensic timestamp fields from the Crow-Eye manifest.
 */
export const FORENSIC_TS_FIELDS = [
  'timestamp', 'start', 'last_execution', 'last_executed', 'run_times', 'run_times_parsed',
  'Time_Access', 'Time_Creation', 'Time_Modification', 
  'install_date', 'installation_date', 'link_date', 'driver_last_write_time', 'driver_time_stamp',
  'created_on', 'modified_on', 'accessed_on', 'deletion_time',
  'last_install_time', 'last_check_time', 'shutdown_time',
  'created_date', 'modified_date', 'accessed_date', 'access_date',
  'connection_date', 'last_modified', 'last_modified_readable',
  // ScheduledTasks, registry_value_changes and USBStorageDevices. Every
  // one of these is a real event time and none of them was listed, so
  // those rows reached the front end and drew no dot at all.
  'task_registered', 'last_run', 'last_completed', 'changed_at',
  'first_connected', 'last_connected', 'last_removed',
  'date_created', 'date_last_connected', 'last_written', 'last_write',
  'bag_last_written',
  'si_creation_time', 'usn_timestamp', 'EventTimestampUTC', 'creation_time',
  // The rest of what `artifact_map` plots. A column the bridge fetches and
  // this list omits arrives in the payload and draws no dot at all - which
  // is silent, and is how the $FILE_NAME times reached the front end and
  // vanished. `test_front_end_reads_every_mapped_time` keeps the two in step.
  //
  // $SI and $FN, from mft_usn_correlated and mft_records/mft_file_names.
  'si_modification_time', 'si_access_time', 'si_mft_entry_change_time',
  'fn_creation_time', 'fn_modification_time', 'fn_access_time',
  'fn_mft_entry_change_time', 'change_timestamp', 'rename_time',
  'created_time', 'modified_time', 'accessed_time', 'mft_modified_time',
  'created', 'modified', 'accessed', 'mft_modified',
  // AmCache's normalised columns - the raw ones hold MM/DD/YYYY text and,
  // in link_date, version strings.
  'link_date_utc', 'install_date_utc', 'msi_install_date_utc',
  'driver_last_write_time_utc', 'driver_time_stamp_utc',
  // MRU and carved keys carry the containing key's write time.
  'key_last_write', 'event_timestamp',
  // SAM accounts, per-app capability use, and AmCache device installs.
  'last_logon', 'password_last_set',
  'last_used_start', 'last_used_stop',
  'first_install_date_utc', 'driver_ver_date_utc', 'date_utc',
  'Last_Run_Time_0', 'Last_Run_Time_1', 'Last_Run_Time_2', 'Last_Run_Time_3',
  'Last_Run_Time_4', 'Last_Run_Time_5', 'Last_Run_Time_6', 'Last_Run_Time_7',
  // Browser. Visits, downloads, cookies, cache fetches, saved logins, form
  // values, extensions, bookmarks, favicons and the tracker (DIPS) times, for
  // both engines. `last_visit_time` is deliberately absent: it is the per-URL
  // most-recent visit, and plotting it beside `visit_time` would draw every
  // URL once per visit AND again at its last one.
  'visit_time', 'start_time', 'end_time', 'last_access_time',
  'request_time', 'response_time', 'date_modified', 'date_created',
  'date_last_used', 'use_date', 'install_time', 'last_updated',
  'date_added', 'date_last_opened', 'last_seen', 'mtime',
  'first_site_storage_time', 'last_site_storage_time',
  'first_user_interaction_time', 'last_user_interaction_time',
  'last_accessed', 'time_created', 'time_last_used', 'last_used',
  // AI agent steps (ai_agent_steps.ts): when the agent took the step.
  'ts',
  // The live process snapshot (processes.db): when a running process
  // started, and when each of its connections opened. A connection row
  // carries its owner's start as `owner_started`, never under this name, so
  // it is not drawn a second time at the process's start.
  'process_create_time', 'connection_create_time'
];

/**
 * Extracts all available timestamps from a forensic object.
 * Returns an array of { time: string, field: string }.
 * Handles arrays and semi-colon separated lists (like Prefetch run_times).
 */
/**
 * Robustly cleans a forensic timestamp string for UTC parsing.
 * Handles space-separated dates and missing timezone indicators.
 */
export function cleanForensicDate(ts) {
  if (!ts || ts === 'N/A' || ts === '0s' || ts === 'None') return null;
  if (typeof ts !== 'string') return ts;

  let cleaned = ts.trim();
  
  // 1. Handle MM/DD/YYYY (USA Format) commonly found in Amcache/Registry
  // Captures "02/12/2026 10:00:00" -> "2026-02-12 10:00:00"
  const usaMatch = cleaned.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})(.*)/);
  if (usaMatch) {
    const [_, m, d, y, time] = usaMatch;
    cleaned = `${y}-${m.padStart(2, '0')}-${d.padStart(2, '0')}${time || ''}`;
  }

  // 2. Handle common space separator: "2026-04-16 10:00:00" -> "2026-04-16T10:00:00"
  if (cleaned.includes(' ') && !cleaned.includes('T')) {
    cleaned = cleaned.replace(' ', 'T');
  }

  // 3. Force UTC if no offset or Z is present
  if (!cleaned.includes('Z') && !cleaned.includes('+') && !/-\d{2}:\d{2}$/.test(cleaned)) {
    cleaned = cleaned + 'Z';
  }

  return cleaned;
}

/**
 * new Date(cleanForensicDate(ts)).getTime(), with string times remembered.
 *
 * The lane layout reruns on every zoom step (it depends on pxPerHour) and
 * parsed every item's time again each time - a regex, a string build and a
 * Date parse, 63 ms per 100,000 against 6 ms looked up. The value is exactly
 * the uncached one, including its quirks: a blank or 'N/A' time is 0 (Date of
 * null), an unparsable one NaN. The memory is cleared past PARSE_CACHE_MAX
 * entries, so a long session cannot grow it without bound.
 */
const PARSE_CACHE_MAX = 500000;
const _parsed = new Map();
export function parseForensicMs(ts) {
  if (typeof ts !== 'string') return new Date(cleanForensicDate(ts)).getTime();
  let ms = _parsed.get(ts);
  if (ms === undefined) {
    if (_parsed.size >= PARSE_CACHE_MAX) _parsed.clear();
    ms = new Date(cleanForensicDate(ts)).getTime();
    _parsed.set(ts, ms);
  }
  return ms;
}


/**
 * Extracts all available timestamps from a forensic object.
 * Returns an array of { time: string, field: string }.
 */
export function getForensicTimestamps(p) {
  const extracted = [];
  if (!p || typeof p !== 'object') return extracted;

  FORENSIC_TS_FIELDS.forEach(f => {
    const val = p[f];
    if (val) {
      const processVal = (v) => {
        if (!v) return;
        const cleaned = cleanForensicDate(v);
        const d = new Date(cleaned);
        const ts = d.getTime();
        if (isNaN(ts)) return;

        // Filter out forensic "null" dates (e.g. 1601-01-01, 1700-01-01)
        if (d.getUTCFullYear() < 1980) return;

        extracted.push({ time: cleaned, field: f });
      };

      if (Array.isArray(val)) {
        val.forEach(processVal);
      } else if (typeof val === 'string' && val.includes(';')) {
        val.split(';').forEach(v => processVal(v.trim()));
      } else {
        processVal(val);
      }
    }
  });

  return extracted;
}

/**
 * Extracts a single primary timestamp from a forensic object for sorting or fingerprinting.
 */
export function getPrimaryTimestamp(obj) {
  if (!obj) return null;
  const raw = obj.timestamp || obj.start || obj.last_execution || obj.last_executed ||
    (Array.isArray(obj.run_times) ? obj.run_times[0] : obj.run_times) ||
    obj.Time_Access || obj.Time_Creation || obj.Time_Modification ||
    obj.si_creation_time || obj.usn_timestamp || obj.link_date ||
    obj.install_date || obj.installation_date || obj.last_install_time ||
    obj.driver_time_stamp || obj.driver_last_write_time || obj.last_modified || obj.last_modified_readable ||
    obj.deletion_time || obj.access_date || obj.accessed_date || obj.last_check_time ||
    obj.modified_date || obj.created_date || obj.first_connected || obj.last_connected || obj.last_removed || obj.connection_date ||
    obj.EventTimestampUTC || obj.creation_time || obj.created_on || obj.modified_on || obj.accessed_on ||
    obj.task_registered || obj.last_run || obj.last_completed ||
    obj.changed_at || obj.last_written || obj.last_write ||
    obj.shutdown_time ||
    // Browser. Without these every browser row has a null primary time and
    // sorts to the front, which no test catches.
    obj.visit_time || obj.start_time || obj.response_time || obj.request_time ||
    obj.last_access_time || obj.last_accessed || obj.date_created ||
    obj.date_last_used || obj.time_last_used || obj.time_created ||
    obj.date_added || obj.date_last_opened || obj.install_time ||
    obj.last_updated || obj.last_used || obj.use_date || obj.end_time ||
    obj.last_user_interaction_time || obj.last_seen || obj.mtime ||
    // AI agent steps.
    obj.ts ||
    // The live process snapshot.
    obj.process_create_time || obj.connection_create_time;

  return cleanForensicDate(raw);
}

/**
 * What an AI agent step is about: the command it ran, the file it wrote or
 * edited, or the opening of the person's prompt. Read from the row's own
 * columns (`command` is cut at 1,000 characters by the bridge; see
 * `command_length`), so the bridge does not ship it twice.
 */
export function aiStepSubject(r) {
  if (!r) return '';
  if (r.kind === 'command') return r.command || '';
  if (r.kind === 'prompt') return r.prompt_preview || '';
  return r.target || '';
}

/**
 * Generates a unique, consistent ID for a forensic event.
 * Used for React keys, linking, and posMap registration.
 */
export function getForensicId(type, timestamp, field, name) {
  const cleaned = cleanForensicDate(timestamp);
  if (!cleaned) return `${type}-0-${field}-unknown`.toLowerCase();

  const t = new Date(cleaned).getTime() || 0;
  const norm = normalizeForensicName(name);
  // Format: {type}-{timestamp_ms}-{field}-{normalized_name}
  return `${type}-${t}-${field}-${norm}`.toLowerCase();
}

/**
 * Centralized Discovery Engine (Version 2.0 - Key Agnostic)
 * Scans the entire data object for forensic artifacts.
 * This ensures that even if a new Registry table is added to the manifest, 
 * it is automatically detected and visualized.
 */
export function getArtifactSources(data) {
  if (!data) return [];
  
  const allItems = [];
  // `ai_agents` is its own lane and its own pill; scanned here it was
  // counted again under Registry.
  const processedKeys = new Set(['sessions', 'srum_app', 'srum_net', 'mft_usn', 'mft', 'aggregated', 'links', 'ai_agents', 'ai_links']);
  // Unique filter to prevent scanning the same array twice
  const seenArrays = new Set();
  
  // 1. Scan top-level keys for artifacts (Prefetch, LNK, BAM, etc.)
  Object.keys(data).forEach(key => {
    if (processedKeys.has(key)) return;
    const items = data[key];
    
    if (Array.isArray(items)) {
      if (seenArrays.has(items)) return;
      seenArrays.add(items);
      items.forEach(item => {
        // Inject source context if missing for forensic icons/coloring
        if (!item.tsType && !item.artifact_type) item.tsType = key;
        allItems.push(item);
      });
    } else if (items && typeof items === 'object') {
      // 2. Scan nested structures (e.g. data.amcache.application_files, data.registry.UserAssist)
      Object.keys(items).forEach(subKey => {
        const subItems = items[subKey];
        if (Array.isArray(subItems)) {
          if (seenArrays.has(subItems)) return;
          seenArrays.add(subItems);
          subItems.forEach(item => {
            if (!item.tsType && !item.artifact_type) item.tsType = subKey;
            allItems.push(item);
          });
        }
      });
    }
  });

  return allItems;
}

