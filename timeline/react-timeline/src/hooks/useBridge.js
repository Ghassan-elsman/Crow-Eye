/**
 * useBridge — Hook wrapping QWebChannel bridge calls.
 * 
 * In production (inside QWebEngineView), window.bridge is set by QWebChannel.
 * In development, it falls back to mock data.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

// FIX: Bug 12 - Bridge Connection Race Condition
// Implements singleton pattern with timeout and retry logic to prevent race conditions
// Ensures reliable bridge initialization even with slow network or multiple component mounts
// Singleton pattern: module-level promise to prevent multiple simultaneous initializations
let bridgePromise = null;

/**
 * Wait for QWebChannel bridge to be available with timeout and retry logic.
 * Implements singleton pattern to prevent race conditions.
 * 
 * @param {number} attempt - Current retry attempt (1-based)
 * @returns {Promise<object|null>} Bridge object or null if failed
 */
function waitForBridge(attempt = 1) {
  const MAX_RETRIES = 3;
  const TIMEOUT_MS = 10000; // 10 seconds
  const RETRY_DELAYS = [1000, 2000, 4000]; // Exponential backoff: 1s, 2s, 4s

  // Return existing promise if initialization already in progress (singleton pattern)
  if (bridgePromise) {
    return bridgePromise;
  }

  bridgePromise = new Promise((resolve) => {
    // Check if bridge already exists
    if (window.bridge) {
      console.log('[useBridge] Bridge already initialized');
      resolve(window.bridge);
      return;
    }

    let timeoutId = null;
    let resolved = false;

    // Timeout handler
    const handleTimeout = () => {
      if (resolved) return;
      resolved = true;
      
      console.warn(`[useBridge] Bridge initialization timeout (attempt ${attempt}/${MAX_RETRIES})`);
      
      // Retry with exponential backoff
      if (attempt < MAX_RETRIES) {
        const delay = RETRY_DELAYS[attempt - 1];
        console.log(`[useBridge] Retrying in ${delay}ms...`);
        
        // Reset singleton promise for retry
        bridgePromise = null;
        
        setTimeout(() => {
          waitForBridge(attempt + 1).then(resolve);
        }, delay);
      } else {
        console.warn('[useBridge] Max retries reached, falling back to dev mode');
        resolve(null);
      }
    };

    // Set timeout
    timeoutId = setTimeout(handleTimeout, TIMEOUT_MS);

    // Load qwebchannel.js from the Qt internal resource
    const script = document.createElement('script');
    script.src = 'qrc:///qtwebchannel/qwebchannel.js';
    
    script.onload = () => {
      if (resolved) return;
      
      try {
        if (window.QWebChannel && window.qt && window.qt.webChannelTransport) {
          new window.QWebChannel(window.qt.webChannelTransport, (channel) => {
            if (resolved) return;
            resolved = true;
            clearTimeout(timeoutId);
            
            window.bridge = channel.objects.bridge;
            console.log('[useBridge] Bridge initialized successfully');
            resolve(window.bridge);
          });
        } else {
          if (resolved) return;
          resolved = true;
          clearTimeout(timeoutId);
          
          console.warn('[useBridge] QWebChannel loaded but transport not found.');
          resolve(null);
        }
      } catch (error) {
        if (resolved) return;
        resolved = true;
        clearTimeout(timeoutId);
        
        console.error('[useBridge] Error creating QWebChannel:', error);
        resolve(null);
      }
    };
    
    script.onerror = () => {
      if (resolved) return;
      resolved = true;
      clearTimeout(timeoutId);
      
      console.warn('[useBridge] No QWebChannel script available (qrc:// failed) — using dev mode');
      resolve(null);
    };
    
    document.head.appendChild(script);
  });

  return bridgePromise;
}

// Data getters run off Crow-Eye's GUI thread when the bridge offers callAsync
// (visualizations/async_bridge.py): the answer comes back on asyncResult, so
// the window and the loading overlay keep painting during a long query.
// Anything else (dialog openers), the mock, and an older bridge stay plain
// synchronous calls. Same block in every dashboard and react-timeline.
let asyncSeq = 0
const asyncPending = new Map()
let asyncHooked = null

// Plain words for the screen; the technical reason goes to the log.
export const NOT_LOADED = "This view didn't load."
export const NOT_ANSWERING = "This view didn't load. Crow-Eye stopped answering."

export class BridgeError extends Error {
  constructor(message, detail) {
    super(message)
    this.name = 'BridgeError'
    this.detail = detail || ''
  }
}

// A call is never given up for being slow: a big case legitimately takes
// minutes (an MFT/USN search 97 s, a timeline day 70 s). After CALL_CHECK_MS
// without an answer the page asks Crow-Eye whether it is still running the
// call (AsyncBridge.asyncRunning) and keeps waiting while it is.
//
// Only an explicit "no" fails the call. A check that gets no answer within
// PROBE_MS means nothing by itself: the question is answered on Crow-Eye's
// GUI thread, which can be busy for that long while the call itself is still
// running. It is asked again after PROBE_MS, and the call fails only after
// PROBE_MISSES unanswered checks in a row (about three minutes with no answer
// at all). A bridge without asyncRunning gets CALL_CEILING_MS in all.
export const CALL_CHECK_MS = 60000
export const PROBE_MS = 30000
export const PROBE_MISSES = 3
export const CALL_CEILING_MS = 10 * 60000

// 'yes' | 'no' | 'unknown' (the check went unanswered).
function stillRunning(bridge, id, startedAt) {
  return new Promise((resolve) => {
    if (typeof bridge.asyncRunning !== 'function') {
      resolve(Date.now() - startedAt < CALL_CEILING_MS ? 'yes' : 'no')
      return
    }
    let settled = false
    const answer = (state) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(state)
    }
    const timer = setTimeout(() => answer('unknown'), PROBE_MS)
    try {
      bridge.asyncRunning(id, (alive) => answer(alive ? 'yes' : 'no'))
    } catch (e) {
      answer('unknown')
    }
  })
}

function canCallAsync(bridge, method) {
  return !!(bridge && bridge.callAsync && bridge.asyncResult && /^get/.test(method))
}

function callViaAsync(bridge, method, args) {
  if (asyncHooked !== bridge) {
    asyncHooked = bridge
    bridge.asyncResult.connect((id, payload) => {
      const done = asyncPending.get(id)
      if (done) { asyncPending.delete(id); done(payload) }
    })
  }
  const id = `${method}#${++asyncSeq}`
  const startedAt = Date.now()
  return new Promise((resolve, reject) => {
    let timer = null
    let misses = 0
    const fail = (why) => {
      asyncPending.delete(id)
      console.error(`[bridge] ${method}: ${why}`)
      reject(new BridgeError(NOT_ANSWERING, why))
    }
    const check = () => {
      timer = null
      stillRunning(bridge, id, startedAt).then((state) => {
        if (!asyncPending.has(id)) return              // answered meanwhile
        if (state === 'yes') { misses = 0; timer = setTimeout(check, CALL_CHECK_MS); return }
        if (state === 'no') { fail('no answer, and Crow-Eye is not running it'); return }
        misses += 1
        if (misses >= PROBE_MISSES) { fail('Crow-Eye did not answer for minutes'); return }
        timer = setTimeout(check, PROBE_MS)
      })
    }
    asyncPending.set(id, (payload) => { clearTimeout(timer); resolve(payload) })
    timer = setTimeout(check, CALL_CHECK_MS)
    bridge.callAsync(method, id, JSON.stringify(args))
  })
}

// A slot that raised answers {"__asyncError": ...}. It used to become null,
// and a view waiting for its first answer then waited forever. It is now a
// failed call: logged, and the view shows its error and Retry.
function parseAnswer(method, raw) {
  const out = JSON.parse(raw || 'null')
  if (out && typeof out === 'object' && out.__asyncError) {
    console.error(`[bridge] ${method}: ${out.__asyncError}`)
    throw new BridgeError(NOT_LOADED, out.__asyncError)
  }
  return out
}

// For the tests: the async path without the React hook around it.
export function _callAsyncForTest(bridge, method, args) {
  return callViaAsync(bridge, method, args).then((raw) => parseAnswer(method, raw))
}

/**
 * Hook to access the QWebChannel bridge.
 * Returns { bridge, isLoading, isDev } 
 */
export function useBridge() {
  const [bridge, setBridge] = useState(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isDev, setIsDev] = useState(false);

  useEffect(() => {
    waitForBridge().then((b) => {
      if (b) {
        setBridge(b);
      } else {
        setIsDev(true);
      }
      setIsLoading(false);
    });
  }, []);

  /**
   * Call a bridge method. Returns parsed JSON.
   * In dev mode, returns null.
   */
  const callBridge = useCallback(async (method, ...args) => {
    if (!bridge) return null;
    if (canCallAsync(bridge, method)) {
      return parseAnswer(method, await callViaAsync(bridge, method, args));
    }

    return new Promise((resolve, reject) => {
      try {
        // QWebChannel slots return via callback
        const result = bridge[method](...args);
        // PyQt slots can return synchronously or via callback
        if (typeof result === 'string') {
          resolve(JSON.parse(result));
        } else if (result && typeof result.then === 'function') {
          result.then(r => resolve(JSON.parse(r))).catch(reject);
        } else {
          resolve(result);
        }
      } catch (e) {
        console.error(`[Bridge] Error calling ${method}:`, e);
        reject(e);
      }
    });
  }, [bridge]);

  return { bridge, callBridge, isLoading, isDev };
}
