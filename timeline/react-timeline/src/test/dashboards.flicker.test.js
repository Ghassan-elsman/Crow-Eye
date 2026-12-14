/**
 * D152-FLICKER for the six other chart dashboards (react-viz has its own,
 * fuller test). They have no test runner, so the Timeline's runs this:
 *
 * - each dashboard's own bridge.js turns __asyncError into an error in plain
 *   words, not null (a null left a loading screen up for good);
 * - each fails a call Crow-Eye no longer runs, and a handshake that never
 *   completes, instead of waiting for ever;
 * - the loading files are the same in every dashboard, and no dashboard
 *   stylesheet blurs behind its overlay (backdrop-filter re-composites every
 *   frame and flickers on some GPUs).
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const viz = resolve(here, '..', '..', '..', '..', 'visualizations');
const OTHERS = ['aiagents', 'browser', 'lnkjl', 'mftusn', 'prefetch', 'shellitems'];
const ALL = [...OTHERS, 'viz'];
const read = (app, file) => readFileSync(resolve(viz, `react-${app}`, 'src', file), 'utf8').replace(/\r\n/g, '\n');

function channel({ running = () => true, handshake = true } = {}) {
  const listeners = [];
  const sent = [];
  const bridge = {
    callAsync: (method, id, args) => sent.push({ method, id, args }),
    asyncResult: { connect: (fn) => listeners.push(fn) },
    asyncRunning: (id, cb) => cb(running(id)),
    answer: (id, payload) => listeners.forEach((fn) => fn(id, payload)),
    sent,
  };
  window.qt = { webChannelTransport: {} };
  window.QWebChannel = function QWebChannel(transport, ready) {
    if (handshake) ready({ objects: { bridge } });
  };
  return bridge;
}

// A fresh copy of each bridge.js per test: the handshake is module state.
const BRIDGES = import.meta.glob('../../../../visualizations/react-*/src/bridge.js');
async function load(app) {
  vi.resetModules();
  const key = Object.keys(BRIDGES).find((k) => k.includes(`/react-${app}/`));
  return BRIDGES[key]();
}

async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

describe.each(OTHERS)('react-%s', (app) => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.spyOn(console, 'warn').mockImplementation(() => {});
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete window.qt;
    delete window.QWebChannel;
  });

  it('__asyncError is an error with Retry wording, not null', async () => {
    const b = channel();
    const mod = await load(app);
    const out = mod.call('getSomething', '{}').catch((e) => e);
    await flush();
    b.answer(b.sent[0].id, JSON.stringify({ __asyncError: 'boom' }));
    const err = await out;
    expect(err).toBeInstanceOf(mod.BridgeError);
    expect(err.message).toBe("This view didn't load.");
  });

  it('a call Crow-Eye no longer runs fails at the first check', async () => {
    channel({ running: () => false });
    const mod = await load(app);
    const out = mod.call('getSomething', '{}').catch((e) => e);
    await vi.advanceTimersByTimeAsync(mod.CALL_CHECK_MS);
    expect((await out).message).toBe(mod.NOT_ANSWERING);
  });

  it('a handshake that never completes fails after 15 s', async () => {
    channel({ handshake: false });
    const mod = await load(app);
    const out = mod.call('getSomething', '{}').catch((e) => e);
    await vi.advanceTimersByTimeAsync(mod.HANDSHAKE_MS);
    expect(mod.HANDSHAKE_MS).toBe(15000);
    expect((await out).message).toBe(mod.NO_CHANNEL);
  });
});

describe('shared loading files', () => {
  it.each(['loadingGate.js', 'loading.js', 'LoadingOverlay.jsx'])('%s is the same in every dashboard', (file) => {
    const first = read('viz', file);
    for (const app of OTHERS) expect(read(app, file), `react-${app}/src/${file}`).toBe(first);
  });

  it.each(ALL)('react-%s: no backdrop-filter, overlay always mounted, error not red', (app) => {
    const css = read(app, 'styles.css');
    expect(css.replace(/\/\*[\s\S]*?\*\//g, '')).not.toMatch(/backdrop-filter\s*:/);
    const error = css.slice(css.indexOf('.loading-overlay--error'));
    expect(error.slice(0, error.indexOf('}'))).not.toMatch(/--red|#ef4444|#f87171|crimson/i);
    const appJsx = read(app, 'App.jsx');
    expect(appJsx).toMatch(/<LoadingOverlay show=\{overlay\}/);
    expect(appJsx).not.toMatch(/\{\s*\w*[lL]oading\s*&&\s*<LoadingOverlay/);
    expect(appJsx).toMatch(/usePending\(\)/);
  });

  it.each(ALL)('react-%s: Retry runs again what failed', (app) => {
    const appJsx = read(app, 'App.jsx');
    expect(appJsx).toMatch(/useLoadError\(hold\)/);
    // Retry is no longer a bare reload of the main data
    expect(appJsx).not.toMatch(/setReloadKey/);
    // every side panel's effect (opened record, program, domain...) reloads on
    // Retry: its catch records sideRetry and the effect depends on sideTry
    const side = (appJsx.match(/, sideRetry\)/g) || []).length;
    const deps = (appJsx.match(/, sideTry\]\)/g) || []).length;
    expect(side).toBeGreaterThan(0);
    expect(deps).toBe(side);
  });

  it('react-mftusn: a failed page of events or hour is the call Retry repeats', () => {
    const appJsx = read('mftusn', 'App.jsx');
    expect(appJsx).toMatch(/'that query failed', \(\) => goPage\(page\)\)/);
    expect(appJsx).toMatch(/'that query failed', \(\) => loadHour\(hour, page\)\)/);
  });
});
