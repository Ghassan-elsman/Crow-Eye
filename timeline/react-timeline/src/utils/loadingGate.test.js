/**
 * D152-FLICKER: the loading screens must not blink.
 *
 * The gate (loadingGate.js): no screen for an answer under SHOW_DELAY_MS;
 * once shown, at least MIN_VISIBLE_MS; off only after busy has been false for
 * SETTLE_MS. The pending count: one count for every request, and a request
 * that was superseded cannot hold the screen up.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  createLoadingGate, createPending, SHOW_DELAY_MS, MIN_VISIBLE_MS, SETTLE_MS,
} from './loadingGate';

function gate(opts) {
  const seen = [];
  const g = createLoadingGate((v) => seen.push(v), opts);
  return { g, seen };
}

describe('createLoadingGate', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('uses the agreed timings', () => {
    expect(SHOW_DELAY_MS).toBe(250);
    expect(MIN_VISIBLE_MS).toBe(400);
    expect(SETTLE_MS).toBeGreaterThan(0);
    expect(SETTLE_MS).toBeLessThanOrEqual(50);
  });

  it('never shows for an answer under 250 ms (a cache hit)', () => {
    const { g, seen } = gate();
    g.update(true);
    vi.advanceTimersByTime(249);
    g.update(false);
    vi.advanceTimersByTime(5000);
    expect(seen).toEqual([]);
    expect(g.visible).toBe(false);
  });

  it('shows after 250 ms of continuous busy', () => {
    const { g, seen } = gate();
    g.update(true);
    vi.advanceTimersByTime(249);
    expect(g.visible).toBe(false);
    vi.advanceTimersByTime(1);
    expect(g.visible).toBe(true);
    expect(seen).toEqual([true]);
  });

  it('once shown, stays at least 400 ms even if the work ends at once', () => {
    const { g, seen } = gate();
    g.update(true);
    vi.advanceTimersByTime(250);           // shown
    vi.advanceTimersByTime(10);
    g.update(false);                       // done 10 ms after it appeared
    vi.advanceTimersByTime(389);
    expect(g.visible).toBe(true);          // 399 ms on screen
    vi.advanceTimersByTime(1);
    expect(g.visible).toBe(false);         // 400 ms
    expect(seen).toEqual([true, false]);
  });

  it('goes only after busy has stayed false for a frame', () => {
    const { g } = gate();
    g.update(true);
    vi.advanceTimersByTime(1000);          // well past the minimum
    g.update(false);
    vi.advanceTimersByTime(SETTLE_MS - 1);
    expect(g.visible).toBe(true);
    vi.advanceTimersByTime(1);
    expect(g.visible).toBe(false);
  });

  it('a hand-over from one request to the next keeps it up (no off-on)', () => {
    const { g, seen } = gate();
    g.update(true);
    vi.advanceTimersByTime(600);           // shown, past its minimum
    g.update(false);                       // the strip answered...
    vi.advanceTimersByTime(SETTLE_MS - 5);
    g.update(true);                        // ...and the day started
    vi.advanceTimersByTime(2000);
    g.update(false);
    vi.advanceTimersByTime(1000);
    expect(seen).toEqual([true, false]);   // one show, one hide
  });

  it('a busy flicker shorter than the delay never shows, however often', () => {
    const { g, seen } = gate();
    for (let i = 0; i < 20; i++) {
      g.update(true);
      vi.advanceTimersByTime(100);
      g.update(false);
      vi.advanceTimersByTime(100);
    }
    expect(seen).toEqual([]);
  });

  it('can start shown (a first load), and still keeps its minimum', () => {
    const { g, seen } = gate({ initiallyVisible: true });
    expect(g.visible).toBe(true);
    g.update(true);
    vi.advanceTimersByTime(50);
    g.update(false);
    vi.advanceTimersByTime(349);
    expect(g.visible).toBe(true);
    vi.advanceTimersByTime(1);
    expect(g.visible).toBe(false);
    expect(seen).toEqual([false]);
  });

  it('a first update(false) takes down a screen that started shown', () => {
    const { g } = gate({ initiallyVisible: true });
    g.update(false);
    vi.advanceTimersByTime(MIN_VISIBLE_MS);
    expect(g.visible).toBe(false);
  });

  it('dispose stops its timers and lets a later update arm again', () => {
    const { g, seen } = gate();
    g.update(true);
    g.dispose();
    vi.advanceTimersByTime(1000);
    expect(seen).toEqual([]);
    g.update(true);                        // StrictMode runs the effect again
    vi.advanceTimersByTime(250);
    expect(seen).toEqual([true]);
  });
});

describe('createPending', () => {
  it('counts what is in flight and calls back on each change', () => {
    const counts = [];
    const p = createPending((n) => counts.push(n));
    const endA = p.begin('a');
    const endB = p.begin('b');
    expect(p.count).toBe(2);
    endA();
    endA();                                // twice is harmless
    expect(p.count).toBe(1);
    endB();
    expect(p.count).toBe(0);
    expect(counts).toEqual([1, 2, 1, 0]);
  });

  it('a superseded request cannot hold the screen up', () => {
    const p = createPending();
    const endOld = p.begin('day');         // never settles (latest() drops it)
    const endNew = p.begin('day');         // another day clicked
    expect(p.count).toBe(1);
    endNew();
    expect(p.count).toBe(0);
    endOld();                              // even if it did settle later
    expect(p.count).toBe(0);
  });

  it('a placeholder replaced by the real request ends with it', () => {
    const p = createPending();
    p.begin('day');                        // the default day's placeholder
    const endDay = p.begin('day');         // the day's own fetch
    endDay();
    expect(p.count).toBe(0);
  });

  it('requests without a key are counted separately', () => {
    const p = createPending();
    const a = p.begin();
    const b = p.begin();
    expect(p.count).toBe(2);
    a(); b();
    expect(p.count).toBe(0);
  });
});

describe('one gate, eight copies', () => {
  // The dashboards share no package with the Timeline, so the file is copied;
  // a drifted copy would bring a blink back in one window only.
  const here = dirname(fileURLToPath(import.meta.url));
  const root = resolve(here, '..', '..', '..', '..');
  const mine = readFileSync(resolve(here, 'loadingGate.js'), 'utf8');
  const dashboards = ['aiagents', 'browser', 'lnkjl', 'mftusn', 'prefetch', 'shellitems', 'viz'];

  it.each(dashboards)('react-%s/src/loadingGate.js is the same file', (name) => {
    const theirs = readFileSync(
      resolve(root, 'visualizations', `react-${name}`, 'src', 'loadingGate.js'), 'utf8');
    expect(theirs.replace(/\r\n/g, '\n')).toBe(mine.replace(/\r\n/g, '\n'));
  });
});
