// @vitest-environment jsdom
/**
 * Round DM, round 2 - the map window's part (L4, L5), locked with
 * eye/tests/DM-LOCK2.sha256; the contract is eye/tests/DM-TEST-CONTRACT-R2.md.
 * Both fail on dm 76149bb.
 *
 *   L4  a live push older than the map the window already has is ignored
 *   L5  the integrity banner never shows a "check" icon for a failure
 *
 * Same fake QWebChannel bridge as NarrativeMap.dm.test.ts (the real bridge.ts runs;
 * React, Testing Library and the page are imported fresh per test).
 * Run from eye/ui/react:  node node_modules/vitest/vitest.mjs run src/test/NarrativeMap.dm2.test.ts
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

function baseGraph(): any {
  return {
    verdict: { id: 'verdict', title: 'Mimikatz executed on this host', reason: 'Established by: Mimikatz executed',
      state: 'proven', authoredBy: 'eye:gemma-test' },
    narratives: [
      { id: 'n1', state: 'proven', title: 'Mimikatz executed', reason: 'Prefetch shows it.',
        authoredBy: 'eye:gemma-test', evs: ['e1'], notes: [] },
      { id: 'n2', state: 'open', title: 'Credential tool was staged', reason: 'Amcache entry expected.',
        authoredBy: 'eye:gemma-test', evs: [], notes: [] },
    ],
    evidence: {
      e1: { id: 'e1', kicker: 'prefetch', data: 'MIMIKATZ.EXE run 3x', content: 'run 3x', reason: 'r',
        ref: 'query_database', query: 'SELECT 1', database: 'prefetch.db', authoredBy: 'eye:gemma-test',
        sealed: 'abcd1234abcd1234', notes: [], free: false },
    },
    globals: [],
    links: [{ id: 'l_n1', from: 'n1', to: 'verdict' }, { id: 'l_n2', from: 'n2', to: 'verdict' }],
    audit: [],
    chain_intact: true,
    integrity: { ok: true, issues: [] },
  };
}

function sig() {
  const cbs: any[] = [];
  return { connect: (cb: any) => { cbs.push(cb); }, disconnect: () => {}, emit: (...a: any[]) => cbs.forEach(cb => cb(...a)) };
}

let current: any = null;

async function mount(graph: any) {
  vi.resetModules();
  const React = await import('react');
  const RTL = await import('@testing-library/react');
  current = RTL;
  const bridge: any = {
    narrative_map_updated: sig(), narrative_map_focus: sig(), narrativeInvestigationComplete: sig(),
    getNarrativeMap: vi.fn(() => Promise.resolve(JSON.stringify(graph))),
    commitMapEdit: vi.fn(async () => JSON.stringify({ ok: false, error: 'not used' })),
    investigateNarrative: vi.fn(),
    query_database: vi.fn(() => JSON.stringify({ success: true, data: { columns: [], rows: [] } })),
  };
  const w: any = window;
  delete w.bridge;
  w.qt = { webChannelTransport: {} };
  w.QWebChannel = function (_t: any, cb: any) { setTimeout(() => cb({ objects: { bridge } }), 0); };
  window.history.replaceState({}, '', '/?view=map');
  const { default: NarrativeMap } = await import('../NarrativeMap');
  const r = RTL.render(React.createElement(NarrativeMap));
  await RTL.screen.findAllByText('Mimikatz executed');
  const settle = () => RTL.act(async () => { await new Promise(res => setTimeout(res, 20)); });
  await settle();
  const push = async (env: any) => {
    RTL.act(() => { bridge.narrative_map_updated.emit(JSON.stringify(env)); });
    await settle();
  };
  return { RTL, bridge, container: r.container as HTMLElement, push, settle };
}

beforeEach(() => {
  vi.spyOn(window, 'alert').mockImplementation(() => {});
  vi.spyOn(window, 'confirm').mockImplementation(() => false);
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  vi.spyOn(console, 'log').mockImplementation(() => {});
});
afterEach(() => {
  if (current) current.cleanup();
  vi.restoreAllMocks();
});

const card = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-narr="${id}"]`)!;

describe('L4 - out-of-order live pushes', () => {
  it('L4: a push older than the loaded map is ignored; a newer one is applied', { timeout: 30000 }, async () => {
    const g = baseGraph(); g.seq = 5;
    const m = await mount(g);
    expect(card(m.container, 'n2').textContent).toContain('Credential tool was staged');

    const older = baseGraph(); older.seq = 4; older.narratives[1].title = 'An older title';
    await m.push({ kind: 'graph', seq: 4, graph: older, change: { action: 'EDIT', kind: 'narrative', ids: ['n2'] } });
    expect(card(m.container, 'n2').textContent, 'an older push overwrote a newer map').not.toContain('An older title');
    expect(card(m.container, 'n2').textContent).toContain('Credential tool was staged');

    const newer = baseGraph(); newer.seq = 6; newer.narratives[1].title = 'A newer title';
    await m.push({ kind: 'graph', seq: 6, graph: newer, change: { action: 'EDIT', kind: 'narrative', ids: ['n2'] } });
    expect(card(m.container, 'n2').textContent).toContain('A newer title');

    const stale = baseGraph(); stale.seq = 5; stale.narratives[1].title = 'Credential tool was staged';
    await m.push({ kind: 'graph', seq: 5, graph: stale });
    expect(card(m.container, 'n2').textContent, 'a push older than the last one applied was applied').toContain('A newer title');
  });
});

describe('L5 - the integrity banner', () => {
  // The check marks drawn by IconShieldCheck, IconCircleCheck and IconLockCheck.
  const CHECK_PATHS = ['m9 12 2 2 4-4', 'm8.5 12 2.5 2.5 4.5-5', 'm9 16 2 2 4-4'];
  const ISSUE = 'narrative_map.json could not be read (bad JSON); the original was kept as '
    + 'narrative_map.corrupt.20261119T100000Z.json and the map was started again.';

  it('L5: a failure is never shown with a check icon', { timeout: 30000 }, async () => {
    const g = baseGraph(); g.integrity = { ok: false, issues: [ISSUE] };
    const m = await mount(g);
    const hits = m.RTL.screen.getAllByText((_: string, el: Element | null) =>
      !!el && el.children.length === 0 && (el.textContent || '').includes('could not be read')) as HTMLElement[];
    expect(hits.length, 'the integrity failure is not shown').toBeGreaterThan(0);
    for (const hit of hits) {
      let box: HTMLElement | null = hit;
      while (box && box.parentElement && !box.querySelector('svg')) box = box.parentElement;
      if (!box || box.querySelector('[data-narr]')) continue;   // reached the board: no icon of its own
      const paths = Array.from(box.querySelectorAll('path')).map(p => (p.getAttribute('d') || '').trim());
      expect(paths.filter(d => CHECK_PATHS.includes(d)), 'the integrity failure carries a check icon').toEqual([]);
    }
  });
});
