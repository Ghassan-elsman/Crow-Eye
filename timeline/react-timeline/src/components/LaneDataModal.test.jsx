// The artifacts lane's data table lists the lane's rows, once each. The bridge
// sends every BAM row twice - getBamData as `bam`, and getRegistryData again as
// its `bam` table, renamed - and the table listed both, as "BAM" and "Reg: Bam",
// while the lane drew one mark. Both take their registry tables from
// laneRegistryTables, so they cannot disagree again.
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import LaneDataModal from './LaneDataModal';

const RANGE = { start: '2026-03-05T00:00:00Z', end: '2026-03-06T00:00:00Z' };
const PATH = '\\Device\\HarddiskVolume3\\Windows\\System32\\notepad.exe';
// getBamData's row, and getRegistryData's copy of the same row.
const BAM_ROW = { process_path: PATH, last_execution: '2026-03-05 10:00:00', sid: 'S-1-5-21-1', app_name: 'notepad.exe' };
const REG_COPY = { id: 1, filename: PATH, path: PATH, access_date: '2026-03-05 10:00:00', sid: 'S-1-5-21-1', tsType: 'bam' };
const USERASSIST = { program_name: 'calc.exe', last_execution: '2026-03-05 11:00:00' };

function total(data) {
  const { unmount } = render(
    <LaneDataModal laneKey="artifacts" laneTitle="Artifacts" data={data} timeRange={RANGE}
                   onClose={() => {}} callBridge={() => {}} />);
  const text = screen.getByText(/Total Artifacts:/).textContent;
  unmount();
  return Number(text.replace(/\D/g, ''));
}

describe('the artifacts lane data table', () => {
  it('lists one BAM row once while the BAM payload arrived', () => {
    // the BAM row, and the UserAssist row; not the registry copy of the BAM row
    expect(total({ bam: [BAM_ROW], dam: [], registry: { bam: [REG_COPY], userassist: [USERASSIST] } })).toBe(2);
  });

  it('keeps every other registry table', () => {
    expect(total({ bam: [], dam: [], registry: { bam: [REG_COPY], userassist: [USERASSIST] } })).toBe(1);
  });

  it('lists the registry copy when no BAM payload came', () => {
    expect(total({ registry: { bam: [REG_COPY], userassist: [USERASSIST] } })).toBe(2);
  });
});
