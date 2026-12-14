// @vitest-environment jsdom
/**
 * Round DM, round 3 - the map window's part, locked with eye/tests/DM-LOCK3.sha256;
 * the contract is eye/tests/DM-TEST-CONTRACT-R3.md. Every test fails on dm 0f7a91a.
 *
 *   L7  the window's "proven" pre-check is the backend's grounded rule: an Eye
 *       narrative whose only support is an investigator claim with no evidence is
 *       not sent as proven; the window says why in words
 *   UX  on load, and on "Fit to view", the whole map is scaled and centred to fit
 *       the window (a 1200 x 800 canvas here)
 *
 * Same fake QWebChannel bridge as the earlier DM window tests (the real bridge.ts
 * runs; React, Testing Library and the page are imported fresh per test).
 * Run from eye/ui/react:  node node_modules/vitest/vitest.mjs run src/test/NarrativeMap.dm3.test.ts
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const W = 1200, H = 800, CARD_W = 300, MIN_CARD_H = 100, SLACK = 8;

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
    // A backend that accepts everything: what the window sends is what is tested.
    commitMapEdit: vi.fn(async (json: string) => {
      const evt = JSON.parse(json); committed.push(evt); seq += 1;
      const h = String(seq % 10).repeat(64);
      return JSON.stringify({ ok: true, seal_hash: h, change: { action: evt.action, kind: evt.kind, ids: [evt.id] },
        audit: { seq, ts: '2026-11-19T10:00:00Z', action: evt.action, actor: 'investigator', target: evt.id || '',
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

// A 1200 x 800 canvas: jsdom does no layout, so the canvas reports its size here.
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

// =========================================================================
describe('L7 - one "proven" rule in the window and the backend', () => {
  for (const childState of ['proven', 'absolute']) {
    it(`L7: an Eye claim supported only by an investigator ${childState} claim with no evidence is not sent as proven`,
      { timeout: 30000 }, async () => {
        const g = baseGraph();
        g.narratives.push({ id: 'n5', state: childState, title: 'Investigator says so', reason: 'r',
          authoredBy: 'investigator', evs: [], notes: [] });
        g.links.push({ id: 'l_n5', from: 'n5', to: 'n2' });
        const m = await mount(g);
        m.RTL.fireEvent.contextMenu(card(m.container, 'n2'), { clientX: 50, clientY: 50 });
        const b = buttonNamed(/mark proven/i);
        expect(b, 'no "Mark proven" in the menu').toBeTruthy();
        m.RTL.fireEvent.click(b!);
        await m.settle();
        const sent = m.committed.filter(e => e.id === 'n2' && (e.state === 'proven' || e.action === 'STATE_CHANGE'));
        expect(sent, 'the window sent what the backend refuses').toEqual([]);
        expect(m.container.textContent).toMatch(/evidence/i);
        expect(card(m.container, 'n2').textContent).toMatch(/open/i);
      });
  }
});

// =========================================================================
function worldTransform(c: HTMLElement) {
  const world = c.querySelector<HTMLElement>('[data-verdict]')!.parentElement!;
  const t = world.style.transform || '';
  const mm = /translate\(\s*(-?[\d.]+)px\s*,\s*(-?[\d.]+)px\s*\)\s*scale\(\s*([\d.]+)\s*\)/.exec(t);
  expect(mm, `the board's transform is not translate(x, y) scale(z): ${t}`).toBeTruthy();
  return { x: +mm![1], y: +mm![2], z: +mm![3] };
}

function outside(c: HTMLElement) {
  const { x, y, z } = worldTransform(c);
  const bad: string[] = [];
  c.querySelectorAll<HTMLElement>('[data-narr],[data-verdict],[data-global]').forEach(el => {
    const left = parseFloat(el.style.left || 'NaN'), top = parseFloat(el.style.top || 'NaN');
    if (Number.isNaN(left) || Number.isNaN(top)) return;
    const sx = x + left * z, sy = y + top * z;
    const id = el.getAttribute('data-narr') || el.getAttribute('data-global') || 'verdict';
    if (sx < -SLACK || sx + CARD_W * z > W + SLACK || sy < -SLACK || sy + MIN_CARD_H * z > H + SLACK) {
      bad.push(`${id} at (${Math.round(sx)}, ${Math.round(sy)}) z=${z.toFixed(2)}`);
    }
  });
  return bad;
}

describe('UX - the whole map fits the window', () => {
  it('UX: on load every card is inside a 1200 x 800 window', { timeout: 30000 }, async () => {
    const m = await mount(baseGraph());
    await m.settle();
    expect(outside(m.container), 'cards open outside the window (it looks empty)').toEqual([]);
  });

  it('UX: "Fit to view" brings every card back after zooming and panning', { timeout: 30000 }, async () => {
    const m = await mount(baseGraph());
    const zoomIn = m.container.querySelector<HTMLElement>('[title="Zoom in"]')!;
    for (let i = 0; i < 5; i++) m.RTL.fireEvent.click(zoomIn);
    await m.settle();
    const fit = m.container.querySelector<HTMLElement>('[title="Fit to view"]')!;
    expect(fit, 'no "Fit to view"').toBeTruthy();
    m.RTL.fireEvent.click(fit);
    await m.settle();
    expect(outside(m.container), '"Fit to view" leaves cards outside the window').toEqual([]);
  });
});
