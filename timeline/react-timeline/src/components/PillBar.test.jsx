// Each pill counts exactly the marks the artifacts lane draws for it. The loop
// read `src.type`/`src.items` off the flat row list getArtifactSources returns,
// so Prefetch, LNK, BAM, Registry, AmCache, ShimCache and Recycle Bin all
// counted 0. Then it counted every time of every row, while the lane draws only
// the times inside the window, once per dedupe key: a Prefetch row's other run
// days raised its pill above the marks on screen.
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import PillBar from './PillBar';
import { ARTIFACT_CONFIG, getForensicTimestamps, getForensicName } from '../utils/formatters';
import { laneArtifactSources, laneSkipsTimestamp, laneTimeIn, laneMarkSig, rowKeyOf, pillOf } from '../utils/laneSources';

const RANGE = { start: '2026-03-05T00:00:00Z', end: '2026-03-05T23:59:59Z' };
const T = '2026-03-05 10:00:00';
const OTHER_DAY = '2026-03-02 09:00:00';
const PATH = '\\Device\\HarddiskVolume3\\Windows\\System32\\notepad.exe';
const DATA = {
  prefetch: [
    // its last run in the window, and two earlier runs on other days: one mark
    { executable_name: 'NOTEPAD.EXE', last_executed: T, run_times: [OTHER_DAY, '2026-03-01 08:00:00'] },
    { executable_name: 'B.EXE', last_executed: T },
  ],
  lnk: [
    // created on another day, accessed in the window: one mark
    { file_name: 'c.lnk', created_date: OTHER_DAY, accessed_date: T },
    // the same row again (a re-sent copy): no second mark
    { file_name: 'c.lnk', accessed_date: T },
  ],
  bam: [{ process_path: PATH, last_execution: T, app_name: 'notepad.exe' }],
  dam: [{ process_path: 'd.exe', last_execution: T }],
  shimcache: [{ path: 'C:\\e.exe', last_modified: T }, { path: 'C:\\old.exe', last_modified: OTHER_DAY }],
  recyclebin: [{ original_filename: 'C:\\f.txt', deletion_time: T }],
  amcache: { application_files: [{ file_name: 'g.exe', link_date: T }] },
  imported: [{ name: 'h.item', timestamp: T }],
  event_logs: [{ EventID: 4688, EventTimestampUTC: T }],
  // three same-second processes with one name are three marks (their rows)
  processes: [1, 2, 3].map(n => ({ image_name: 'svchost.exe', process_create_time: T, row_id: n })),
  process_connections: [{ protocol: 'tcp', connection_create_time: T, row_id: 1 }],
  registry: {
    // getRegistryData's copy of the BAM row above: drawn and counted once, as BAM
    bam: [{ id: 1, filename: PATH, access_date: T, tsType: 'bam' }],
    userassist: [{ program_name: 'j.exe', last_execution: T }],
    scheduled_tasks: [{ name: 'k', task_registered: T, last_run: OTHER_DAY }],
    key_times: [{ path: 'HKLM\\Software\\L', last_written: T }],
  },
};
// The marks the lane draws in RANGE, per pill.
const WANT = {
  prefetch: 2, lnk: 1, bam: 2, registry: 2, amcache: 1, shimcache: 1, recyclebin: 1,
  imported: 1, key_times: 1, event_logs: 1, all_event_ids: 1, processes: 4,
};

// The lane's 5.1 loop, step for step (TimelineView): its sources, its skips,
// its window and its dedupe key - every pill's marks, independent of PillBar.
function laneMarks(data, range) {
  const inBounds = laneTimeIn(range.start, range.end);
  const seen = new Set();
  const marks = {};
  laneArtifactSources(data).forEach(src => {
    (Array.isArray(src.items) ? src.items : []).forEach(p => {
      getForensicTimestamps(p).forEach(tsInfo => {
        if (laneSkipsTimestamp(src.type, tsInfo.field) || !inBounds(tsInfo.time)) return;
        const sig = laneMarkSig(src.type, tsInfo, getForensicName(p), rowKeyOf(src.type, p));
        if (seen.has(sig)) return;
        seen.add(sig);
        const pill = pillOf(src.type);
        marks[pill] = (marks[pill] || 0) + 1;
      });
    });
  });
  return marks;
}

function pillCounts(data, range = RANGE) {
  const state = { activeArtifacts: {}, toggleArtifact: () => {}, timeRange: range };
  const { unmount } = render(<PillBar state={state} data={data} />);
  const got = {};
  for (const key of Object.keys(WANT)) {
    const button = screen.getByText(ARTIFACT_CONFIG[key].label).closest('button');
    got[key] = Number(button.querySelector('.pill__count')?.textContent ?? 0);
  }
  unmount();
  return got;
}

describe('the pills count the marks the lane draws', () => {
  it('gives every artifacts-lane pill the count of its marks', () => {
    expect(pillCounts(DATA)).toEqual(WANT);
  });

  it('equals the lane loop for every family', () => {
    const marks = laneMarks(DATA, RANGE);
    const got = pillCounts(DATA);
    for (const pill of Object.keys(marks)) expect([pill, got[pill]]).toEqual([pill, marks[pill]]);
  });

  it('does not count a Prefetch row\'s run days outside the window', () => {
    const one = { prefetch: [DATA.prefetch[0]] };
    expect(pillCounts(one).prefetch).toBe(1);
    expect(laneMarks(one, RANGE).prefetch).toBe(1);
    // the same row, in a window holding all three of its runs
    expect(pillCounts(one, { start: '2026-03-01T00:00:00Z', end: '2026-03-06T00:00:00Z' }).prefetch).toBe(3);
  });

  it('counts the registry copy of a BAM row when no BAM payload came', () => {
    const { bam: _bam, dam: _dam, ...noBam } = DATA;
    expect(pillCounts(noBam)).toEqual({ ...WANT, bam: 1 });
  });
});
