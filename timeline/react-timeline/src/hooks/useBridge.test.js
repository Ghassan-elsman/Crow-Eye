/**
 * D152-FLICKER: a call that fails or never answers ends in an error and
 * Retry, never in a loading screen for good - and a slow call that Crow-Eye
 * is still running is waited for, however long it takes.
 */
import {
  _callAsyncForTest, BridgeError, NOT_LOADED, NOT_ANSWERING,
  CALL_CHECK_MS, PROBE_MS, PROBE_MISSES, CALL_CEILING_MS,
} from './useBridge';

/** A bridge as QWebChannel shows AsyncBridge to the page. */
function fakeBridge({ running = () => true, probe = true } = {}) {
  const listeners = [];
  const sent = [];
  const bridge = {
    callAsync: (method, id, args) => sent.push({ method, id, args }),
    asyncResult: { connect: (fn) => listeners.push(fn) },
    answer: (id, payload) => listeners.forEach((fn) => fn(id, payload)),
    sent,
  };
  if (probe) bridge.asyncRunning = (id, cb) => { const r = running(id); if (r !== undefined) cb(r); };
  return bridge;
}

async function settled(p) {
  let state = 'pending';
  let value;
  p.then((v) => { state = 'resolved'; value = v; }, (e) => { state = 'rejected'; value = e; });
  for (let i = 0; i < 5; i++) await Promise.resolve();
  return { state, value };
}

describe('useBridge async calls', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('timings are generous', () => {
    expect(CALL_CHECK_MS).toBe(60000);
    expect(PROBE_MS).toBeGreaterThanOrEqual(15000);
    expect(CALL_CEILING_MS).toBeGreaterThanOrEqual(5 * 60000);
  });

  it('an answer resolves the call', async () => {
    const b = fakeBridge();
    const p = _callAsyncForTest(b, 'getThing', ['x']);
    b.answer(b.sent[0].id, JSON.stringify({ ok: 1 }));
    await expect(p).resolves.toEqual({ ok: 1 });
  });

  it('__asyncError is a failed call in plain words, not null', async () => {
    const b = fakeBridge();
    const p = _callAsyncForTest(b, 'getThing', []);
    b.answer(b.sent[0].id, JSON.stringify({ __asyncError: 'KeyError: day' }));
    const err = await p.catch((e) => e);
    expect(err).toBeInstanceOf(BridgeError);
    expect(err.message).toBe(NOT_LOADED);
    expect(err.message).not.toMatch(/KeyError/);   // the reason goes to the log
    expect(err.detail).toBe('KeyError: day');
  });

  it('a slow call Crow-Eye is still running is waited for, past minutes', async () => {
    const b = fakeBridge({ running: () => true });
    const p = _callAsyncForTest(b, 'getDay', []);
    for (let i = 0; i < 5; i++) {
      await vi.advanceTimersByTimeAsync(CALL_CHECK_MS);
    }
    expect((await settled(p)).state).toBe('pending');     // 5 minutes in
    b.answer(b.sent[0].id, JSON.stringify([1, 2]));
    await expect(p).resolves.toEqual([1, 2]);
  });

  it('a call Crow-Eye no longer has fails at the first check', async () => {
    const b = fakeBridge({ running: () => false });
    const p = _callAsyncForTest(b, 'getDay', []);
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS - 1);
    expect((await settled(p)).state).toBe('pending');
    await vi.advanceTimersByTimeAsync(1);
    const err = await p.catch((e) => e);
    expect(err).toBeInstanceOf(BridgeError);
    expect(err.message).toBe(NOT_ANSWERING);
  });

  it('an unanswered check is not a "no": the call keeps waiting and its late answer lands', async () => {
    // Crow-Eye's GUI thread busy for over PROBE_MS: the check goes unanswered
    // while the call itself is still running on the pool.
    const b = fakeBridge({ running: () => undefined });    // never calls back
    const p = _callAsyncForTest(b, 'getDay', []);
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS + PROBE_MS);   // one check timed out
    expect((await settled(p)).state).toBe('pending');
    await vi.advanceTimersByTimeAsync(PROBE_MS + PROBE_MS - 1);     // second one too, almost
    expect((await settled(p)).state).toBe('pending');
    b.answer(b.sent[0].id, JSON.stringify({ day: 'late' }));
    await expect(p).resolves.toEqual({ day: 'late' });
  });

  it('a check answered after it timed out does not fail the call', async () => {
    let late = null;
    const b = fakeBridge({ running: () => undefined });
    b.asyncRunning = (id, cb) => { late = cb; };            // answers, but late
    const p = _callAsyncForTest(b, 'getDay', []);
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS + PROBE_MS);
    late(false);                                            // the stale reply to the first check
    await vi.advanceTimersByTimeAsync(1);
    expect((await settled(p)).state).toBe('pending');
    b.answer(b.sent[0].id, '[1]');
    await expect(p).resolves.toEqual([1]);
  });

  it('a "yes" resets the count of unanswered checks', async () => {
    let n = 0;
    // unanswered, unanswered, yes, unanswered, unanswered: never three in a row
    const b = fakeBridge({ running: () => ([undefined, undefined, true][n++ % 3]) });
    const p = _callAsyncForTest(b, 'getDay', []);
    await vi.advanceTimersByTimeAsync(10 * CALL_CHECK_MS);
    expect((await settled(p)).state).toBe('pending');
    b.answer(b.sent[0].id, '{}');
    await expect(p).resolves.toEqual({});
  });

  it('fails only after PROBE_MISSES unanswered checks in a row (about 3 minutes)', async () => {
    expect(PROBE_MISSES).toBe(3);
    const b = fakeBridge({ running: () => undefined });
    const p = _callAsyncForTest(b, 'getDay', []);
    const out = p.catch((e) => e);
    // checks at 60 s, 120 s, 180 s; each unanswered after 30 s
    const failsAt = CALL_CHECK_MS + PROBE_MISSES * PROBE_MS + (PROBE_MISSES - 1) * PROBE_MS;
    await vi.advanceTimersByTimeAsync(failsAt - 1);
    expect((await settled(p)).state).toBe('pending');
    await vi.advanceTimersByTimeAsync(1);
    expect((await out).message).toBe(NOT_ANSWERING);
    expect(failsAt).toBeLessThanOrEqual(4 * 60000);
  });

  it('an older bridge without asyncRunning gets the long ceiling', async () => {
    const b = fakeBridge({ probe: false });
    const p = _callAsyncForTest(b, 'getDay', []);
    await vi.advanceTimersByTimeAsync(CALL_CEILING_MS - CALL_CHECK_MS);
    expect((await settled(p)).state).toBe('pending');
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS);
    await expect(p).rejects.toThrow(NOT_ANSWERING);
  });

  it('a late answer after the call failed is dropped quietly', async () => {
    const b = fakeBridge({ running: () => false });
    const p = _callAsyncForTest(b, 'getDay', []);
    const failed = p.catch((e) => e);
    await vi.advanceTimersByTimeAsync(CALL_CHECK_MS);
    expect((await failed).message).toBe(NOT_ANSWERING);
    expect(() => b.answer(b.sent[0].id, '{}')).not.toThrow();
  });
});
