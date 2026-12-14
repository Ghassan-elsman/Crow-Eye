// @vitest-environment jsdom
/**
 * Round DM, round 11 - the window's half of "no commit or lock wait on the GUI
 * thread", locked with eye/tests/DM-LOCK11.sha256; the contract is
 * eye/tests/DM-TEST-CONTRACT-R11.md. Fails on dm 7461057.
 *
 * The window reads the map and commits through the bridge's callAsync (a worker
 * thread), never the synchronous getNarrativeMap / commitMapEdit slots, and shows
 * "saving…" until asyncResult brings the backend's answer (done, or refused in words).
 *
 * Run from eye/ui/react:  node node_modules/vitest/vitest.mjs run src/test/NarrativeMap.dm11.test.ts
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


describe('1 - reads and commits off the GUI thread', () => {
  it('1: the map is read and a commit is sent through callAsync, with "saving…" until the answer',
    { timeout: 30000 }, async () => {
      const m = await mount(baseGraph());
      expect(m.calls.some(c => c.method === 'getNarrativeMap'), 'the map was read through the synchronous slot').toBe(true);
      expect(m.bridge.getNarrativeMap).not.toHaveBeenCalled();
      await tap(m, card(m.container, 'n3'));
      const title = m.RTL.screen.getByDisplayValue('Suspect used a second account');
      m.RTL.fireEvent.change(title, { target: { value: 'Suspect used a second local account' } });
      m.RTL.fireEvent.click(buttonNamed(/^save/i)!);
      await m.settle();
      expect(m.bridge.commitMapEdit, 'the commit went through the synchronous slot').not.toHaveBeenCalled();
      expect(m.held.length, 'no commit was sent through callAsync').toBe(1);
      expect(m.container.textContent, 'nothing says the change is being saved').toMatch(/saving/i);
      await m.answer({ ok: false, rule: 'r9', error: 'GEP R9: a reason is required.' });
      expect(m.container.textContent).not.toMatch(/saving…|saving\.\.\./i);
      expect(m.container.textContent).toMatch(/reason is required/i);
      expect(card(m.container, 'n3').textContent).toContain('Suspect used a second account');
    });
});
