// @vitest-environment jsdom
/**
 * Round DM, round 6 - the map window's part, locked with eye/tests/DM-LOCK6.sha256;
 * the contract is eye/tests/DM-TEST-CONTRACT-R6.md. Every test fails on dm 74ef4b0.
 *
 *   M1  `groundingLost` on the verdict and on a claim is shown in words, on the card
 *       (or the verdict box) and in the Inspector, as an amber marker: the
 *       `--color-warning` token (urgent-but-not-alarm; red is only for urgent).
 *       Audit rows by actor "rule" are labelled as the evidence rule, never
 *       "Investigator" and never with the person icon; every actor the backend writes
 *       ("investigator", "eye", "rule", "system") has its own label.
 *   L8  a refusal notice never ends a sentence twice ("evidence..").
 *
 * Same fake QWebChannel bridge and 1200 x 800 canvas as NarrativeMap.dm3.test.ts.
 * Run from eye/ui/react:  node node_modules/vitest/vitest.mjs run src/test/NarrativeMap.dm6.test.ts
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'fs';
import { join } from 'path';

const W = 1200, H = 800;
const CSS = readFileSync(join(__dirname, '..', 'NarrativeMap.css'), 'utf8');
const FLAG_V = 'Grounding lost: no main claim under this verdict is grounded in evidence any more. It stays as decided; attach evidence or re-decide it.';
const FLAG_N = 'Grounding lost: there is no evidence under this claim any more. It stays as you set it; attach evidence, or make it absolute.';
const PERSON = 'M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2';   // IconUser
const RED = /f43f5e|244,\s*63,\s*94|--color-error/i;

function baseGraph(): any {
  return {
    verdict: { id: 'verdict', title: 'Mimikatz executed on this host', reason: 'r', state: 'open', authoredBy: 'eye:gemma-test' },
    narratives: [
      { id: 'n1', state: 'proven', title: 'Mimikatz executed', reason: 'Prefetch shows it.',
        authoredBy: 'eye:gemma-test', evs: ['e1'], notes: [] },
      { id: 'n2', state: 'open', title: 'Credential tool was staged', reason: 'Amcache entry expected.',
        authoredBy: 'eye:gemma-test', evs: [], notes: [] },
      { id: 'n3', state: 'needs', title: 'Suspect used a second account', reason: 'Investigator hypothesis.',
        authoredBy: 'investigator', evs: [], notes: [] },
    ],
    evidence: {
      e1: { id: 'e1', kicker: 'prefetch', data: 'MIMIKATZ.EXE run 3x', content: 'run 3x', reason: 'r',
        ref: 'query_database', query: 'SELECT 1', database: 'prefetch.db', authoredBy: 'eye:gemma-test',
        sealed: 'abcd1234abcd1234', notes: [], free: false },
    },
    globals: [{ id: 'g1', kicker: 'note', title: 'System identity', body: 'DESKTOP-01', authoredBy: 'eye:gemma-test', notes: [] }],
    links: [{ id: 'l_n1', from: 'n1', to: 'verdict' }, { id: 'l_n2', from: 'n2', to: 'verdict' },
      { id: 'l_n3', from: 'n3', to: 'verdict' }],
    audit: [], chain_intact: true, integrity: { ok: true, issues: [] }, seq: 3,
  };
}

function sig() {
  const cbs: any[] = [];
  return { connect: (cb: any) => { cbs.push(cb); }, disconnect: () => {}, emit: (...a: any[]) => cbs.forEach(cb => cb(...a)) };
}

let current: any = null;
let seq = 10;

async function mount(graph: any) {
  vi.resetModules();
  const React = await import('react');
  const RTL = await import('@testing-library/react');
  current = RTL;
  const committed: any[] = [];
  const bridge: any = {
    narrative_map_updated: sig(), narrative_map_focus: sig(), narrativeInvestigationComplete: sig(),
    getNarrativeMap: vi.fn(() => Promise.resolve(JSON.stringify(graph))),
    commitMapEdit: vi.fn(async (json: string) => {
      const evt = JSON.parse(json); committed.push(evt); seq += 1;
      const h = String(seq % 10).repeat(64);
      return JSON.stringify({ ok: true, seal_hash: h, change: { action: evt.action, kind: evt.kind, ids: [evt.id] },
        audit: { seq, ts: '2026-11-20T10:00:00Z', action: evt.action, actor: 'investigator', target: evt.id || '',
          reason: evt.reason || '', gep: { r9: 'PASS', r10: 'N-A', r11: 'N-A' }, prevHash: '', hash: h } });
    }),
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
  const settle = () => RTL.act(async () => { await new Promise(res => setTimeout(res, 30)); });
  await settle();
  return { RTL, bridge, committed, container: r.container as HTMLElement, settle };
}

const saved: [any, string, PropertyDescriptor | undefined][] = [];
function defineOn(obj: any, prop: string, desc: PropertyDescriptor) {
  saved.push([obj, prop, Object.getOwnPropertyDescriptor(obj, prop)]);
  Object.defineProperty(obj, prop, { configurable: true, ...desc });
}
const isCanvas = (el: any) => !!el && !!el.classList && el.classList.contains('nm-canvas');

beforeEach(() => {
  vi.spyOn(window, 'alert').mockImplementation(() => {});
  vi.spyOn(window, 'confirm').mockImplementation(() => false);
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const proto = HTMLElement.prototype as any;
  for (const [p, v] of [['clientWidth', W], ['clientHeight', H], ['offsetWidth', W], ['offsetHeight', H]] as const) {
    const orig = Object.getOwnPropertyDescriptor(proto, p);
    defineOn(proto, p, { get() { return isCanvas(this) ? v : (orig?.get ? orig.get.call(this) : 0); } });
  }
  const gb = Element.prototype.getBoundingClientRect;
  defineOn(Element.prototype, 'getBoundingClientRect', { writable: true, value: function (this: Element) {
    if (isCanvas(this)) return { x: 0, y: 0, left: 0, top: 0, width: W, height: H, right: W, bottom: H, toJSON() {} } as any;
    return gb.call(this);
  } });
  defineOn(window, 'innerWidth', { writable: true, value: W });
  defineOn(window, 'innerHeight', { writable: true, value: H + 160 });
  if (!(window as any).ResizeObserver) {
    defineOn(window, 'ResizeObserver', { writable: true, value: class {
      cb: any; constructor(cb: any) { this.cb = cb; }
      observe(el: Element) { setTimeout(() => this.cb([{ target: el, contentRect: { width: W, height: H } }], this), 0); }
      unobserve() {} disconnect() {}
    } });
  }
});
afterEach(() => {
  if (current) current.cleanup();
  while (saved.length) {
    const [obj, prop, desc] = saved.pop()!;
    if (desc) Object.defineProperty(obj, prop, desc); else delete obj[prop];
  }
  vi.restoreAllMocks();
});

const card = (c: HTMLElement, id: string) => c.querySelector<HTMLElement>(`[data-narr="${id}"]`)!;
const buttonNamed = (re: RegExp) => Array.from(document.body.querySelectorAll('button'))
  .find(b => re.test((b.textContent || '').trim())) as HTMLButtonElement | undefined;

async function tap(m: any, el: HTMLElement) {
  m.RTL.fireEvent.pointerDown(el, { button: 0, clientX: 5, clientY: 5, pointerId: 1 });
  await m.RTL.act(async () => { window.dispatchEvent(new PointerEvent('pointerup', { clientX: 5, clientY: 5, pointerId: 1 })); });
  await m.settle();
}

// =========================================================================
// M1 - groundingLost
// =========================================================================
function flaggedGraph() {
  const g = baseGraph();
  g.verdict = { ...g.verdict, state: 'proven', groundingLost: FLAG_V };
  g.narratives[1] = { ...g.narratives[1], state: 'proven', stateBy: 'investigator', groundingLost: FLAG_N };
  return g;
}

// The element that shows the flag: the deepest one whose text or title speaks of grounding.
function marker(root: HTMLElement): HTMLElement | null {
  const all = [root, ...Array.from(root.querySelectorAll<HTMLElement>('*'))];
  const hits = all.filter(el => /grounding/i.test(el.getAttribute('title') || '')
    || (el.children.length === 0 && /grounding/i.test(el.textContent || '')));
  return hits.length ? hits[hits.length - 1] : null;
}

function cssFor(cls: string) {
  const out: string[] = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let mm: RegExpExecArray | null;
  while ((mm = re.exec(CSS))) {
    if (mm[1].split(',').some(s => new RegExp(`\\.${cls}(?![\\w-])`).test(s))) out.push(mm[2]);
  }
  return out.join(';');
}

// The marker (or up to two elements around it) styled with the warning token, inline or by class.
function tone(el: HTMLElement) {
  let cur: HTMLElement | null = el;
  for (let i = 0; cur && i < 3; i++, cur = cur.parentElement) {
    const styles = [cur.getAttribute('style') || '', ...Array.from(cur.classList).map(cssFor)].join(';');
    if (RED.test(styles)) return 'red';
    if (/--color-warning|#f59e0b/i.test(styles)) return 'amber';
  }
  return 'none';
}

// The side panel: what lies outside the board.
function sideText(m: any) {
  const board = m.container.querySelector('[data-verdict]')!.parentElement!.parentElement!;
  const aside = Array.from(m.container.querySelectorAll<HTMLElement>('aside')).filter(el => !board.contains(el));
  return aside.map(el => el.textContent || '').join(' ');
}

describe('M1 - groundingLost is shown in words, amber, on the card and in the Inspector', () => {
  it('M1: the verdict', { timeout: 30000 }, async () => {
    const m = await mount(flaggedGraph());
    const v = m.container.querySelector<HTMLElement>('[data-verdict]')!;
    const mk = marker(v);
    expect(mk, 'the verdict box does not show the lost grounding').toBeTruthy();
    expect(tone(mk!), 'the marker is not the warning token (or it is red)').toBe('amber');
    await tap(m, v);
    expect(sideText(m), 'the Inspector does not show the flag in words').toContain(FLAG_V);
  });

  it('M1: a claim the investigator proved', { timeout: 30000 }, async () => {
    const m = await mount(flaggedGraph());
    const c = card(m.container, 'n2');
    const mk = marker(c);
    expect(mk, 'the card does not show the lost grounding').toBeTruthy();
    expect(tone(mk!)).toBe('amber');
    await tap(m, c);
    expect(sideText(m)).toContain(FLAG_N);
  });
});

// =========================================================================
// M1 - who wrote each audit row
// =========================================================================
function auditGraph() {
  const g = baseGraph();
  const row = (s: number, actor: string, action: string) => ({ seq: s, ts: '2026-11-20T10:00:00Z', action, actor,
    target: `tgt${s}`, reason: `why${s}`, gep: { r9: 'PASS', r10: 'N-A', r11: 'N-A' },
    prevHash: s > 1 ? String(s - 1).repeat(64) : '', hash: String(s).repeat(64) });
  g.audit = [row(4, 'system', 'CREATE'), row(3, 'rule', 'MARK_NEGATIVE'), row(2, 'eye', 'EDIT'), row(1, 'investigator', 'MOVE')];
  return g;
}

async function auditRows(m: any) {
  const tab = buttonNamed(/^audit$/i);
  expect(tab, 'no Audit tab').toBeTruthy();
  m.RTL.fireEvent.click(tab!);
  await m.settle();
  const rows: Record<number, HTMLElement> = {};
  for (const s of [1, 2, 3, 4]) {
    const leaf = Array.from(m.container.querySelectorAll<HTMLElement>('*'))
      .find(el => el.children.length === 0 && new RegExp(`^#${s}\\b`).test((el.textContent || '').trim()));
    let r: HTMLElement | null = leaf || null;
    while (r && !(r.textContent || '').includes(`why${s}`)) r = r.parentElement;
    if (r) rows[s] = r;
  }
  return rows;
}

const labelOf = (row: HTMLElement | undefined, s: number) =>
  (row?.textContent || '').replace(new RegExp(`#${s}\\b`), '').replace(/tgt\d+|why\d+|MARK_NEGATIVE|CREATE|EDIT|MOVE|R9|R10|R11/g, '');

describe('M1 - who wrote each audit row', () => {
  it('M1: a "rule" row is the evidence rule, never the investigator', { timeout: 30000 }, async () => {
    const m = await mount(auditGraph());
    const rows = await auditRows(m);
    expect(rows[3], 'the rule row is not shown').toBeTruthy();
    const label = labelOf(rows[3], 3);
    expect(label).toMatch(/rule/i);
    expect(label, 'the rule row is labelled as the investigator').not.toMatch(/investigator|\bINV\b/i);
    const paths = Array.from(rows[3].querySelectorAll('path')).map(p => p.getAttribute('d'));
    expect(paths, 'the rule row carries the person icon').not.toContain(PERSON);
  });

  it('M1: every actor the backend writes has its own label', { timeout: 30000 }, async () => {
    const m = await mount(auditGraph());
    const rows = await auditRows(m);
    expect(labelOf(rows[1], 1)).toMatch(/investigator/i);
    expect(labelOf(rows[2], 2)).toMatch(/\beye\b/i);
    expect(labelOf(rows[3], 3)).toMatch(/\brule\b/i);
    expect(labelOf(rows[4], 4)).toMatch(/system/i);
    expect(labelOf(rows[3], 3)).not.toMatch(/investigator|\beye\b|system/i);
    expect(labelOf(rows[4], 4)).not.toMatch(/investigator|\brule\b/i);
    expect(labelOf(rows[2], 2)).not.toMatch(/investigator|\brule\b|system/i);
  });
});

// =========================================================================
// L8 - one full stop
// =========================================================================
describe('L8 - one full stop', () => {
  it('L8: a refusal ending in a full stop is not given a second one', { timeout: 30000 }, async () => {
    const m = await mount(baseGraph());
    m.bridge.commitMapEdit.mockImplementation(async () => JSON.stringify({ ok: false, rule: 'r10', error:
      'Not proven: this Eye narrative has no evidence under it. Attach evidence to it, or make it absolute if you know it from outside the evidence.' }));
    await tap(m, card(m.container, 'n3'));
    const title = m.RTL.screen.getByDisplayValue('Suspect used a second account');
    m.RTL.fireEvent.change(title, { target: { value: 'Suspect used a second local account' } });
    m.RTL.fireEvent.click(buttonNamed(/^save/i)!);
    await m.settle();
    const text = m.container.textContent || '';
    expect(text).toMatch(/outside the evidence/);
    expect(text, 'the notice ends a sentence twice').not.toMatch(/\.\./);
  });
});
