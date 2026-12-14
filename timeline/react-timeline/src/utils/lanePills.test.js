// Every pill hides its own marks in the artifacts lane, not only its links.
// The lane consulted the Key times and Event Log pills alone, so switching
// Prefetch, LNK, BAM, AmCache, ShimCache, Recycle Bin or Registry off removed
// their links and left every mark drawn.
import { describe, expect, it } from 'vitest';
import { laneVisibleSources, pillOf } from './laneSources';

const DATA = {
  prefetch: [{ executable_name: 'a.exe' }],
  lnk: [{ Source_Name: 'b.lnk' }],
  bam: [{ program: 'c.exe' }],
  dam: [{ program: 'd.exe' }],
  shimcache: [{ path: 'e.exe' }],
  recyclebin: [{ original_filename: 'f.txt' }],
  amcache: { application_files: [{ name: 'g.exe' }] },
  imported: [{ name: 'h' }],
  event_logs: [{ EventID: 4688 }],
  registry: { UserAssist: [{ program_name: 'i.exe' }], key_times: [{ filename: 'k', bounded_time: 1 }] },
};
const ON = { prefetch: true, lnk: true, bam: true, shimcache: true, recyclebin: true,
             amcache: true, registry: true, event_logs: true, key_times: false };
const types = (active) => laneVisibleSources(DATA, active).filter(s => s.items).map(s => s.type).sort();

describe('the artifacts lane follows every pill', () => {
  it('draws each source while its pill is on', () => {
    expect(types(ON)).toEqual(['amcache', 'bam', 'dam', 'event_logs', 'imported', 'lnk',
                               'prefetch', 'recyclebin', 'shimcache', 'userassist']);
  });

  it('hides a source when its pill is off', () => {
    for (const pill of ['prefetch', 'lnk', 'bam', 'shimcache', 'recyclebin', 'amcache', 'registry']) {
      const got = types({ ...ON, [pill]: false });
      for (const t of got) expect(pillOf(t)).not.toBe(pill);
    }
    expect(types({ ...ON, bam: false })).not.toContain('dam');            // DAM rides with BAM
    expect(types({ ...ON, registry: false })).not.toContain('userassist');
  });

  it('keeps imported evidence, and the two opt-in pills start off', () => {
    const all = Object.fromEntries(Object.keys(ON).map(k => [k, false]));
    expect(types(all)).toEqual(['imported']);
    expect(types(ON)).not.toContain('key_times');
    expect(types({ ...ON, key_times: true })).toContain('key_times');
  });
});

// One BAM row reached the lane twice: getBamData's `bam`, and getRegistryData's
// `bam` table (the same row renamed), both typed 'bam' - two marks for one row.
describe('the artifacts lane takes BAM from one payload', () => {
  const BAM_ROW = { process_path: 'c.exe', last_execution: '2026-03-05 10:00:00', app_name: 'c.exe' };
  const REG_COPY = { id: 1, filename: 'c.exe', access_date: '2026-03-05 10:00:00', tsType: 'bam' };
  const bamSources = (data) => laneVisibleSources(data, ON).filter(s => s.type === 'bam');

  it('leaves out the registry copy while the BAM payload arrived', () => {
    const got = bamSources({ bam: [BAM_ROW], registry: { bam: [REG_COPY], UserAssist: [{ program_name: 'i.exe' }] } });
    expect(got.map(s => s.items)).toEqual([[BAM_ROW]]);
  });

  it('keeps every other registry table', () => {
    const data = { bam: [BAM_ROW], registry: { bam: [REG_COPY], UserAssist: [{ program_name: 'i.exe' }] } };
    expect(laneVisibleSources(data, ON).map(s => s.type)).toContain('userassist');
  });

  it('draws the registry copy when no BAM payload came', () => {
    const got = bamSources({ registry: { bam: [REG_COPY] } });
    expect(got.filter(s => s.items).map(s => s.items)).toEqual([[REG_COPY]]);
  });
});

// Imported evidence is a real toggle: its pill showed a count and looked
// switched off while its marks were always drawn.
describe('the Imported Evidence pill', () => {
  it('answers for imported evidence, which shows until it is switched off', () => {
    expect(pillOf('imported')).toBe('imported');
    expect(types(ON)).toContain('imported');
    expect(types({ ...ON, imported: true })).toContain('imported');
    expect(types({ ...ON, imported: false })).not.toContain('imported');
  });
});
