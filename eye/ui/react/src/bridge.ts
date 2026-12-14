/**
 * QWebChannel Bridge Integration for Eye Forensic Assistant
 * 
 * This module handles the initialization and communication with the Python backend
 * through PyQt5's QWebChannel. It provides TypeScript-safe access to Python methods
 * and handles async signal updates.
 * 
 */

import type { EYEBridge, EyeDialogueEntry } from './types';

// Extend Window interface to include QWebChannel
declare global {
  interface Window {
    qt?: {
      webChannelTransport: any;
    };
    QWebChannel?: any;
    bridge?: EYEBridge;
  }
}

/**
 * Signal listener callback types
 */
export type QueryCompleteCallback = (responseJson: string) => void;
export type ReportUpdatedCallback = (reportJson: string) => void;
export type ErrorOccurredCallback = (errorMessage: string) => void;
export type StatusUpdatedCallback = (statusMessage: string) => void;
export type DialogueUpdatedCallback = (entryJson: string) => void;
export type NarrativeMapUpdatedCallback = (envelopeJson: string) => void;
export type NarrativeInvestigationCompleteCallback = (narrativeId: string) => void;
export type NarrativeMapFocusCallback = (cardId: string) => void;

/**
 * Bridge initialization state
 */
let bridgeInitialized = false;
let bridgeInitPromise: Promise<EYEBridge> | null = null;

/**
 * Signal listeners storage
 */
const signalListeners = {
  queryComplete: [] as QueryCompleteCallback[],
  reportUpdated: [] as ReportUpdatedCallback[],
  errorOccurred: [] as ErrorOccurredCallback[],
  statusUpdated: [] as StatusUpdatedCallback[],
  dialogueUpdated: [] as DialogueUpdatedCallback[],
  narrativeMapUpdated: [] as NarrativeMapUpdatedCallback[],
  narrativeInvestigationComplete: [] as NarrativeInvestigationCompleteCallback[],
  narrativeMapFocus: [] as NarrativeMapFocusCallback[],
  backendStatus: [] as Array<(status: BackendStatus) => void>,
  backendDoctor: [] as Array<(report: DoctorReport) => void>,
};

/**
 * Initialize QWebChannel bridge connection to Python backend.
 * 
 * This function establishes the bidirectional communication channel between
 * the React frontend and PyQt5 backend. It should be called once during
 * application initialization.
 * 
 * @returns Promise that resolves to the EYEBridge interface
 * @throws Error if QWebChannel is not available or initialization fails
 */
export function initializeBridge(): Promise<EYEBridge> {
  // Return existing promise if already initializing
  if (bridgeInitPromise) {
    return bridgeInitPromise;
  }

  bridgeInitPromise = new Promise((resolve, reject) => {
    // Never wait for ever: a QWebChannel callback that never fires left the Eye on
    // its loading screen with nothing said.
    const timer = setTimeout(() => {
      bridgeInitPromise = null;
      reject(new Error('The Eye could not reach Crow-Eye (no answer in 15 s)'));
    }, 15000);
    const done = (fn: () => void) => { clearTimeout(timer); fn(); };
    // Check if running in PyQt5 QWebEngineView
    if (!window.qt || !window.qt.webChannelTransport) {
      console.warn('QWebChannel transport not available - running in standalone mode');
      done(() => reject(new Error('QWebChannel not available')));
      return;
    }

    // Check if QWebChannel constructor is available
    if (!window.QWebChannel) {
      console.error('QWebChannel constructor not found');
      done(() => reject(new Error('QWebChannel constructor not available')));
      return;
    }

    try {
      // Initialize QWebChannel with the transport provided by PyQt5
      new window.QWebChannel(window.qt.webChannelTransport, (channel: any) => {
        // Extract bridge object from channel
        const bridge = channel.objects.bridge as EYEBridge;

        if (!bridge) {
          console.error('Bridge object not found in QWebChannel');
          done(() => reject(new Error('Bridge object not available')));
          return;
        }

        // Store bridge globally for easy access
        window.bridge = bridge;

        // Connect signal listeners
        connectSignalListeners(bridge);

        bridgeInitialized = true;
        console.log('QWebChannel bridge initialized successfully');
        done(() => resolve(bridge));
      });
    } catch (error) {
      console.error('Failed to initialize QWebChannel:', error);
      done(() => reject(error));
    }
  });

  return bridgeInitPromise;
}

/**
 * Connect signal listeners to Python backend signals.
 * 
 * The Python backend emits signals for async operations:
 * - query_complete: Emitted when a query finishes processing
 * - report_updated: Emitted when the report state changes
 * - error_occurred: Emitted when an error occurs in the backend
 * - truncation_warning: Emitted when messages are truncated/summarized
 * 
 * @param bridge The initialized EYEBridge object
 */
function connectSignalListeners(bridge: any) {
  // The backend doctor's full report (run_backend_doctor).
  if (bridge.backend_doctor_result && bridge.backend_doctor_result.connect) {
    bridge.backend_doctor_result.connect((json: string) => {
      try {
        const report = JSON.parse(json) as DoctorReport;
        signalListeners.backendDoctor.forEach(cb => {
          try { cb(report); } catch (error) { console.error('backend doctor callback', error); }
        });
      } catch (error) {
        console.error('Malformed backend doctor report', error);
      }
    });
  }
  // The model backend's state, while it is checked and after (start_backend_check).
  if (bridge.backend_status_changed && bridge.backend_status_changed.connect) {
    bridge.backend_status_changed.connect((json: string) => {
      try {
        const status = JSON.parse(json) as BackendStatus;
        signalListeners.backendStatus.forEach(cb => {
          try { cb(status); } catch (error) { console.error('backend status callback', error); }
        });
      } catch (error) {
        console.error('Malformed backend status', error);
      }
    });
  }

  // Connect to query_complete signal
  if (bridge.query_complete && bridge.query_complete.connect) {
    bridge.query_complete.connect((responseJson: string) => {
      console.log('Signal received: query_complete');
      signalListeners.queryComplete.forEach(callback => {
        try {
          callback(responseJson);
        } catch (error) {
          console.error('Error in query_complete callback:', error);
        }
      });
    });
  }

  // Connect to report_updated signal
  if (bridge.report_updated && bridge.report_updated.connect) {
    bridge.report_updated.connect((reportJson: string) => {
      console.log('Signal received: report_updated');
      signalListeners.reportUpdated.forEach(callback => {
        try {
          callback(reportJson);
        } catch (error) {
          console.error('Error in report_updated callback:', error);
        }
      });
    });
  }

  // Connect to error_occurred signal
  if (bridge.error_occurred && bridge.error_occurred.connect) {
    bridge.error_occurred.connect((errorMessage: string) => {
      console.log('Signal received: error_occurred');
      signalListeners.errorOccurred.forEach(callback => {
        try {
          callback(errorMessage);
        } catch (error) {
          console.error('Error in error_occurred callback:', error);
        }
      });
    });
  }

  // Connect to status_updated signal
  if (bridge.status_updated && bridge.status_updated.connect) {
    bridge.status_updated.connect((message: string) => {
      console.log('Signal received: status_updated', message);
      signalListeners.statusUpdated.forEach(callback => {
        try {
          callback(message);
        } catch (error) {
          console.error('Error in status_updated callback:', error);
        }
      });
    });
  }

  // Connect to dialogue_updated signal (Eye<->LLM conversation stream)
  if (bridge.dialogue_updated && bridge.dialogue_updated.connect) {
    bridge.dialogue_updated.connect((entryJson: string) => {
      signalListeners.dialogueUpdated.forEach(callback => {
        try {
          callback(entryJson);
        } catch (error) {
          console.error('Error in dialogue_updated callback:', error);
        }
      });
    });
  }

  // Connect to narrative_map_updated signal (Eye or investigator changed the map)
  if (bridge.narrative_map_updated && bridge.narrative_map_updated.connect) {
    bridge.narrative_map_updated.connect((envelopeJson: string) => {
      signalListeners.narrativeMapUpdated.forEach(callback => {
        try {
          callback(envelopeJson);
        } catch (error) {
          console.error('Error in narrative_map_updated callback:', error);
        }
      });
    });
  }

  // Connect to narrative_map_focus signal (another window asked to focus a card:
  // open/raise the map and select + open that Verdict/Narrative/Evidence detail).
  if (bridge.narrative_map_focus && bridge.narrative_map_focus.connect) {
    bridge.narrative_map_focus.connect((cardId: string) => {
      signalListeners.narrativeMapFocus.forEach(callback => {
        try {
          callback(cardId);
        } catch (error) {
          console.error('Error in narrative_map_focus callback:', error);
        }
      });
    });
  }

  // Connect to narrativeInvestigationComplete signal (a double-click investigate finished)
  if (bridge.narrativeInvestigationComplete && bridge.narrativeInvestigationComplete.connect) {
    bridge.narrativeInvestigationComplete.connect((narrativeId: string) => {
      signalListeners.narrativeInvestigationComplete.forEach(callback => {
        try {
          callback(narrativeId);
        } catch (error) {
          console.error('Error in narrativeInvestigationComplete callback:', error);
        }
      });
    });
  }

  // Connect to truncation_warning signal
  if (bridge.truncation_warning && bridge.truncation_warning.connect) {
    bridge.truncation_warning.connect((warningJson: string) => {
      console.log('Signal received: truncation_warning');
      truncationWarningListeners.forEach(callback => {
        try {
          callback(warningJson);
        } catch (error) {
          console.error('Error in truncation_warning callback:', error);
        }
      });
    });
  }
}

/**
 * Register a callback for query_complete signal.
 * 
 * @param callback Function to call when query completes
 * @returns Unsubscribe function
 */
export function onQueryComplete(callback: QueryCompleteCallback): () => void {
  signalListeners.queryComplete.push(callback);
  return () => {
    const index = signalListeners.queryComplete.indexOf(callback);
    if (index > -1) {
      signalListeners.queryComplete.splice(index, 1);
    }
  };
}

/**
 * Register a callback for report_updated signal.
 * 
 * @param callback Function to call when report is updated
 * @returns Unsubscribe function
 */
export function onReportUpdated(callback: ReportUpdatedCallback): () => void {
  signalListeners.reportUpdated.push(callback);
  return () => {
    const index = signalListeners.reportUpdated.indexOf(callback);
    if (index > -1) {
      signalListeners.reportUpdated.splice(index, 1);
    }
  };
}

/**
 * Register a callback for error_occurred signal.
 * 
 * @param callback Function to call when an error occurs
 * @returns Unsubscribe function
 */
export function onErrorOccurred(callback: ErrorOccurredCallback): () => void {
  signalListeners.errorOccurred.push(callback);
  return () => {
    const index = signalListeners.errorOccurred.indexOf(callback);
    if (index > -1) {
      signalListeners.errorOccurred.splice(index, 1);
    }
  };
}

export function onStatusUpdated(callback: StatusUpdatedCallback): () => void {
  signalListeners.statusUpdated.push(callback);
  return () => {
    signalListeners.statusUpdated = signalListeners.statusUpdated.filter(cb => cb !== callback);
  };
}

export function onDialogueUpdated(callback: DialogueUpdatedCallback): () => void {
  signalListeners.dialogueUpdated.push(callback);
  return () => {
    signalListeners.dialogueUpdated = signalListeners.dialogueUpdated.filter(cb => cb !== callback);
  };
}

/**
 * Register a callback for narrative_map_updated signal. The payload is a JSON
 * envelope: { kind: 'graph'|'patch', graph?, change?, audit? }.
 *
 * @returns Unsubscribe function
 */
export function onNarrativeMapUpdated(callback: NarrativeMapUpdatedCallback): () => void {
  signalListeners.narrativeMapUpdated.push(callback);
  return () => {
    signalListeners.narrativeMapUpdated = signalListeners.narrativeMapUpdated.filter(cb => cb !== callback);
  };
}

/**
 * Register a callback fired when a background "investigate this narrative" run
 * finishes (payload: the narrative id). Used to clear the per-card spinner.
 *
 * @returns Unsubscribe function
 */
export function onNarrativeInvestigationComplete(callback: NarrativeInvestigationCompleteCallback): () => void {
  signalListeners.narrativeInvestigationComplete.push(callback);
  return () => {
    signalListeners.narrativeInvestigationComplete = signalListeners.narrativeInvestigationComplete.filter(cb => cb !== callback);
  };
}

/**
 * Register a callback fired when another window (e.g. the Compliance panel) asks
 * to focus a specific Verdict/Narrative/Evidence card in this Narrative Map.
 *
 * @returns Unsubscribe function
 */
export function onNarrativeMapFocus(callback: NarrativeMapFocusCallback): () => void {
  signalListeners.narrativeMapFocus.push(callback);
  return () => {
    signalListeners.narrativeMapFocus = signalListeners.narrativeMapFocus.filter(cb => cb !== callback);
  };
}

/**
 * Ask Crow-Eye to open/raise the Narrative Map window and focus a card by id
 * (opening its detail panel). Called from the Compliance window. Fire-and-forget.
 */
export function focusNarrativeMap(cardId: string): void {
  const b = getBridge() as any;
  if (!b || typeof b.focus_narrative_map !== 'function') return;
  try {
    b.focus_narrative_map(cardId);
  } catch (error) {
    console.error('Error invoking focus_narrative_map:', error);
  }
}

/**
 * Ask the Eye to investigate a narrative further in the background. New evidence
 * attaches to that narrative; no chat bubble is posted. Fire-and-forget.
 */
export function investigateNarrative(narrativeId: string): void {
  const b = getBridge() as any;
  if (!b || typeof b.investigateNarrative !== 'function') return;
  try {
    b.investigateNarrative(narrativeId);
  } catch (error) {
    console.error('Error invoking investigateNarrative:', error);
  }
}

/**
 * Fetch the active case's Narrative Map (MapGraph + recent audit) as a JSON string.
 * Returns null when the bridge / backend method is unavailable (standalone mode).
 */
export async function getNarrativeMap(): Promise<string | null> {
  const b = getBridge() as any;
  if (!b || typeof b.getNarrativeMap !== 'function') return null;
  try {
    // Off Crow-Eye's GUI thread when the bridge can (the read may wait for the
    // case lock); the plain call otherwise.
    const raw = await callSlotAsync(b, 'getNarrativeMap', [], MAP_ANSWER_TIMEOUT_MS);
    if (typeof raw === 'string' && raw.includes('"__asyncError"')) {
      const parsed = JSON.parse(raw);
      if (parsed && parsed.__asyncError) throw new Error(parsed.__asyncError);
    }
    return raw;
  } catch (error) {
    console.error('Error getting narrative map:', error);
    return null;
  }
}

/**
 * Commit one Narrative Map mutation through the backend (validates GEP + seals).
 * Returns the parsed result { ok, seal_hash, audit, change } or { ok: false, error }
 * when the backend refused it. When the backend could not be reached the result is
 * { ok: false, transport: true, error }, and null in standalone mode (no bridge):
 * the caller treats both as "not saved".
 */
// How long the map window waits for Crow-Eye's answer: longer than a commit's
// wait for the case lock (15 s), so a slow answer is never taken for a lost one.
export const MAP_ANSWER_TIMEOUT_MS = 25000;

export async function commitMapEdit(eventJson: string): Promise<any | null> {
  const b = getBridge() as any;
  if (!b || typeof b.commitMapEdit !== 'function') return null;
  try {
    // Off Crow-Eye's GUI thread when the bridge can: a commit may wait for the
    // case lock, and the window must not wait with it.
    const res = await callSlotAsync(b, 'commitMapEdit', [eventJson], MAP_ANSWER_TIMEOUT_MS);
    const parsed = typeof res === 'string' ? JSON.parse(res) : res;
    if (parsed && typeof parsed === 'object' && parsed.__asyncError) {
      return { ok: false, transport: true, error: String(parsed.__asyncError) };
    }
    return parsed && typeof parsed === 'object'
      ? parsed
      : { ok: false, transport: true, error: 'no answer from Crow-Eye' };
  } catch (error) {
    console.error('Error committing map edit:', error);
    return { ok: false, transport: true, error: error instanceof Error ? error.message : String(error) };
  }
}

/**
 * Send natural language query to backend.
 * 
 * This is a convenience wrapper around window.bridge.process_query()
 * that handles bridge availability and error cases.
 * 
 * @param query Natural language query string
 * @returns Promise resolving to JSON response string
 * @throws Error if bridge is not initialized
 */
export async function sendMessage(query: string): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.process_query(query);
    return response;
  } catch (error) {
    console.error('Error sending message to bridge:', error);
    throw error;
  }
}

/**
 * Check if the bridge is initialized and ready.
 * 
 * @returns true if bridge is available, false otherwise
 */
/**
 * Call a bridge slot off Crow-Eye's GUI thread when the bridge can
 * (EYEBridge.callAsync / asyncResult), else the plain synchronous call. A slow
 * slot run the plain way holds the whole application while it runs: one stored
 * evidence query over the MFT/USN table froze Crow-Eye for 10 s. Resolves with
 * the slot's JSON string; an off-thread failure resolves with
 * {"__asyncError": "..."}, which callers treat like any failed answer.
 */
let asyncSeq = 0;
// Every Eye window (chat, Narrative Map, evidence) shares one bridge and hears
// every asyncResult: the ids carry this page's own prefix so one window's
// answer never resolves another's request.
const asyncPage = Math.random().toString(36).slice(2, 10);
const asyncPending = new Map<string, (payload: string) => void>();
const asyncHooked = new WeakSet<object>();
interface AsyncCapableBridge {
  callAsync?: (method: string, requestId: string, argsJson: string) => void;
  asyncResult?: { connect: (cb: (requestId: string, payload: string) => void) => void };
  [slot: string]: unknown;
}
export function callSlotAsync(bridge: AsyncCapableBridge, method: string, args: unknown[],
                              timeoutMs?: number): Promise<string> {
  if (!bridge || typeof bridge.callAsync !== 'function' || !bridge.asyncResult
      || typeof bridge.asyncResult.connect !== 'function') {
    return Promise.resolve((bridge[method] as (...a: unknown[]) => string | Promise<string>)(...args));
  }
  if (!asyncHooked.has(bridge)) {
    asyncHooked.add(bridge);
    bridge.asyncResult.connect((id: string, payload: string) => {
      const resolve = asyncPending.get(id);
      if (resolve) { asyncPending.delete(id); resolve(payload); }
    });
  }
  asyncSeq += 1;
  const id = `eye-${asyncPage}-${asyncSeq}`;
  return new Promise<string>((resolve) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    asyncPending.set(id, (payload: string) => {
      if (timer !== undefined) clearTimeout(timer);
      resolve(payload);
    });
    // An answer that never comes (Crow-Eye closed the call, or hung) ends as a
    // failed answer after timeoutMs, in words; a late answer is then ignored.
    if (timeoutMs && timeoutMs > 0) {
      timer = setTimeout(() => {
        if (!asyncPending.has(id)) return;
        asyncPending.delete(id);
        resolve(JSON.stringify({ __asyncError: `Crow-Eye did not answer within ${Math.round(timeoutMs / 1000)} s` }));
      }, timeoutMs);
    }
    bridge.callAsync!(method, id, JSON.stringify(args));
  });
}

export function isBridgeReady(): boolean {
  return bridgeInitialized && window.bridge !== undefined;
}

/**
 * Get the bridge instance if available.
 * 
 * @returns EYEBridge instance or undefined if not initialized
 */
export function getBridge(): EYEBridge | undefined {
  return window.bridge;
}

/**
 * Get context statistics from the backend.
 * 
 * This function retrieves conversation history statistics including
 * message count, token usage, and truncation information.
 * 
 * @returns Promise resolving to JSON string with context stats
 * @throws Error if bridge is not initialized
 */
export async function getContextStats(): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.get_context_stats();
    return response;
  } catch (error) {
    console.error('Error getting context stats from bridge:', error);
    throw error;
  }
}

/**
 * Clear conversation history except the first message.
 * 
 * This function clears the conversation history in the backend,
 * preserving only the initial context-setting message.
 * 
 * @returns Promise resolving to JSON string with operation result
 * @throws Error if bridge is not initialized
 */
export async function clearConversationHistory(): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.clear_conversation_history();
    return response;
  } catch (error) {
    console.error('Error clearing conversation history:', error);
    throw error;
  }
}

/**
 * Get the full conversation history from backend.
 * 
 * @returns Promise resolving to JSON string with history
 */
export async function getConversationHistory(): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.get_conversation_history();
    return response;
  } catch (error) {
    console.error('Error getting conversation history from bridge:', error);
    throw error;
  }
}

/**
 * The last `count` messages' id, role and metadata (no content): what the
 * chat realigns its ids with after each answer. Falls back to the whole
 * history on a bridge without the slot.
 */
export async function getRecentMessageIds(count: number): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }
  if (typeof window.bridge.get_recent_message_ids === 'function') {
    return window.bridge.get_recent_message_ids(count);
  }
  return window.bridge.get_conversation_history();
}

/**
 * Request to show or hide the report pane.
 * 
 * @param visible True to show, False to hide
 */
export function setReportPaneVisible(visible: boolean): void {
  if (window.bridge && window.bridge.set_report_pane_visible) {
    window.bridge.set_report_pane_visible(visible);
  } else {
    console.warn('Bridge not available or set_report_pane_visible not supported');
  }
}

/**
 * Get the list of available models and their quota status.
 * 
 * @returns Promise resolving to an array of model objects with id and quota properties
 */
export async function getAvailableModelsWithQuota(): Promise<{id: string, quota: string}[]> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const responseJson = await window.bridge.get_available_models_with_quota();
    const response = JSON.parse(responseJson);
    if (response.success && response.data) {
      return response.data;
    }
    return [];
  } catch (error) {
    console.error('Error getting available models with quota:', error);
    return [];
  }
}

export interface GroupedBackendOption {
  backend: string;
  model_name: string;
  label: string;
  is_active: boolean;
}

export interface GroupedBackendResponse {
  "Cloud API": GroupedBackendOption[];
  "Local Server": GroupedBackendOption[];
  "Local CLI": GroupedBackendOption[];
}

/**
 * Get all configured or active backend connections and their models, grouped by backend type.
 */
export async function getGroupedBackendConnections(): Promise<GroupedBackendResponse | null> {
  if (!window.bridge || typeof window.bridge.get_grouped_backend_connections !== 'function') {
    return null;
  }

  try {
    const responseJson = await window.bridge.get_grouped_backend_connections();
    const response = JSON.parse(responseJson);
    if (response.success && response.data) {
      return response.data as GroupedBackendResponse;
    }
    return null;
  } catch (error) {
    console.error('Error getting grouped backend connections:', error);
    return null;
  }
}

const groupedBackendsListeners: Array<(g: GroupedBackendResponse) => void> = [];

/**
 * Subscribe to the background live-refreshed model-menu grouping. The bridge
 * returns a fast cached grouping synchronously (getGroupedBackendConnections)
 * and then pushes the authoritative live listing through this signal.
 */
export function onGroupedBackendsReady(callback: (g: GroupedBackendResponse) => void): () => void {
  groupedBackendsListeners.push(callback);
  const b = window.bridge as any;
  if (b && b.grouped_backends_ready && b.grouped_backends_ready.connect && !b.__groupedBackendsHooked) {
    b.__groupedBackendsHooked = true;
    b.grouped_backends_ready.connect((json: string) => {
      try {
        const res = JSON.parse(json);
        if (res.success && res.data) {
          groupedBackendsListeners.forEach(cb => {
            try { cb(res.data as GroupedBackendResponse); } catch (e) { console.error('grouped_backends_ready cb failed:', e); }
          });
        }
      } catch (e) { console.error('grouped_backends_ready parse failed:', e); }
    });
  }
  return () => {
    const i = groupedBackendsListeners.indexOf(callback);
    if (i > -1) groupedBackendsListeners.splice(i, 1);
  };
}

/**
 * Switch the actively connected AI model.
 * 
 * @param modelName The ID of the model to switch to
 * @returns Promise resolving to true if successful, false otherwise
 */
export async function switchActiveModel(modelName: string): Promise<boolean> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const success = await window.bridge.switch_active_model(modelName);
    return success;
  } catch (error) {
    console.error('Error switching active model:', error);
    return false;
  }
}

/**
 * Snapshot of whether the Eye is currently wired up to its AI backend.
 * Used by the chat "Eye Synchronization" step to decide whether to proceed
 * with the triage handshake or surface a clear disconnect message.
 */
export interface BackendStatus {
  /** checking | connected | failed | not_configured */
  state?: 'checking' | 'connected' | 'failed' | 'not_configured';
  /** seconds waited so far (checking) or taken (connected / failed) */
  seconds?: number;
  connected: boolean;
  backend: string | null;
  model: string | null;
  integration_type: string | null;
  detail: string;
  /** the backend doctor's checks, attached to a finished check */
  doctor?: DoctorReport;
}

/** One fix the backend doctor offers: applied by apply_backend_fix, or by the UI. */
export interface DoctorFix {
  action: 'set_model' | 'set_effort' | 'open_setup' | 'retry';
  label: string;
  value?: string;
}

export interface DoctorCheck {
  id: string;
  title: string;
  status: 'ok' | 'warn' | 'fail' | 'skip';
  detail: string;
  fix?: DoctorFix | null;
}

export interface DoctorReport {
  ok: boolean;
  summary: string;
  backend?: string;
  model?: string;
  seconds?: number;
  checks: DoctorCheck[];
}

/** Run every setup check for the configured model; the report arrives on onBackendDoctor. */
export async function runBackendDoctor(): Promise<boolean> {
  if (!window.bridge || typeof window.bridge.run_backend_doctor !== 'function') return false;
  try {
    await window.bridge.run_backend_doctor();
    return true;
  } catch (error) {
    console.error('Error running the backend doctor:', error);
    return false;
  }
}

/** Apply one of the doctor's fixes (set_model / set_effort); the backend is then re-checked. */
export async function applyBackendFix(fix: DoctorFix): Promise<{ ok: boolean; detail: string }> {
  if (!window.bridge || typeof window.bridge.apply_backend_fix !== 'function') {
    return { ok: false, detail: 'This version of the Eye cannot apply fixes.' };
  }
  try {
    const parsed = JSON.parse(await window.bridge.apply_backend_fix(JSON.stringify(fix)));
    return { ok: !!parsed?.success, detail: parsed?.data?.detail || parsed?.error || '' };
  } catch (error) {
    return { ok: false, detail: String(error) };
  }
}

/** Register for the backend doctor's reports; returns an unsubscribe function. */
export function onBackendDoctor(callback: (report: DoctorReport) => void): () => void {
  signalListeners.backendDoctor.push(callback);
  return () => {
    signalListeners.backendDoctor = signalListeners.backendDoctor.filter(cb => cb !== callback);
  };
}

/**
 * Check whether the active AI backend (cloud or local) is reachable.
 *
 * Never throws — on bridge error returns `{ connected: false, ... }` so the
 * caller can render a single graceful disconnect message.
 */
export async function getBackendStatus(): Promise<BackendStatus> {
  const fallback: BackendStatus = {
    connected: false,
    backend: null,
    model: null,
    integration_type: null,
    detail: 'Bridge not initialized',
  };
  if (!window.bridge || typeof window.bridge.get_backend_status !== 'function') {
    return fallback;
  }
  try {
    const response = await window.bridge.get_backend_status();
    const parsed = JSON.parse(response);
    if (parsed && parsed.success && parsed.data) {
      return parsed.data as BackendStatus;
    }
    return { ...fallback, detail: parsed?.error || 'Backend status unavailable' };
  } catch (error) {
    console.error('Error checking backend status:', error);
    return { ...fallback, detail: error instanceof Error ? error.message : String(error) };
  }
}

/**
 * Start a model-backend check on a worker thread (never blocks the Eye).
 * Progress and the outcome arrive through onBackendStatusChanged.
 */
export async function startBackendCheck(): Promise<BackendStatus | null> {
  if (!window.bridge || typeof window.bridge.start_backend_check !== 'function') {
    return null;
  }
  try {
    const parsed = JSON.parse(await window.bridge.start_backend_check());
    return parsed && parsed.data ? (parsed.data as BackendStatus) : null;
  } catch (error) {
    console.error('Error starting the backend check:', error);
    return null;
  }
}

/** Register for the model backend's state; returns an unsubscribe function. */
export function onBackendStatusChanged(callback: (status: BackendStatus) => void): () => void {
  signalListeners.backendStatus.push(callback);
  return () => {
    signalListeners.backendStatus = signalListeners.backendStatus.filter(cb => cb !== callback);
  };
}

/**
 * Trigger the automated forensic triage report if it doesn't exist.
 *
 * @returns Promise resolving to JSON string with operation result
 */
export async function initializeTriage(): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.initialize_triage();
    return response;
  } catch (error) {
    console.error('Error triggering initial triage:', error);
    throw error;
  }
}

/**
 * Show the Case Context dialog in the PyQt backend.
 */
export function showCaseContext(): void {
  if (window.bridge && window.bridge.requestCaseContext) {
    window.bridge.requestCaseContext();
  }
}

/**
 * Show the Case Summary dialog in the PyQt backend.
 */
export function showCaseSummary(): void {
  if (window.bridge && window.bridge.requestCaseSummary) {
    window.bridge.requestCaseSummary();
  }
}

/**
 * Show the Settings/Onboarding wizard in the PyQt backend.
 */
export function showSettings(): void {
  if (window.bridge && window.bridge.requestSettings) {
    window.bridge.requestSettings();
  }
}

/**
 * Open the "Add new evidence" import flow in the PyQt backend. The native file
 * picker, CSV/JSON→SQLite conversion, and case refresh all happen Python-side
 * (a QFileDialog cannot be hosted by the bridge QObject).
 */
export function openAddEvidence(): void {
  if (window.bridge && window.bridge.requestAddEvidence) {
    window.bridge.requestAddEvidence();
  }
}

/**
 * Open the GEP Compliance dashboard in its own OS window so the investigator
 * can view chat, report, and compliance side by side. Falls back to the
 * legacy URL-swap (in-app view replacement) if the PyQt bridge is unavailable
 * (e.g. running the React build in a plain browser for development).
 */
export function openComplianceWindow(): void {
  if (window.bridge && window.bridge.requestComplianceWindow) {
    window.bridge.requestComplianceWindow();
    return;
  }
  const url = new URL(window.location.href);
  url.searchParams.set('view', 'compliance');
  window.location.href = url.toString();
}

/**
 * Open the Narrative Map (the Eye's working memory) in its own OS window. Falls
 * back to the legacy URL-swap if the PyQt bridge is unavailable.
 */
export function openNarrativeMapWindow(): void {
  const b = window.bridge as any;
  if (b && b.requestNarrativeMapWindow) {
    b.requestNarrativeMapWindow();
    return;
  }
  const url = new URL(window.location.href);
  url.searchParams.set('view', 'map');
  window.location.href = url.toString();
}

/**
 * Open the Imported Evidence window (all imported databases/documents with
 * SHA-256 hashes + integrity verification). Falls back to the URL-swap when the
 * PyQt bridge is unavailable.
 */
export function openEvidenceWindow(): void {
  const b = window.bridge as any;
  if (b && b.requestEvidenceWindow) {
    b.requestEvidenceWindow();
    return;
  }
  const url = new URL(window.location.href);
  url.searchParams.set('view', 'evidence');
  window.location.href = url.toString();
}

// ── Imported Evidence (chain of custody) ───────────────────────────────

export interface ImportedEvidenceEntry {
  id: string;
  name: string;
  kind: 'database' | 'document';
  imported_at: string;
  source_path: string | null;
  dest_path: string;
  size_bytes: number | null;
  sha256: string | null;
  sha256_source: string | null;
  integrity?: 'verified' | 'mismatch' | 'missing' | 'verifying';
  source_type?: string;
  table?: string;
  row_count?: number;
  primary_timestamp?: string;
  hashed_late?: boolean;
}

/**
 * Immediate imported-evidence listing (integrity: "verifying"); the backend
 * re-hashes every file in the background and pushes the VERIFIED listing via
 * the imported_evidence_ready signal (subscribe with onImportedEvidenceReady).
 */
export async function getImportedEvidence(): Promise<string | null> {
  const b = window.bridge as any;
  if (!b || typeof b.get_imported_evidence !== 'function') return null;
  try {
    return await b.get_imported_evidence();
  } catch (error) {
    console.error('Error fetching imported evidence:', error);
    return null;
  }
}

const importedEvidenceListeners: Array<(json: string) => void> = [];

/** Subscribe to the async verified imported-evidence listing. */
export function onImportedEvidenceReady(callback: (json: string) => void): () => void {
  importedEvidenceListeners.push(callback);
  // Lazy signal hookup (the main connectSignals ran before this window's needs).
  const b = window.bridge as any;
  if (b && b.imported_evidence_ready && b.imported_evidence_ready.connect && !(b.__evidenceReadyHooked)) {
    b.__evidenceReadyHooked = true;
    b.imported_evidence_ready.connect((json: string) => {
      importedEvidenceListeners.forEach(cb => {
        try { cb(json); } catch (e) { console.error('imported_evidence_ready callback failed:', e); }
      });
    });
  }
  return () => {
    const i = importedEvidenceListeners.indexOf(callback);
    if (i > -1) importedEvidenceListeners.splice(i, 1);
  };
}

/**
 * Pin a message to prevent it from being summarized.
 * 
 * @param messageId The ID of the message to pin
 * @returns Promise resolving to JSON string with operation result
 */
export async function pinMessage(messageId: string): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.pin_message(messageId);
    return response;
  } catch (error) {
    console.error('Error pinning message:', error);
    throw error;
  }
}

/**
 * Unpin a message to allow it to be summarized.
 * 
 * @param messageId The ID of the message to unpin
 * @returns Promise resolving to JSON string with operation result
 */
export async function unpinMessage(messageId: string): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.unpin_message(messageId);
    return response;
  } catch (error) {
    console.error('Error unpinning message:', error);
    throw error;
  }
}

/**
 * Export the truncation audit trail to a file.
 *
 * @param outputPath The path where the audit trail should be exported
 * @returns Promise resolving to JSON string with operation result
 */
export async function exportAuditTrail(outputPath: string): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.export_audit_trail(outputPath);
    return response;
  } catch (error) {
    console.error('Error exporting audit trail:', error);
    throw error;
  }
}

/**
 * GEP Rule 7 / Compliance dashboard: fetch the live Ghassan Elsman Protocol
 * compliance state for all 11 rules (8 read-side rules 0-7 + 3 write-side
 * rules 8-10 covering the correlation_create_* / correlation_edit_* tools).
 *
 * Returns the parsed envelope from the Python bridge:
 *   { success: true, data: { rules: [{id, name, status, detail}, ...] }, error: null }
 * On bridge failure, returns the same shape with success=false + error string.
 *
 * The frontend renders any rule id the backend emits — no enum gating —
 * so future rule additions only require backend changes plus
 * RULE_BLURB / RULE_GUIDANCE entries in ProtocolCompliancePanel.tsx.
 */
export interface GepRuleStatus {
  id: number | string;
  name: string;
  status: 'PASS' | 'PARTIAL' | 'FAIL' | 'N-A' | string;
  detail: string;
  /** GEP principle(s) this operating rule / Eye process upholds, e.g. ["GEP-6"]. */
  gep?: string[];
}
/** A live status for one of the 10 GEP protocol principles. */
export interface GepPrinciple {
  id: string;           // "GEP-1" .. "GEP-10"
  name: string;
  status: 'PASS' | 'PARTIAL' | 'FAIL' | 'N-A' | string;
  detail: string;
  upheld_by: string[];  // names of the rules/processes that uphold it
  /** Why the status is what it is: 'verified' | 'structural' | 'config' | 'per-answer'. */
  basis?: string;
}
export interface GepComplianceResponse {
  success: boolean;
  data: { rules: GepRuleStatus[]; gep_principles?: GepPrinciple[] } | null;
  error: string | null;
}

export async function getGepComplianceStatus(): Promise<GepComplianceResponse> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }
  try {
    const raw = await window.bridge.get_gep_compliance_status();
    return JSON.parse(raw) as GepComplianceResponse;
  } catch (error) {
    console.error('Error fetching GEP compliance status:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Activity Audit — chronological log of every query the Eye made,
 * the evidence each tool call returned, and every change to the report. */
export type AuditEntryType =
  | 'user_query'
  | 'assistant_response'
  | 'tool_call'
  | 'tool_result'
  | 'report_added'
  | 'report_edited'
  | 'report_deleted'
  | 'report_other'
  | 'narrative_map'
  | 'evidence_import';

export interface ActivityAuditEntry {
  timestamp: string;
  type: AuditEntryType;
  summary: string;
  detail: string;
  tools: string[] | null;
  block_id: string | null;
  iteration: number | null;
  // For narrative_map entries: the Verdict/Narrative/Evidence node id, used to
  // deep-link the entry to that card's detail panel in the Narrative Map window.
  card_id?: string | null;
}

export interface ActivityAuditResponse {
  success: boolean;
  data: { entries: ActivityAuditEntry[]; count: number } | null;
  error: string | null;
}

export async function getActivityAudit(): Promise<ActivityAuditResponse> {
  if (!window.bridge || typeof window.bridge.get_activity_audit !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_activity_audit (rebuild required).',
    };
  }
  try {
    const raw = await window.bridge.get_activity_audit();
    return JSON.parse(raw) as ActivityAuditResponse;
  } catch (error) {
    console.error('Error fetching activity audit:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Per-step execution history — each pipeline step (RAG lookup, tool
 * execution, synthesis, …) with the list of every time it ran and the
 * timestamp + status of each run. Shown in the Compliance window. */
export interface StepRun {
  timestamp: string;
  status: string;            // "active" | "done" | "error"
  iteration: number | null;
  query: string;
  detail: string | null;
  tool: string | null;
}

export interface StepHistoryGroup {
  key: string;
  type: string;              // "thinking" | "rag" | "tool_call" | "synthesis"
  label: string;
  run_count: number;
  last_status: string | null;
  last_timestamp: string | null;
  runs: StepRun[];
}

export interface StepHistoryResponse {
  success: boolean;
  data: { steps: StepHistoryGroup[]; total_runs: number } | null;
  error: string | null;
}

export async function getStepHistory(): Promise<StepHistoryResponse> {
  if (!window.bridge || typeof window.bridge.get_step_history !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_step_history (rebuild required).',
    };
  }
  try {
    const raw = await callSlotAsync(window.bridge as never, 'get_step_history', []);
    return JSON.parse(raw) as StepHistoryResponse;
  } catch (error) {
    console.error('Error fetching step history:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Full Eye<->LLM conversation (prompts, reasoning, tool calls + results)
 * grouped by the investigator question that produced it — shown in the
 * Compliance window. Reuses the EyeDialogueEntry shape from types.ts. */
export interface DialogueConversation {
  query: string;
  started: string;
  entry_count: number;
  entries: EyeDialogueEntry[];
}

export interface DialogueHistoryResponse {
  success: boolean;
  data: { conversations: DialogueConversation[]; total_entries: number } | null;
  error: string | null;
}

export async function getDialogueHistory(): Promise<DialogueHistoryResponse> {
  if (!window.bridge || typeof window.bridge.get_dialogue_history !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_dialogue_history (rebuild required).',
    };
  }
  try {
    const raw = await callSlotAsync(window.bridge as never, 'get_dialogue_history', []);
    return JSON.parse(raw) as DialogueHistoryResponse;
  } catch (error) {
    console.error('Error fetching dialogue history:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Per-answer behavioral GEP compliance — for each question, whether the Eye
 * followed the protocol (direct answer, dual output, timestamps, proactive
 * investigation). Shown in the Compliance window. */
export interface GepCheck {
  id: number | string;   // turn evaluators emit "GEP-1".."GEP-10"
  name: string;
  status: 'PASS' | 'FAIL' | 'PARTIAL' | 'N-A' | string;
  detail: string;
}

export interface GepTurn {
  query: string;
  timestamp: string;
  summary: string;
  checks: GepCheck[];
}

export interface GepTurnsResponse {
  success: boolean;
  data: { turns: GepTurn[]; total_turns: number } | null;
  error: string | null;
}

export async function getGepTurns(): Promise<GepTurnsResponse> {
  if (!window.bridge || typeof window.bridge.get_gep_turns !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_gep_turns (rebuild required).',
    };
  }
  try {
    const raw = await callSlotAsync(window.bridge as never, 'get_gep_turns', []);
    return JSON.parse(raw) as GepTurnsResponse;
  } catch (error) {
    console.error('Error fetching GEP turns:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Reasoning trace — for a decomposed question, WHY each sub-question was created
 * and WHY each conclusion follows from which evidence. Shown in the Compliance
 * window (GEP-8 Transparency, GEP-2 Traceability). */
export interface ReasoningEvidence {
  ref: string;
  note: string;
}

export interface ReasoningSubQuestion {
  id: string;
  q: string;
  why_created: string;
  conclusion: string;
  why_concluded: string;
  evidence: ReasoningEvidence[];
  status: string;
}

export interface ReasoningPremise {
  claim: string;
  verdict: string;
  why: string;
  evidence: ReasoningEvidence[];
}

export interface ReasoningTurn {
  query: string;
  timestamp: string;
  strategy: string;
  sub_questions: ReasoningSubQuestion[];
  premises: ReasoningPremise[];
  consolidation: string;
  knowledge_consulted: string[];
}

export interface ReasoningTurnsResponse {
  success: boolean;
  data: { turns: ReasoningTurn[]; total_turns: number } | null;
  error: string | null;
}

export async function getReasoningTurns(): Promise<ReasoningTurnsResponse> {
  if (!window.bridge || typeof window.bridge.get_reasoning_turns !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_reasoning_turns (rebuild required).',
    };
  }
  try {
    const raw = await callSlotAsync(window.bridge as never, 'get_reasoning_turns', []);
    return JSON.parse(raw) as ReasoningTurnsResponse;
  } catch (error) {
    console.error('Error fetching reasoning turns:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Chain-of-custody Evidence Seals — one per LLM payload — proving exactly
 * which bytes the model saw (SHA-256 + token count + provenance + hash chain). */
export interface EvidenceRef {
  tool?: string;
  database?: string;
  table?: string;
  sql?: string;
  row_count?: number;
  rowids?: any[];
  source_path?: string;
  record_number?: number;
  computed_file_offsets?: { record_number: number; computed_file_offset: number; record_size: number }[];
  row_index_range?: number[];
}

/** Explicit character range of a cut within the original message:
 * which chars were kept (processed) vs dropped. */
export interface CutRange {
  unit: string;            // "chars"
  total: number;
  processed: [number, number];
  dropped: [number, number];
}

export interface CutDetail {
  action: string;
  message_id?: string;
  role?: string;
  iteration?: number | null;
  token_count: number;
  sha256: string;
  cut_range?: CutRange;
  // Dropped portion: bounded inline preview + full length/hash/sidecar.
  cut_content: string;
  cut_content_len?: number;
  cut_content_sha256?: string;
  cut_content_sidecar?: string | null;
  // Surviving portion: bounded inline preview + full length/hash/sidecar.
  processed_content?: string;
  processed_content_len?: number;
  processed_content_sha256?: string;
  processed_content_sidecar?: string | null;
  processed_file_offsets?: any[];
  dropped_file_offsets?: any[];
}

/** A cut_detail flattened with its parent seal's context, for the dedicated
 * "Processed vs Dropped Payload" Compliance section. */
export interface FlatCutDetail extends CutDetail {
  seq?: number;
  timestamp?: string;
  phase?: string;
  query?: string;
  model?: string;
  // Set for synthesized entries: 'assembly_budget' (system prompt / RAG / history
  // budget trims) or 'refused' (the message the Eye refused to send).
  source?: string;
  payload_sha256?: string;
  payload_sidecar?: string | null;
  max_context_tokens?: number;
}

export interface PayloadCutDetailsResponse {
  success: boolean;
  data: { cuts: FlatCutDetail[]; total: number } | null;
  error: string | null;
}

/** Full dropped/processed bytes for one cut, fetched on demand from its
 * sidecar file (when the inline preview was bounded). */
export interface DroppedPayloadFullResponse {
  success: boolean;
  data: { sha256: string; len: number; content: string } | null;
  error: string | null;
}

export interface PayloadSeal {
  seq: number;
  timestamp: string;
  phase: string;
  iteration: number | null;
  query: string;
  model: string;
  max_context_tokens: number;
  payload_tokens: number;
  truncated: boolean;
  payload_sha256: string;
  prev_seal_hash: string;
  seal_hash: string;
  evidence_refs: EvidenceRef[];
  cut_details?: CutDetail[];
}

export interface PayloadSealsResponse {
  success: boolean;
  data: { seals: PayloadSeal[]; total_seals: number; chain_valid: boolean } | null;
  error: string | null;
}

export async function getPayloadSeals(): Promise<PayloadSealsResponse> {
  if (!window.bridge || typeof window.bridge.get_payload_seals !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_payload_seals (rebuild required).',
    };
  }
  try {
    const raw = await window.bridge.get_payload_seals();
    return JSON.parse(raw) as PayloadSealsResponse;
  } catch (error) {
    console.error('Error fetching payload seals:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Chain-of-custody audit events — every context-integrity decision the Eye
 * made (evidence preservation, self-heal summarize/drop, pin/unpin, hard
 * refusals). Backed by EYE_Logs/truncation_audit.log. */
export interface TruncationEvent {
  timestamp: string;
  action: string;   // PRESERVED | SUMMARIZED | TRUNCATED | PINNED | UNPINNED | REFUSED_OVERFLOW
  id: string;
  tokens: number;
  reason: string;
  hash: string;
  metadata: Record<string, any>;
}

export interface TruncationEventsResponse {
  success: boolean;
  data: { events: TruncationEvent[]; counts: Record<string, number>; total: number } | null;
  error: string | null;
}

export async function getTruncationEvents(): Promise<TruncationEventsResponse> {
  if (!window.bridge || typeof window.bridge.get_truncation_events !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_truncation_events (rebuild required).',
    };
  }
  try {
    const raw = await window.bridge.get_truncation_events();
    return JSON.parse(raw) as TruncationEventsResponse;
  } catch (error) {
    console.error('Error fetching truncation events:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Every per-payload cut (summarize / drop / tool-output cap) flattened across
 * all seals, for the dedicated "Processed vs Dropped Payload" section. */
export async function getPayloadCutDetails(): Promise<PayloadCutDetailsResponse> {
  if (!window.bridge || typeof window.bridge.get_payload_cut_details !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_payload_cut_details (rebuild required).',
    };
  }
  try {
    const raw = await window.bridge.get_payload_cut_details();
    return JSON.parse(raw) as PayloadCutDetailsResponse;
  } catch (error) {
    console.error('Error fetching payload cut details:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Fetch the COMPLETE dropped/processed bytes for one cut from its sidecar,
 * keyed by the content SHA-256 recorded on the cut detail. */
export async function getDroppedPayloadFull(sha256: string): Promise<DroppedPayloadFullResponse> {
  if (!window.bridge || typeof window.bridge.get_dropped_payload_full !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_dropped_payload_full (rebuild required).',
    };
  }
  try {
    const raw = await window.bridge.get_dropped_payload_full(sha256);
    return JSON.parse(raw) as DroppedPayloadFullResponse;
  } catch (error) {
    console.error('Error fetching dropped payload:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/** Fetch the COMPLETE sent payload (system prompt + history + tools + user
 * message) for one seal, keyed by its payload SHA-256. The backend decompresses
 * older (zstd/gzip) sidecars transparently. */
export async function getSealedPayloadFull(sha256: string): Promise<DroppedPayloadFullResponse> {
  if (!window.bridge || typeof window.bridge.get_sealed_payload_full !== 'function') {
    return {
      success: false,
      data: null,
      error: 'Bridge does not expose get_sealed_payload_full (rebuild required).',
    };
  }
  try {
    const raw = await window.bridge.get_sealed_payload_full(sha256);
    return JSON.parse(raw) as DroppedPayloadFullResponse;
  } catch (error) {
    console.error('Error fetching sealed payload:', error);
    return {
      success: false,
      data: null,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

/**
 * Update the token budget allocation.
 * 
 * @param budgetJson JSON string with new budget allocation
 * @returns Promise resolving to JSON string with operation result
 */
export async function updateTokenBudget(budgetJson: string): Promise<string> {
  if (!window.bridge) {
    throw new Error('Bridge not initialized. Call initializeBridge() first.');
  }

  try {
    const response = await window.bridge.update_token_budget(budgetJson);
    return response;
  } catch (error) {
    console.error('Error updating token budget:', error);
    throw error;
  }
}

/**
 * Signal listener callback for truncation warnings
 */
export type TruncationWarningCallback = (warningJson: string) => void;

/**
 * Storage for truncation warning listeners
 */
const truncationWarningListeners: TruncationWarningCallback[] = [];

/**
 * Register a callback for truncation_warning signal.
 * 
 * @param callback Function to call when truncation warning is emitted
 * @returns Unsubscribe function
 */
export function onTruncationWarning(callback: TruncationWarningCallback): () => void {
  truncationWarningListeners.push(callback);
  return () => {
    const index = truncationWarningListeners.indexOf(callback);
    if (index > -1) {
      truncationWarningListeners.splice(index, 1);
    }
  };
}
