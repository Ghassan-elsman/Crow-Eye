// @vitest-environment jsdom
/**
 * Round DM (desktop Narrative Map) - acceptance tests for the map window
 * (NarrativeMap.tsx + its CSS), locked with eye/tests/DM-LOCK.sha256; the contract
 * is eye/tests/DM-TEST-CONTRACT.md.
 *
 * The page talks to a fake QWebChannel bridge (window.qt + window.QWebChannel), so
 * the real bridge.ts runs. Every test imports React, Testing Library and the page
 * fresh (vi.resetModules), because bridge.ts keeps its connection in module state.
 *
 * Run from eye/ui/react:  node node_modules/vitest/vitest.mjs run src/test/NarrativeMap.dm.test.ts
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'fs';
import { join } from 'path';

const SRC = join(__dirname, '..');
const TSX = readFileSync(join(SRC, 'NarrativeMap.tsx'), 'utf8');
const CSS = readFileSync(join(SRC, 'NarrativeMap.css'), 'utf8');
const INDEX_CSS = readFileSync(join(SRC, 'index.css'), 'utf8');

// ── fixtures ────────────────────────────────────────────────────────────
const SQL = "SELECT * FROM prefetch_data WHERE name LIKE '%MIMIKATZ%'";
const CONTENT = 'MIMIKATZ.EXE-1A2B3C4D.pf full captured text: run count 3, last run 02:14';
const HASH = (c: string) => c.repeat(64);

function baseGraph(): any {
  return {
    verdict: { id: 'verdict', title: 'Mimikatz executed on this host', reason: 'Established by: Mimikatz executed',
      state: 'proven', authoredBy: 'eye:gemma-test' },
    narratives: [
      { id: 'n1', state: 'proven', title: 'Mimikatz executed', reason: 'Prefetch shows it.',
        authoredBy: 'eye:gemma-test', evs: ['e1'], notes: [], x: 123, y: 456 },
      { id: 'n2', state: 'open', title: 'Credential tool was staged', reason: 'Amcache entry expected.',
        authoredBy: 'eye:gemma-test', evs: [], notes: [] },
      { id: 'n3', state: 'needs', title: 'Suspect used a second account', reason: 'Investigator hypothesis.',
        authoredBy: 'investigator', evs: [], notes: [] },
    ],
    evidence: {
      e1: { id: 'e1', kicker: 'prefetch', data: 'MIMIKATZ.EXE run 3x', content: CONTENT,
        reason: 'Result that established this finding.', ref: 'query_database', query: SQL, database: 'prefetch.db',
        authoredBy: 'eye:gemma-test', sealed: 'abcd1234abcd1234', notes: [], free: false },
    },
    globals: [{ id: 'g1', kicker: 'note', title: 'System identity', body: 'DESKTOP-01, Windows 11',
      authoredBy: 'eye:gemma-test', notes: [] }],
    links: [{ id: 'l_n1', from: 'n1', to: 'verdict' }, { id: 'l_n2', from: 'n2', to: 'verdict' },
      { id: 'l_n3', from: 'n3', to: 'verdict' }],
    audit: [],
    chain_intact: true,
  };
}

function sig() {
  const cbs: any[] = [];
  return { connect: (cb: any) => { cbs.push(cb); }, disconnect: () => {}, emit: (...a: any[]) => cbs.forEach(cb => cb(...a)) };
}

let seq = 0;
function okResult(evt: any) {
  seq += 1;
  const h = HASH(((seq % 9) + 1).toString());
  return {
    ok: true, seal_hash: h,
    audit: { seq, ts: '2026-11-19T10:00:00Z', action: evt.action, actor: 'investigator', kind: evt.kind,
      target: evt.label || evt.id || '', card_id: evt.id || '', reason: evt.reason || '', evidence: evt.evidence || [],
      gep: { r9: 'PASS', r10: 'N-A', r11: 'N-A' }, prevHash: '', hash: h },
    change: { action: evt.action, kind: evt.kind, ids: [evt.id].filter(Boolean), state: evt.state },
  };
}

// The backend's EDIT, as NarrativeMapService._apply does it (evidence: kicker/data/reason/ref).
function applyEditLikeBackend(g: any, evt: any) {
  const p = evt.patch || evt.object || {};
  if (evt.kind === 'evidence' && g.evidence[evt.id]) {
    for (const k of ['kicker', 'data', 'reason', 'ref']) if (k in p) g.evidence[evt.id][k] = p[k];
  } else if (evt.kind === 'narrative') {
    const n = g.narratives.find((x: any) => x.id === evt.id);
    if (n) for (const k of ['title', 'reason']) if (k in p) n[k] = p[k];
  }
}

interface MountOpts {
  graph?: any;
  connected?: boolean;
  holdGraph?: boolean;
  commit?: (evt: any, m: Mounted) => any;   // return a result object, or throw
  search?: string;
}
interface Mounted {
  bridge: any; committed: any[]; graph: any; RTL: any; container: HTMLElement;
  release: () => void; push: (g: any, extra?: any) => void;
}

let current: any = null;

async function mount(opts: MountOpts = {}): Promise<Mounted> {
  vi.resetModules();
  const React = await import('react');
  const RTL = await import('@testing-library/react');
  current = RTL;
  const graph = JSON.parse(JSON.stringify(opts.graph ?? baseGraph()));
  const committed: any[] = [];
  let release: () => void = () => {};
  const m: any = { committed, graph, RTL };
  const bridge: any = {
    narrative_map_updated: sig(), narrative_map_focus: sig(), narrativeInvestigationComplete: sig(),
    getNarrativeMap: vi.fn(() => opts.holdGraph
      ? new Promise<string>(res => { release = () => res(JSON.stringify(graph)); })
      : Promise.resolve(JSON.stringify(graph))),
    commitMapEdit: vi.fn(async (json: string) => {
      const evt = JSON.parse(json);
      committed.push(evt);
      const r = opts.commit ? opts.commit(evt, m) : okResult(evt);
      return JSON.stringify(r);
    }),
    investigateNarrative: vi.fn(),
    query_database: vi.fn(() => JSON.stringify({ success: true, data: { columns: ['name'], rows: [{ name: 'MIMIKATZ.EXE' }] } })),
  };
  m.bridge = bridge;
  m.release = () => release();
  m.push = (g: any, extra: any = {}) => RTL.act(() => {
    bridge.narrative_map_updated.emit(JSON.stringify({ kind: 'graph', graph: g, ...extra }));
  });
  const w: any = window;
  delete w.bridge;
  if (opts.connected === false) {
    delete w.qt; delete w.QWebChannel;
  } else {
    w.qt = { webChannelTransport: {} };
    w.QWebChannel = function (_t: any, cb: any) { setTimeout(() => cb({ objects: { bridge } }), 0); };
  }
  window.history.replaceState({}, '', '/' + (opts.search ?? '?view=map'));
  const { default: NarrativeMap } = await import('../NarrativeMap');
  const r = RTL.render(React.createElement(NarrativeMap));
  m.container = r.container;
  if (opts.connected !== false && !opts.holdGraph) {
    await RTL.screen.findAllByText('Mimikatz executed');
  }
  return m as Mounted;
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

// ── helpers ─────────────────────────────────────────────────────────────
const card = (m: Mounted, id: string) => m.container.querySelector<HTMLElement>(`[data-narr="${id}"]`)!;
const evCard = (m: Mounted, id: string) => m.container.querySelector<HTMLElement>(`[data-ev="${id}"]`)!;

async function tap(m: Mounted, el: HTMLElement) {
  const { fireEvent, act } = m.RTL;
  fireEvent.pointerDown(el, { button: 0, clientX: 5, clientY: 5, pointerId: 1 });
  await act(async () => { window.dispatchEvent(new PointerEvent('pointerup', { clientX: 5, clientY: 5, pointerId: 1 })); });
}

function buttonNamed(m: Mounted, re: RegExp, within: ParentNode = document.body): HTMLButtonElement | undefined {
  return Array.from(within.querySelectorAll('button')).find(b => re.test((b.textContent || '').trim())) as any;
}

const addNarrativeButton = (m: Mounted) => buttonNamed(m, /^(\+\s*)?(add\s+)?narrative$/i);

async function settle(m: Mounted) {
  await m.RTL.act(async () => { await new Promise(r => setTimeout(r, 20)); });
}

function detailModalFor(m: Mounted, title: string): HTMLElement | null {
  const btn = buttonNamed(m, /dive deeper/i);
  if (!btn) return null;
  let el: HTMLElement | null = btn;
  while (el && !(el.textContent || '').includes(title)) el = el.parentElement;
  if (!el || el.querySelector('[data-narr]')) return null;   // the board, not a modal
  return el;
}

const RED = /f43f5e|244,\s*63,\s*94|--color-error/i;

// =========================================================================
describe('U2 - window edits are the investigator, never the Eye', () => {
  it('U2: the default author of a window edit is the investigator', async () => {
    const m = await mount();
    m.RTL.fireEvent.click(addNarrativeButton(m)!);
    await settle(m);
    const ev = m.committed.find(e => e.action === 'CREATE' && e.kind === 'narrative');
    expect(ev, 'adding a narrative sent nothing').toBeTruthy();
    expect(ev.actor).toBe('investigator');
    expect(JSON.stringify(ev)).not.toMatch(/"eye(:|")/);
  });

  it('U2: no control in the window switches authorship to the Eye', async () => {
    const m = await mount();
    for (let round = 1; round <= 2; round++) {
      const header = m.container.querySelector('header');
      if (header) for (const b of Array.from(header.querySelectorAll('button'))) m.RTL.fireEvent.click(b);
      m.committed.length = 0;
      m.RTL.fireEvent.click(addNarrativeButton(m)!);
      await settle(m);
      const ev = m.committed.find(e => e.action === 'CREATE' && e.kind === 'narrative');
      expect(ev, `round ${round}: adding a narrative sent nothing`).toBeTruthy();
      expect(ev.actor, `round ${round}: the window wrote as the Eye`).toBe('investigator');
    }
  });

  it('U2: no hardcoded model name in the window', () => {
    expect(TSX).not.toMatch(/gemma-4-31b-it/);
  });
});

// =========================================================================
describe('U3 - a refused commit rolls back and says so', () => {
  const editAndSave = async (m: Mounted) => {
    await tap(m, card(m, 'n2'));
    const title = m.RTL.screen.getByDisplayValue('Credential tool was staged');
    const reason = m.RTL.screen.getByDisplayValue('Amcache entry expected.');
    m.RTL.fireEvent.change(title, { target: { value: 'Renamed by the investigator' } });
    m.RTL.fireEvent.change(reason, { target: { value: '' } });
    m.RTL.fireEvent.click(buttonNamed(m, /^save/i)!);
    await settle(m);
  };
  const auditText = async (m: Mounted) => {
    const tab = buttonNamed(m, /^audit$/i);
    if (tab) m.RTL.fireEvent.click(tab);
    await settle(m);
    return (m.container.textContent || '');
  };

  it('U3: backend refusal (R9) - rolled back, refusal shown in words, no sealed row', async () => {
    const m = await mount({ commit: () => ({ ok: false, error: 'GEP R9: a reason is required', rule: 'r9' }) });
    await editAndSave(m);
    expect(m.committed.some(e => e.action === 'EDIT'), 'the edit was never sent').toBe(true);
    await m.RTL.waitFor(() => expect(card(m, 'n2').textContent).toContain('Credential tool was staged'));
    expect(card(m, 'n2').textContent).not.toContain('Renamed by the investigator');
    expect(m.container.textContent).toMatch(/reason is required/i);
    const text = await auditText(m);
    expect(/EDIT/.test(text) && !/refused|not sealed|unsealed|rejected/i.test(text),
      'the Audit tab shows the refused edit as a sealed row').toBe(false);
  });

  it('U3: bridge down - rolled back, failure shown in words, no sealed row', async () => {
    const m = await mount({ commit: () => { throw new Error('bridge gone'); } });
    await editAndSave(m);
    await m.RTL.waitFor(() => expect(card(m, 'n2').textContent).toContain('Credential tool was staged'));
    expect(card(m, 'n2').textContent).not.toContain('Renamed by the investigator');
    expect(m.container.textContent).toMatch(/not saved|could not save|couldn.t save|not committed|failed|unavailable|not connected|lost the connection/i);
    const text = await auditText(m);
    expect(/EDIT/.test(text) && !/refused|not sealed|unsealed|rejected|failed/i.test(text)).toBe(false);
  });

  it('U3: no locally made hash is ever shown as a seal', () => {
    expect(TSX).not.toMatch(/fnv1a\s*\(/);
  });
});

// =========================================================================
describe('U4 - hydration keeps positions and the evidence source', () => {
  it('U4: a dragged narrative keeps its x/y after loading', async () => {
    const m = await mount();
    expect(card(m, 'n1').style.left).toBe('123px');
    expect(card(m, 'n1').style.top).toBe('456px');
  });

  it('U4: evidence keeps query/database/content (Query row, rows reload)', async () => {
    const m = await mount();
    m.RTL.fireEvent.doubleClick(evCard(m, 'e1'));
    await settle(m);
    expect(m.RTL.screen.getAllByText(SQL).length, 'no Query row').toBeGreaterThan(0);
    expect(m.container.textContent).toContain(CONTENT);
    await m.RTL.waitFor(() => expect(m.bridge.query_database).toHaveBeenCalledWith('prefetch.db', SQL));
  });
});

// =========================================================================
describe('U5 - the evidence edit uses the backend contract and sticks', () => {
  it('U5: editing evidence text commits data and survives the backend echo', async () => {
    const m = await mount({
      commit: (evt, mm) => {
        if (evt.action === 'EDIT') applyEditLikeBackend(mm.graph, evt);
        const r = okResult(evt);
        mm.bridge.narrative_map_updated.emit(JSON.stringify({ kind: 'graph', graph: mm.graph, change: r.change, audit: r.audit }));
        return r;
      },
    });
    await tap(m, evCard(m, 'e1'));
    const data = m.RTL.screen.getByDisplayValue('MIMIKATZ.EXE run 3x');
    m.RTL.fireEvent.change(data, { target: { value: 'MIMIKATZ.EXE ran 3 times (02:14 last)' } });
    m.RTL.fireEvent.click(buttonNamed(m, /^save/i)!);
    await settle(m);
    const ev = m.committed.find(e => e.action === 'EDIT' && e.kind === 'evidence');
    expect(ev, 'the evidence edit was never sent').toBeTruthy();
    expect((ev.patch || {}).data).toBe('MIMIKATZ.EXE ran 3 times (02:14 last)');
    expect('title' in (ev.patch || {}), 'evidence has no title field in the backend').toBe(false);
    await m.RTL.waitFor(() => expect(evCard(m, 'e1').textContent).toContain('MIMIKATZ.EXE ran 3 times'));
  });
});

// =========================================================================
describe('U7 - Make absolute / Make base work on the first click', () => {
  for (const [label, action] of [[/make absolute/i, 'MAKE_ABSOLUTE'], [/make base/i, 'MAKE_BASE']] as const) {
    it(`U7: ${action} commits on the first click`, async () => {
      const m = await mount();
      m.RTL.fireEvent.contextMenu(card(m, 'n2'), { clientX: 50, clientY: 50 });
      m.RTL.fireEvent.click(buttonNamed(m, label)!);
      await settle(m);
      expect(window.alert).not.toHaveBeenCalled();
      expect(m.committed.some(e => e.action === action && e.id === 'n2'), `${action} was not sent`).toBe(true);
    });
  }
});

// =========================================================================
describe('U8 - no placeholder evidence lands on a narrative nobody chose', () => {
  it('U8: "+ Evidence" with nothing selected attaches to no narrative', async () => {
    const m = await mount();
    const b = buttonNamed(m, /^(\+\s*)?(add\s+)?evidence$/i);
    if (b) m.RTL.fireEvent.click(b);
    await settle(m);
    const attached = m.committed.filter(e => e.action === 'CREATE' && e.kind === 'evidence' && e.to);
    expect(attached, 'placeholder evidence was attached to a narrative nobody selected').toEqual([]);
    expect(card(m, 'n2').textContent).not.toMatch(/1 evidence/);
  });
});

// =========================================================================
describe('U9 - one rule in the window and the backend', () => {
  it('U9: an Eye narrative with a proven child may be marked proven', async () => {
    const g = baseGraph();
    g.narratives.push({ id: 'n4', state: 'proven', title: 'Amcache lists mimikatz.exe', reason: 'Amcache row.',
      authoredBy: 'eye:gemma-test', evs: ['e2'], notes: [] });
    g.evidence.e2 = { id: 'e2', kicker: 'amcache', data: 'mimikatz.exe sha1 0d5e1a', reason: 'r', ref: 'amcache.db:t:4',
      authoredBy: 'eye:gemma-test', notes: [], free: false };
    g.links.push({ id: 'l_n4', from: 'n4', to: 'n2' });
    const m = await mount({ graph: g });
    m.RTL.fireEvent.contextMenu(card(m, 'n2'), { clientX: 50, clientY: 50 });
    m.RTL.fireEvent.click(buttonNamed(m, /mark proven/i)!);
    await settle(m);
    expect(window.alert).not.toHaveBeenCalled();
    expect(m.committed.some(e => e.id === 'n2' && e.state === 'proven'), 'the window refused what the backend allows').toBe(true);
  });
});

// =========================================================================
describe('U10 - keyboard: confirmation, focus, Escape', () => {
  const pressDelete = (m: Mounted) => {
    m.RTL.fireEvent.keyDown(document.body, { key: 'Delete' });
    m.RTL.fireEvent.keyDown(document.body, { key: 'Backspace' });
  };

  it('U10: Delete with a detail window open deletes nothing', async () => {
    const m = await mount();
    m.RTL.act(() => { m.bridge.narrative_map_focus.emit('n2'); });
    await settle(m);
    expect(detailModalFor(m, 'Credential tool was staged'), 'the detail window did not open').toBeTruthy();
    pressDelete(m);
    await settle(m);
    expect(m.committed.filter(e => e.action === 'DELETE')).toEqual([]);
  });

  it('U10: Delete asks before deleting (declined -> nothing deleted)', async () => {
    const m = await mount();
    await tap(m, card(m, 'n2'));
    pressDelete(m);
    await settle(m);
    expect(m.committed.filter(e => e.action === 'DELETE'), 'deleted with no confirmation').toEqual([]);
    expect(card(m, 'n2')).toBeTruthy();
  });

  it('U10: cards take keyboard focus', async () => {
    const m = await mount();
    for (const sel of ['[data-narr="n1"]', '[data-narr="n2"]', '[data-ev="e1"]', '[data-verdict]', '[data-global="g1"]']) {
      const el = m.container.querySelector<HTMLElement>(sel)!;
      expect(el, sel).toBeTruthy();
      expect(el.tabIndex, `${sel} cannot take keyboard focus`).toBeGreaterThanOrEqual(0);
    }
  });

  it('U10: Escape closes the narrative and evidence detail windows', async () => {
    const m = await mount();
    m.RTL.act(() => { m.bridge.narrative_map_focus.emit('n2'); });
    await settle(m);
    expect(detailModalFor(m, 'Credential tool was staged')).toBeTruthy();
    m.RTL.fireEvent.keyDown(document.body, { key: 'Escape' });
    await settle(m);
    expect(detailModalFor(m, 'Credential tool was staged'), 'Escape left the narrative window open').toBeNull();

    m.RTL.fireEvent.doubleClick(evCard(m, 'e1'));
    await settle(m);
    expect(m.RTL.screen.queryAllByText('Attached to').length, 'the evidence window did not open').toBeGreaterThan(0);
    m.RTL.fireEvent.keyDown(document.body, { key: 'Escape' });
    await settle(m);
    expect(m.RTL.screen.queryAllByText('Attached to'), 'Escape left the evidence window open').toEqual([]);
  });
});

// =========================================================================
describe('U11 - wires are not re-measured on every pan/zoom tick', () => {
  it('U11: 10 zoom ticks and 10 pan moves read no layout', async () => {
    const m = await mount();
    await settle(m);
    let reads = 0;
    const saved: [any, string, PropertyDescriptor][] = [];
    for (const p of ['offsetLeft', 'offsetTop', 'offsetWidth', 'offsetHeight']) {
      const d = Object.getOwnPropertyDescriptor(HTMLElement.prototype, p)!;
      saved.push([HTMLElement.prototype, p, d]);
      Object.defineProperty(HTMLElement.prototype, p, { configurable: true, get() { reads++; return d.get ? d.get.call(this) : 0; } });
    }
    const gb = Object.getOwnPropertyDescriptor(Element.prototype, 'getBoundingClientRect')!;
    saved.push([Element.prototype, 'getBoundingClientRect', gb]);
    Object.defineProperty(Element.prototype, 'getBoundingClientRect', { configurable: true, writable: true,
      value: function (this: Element) { reads++; return (gb.value as any).call(this); } });
    try {
      const zoomIn = m.container.querySelector<HTMLElement>('[title="Zoom in"]') || buttonNamed(m, /zoom in/i)!;
      for (let i = 0; i < 10; i++) { m.RTL.fireEvent.click(zoomIn); }
      await settle(m);
      const canvas = m.container.querySelector<HTMLElement>('[data-verdict]')!.parentElement!.parentElement!;
      m.RTL.fireEvent.pointerDown(canvas, { button: 0, clientX: 300, clientY: 300, pointerId: 2 });
      for (let i = 1; i <= 10; i++) m.RTL.fireEvent.pointerMove(canvas, { clientX: 300 + i * 7, clientY: 300 + i * 3, pointerId: 2 });
      await m.RTL.act(async () => { window.dispatchEvent(new PointerEvent('pointerup', { clientX: 370, clientY: 330, pointerId: 2 })); });
      await settle(m);
    } finally {
      for (const [obj, p, d] of saved) Object.defineProperty(obj, p, d);
    }
    expect(reads, 'the wires were re-measured on pan/zoom').toBe(0);
  });
});

// =========================================================================
describe('U12 - a focus request is queued until the map has loaded', () => {
  it('U12: a focus carried in the loaded map opens that card', async () => {
    const g = baseGraph(); g.focus = 'n2';
    const m = await mount({ graph: g });
    await settle(m);
    expect(detailModalFor(m, 'Credential tool was staged'), 'the pending focus was dropped').toBeTruthy();
  });

  it('U12: a focus that arrives before the map loads is applied once it loads', async () => {
    const m = await mount({ holdGraph: true });
    await m.RTL.waitFor(() => expect(m.bridge.getNarrativeMap).toHaveBeenCalled());
    m.RTL.act(() => { m.bridge.narrative_map_focus.emit('n2'); });
    await m.RTL.act(async () => { m.release(); });
    await m.RTL.screen.findAllByText('Credential tool was staged');
    await settle(m);
    expect(detailModalFor(m, 'Credential tool was staged'), 'the focus that came early was dropped').toBeTruthy();
  });
});

// =========================================================================
describe('U13 - loading and disconnected states', () => {
  it('U13: before the map loads there is a loading state, not an empty case', async () => {
    const m = await mount({ holdGraph: true });
    await m.RTL.waitFor(() => expect(m.bridge.getNarrativeMap).toHaveBeenCalled());
    const text = m.container.textContent || '';
    expect(text).not.toMatch(/No narratives yet/i);
    expect(text).not.toMatch(/Overall verdict/i);
    expect(text).toMatch(/loading/i);
    await m.RTL.act(async () => { m.release(); });
  });

  it('U13: with no bridge the board is read-only and says why', async () => {
    const m = await mount({ connected: false });
    await settle(m);
    const text = m.container.textContent || '';
    expect(text).not.toMatch(/connecting…/);
    expect(text).toMatch(/not connected|disconnected|offline|cannot reach|could not reach|no connection/i);
    const add = addNarrativeButton(m);
    if (add) m.RTL.fireEvent.click(add);
    await settle(m);
    expect(m.RTL.screen.queryAllByText('New narrative'), 'the disconnected board is editable').toEqual([]);
  });
});

// =========================================================================
describe('U14 - notes on global cards', () => {
  it('U14: a note typed on a global card is committed', async () => {
    const m = await mount();
    await tap(m, m.container.querySelector<HTMLElement>('[data-global="g1"]')!);
    const box = m.RTL.screen.getByPlaceholderText(/add a note/i);
    m.RTL.fireEvent.change(box, { target: { value: 'Hostname matches the warrant.' } });
    m.RTL.fireEvent.keyDown(box, { key: 'Enter' });
    await settle(m);
    expect(m.committed.some(e => e.action === 'NOTE' && e.kind === 'global' && e.id === 'g1'),
      'the note box accepted a note and dropped it').toBe(true);
  });
});

// =========================================================================
describe('U-LOW', () => {
  const rulesFor = (css: string, selector: string) => {
    const out: string[] = [];
    const re = /([^{}]+)\{([^{}]*)\}/g;
    let mm: RegExpExecArray | null;
    while ((mm = re.exec(css))) {
      if (mm[1].split(',').some(s => s.trim() === selector)) out.push(mm[2]);
    }
    return out;
  };
  const vars: Record<string, string> = {};
  for (const mm of INDEX_CSS.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) if (!(mm[1] in vars)) vars[mm[1]] = mm[2].trim();
  const resolve = (v: string): string => {
    const m = /var\((--[\w-]+)\)/.exec(v);
    return m ? resolve(vars[m[1]] || '') : v.trim().toLowerCase();
  };
  const colorOf = (selector: string) => {
    const bodies = rulesFor(CSS, selector);
    const decl = bodies.map(b => /(?:^|;)\s*color\s*:\s*([^;]+)/.exec(b)).filter(Boolean).pop();
    return decl ? resolve(decl![1]) : '';
  };

  it('U-LOW: investigator is people blue #4f8eff, the Eye is AI cyan #22d3ee', () => {
    expect(colorOf('.nm-author.inv')).toBe('#4f8eff');
    expect(colorOf('.nm-note-by.investigator')).toBe('#4f8eff');
    expect(colorOf('.nm-author.eye')).toBe('#22d3ee');
    expect(colorOf('.nm-note-by.eye')).toBe('#22d3ee');
  });

  it('U-LOW: red only for urgent - not for "unproven" or DETACH/DELETE rows', async () => {
    const g = baseGraph();
    g.verdict.state = 'unproven';
    g.audit = ['DETACH', 'DELETE', 'MARK_NEGATIVE'].map((a, i) => ({ seq: i + 1, ts: '2026-11-19T10:00:00Z', action: a,
      actor: 'investigator', target: 't', reason: 'r', gep: { r9: 'PASS', r10: 'N-A', r11: 'N-A' },
      prevHash: i ? HASH(String(i)) : '', hash: HASH(String(i + 1)) }));
    const m = await mount({ graph: g });
    const v = m.container.querySelector<HTMLElement>('[data-verdict]')!;
    expect(v.getAttribute('style') || '').not.toMatch(RED);
    const tab = buttonNamed(m, /^audit$/i);
    if (tab) m.RTL.fireEvent.click(tab);
    await settle(m);
    expect(m.container.textContent).toMatch(/DETACH/);
    const styled = Array.from(m.container.querySelectorAll<HTMLElement>('[style]')).map(e => e.getAttribute('style') || '');
    expect(styled.filter(s => RED.test(s)), 'red is used for a non-urgent state or row').toEqual([]);
  });

  it('U-LOW: under reduced motion a still marker replaces the pulse', () => {
    const at = CSS.indexOf('prefers-reduced-motion');
    expect(at).toBeGreaterThan(-1);
    let i = CSS.indexOf('{', at), depth = 0, end = i;
    for (; end < CSS.length; end++) {
      if (CSS[end] === '{') depth++;
      else if (CSS[end] === '}') { depth--; if (depth === 0) break; }
    }
    const block = CSS.slice(i + 1, end);
    const pulseRules = Array.from(block.matchAll(/([^{}]*\.pulse[^{}]*)\{([^{}]*)\}/g));
    expect(pulseRules.some(r => /(outline|box-shadow|border(-color)?)\s*:/.test(r[2]) && !/animation/.test(r[2])),
      'reduced motion removes the pulse and puts nothing still in its place').toBe(true);
  });

  it("U-LOW: the app's icon set, not the glyphs ◆ ⬡ ⚠ ✕ ←", () => {
    for (const g of ['◆', '⬡', '⚠', '✕', '←']) expect(TSX.includes(g), `glyph ${g} in NarrativeMap.tsx`).toBe(false);
  });

  it('U-LOW: the case name shows when the window is opened with &case=', async () => {
    const m = await mount({ search: '?view=map&case=Case%2042%20-%20Laptop' });
    expect(m.container.textContent).toContain('Case 42 - Laptop');
  });

  it('U-LOW: the narrative detail window follows live updates', async () => {
    const m = await mount();
    m.RTL.act(() => { m.bridge.narrative_map_focus.emit('n2'); });
    await settle(m);
    expect(detailModalFor(m, 'Credential tool was staged')).toBeTruthy();
    const g = baseGraph();
    g.narratives[1].title = 'Credential tool staged in C:\\Users\\Public';
    m.push(g, { change: { action: 'EDIT', kind: 'narrative', ids: ['n2'] } });
    await settle(m);
    expect(detailModalFor(m, 'Credential tool staged in C:\\Users\\Public'), 'the open detail window shows the old claim').toBeTruthy();
  });

  it('U-LOW: the evidence detail window follows live updates', async () => {
    const m = await mount();
    m.RTL.fireEvent.doubleClick(evCard(m, 'e1'));
    await settle(m);
    const g = baseGraph();
    g.evidence.e1.reason = 'Corroborated by Security 4688 at 02:14.';
    m.push(g, { change: { action: 'EDIT', kind: 'evidence', ids: ['e1'] } });
    await settle(m);
    expect(m.container.textContent).toContain('Corroborated by Security 4688 at 02:14.');
  });
});
