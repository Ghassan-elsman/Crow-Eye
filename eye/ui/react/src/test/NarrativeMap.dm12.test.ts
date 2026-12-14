// @vitest-environment jsdom
/**
 * Round DM, round 12 - the window's LOWs, locked with eye/tests/DM-LOCK12.sha256; the
 * contract is eye/tests/DM-TEST-CONTRACT-R12.md. Every test fails on dm e22c8b3.
 *
 *   timeout   a commit answer that never comes turns "Saving..." into a refusal in
 *             words within 30 s, and the board goes back to the last backend graph
 *   amber     the "not yet verified" banner uses the warning colour, not red
 *   contrast  the "Saving..." pill's text meets 4.5:1 against what it sits on
 *
 * Same callAsync-capable fake bridge as NarrativeMap.dm11.test.ts.
 * Run from eye/ui/react:  node node_modules/vitest/vitest.mjs run src/test/NarrativeMap.dm12.test.ts
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const W = 1200, H = 800;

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
  const calls: { method: string; id: string; args: any[] }[] = [];
  const held: { id: string; args: any[] }[] = [];
  const asyncResult = sig();
  const bridge: any = {
    narrative_map_updated: sig(), narrative_map_focus: sig(), narrativeInvestigationComplete: sig(),
    asyncResult,
    // The synchronous slots stay for old callers; the window must not use them.
    getNarrativeMap: vi.fn(() => Promise.resolve(JSON.stringify(graph))),
    commitMapEdit: vi.fn(async () => JSON.stringify({ ok: false, error: 'synchronous slot used' })),
    callAsync: vi.fn((method: string, id: string, argsJson: string) => {
      const args = JSON.parse(argsJson || '[]');
      calls.push({ method, id, args });
      if (method === 'getNarrativeMap') setTimeout(() => asyncResult.emit(id, JSON.stringify(graph)), 0);
      else if (method === 'commitMapEdit') held.push({ id, args });   // answered later by the test
      else setTimeout(() => asyncResult.emit(id, JSON.stringify({ success: true, data: { columns: [], rows: [] } })), 0);
    }),
    investigateNarrative: vi.fn(),
    query_database: vi.fn(() => JSON.stringify({ success: true, data: { columns: [], rows: [] } })),
  };
  const answer = (res: any) => RTL.act(async () => {
    const h = held.shift(); if (!h) throw new Error('no commit is waiting');
    asyncResult.emit(h.id, JSON.stringify(res));
    await new Promise(r => setTimeout(r, 30));
  });
  const w: any = window;
  delete w.bridge;
  w.qt = { webChannelTransport: {} };
  w.QWebChannel = function (_t: any, cb: any) { setTimeout(() => cb({ objects: { bridge } }), 0); };
  window.history.replaceState({}, '', '/?view=map');
  const { default: NarrativeMap } = await import('../NarrativeMap');
  const r = RTL.render(React.createElement(NarrativeMap));
  await RTL.screen.findAllByText('Mimikatz executed', {}, { timeout: 5000 });
  const settle = () => RTL.act(async () => { await new Promise(res => setTimeout(res, 30)); });
  await settle();
  return { RTL, bridge, calls, held, answer, container: r.container as HTMLElement, settle };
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


import { readFileSync } from 'fs';
import { join } from 'path';

const CSS = readFileSync(join(__dirname, '..', 'NarrativeMap.css'), 'utf8');
const INDEX_CSS = readFileSync(join(__dirname, '..', 'index.css'), 'utf8');
const RED = /f43f5e|244,\s*63,\s*94|--color-error|#ef4444/i;

describe('timeout - a lost answer', () => {
  it('timeout: "Saving..." becomes a refusal in words and the board goes back', { timeout: 45000 }, async () => {
    const m = await mount(baseGraph());
    await tap(m, card(m.container, 'n3'));
    const title = m.RTL.screen.getByDisplayValue('Suspect used a second account');
    m.RTL.fireEvent.change(title, { target: { value: 'Suspect used a second local account' } });
    m.RTL.fireEvent.click(buttonNamed(/^save/i)!);
    await m.settle();
    expect(m.held.length, 'the commit was not sent through callAsync').toBe(1);
    expect(m.container.textContent).toMatch(/saving/i);
    // The answer never comes.
    await m.RTL.waitFor(() => expect(m.container.textContent).not.toMatch(/saving…|saving\.\.\./i), { timeout: 32000 });
    expect(m.container.textContent).toMatch(/not saved|no answer|timed out|did not answer|lost/i);
    expect(card(m.container, 'n3').textContent).toContain('Suspect used a second account');
  });
});

function cssRules(css: string) {
  const out: [string, string][] = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let mm: RegExpExecArray | null;
  while ((mm = re.exec(css))) out.push([mm[1].trim(), mm[2]]);
  return out;
}
const VARS: Record<string, string> = {};
for (const mm of INDEX_CSS.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) if (!(mm[1] in VARS)) VARS[mm[1]] = mm[2].trim();
const resolve = (v: string): string => { const m = /var\((--[\w-]+)\)/.exec(v); return m ? resolve(VARS[m[1]] || '') : v.trim(); };

function decl(cls: string, prop: string): string | null {
  let val: string | null = null;
  for (const [sel, body] of cssRules(CSS)) {
    if (!sel.split(',').some(s => new RegExp(`\\.${cls}(?![\\w-])`).test(s))) continue;
    const m = new RegExp(`(?:^|;)\\s*${prop}\\s*:\\s*([^;]+)`).exec(body);
    if (m) val = m[1].trim();
  }
  return val;
}

function rgb(c: string): [number, number, number, number] {
  c = c.trim();
  if (/^var\(/.test(c)) c = resolve(c);
  let m = /^#([0-9a-f]{6})$/i.exec(c);
  if (m) return [parseInt(m[1].slice(0, 2), 16), parseInt(m[1].slice(2, 4), 16), parseInt(m[1].slice(4, 6), 16), 1];
  m = /^#([0-9a-f]{3})$/i.exec(c);
  if (m) return [...m[1].split('').map(x => parseInt(x + x, 16)), 1] as any;
  m = /^rgba?\(([^)]+)\)$/i.exec(c);
  if (m) { const p = m[1].split(',').map(x => parseFloat(x)); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; }
  m = /^color-mix\(in srgb,\s*(.+?)\s+(\d+(?:\.\d+)?)%,\s*transparent\)$/i.exec(c);
  if (m) { const b = rgb(m[1]); return [b[0], b[1], b[2], parseFloat(m[2]) / 100]; }
  throw new Error(`cannot read colour ${c}`);
}
const over = (top: number[], under: number[]) => [0, 1, 2].map(i => top[i] * top[3] + under[i] * (1 - top[3]));
const lum = (c: number[]) => { const f = (v: number) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
const ratio = (a: number[], b: number[]) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

describe('contrast - the "Saving..." pill', () => {
  it('contrast: the pill text is at least 4.5:1 against its background', () => {
    const base = rgb(resolve(VARS['--color-bg-base'] || '#0d0e14'));
    const header = over(rgb(decl('nm-header', 'background') || 'rgba(19,20,28,0.85)'), base);
    const bgDecl = decl('nm-saving', 'background') || decl('nm-connecting', 'background') || 'transparent';
    const bg = bgDecl === 'transparent' ? header : over(rgb(bgDecl), header);
    const fg = rgb(decl('nm-saving', 'color') || decl('nm-connecting', 'color') || '#ffffff');
    const r = ratio(over(fg, bg), bg);
    expect(r, `"Saving..." is ${r.toFixed(2)}:1`).toBeGreaterThanOrEqual(4.5);
  });
});

describe('amber - "not yet verified" is a warning, not an alarm', () => {
  it('amber: the not-yet-verified banner uses the warning colour', { timeout: 30000 }, async () => {
    const g = baseGraph();
    g.integrity = { ok: false, issues: ['The map was read while another program held the case lock: it is not yet verified against the audit log. It is checked at the next read or change.'] };
    const m = await mount(g);
    const leaf = Array.from(m.container.querySelectorAll<HTMLElement>('*'))
      .find(el => el.children.length === 0 && /not yet verified/i.test(el.textContent || ''));
    expect(leaf, 'the banner is not shown').toBeTruthy();
    let tone = 'none';
    let cur: HTMLElement | null = leaf!;
    for (let i = 0; cur && i < 4 && tone === 'none'; i++, cur = cur.parentElement) {
      const styles = [cur.getAttribute('style') || '',
        ...Array.from(cur.classList).map(c => [decl(c, 'color') || '', decl(c, 'background') || '', decl(c, 'border-color') || ''].join(';'))].join(';');
      if (RED.test(styles)) tone = 'red';
      else if (/--color-warning|#f59e0b/i.test(styles)) tone = 'amber';
    }
    expect(tone, 'the not-yet-verified banner is red (red is for what is urgent)').toBe('amber');
  });
});
