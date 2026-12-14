// One BAM row counts once in the Week view. The bridge sends each BAM row twice
// - getBamData as `bam`, and getRegistryData again as its `bam` table, renamed -
// and the Week view counted it as one execution AND one registry entry. It takes
// its registry tables from laneRegistryTables now, as the lane does.
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import WeekView from './WeekView';

const STATE = { timeRange: { start: '2026-03-02T00:00:00Z', end: '2026-03-09T00:00:00Z' },
                setTimeRange: () => {}, setViewModeOverride: () => {} };
const PATH = '\\Device\\HarddiskVolume3\\Windows\\System32\\notepad.exe';
// getBamData's row, and getRegistryData's copy of the same row.
const BAM_ROW = { process_path: PATH, last_execution: '2026-03-05 10:00:00', sid: 'S-1-5-21-1', app_name: 'notepad.exe' };
const REG_COPY = { id: 1, filename: PATH, path: PATH, access_date: '2026-03-05 10:00:00', sid: 'S-1-5-21-1', tsType: 'bam' };
const USERASSIST = { program_name: 'calc.exe', last_execution: '2026-03-05 11:00:00' };

// The week's total of one bar, read from each day's "<Label>: <n>" title.
function week(data) {
  const { unmount } = render(<WeekView data={data} state={STATE} />);
  const sum = (label) => screen.getAllByTitle(new RegExp(`^${label}: \\d+$`))
    .reduce((n, el) => n + Number(el.getAttribute('title').split(': ')[1]), 0);
  const got = { exec: sum('Execution'), registry: sum('Registry') };
  unmount();
  return got;
}

describe('the Week view counts', () => {
  it('counts one BAM row once, as an execution', () => {
    expect(week({ bam: [BAM_ROW], dam: [], registry: { bam: [REG_COPY] } })).toEqual({ exec: 1, registry: 0 });
  });

  it('still counts every other registry table', () => {
    expect(week({ bam: [BAM_ROW], dam: [], registry: { bam: [REG_COPY], userassist: [USERASSIST] } }))
      .toEqual({ exec: 1, registry: 1 });
  });

  it('counts the registry copy when no BAM payload came', () => {
    expect(week({ registry: { bam: [REG_COPY] } })).toEqual({ exec: 0, registry: 1 });
  });
});

// The per-day pass over the bridge's counts (getAggregatedCounts) read a
// `registry` key the bridge never sends: its key is `registry_others`.
describe('the Week view reads the bridge keys', () => {
  const at = (count) => [{ day: '2026-03-05', hour: '10', count }];
  const AGG = {
    SystemLogs: at(4), srum_app: at(5), mft_usn: at(6),
    prefetch: at(2), lnk: at(1), processes: at(1), process_connections: at(7),
    amcache: at(3), shimcache: at(2), recyclebin: at(1), registry_others: at(3),
    browser: at(8), ai_agents: at(9),
  };

  function bars(data) {
    const { unmount } = render(<WeekView data={data} state={STATE} />);
    const sum = (label) => screen.getAllByTitle(new RegExp(`^${label}: \\d+$`))
      .reduce((n, el) => n + Number(el.getAttribute('title').split(': ')[1]), 0);
    const got = {};
    for (const label of ['Sessions', 'SRUM', 'MFT', 'Execution', 'Amcache', 'Shimcache',
                         'RecycleBin', 'Registry', 'Browser', 'AI agents']) got[label] = sum(label);
    unmount();
    return got;
  }

  it('counts every source under its own bar, connections in none', () => {
    expect(bars({ aggregated: AGG })).toEqual({
      Sessions: 4, SRUM: 5, MFT: 6, Execution: 4, Amcache: 3, Shimcache: 2,
      RecycleBin: 1, Registry: 3, Browser: 8, 'AI agents': 9,
    });
  });
});
