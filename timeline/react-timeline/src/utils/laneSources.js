/**
 * The artifacts lane's sources, shared by the lane (TimelineView) and the links
 * (useLinks).
 *
 * A link is drawn between two plotted marks, found by id, and an id is built from
 * the source's `type` (getForensicId). The two used to keep their own lists:
 * useLinks typed every registry row 'registry' and event-log rows
 * 'salvaged_event_logs' while the lane typed them by table name and 'event_logs',
 * and it kept the Prefetch 'accessed_on' ends the lane then dropped - so those links
 * were computed and never drawn, and the detail panel never listed them. One list
 * now; the lane plots the last-access time too, and links it.
 */
import { parseForensicMs, getForensicTimestamps, getForensicName, normalizeForensicName, cleanForensicDate, ARTIFACT_CONFIG } from './formatters';
import { heuristicFlatten } from './dataUtils';

/**
 * Registry tables the artifacts lane takes from their own payload instead.
 * The bridge sends every BAM row twice: getBamData as `bam` (last_execution),
 * and getRegistryData again as its `bam` table, renamed (rowid AS id,
 * process_path AS filename, last_execution AS access_date). Both are typed
 * 'bam' here, and the field differs, so one row drew two marks at the same
 * time and was two link ends. BAM keeps one last-run time per program: one
 * row, one mark. The registry copy stays in `data.registry` for every other
 * reader; only the lane (and useLinks, which reads this list) leave it out,
 * and only while the own payload arrived. getRegistryData has no DAM table
 * today; DAM is listed so that a future copy cannot double it either.
 */
const OWN_PAYLOAD = { bam: 'bam', dam: 'dam' };
const drawnElsewhere = (data, table) => {
  const own = OWN_PAYLOAD[table.toLowerCase()];
  return Boolean(own) && Array.isArray(data[own]);
};

/**
 * The `data.registry` tables the artifacts lane draws, by their payload key:
 * every one but a copy of a source the lane takes from its own payload. The
 * lane, useLinks (through laneArtifactSources) and the lane's data table
 * (LaneDataModal) all take their registry tables from here, so the three
 * cannot disagree about which rows are the lane's.
 */
export function laneRegistryTables(data) {
  if (!data || !data.registry) return [];
  return Object.keys(data.registry).filter(table => !drawnElsewhere(data, table));
}

/** Every source the artifacts lane plots, as {items, type}. */
export function laneArtifactSources(data) {
  if (!data) return [];
  const registry = data.registry || {};
  const am = data.amcache || data.amcache_applications;
  return [
    { items: data.prefetch || data.prefetch_data, type: 'prefetch' },
    { items: data.lnk, type: 'lnk' },
    { items: data.bam, type: 'bam' },
    { items: data.dam, type: 'dam' },
    { items: data.shimcache, type: 'shimcache' },
    { items: data.recyclebin, type: 'recyclebin' },
    { items: am?.application_files, type: 'amcache' },
    { items: am?.applications, type: 'amcache' },
    { items: am?.drivers, type: 'amcache' },
    { items: am?.devices, type: 'amcache' },
    { items: am?.driver_packages, type: 'amcache' },
    { items: data.imported, type: 'imported' },
    // Windows Event Log. This list is hand-written - the registry spreads
    // itself out below, everything else is named - so a payload key
    // missing from it is fetched, counted in the pill, and drawn nowhere.
    // That is exactly what happened here: 553 rows on the day this was
    // written, all of them absent from the lane.
    { items: data.event_logs, type: 'event_logs' },
    // The live process snapshot: a process's start, and each connection's
    // open, both answering to the Live Processes pill.
    { items: data.processes, type: 'processes' },
    { items: data.process_connections, type: 'process_connections' },
    ...laneRegistryTables(data).map(table => ({ items: registry[table], type: table.toLowerCase() }))
  ];
}

/**
 * The pill that shows and hides a source of the artifacts lane. Every registry
 * table answers to the Registry pill; DAM to BAM's; imported evidence to its
 * own, which starts on (useTimelineState). It had no pill here, so it was
 * always drawn while its pill showed a count and looked switched off.
 */
const PILL_OF = { dam: 'bam', amcache: 'amcache', event_logs: 'event_logs', key_times: 'key_times',
                  processes: 'processes', process_connections: 'processes', imported: 'imported' };
export function pillOf(type) {
  return PILL_OF[type] ||
    (['prefetch', 'lnk', 'bam', 'shimcache', 'recyclebin'].includes(type) ? type : 'registry');
}

/**
 * The sources whose rows are each their own mark, however alike. Three
 * svchost.exe started in the same second are three processes, and two
 * connections opened in one second to one address are two connections; keyed
 * on type-time-field-name alone they drew one mark and one table row. The
 * bridge sends each row's SQLite rowid (`row_id`, `id` and `_src_rowid` are
 * the same), and the AI-agents lane keys its steps on it the same way.
 */
const ROW_KEYED = new Set(['processes', 'process_connections']);
const isRowId = (v) => (typeof v === 'number' && Number.isInteger(v)) ||
  (typeof v === 'string' && /^\d+$/.test(v));
export function rowKeyOf(type, p) {
  if (!ROW_KEYED.has(type) || !p) return '';
  // Only a real row id. A mark keeps the row's `row_id` while its `id` is
  // replaced by the mark's id, and a link end's `id` is its forensic id
  // ("processes-<ms>-<field>-<name>"): neither is a row, and taking one as
  // a row key would give "svchost#processes-..." - an id no mark has.
  for (const rid of [p.row_id, p._src_rowid, p.id]) {
    if (isRowId(rid)) return `#${rid}`;
  }
  return '';
}

/**
 * The sources the lane actually draws: each only while its pill is on. Registry
 * KEY write times (and AmCache's) start off - an upper bound, ~2,200 of them on
 * install day - as does the wider event log. The lane used to consult only those
 * two pills, so switching Prefetch, LNK, BAM, AmCache, ShimCache, Recycle Bin or
 * Registry off hid their links and kept every one of their marks on screen.
 */
export function laneVisibleSources(data, activeArtifacts = {}) {
  return laneArtifactSources(data).filter(src => {
    const pill = pillOf(src.type);
    if (!pill) return true;
    if (pill === 'key_times' || pill === 'event_logs') return !!activeArtifacts[pill];
    return activeArtifacts[pill] !== false;
  });
}

/**
 * Timestamps the lane never plots. None today: a Prefetch file's last-access time
 * (accessed_on) is plotted as 'accessed' and linked like every other time - it is
 * not a run, and the lane labels it as an access, but it places the program on the
 * timeline and ties it to the artifacts around it.
 */
export function laneSkipsTimestamp(type, field) {   // eslint-disable-line no-unused-vars
  return false;
}

/**
 * Whether a time falls in the window the artifacts lane draws (TimelineView:
 * `inBounds`, from state.timeRange). The lane and the pill counts both use
 * this, so a time the lane drops is not counted either.
 */
export function laneTimeIn(start, end) {
  const lo = new Date(cleanForensicDate(start)).getTime();
  const hi = new Date(cleanForensicDate(end)).getTime();
  return (ts) => {
    if (!ts) return false;
    const t = new Date(cleanForensicDate(ts)).getTime();
    return t >= lo && t <= hi;
  };
}

/**
 * The artifacts lane's dedupe key for one time of one row: type, time, field,
 * the normalised name, and the row (`rowKey`, from rowKeyOf: '' for every
 * source but the live process snapshot). Two times with one key are one mark.
 * The lane's own loop (TimelineView 5.1) and laneMarkCounts both key on it.
 */
export function laneMarkSig(type, tsInfo, name, rowKey) {
  return `${type}-${tsInfo.time}-${tsInfo.field}-${normalizeForensicName(name)}${rowKey}`.toLowerCase();
}

/**
 * How many marks the artifacts lane draws for each pill: exactly the lane's
 * own 5.1 loop - every source it draws (laneArtifactSources, so a BAM row is
 * counted once, not again as its registry copy), every time it plots
 * (laneSkipsTimestamp), only inside the window (laneTimeIn), once per dedupe
 * key (laneMarkSig) - under the pill that shows and hides it (pillOf).
 *
 * Counted whether the pill is on or off, so a pill that is off still says
 * how many marks it would add. A row's times outside the window (Prefetch's
 * other run days, a file's older times) are not counted: the lane does not
 * draw them. With no window, every time counts.
 */
export function laneMarkCounts(data, range) {
  const inWindow = range && range.start && range.end ? laneTimeIn(range.start, range.end) : () => true;
  const seen = new Set();
  const counts = {};
  laneArtifactSources(data).forEach(src => {
    const pill = pillOf(src.type);
    heuristicFlatten(src.items).forEach(p => {
      getForensicTimestamps(p).forEach(tsInfo => {
        if (laneSkipsTimestamp(src.type, tsInfo.field) || !inWindow(tsInfo.time)) return;
        const sig = laneMarkSig(src.type, tsInfo, getForensicName(p), rowKeyOf(src.type, p));
        if (seen.has(sig)) return;
        seen.add(sig);
        counts[pill] = (counts[pill] || 0) + 1;
      });
    });
  });
  return counts;
}

/**
 * The colour of an artifacts-lane mark: its pill's (ARTIFACT_CONFIG), so the
 * mark and the pill that shows and hides it read as one family. Every registry
 * table wears the Registry pill's colour; the shapes (TimelineView's
 * forensicMap) still tell the tables apart. Red is for urgent only and is no
 * pill's colour, so no mark is red.
 */
export function pillColourOf(type) {
  const pill = pillOf(type);
  return (pill && ARTIFACT_CONFIG[pill]?.color) || null;
}

/**
 * Where a SRUM lane starts row `idx`'s band: `durationMs` back from its timestamp
 * (at least 20 s), but never before the same app's previous row ended. The lane
 * draws the band from here and registers it as a link point; useLinks must use
 * the same number or a link to the band's start finds no mark.
 *
 * Without the clamp a duration is trusted as given, and SRUM's are not all
 * durations: background_cycle_time is a CPU cycle count, and connected_time has
 * read 592,606 hours on a real case - a band "starting" in 1958.
 */
export function srumBandStart(rows, idx, durationMs, keyOf, prevEnds) {
  const row = rows[idx];
  let start = parseForensicMs(row.timestamp) - Math.max(20000, durationMs || 0);
  if (prevEnds) {
    // srumPrevEnds, computed once for the whole array
    const prevEnd = prevEnds[idx];
    if (prevEnd !== null && start < prevEnd) start = prevEnd;
    return start;
  }
  const key = keyOf(row);
  for (let i = idx - 1; i >= 0; i--) {
    if (keyOf(rows[i]) === key) {
      // cleaned like the row's own time: a bare SRUM timestamp is UTC (parsed
      // raw it was local time, so the clamp moved with the viewer's zone)
      const prevEnd = parseForensicMs(rows[i].timestamp);
      if (start < prevEnd) start = prevEnd;
      break;
    }
  }
  return start;
}

/**
 * For every row, the time of the nearest EARLIER row of the same app (keyOf),
 * or null: what srumBandStart's backward scan finds, in one pass. The scan per
 * row walked back past every other app's rows, O(n^2) over a day of SRUM with
 * many apps, and it ran twice per row (face and background time). Pass the
 * result as srumBandStart's prevEnds.
 */
export function srumPrevEnds(rows, keyOf) {
  const last = new Map();
  const out = new Array(rows.length);
  for (let i = 0; i < rows.length; i++) {
    const key = keyOf(rows[i]);
    out[i] = last.has(key) ? last.get(key) : null;
    last.set(key, parseForensicMs(rows[i].timestamp));
  }
  return out;
}

/** Malformed (object, not list) payloads the lane salvages, with the type it plots them as. */
export function laneSalvageSources(data) {
  if (!data) return [];
  return [
    { items: data.sessions?.events, type: 'salvaged_sessions_events' },
    { items: data.srum_app, type: 'salvaged_srum_app' },
    { items: data.srum_net?.connectivity, type: 'salvaged_srum_net_conn' },
    { items: data.srum_net?.data_usage, type: 'salvaged_srum_net_usage' },
    { items: data.mft_usn, type: 'salvaged_mft_usn' },
  ].filter(src => src.items && typeof src.items === 'object' && !Array.isArray(src.items));
}
