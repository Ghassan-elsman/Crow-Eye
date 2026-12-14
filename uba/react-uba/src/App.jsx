import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useBridge } from './hooks/useBridge.js'
import EmptyState from './components/EmptyState.jsx'
import AnalysisProgress from './components/AnalysisProgress.jsx'
import TopBar from './components/TopBar.jsx'
import FilterBar from './components/FilterBar.jsx'
import StorylineView from './components/StorylineView.jsx'
import ActivityMapView from './components/ActivityMapView.jsx'
import SignInsView from './components/SignInsView.jsx'
import CoveragePanel from './components/CoveragePanel.jsx'
import RulesView from './components/RulesView.jsx'
import EvidenceModal from './components/EvidenceModal.jsx'
import { AgentActivityView, TimeInFrontView } from './components/AgentActivity.jsx'
import { TimeContext } from './timeContext.js'
import { EditionContext, START_EDITION, editionOf } from './edition.js'
import { DEFAULT_PREF, normalisePref } from './timepref.js'
import { EMPTY_FILTERS, openDriversFilters } from './filters.js'
import { OPENING_MAX_MS, gateHeld, newestOnly, readNewest } from './opening.js'

// Views of the full edition live in ./components/private/ and are found at
// build time where the folder is present; the desktop's copy builds without
// them (edition.js). Each names the view id it opens under (VIEW_ID).
const EDITION_VIEWS = import.meta.glob('./components/private/*.jsx', { eager: true })
const editionView = (id) => {
  const mod = Object.values(EDITION_VIEWS).find((m) => m && m.VIEW_ID === id)
  return (mod && mod.default) || null
}
const DriversView = editionView('drivers')

// The filter state lives in ./filters.js (EMPTY_FILTERS, the tiles, the Who
// drove it opener, the filter bar's chips and Reset all), one place for it.

// An initial filter from the bridge (getInitialFilter / initialFilterChanged:
// the Behaviour Results view's "Open in User Behavior") as a filter state.
// Everything else starts clear, oldest first, so the window reads as the
// story of that person in that time range.
function filtersFromInitial(f) {
  return {
    ...EMPTY_FILTERS,
    actor_sids: Array.isArray(f.actor_sids) ? f.actor_sids.filter(Boolean) : [],
    actors: Array.isArray(f.actors) ? f.actors : [],
    start: f.start || '',
    end: f.end || '',
    order: 'asc',
  }
}

// The opening screen's words while the first view is drawn under it: the
// analysis screen itself, full, so nothing moves between the two.
const OPENING = { percent: 100, label: 'Opening the newest day…' }
// A view that never says it is ready is shown anyway after this long.

export default function App() {
  const { bridge, callBridge, callAsync, isLoading, isDev } = useBridge()
  const [status, setStatus] = useState(null)
  const [phase, setPhase] = useState({ percent: 0, label: 'Starting…' })
  const [summary, setSummary] = useState(null)
  // The unfiltered summary, kept so the day rail always shows the WHOLE case.
  // Built from the filtered one it would collapse to the single selected day,
  // and picking a day would remove the means of picking another.
  const [baseSummary, setBaseSummary] = useState(null)
  const [users, setUsers] = useState([])
  const [apps, setApps] = useState([])
  const [rules, setRules] = useState([])
  const [sessionsReport, setSessionsReport] = useState(null)
  const [coverage, setCoverage] = useState(null)
  const [view, setView] = useState('storyline')
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [modalEventId, setModalEventId] = useState(null)
  // Rows of one source table, opened from the full edition's drivers tab (a mark, a program).
  const [modalRows, setModalRows] = useState(null)
  const [driversDay, setDriversDay] = useState('')
  // Bumped when the Behaviour Rule Creator saves or deletes a rule, so the
  // Rules view reads the list again.
  const [rulesVersion, setRulesVersion] = useState(0)
  // The time preference (display only; stored and sent times stay UTC) and
  // the evidence machine's zone, for every time on screen (timeContext.js).
  const [timePref, setTimePrefState] = useState(DEFAULT_PREF)
  const [machineTz, setMachineTz] = useState(null)
  // Which edition this is (getEdition, edition.js): full until the bridge
  // says slim
  const [edition, setEdition] = useState(START_EDITION)
  // The window opens straight into its first view (round D152-UBA6B): the
  // saved time preference and the case's zone are read before any view is
  // drawn, and the story stays under the opening screen until its Workday
  // is in, so no half-built layout shows on the way (it flashed the tiles
  // and the day strip, then the Workday pushed them down).
  const [prefReady, setPrefReady] = useState(false)
  const [opened, setOpened] = useState(false)
  const markOpened = useCallback(() => setOpened(true), [])
  const started = useRef(false)
  const rerunRef = useRef(null)
  // Where the current filter came from ("Behaviour Results: ..."), shown in
  // the filter bar until the analyst clears it. Cleared by any filter change
  // that removes the person and the time range.
  const [origin, setOrigin] = useState('')
  // The filters as they are now, for callbacks wired once (bridge signals,
  // the post-analysis refresh), and the last initial-filter seq applied.
  const filtersRef = useRef(EMPTY_FILTERS)
  const appliedSeq = useRef(0)
  const analysedRef = useRef(false)
  filtersRef.current = filters

  // Wire bridge signals
  useEffect(() => {
    if (!bridge) return
    if (bridge.analysisProgress)
      bridge.analysisProgress.connect((p, l) => setPhase({ percent: p, label: l }))
    if (bridge.analysisComplete)
      bridge.analysisComplete.connect(() => refreshAfterAnalysis())
    if (bridge.analysisError)
      bridge.analysisError.connect((e) => setPhase({ percent: 0, label: 'Error: ' + e, error: true }))
    // Another window asked again with a new filter (the window stays open).
    if (bridge.initialFilterChanged)
      bridge.initialFilterChanged.connect((json) => {
        let info = {}
        try { info = JSON.parse(json) || {} } catch { info = {} }
        applyInitialRef.current(info)
      })
    // The Behaviour Rule Creator (a Qt window) saved or deleted a rule.
    if (bridge.rulesChanged)
      bridge.rulesChanged.connect((json) => {
        let info = {}
        try { info = JSON.parse(json) || {} } catch { info = {} }
        setRulesVersion((v) => v + 1)
        if (info.rerun && rerunRef.current) rerunRef.current()
      })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bridge])

  // The saved time preference and the case's own zone: settings, not results,
  // so they are read before the analysis finishes.
  useEffect(() => {
    if (isLoading || isDev) return
    callBridge('getTimePref').then((p) => { if (p) setTimePrefState(normalisePref(p)) }).catch(() => {})
      .finally(() => setPrefReady(true))
    if (bridge && bridge.getEdition) {
      callBridge('getEdition', '{}').then((e) => setEdition(editionOf(e))).catch(() => {})
    }
    callAsync('getCaseTimeZone').then((tz) => {
      setMachineTz(tz && typeof tz === 'object' ? tz : { known: false, reason: 'The case time zone could not be read.' })
    }).catch(() => setMachineTz({ known: false, reason: 'The case time zone could not be read.' }))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isLoading, isDev])
  const setTimePref = useCallback((next) => {
    const p = normalisePref(next)
    setTimePrefState(p)
    callBridge('setTimePref', JSON.stringify(p)).catch(() => {})
  }, [callBridge])
  const timeValue = useMemo(() => ({ pref: timePref, machine: machineTz, setPref: setTimePref }),
    [timePref, machineTz, setTimePref])

  // Initial status
  useEffect(() => {
    if (isLoading) return
    if (isDev) { setStatus({ dev: true, parsed_data_available: false, databases: {} }); return }
    // An initial filter first, so the first summary and story are already
    // the filtered ones. Held in state while the analysis runs.
    callBridge('getInitialFilter').then((info) => { if (info) applyInitialRef.current(info) })
      .catch(() => {})
    callBridge('getStatus').then((s) => {
      setStatus(s)
      if (s && s.parsed_data_available && !s.analysis_done && !started.current) {
        started.current = true
        callBridge('startAnalysis')
      } else if (s && s.analysis_done) {
        refreshAfterAnalysis()
      }
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isLoading, isDev])

  const refreshAfterAnalysis = useCallback(async () => {
    analysedRef.current = true
    setStatus((prev) => ({ ...(prev || {}), analysis_done: true, parsed_data_available: true }))
    const lists = Promise.all([
      callBridge('getUsers'), callBridge('getApps'), callBridge('getRules'),
      // getSessions reads the registry/logs - run it off the GUI thread.
      callAsync('getSessions'), callBridge('getCoverage')])
    // Off Crow-Eye's GUI thread (uba_bridge ASYNC_SLOTS): 0.4-0.9 s on a real
    // case, kept by the bridge for a reopen. Asked now, behind the GUI-thread
    // reads above (the channel runs them in order), not after the lists come
    // back: the Workday waits on it (round D152-UBA6B).
    readSummary()
    const [u, a, r, sess, cov] = await lists
    if (u) setUsers(u.users || [])
    if (a) setApps(a.apps || [])
    if (r && !r.pending) setRules(r.rules || [])
    if (sess && !sess.pending) setSessionsReport(sess)
    if (cov) setCoverage(cov)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [callBridge, callAsync])

  // The whole case's summary. No answer (the slot raised) lifts the opening
  // screen at once and says so, with Retry: the Workday has no days to wait
  // for (round D152-UBA6B).
  // Only the newest read lands: a Retry overtaken by a new analysis (or by
  // the read after it) is dropped, so its failure never lifts the opening
  // screen of the reopen (round D152-UBA6C).
  const [summaryFailed, setSummaryFailed] = useState(false)
  const summaryReads = useRef(null)
  if (!summaryReads.current) summaryReads.current = newestOnly()
  const readSummary = useCallback(() => {
    setSummaryFailed(false)
    readNewest(summaryReads.current, () => callAsync('getSummary', JSON.stringify(EMPTY_FILTERS)), {
      failed: () => { setSummaryFailed(true); setOpened(true) },
      answer: (s) => { setBaseSummary(s); setSummary(s) },
    }).then((state) => {
      if (state === 'stale' || state === 'failed') return
      // A filter set before the analysis finished (an initial filter): its
      // own summary, after the whole-case one, so the tiles match the story.
      const f = filtersRef.current
      if (f !== EMPTY_FILTERS) refreshSummary(f)
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [callAsync])

  // The newest request wins: answers arrive off the GUI thread and out of
  // order when filters change quickly.
  const summarySeq = useRef(0)
  const refreshSummary = useCallback((f) => {
    const id = ++summarySeq.current
    callAsync('getSummary', JSON.stringify(f)).then((s) => {
      if (id === summarySeq.current && s && !s.pending) setSummary(s)
    })
  }, [callAsync])

  const onFiltersChange = useCallback((next) => {
    setFilters(next)
    refreshSummary(next)
    if (!(next.actor_sids || []).length && !next.start && !next.end) setOrigin('')
  }, [refreshSummary])

  // {"filter": {...} | null, "seq": n}: apply each seq once. A null filter
  // (the opener asked for no narrowing) clears what an earlier one set.
  const applyInitial = useCallback((info) => {
    if (!info || typeof info.seq !== 'number' || info.seq <= appliedSeq.current) return
    appliedSeq.current = info.seq
    const next = info.filter ? filtersFromInitial(info.filter) : EMPTY_FILTERS
    // Now, not at the next render: the post-analysis refresh may read it first.
    filtersRef.current = next
    setFilters(next)
    setOrigin(info.filter ? (info.filter.label || 'another window') : '')
    setView('storyline')
    if (analysedRef.current) refreshSummary(next)
  }, [refreshSummary])
  const applyInitialRef = useRef(applyInitial)
  applyInitialRef.current = applyInitial

  // A view that never says it is ready (a read that failed without an
  // answer) is shown anyway: the opening screen never stays for good.
  const analysed = Boolean(status && status.analysis_done)
  useEffect(() => {
    if (!analysed || opened) return undefined
    const t = setTimeout(() => setOpened(true), OPENING_MAX_MS)
    return () => clearTimeout(t)
  }, [analysed, opened])

  // From the Sign-ins view: narrow the story to one session's window and go
  // there, so "what happened while they were signed in" is one click.
  const focusWindow = useCallback((start, end) => {
    const next = { ...EMPTY_FILTERS, start, end, order: 'asc' }
    setFilters(next)
    refreshSummary(next)
    setView('storyline')
  }, [refreshSummary])

  // From the coverage panel: show only this rule's findings.
  // From the Rules view: analyse again with the switches as now saved. The
  // progress screen shows while it runs; analysisComplete brings the views back.
  const rerunAnalysis = useCallback(() => {
    setPhase({ percent: 0, label: 'Starting…' })
    setOpened(false)
    // a summary read still out belongs to the analysis being replaced
    if (summaryReads.current) summaryReads.current.cancel()
    setSummaryFailed(false)
    setStatus((prev) => ({ ...(prev || {}), analysis_done: false }))
    callBridge('rerunAnalysis')
  }, [callBridge])
  rerunRef.current = rerunAnalysis

  // From the drivers tab: the Activity Story narrowed to what a tile,
  // a bar or a cell counted - the same filter its number came from.
  const openDrivers = useCallback((patch) => {
    const next = openDriversFilters(filters, patch)
    setFilters(next)
    refreshSummary(next)
    setView('storyline')
  }, [filters, refreshSummary])

  // From the day summary's drivers line: that day on the drivers tab.
  const openDriversDay = useCallback((day) => {
    setDriversDay(day)
    setView('drivers')
  }, [])

  const focusRule = useCallback((ruleId) => {
    const next = { ...EMPTY_FILTERS, rules: [ruleId] }
    setFilters(next)
    refreshSummary(next)
    setView('storyline')
  }, [refreshSummary])

  if (isLoading || !status) {
    return <div className="center-screen"><p>Connecting…</p></div>
  }
  if (!status.parsed_data_available && !status.analysis_done) {
    return <EmptyState status={status} isDev={isDev} />
  }
  if (!status.analysis_done) {
    return <AnalysisProgress phase={phase} />
  }
  // The analysis is in; the time settings first (both answered while the
  // stored analysis loads), then the view drawn under the opening screen
  if (!isDev && !(prefReady && machineTz)) {
    return <AnalysisProgress phase={OPENING} />
  }
  // only the story waits for its Workday; any other view is drawn as it comes
  const gated = gateHeld({ opened, view })

  return (
    <TimeContext.Provider value={timeValue}>
    <EditionContext.Provider value={edition}>
    {gated && (
      <div className="opening-gate" data-ua="opening-gate"><AnalysisProgress phase={OPENING} /></div>
    )}
    <div className={'uba-app' + (gated ? ' is-opening' : '')} aria-hidden={gated || undefined}>
      <TopBar view={view} setView={setView} summary={summary} coverage={coverage}
        sessionsReport={sessionsReport} />
      {edition.slim && edition.note && (
        <p className="sentinel-note" data-sentinel-note="">{edition.note}</p>
      )}
      {view !== 'coverage' && view !== 'signins' && view !== 'rules' && (
        <FilterBar filters={filters} onChange={onFiltersChange} users={users}
          apps={apps} rules={rules} summary={summary} caseSummary={baseSummary} origin={origin}
          onClearOrigin={() => onFiltersChange({ ...filters, actor_sids: [], actors: [], start: '', end: '' })} />
      )}
      <div className="body">
        <div className="main">
          {summaryFailed && (
            <p className="empty-hint load-failed" data-ua="summary-failed">
              The case overview could not be read.
              <button type="button" className="retry-btn" onClick={readSummary}>Retry</button>
            </p>
          )}
          {view === 'storyline' && (
            <StorylineView filters={filters} summary={summary} callBridge={callBridge} callAsync={callAsync}
              railSummary={baseSummary || summary}
              opening={gated} onOpened={markOpened}
              sessions={sessionsReport ? sessionsReport.sessions : []}
              onFiltersChange={onFiltersChange}
              onOpenEvidence={setModalEventId}
              onOpenDrivers={openDrivers} onOpenDriversDay={openDriversDay} />
          )}
          {view === 'drivers' && DriversView && !edition.slim && (
            <DriversView summary={summary} filters={filters} callBridge={callBridge} callAsync={callAsync}
              onOpenStory={openDrivers} onOpenRows={setModalRows} initialDay={driversDay} />
          )}
          {view === 'agents' && (
            <AgentActivityView summary={baseSummary || summary} filters={filters} callAsync={callAsync}
              onOpenRows={setModalRows} />
          )}
          {view === 'in_front' && (
            <TimeInFrontView summary={baseSummary || summary} filters={filters} callAsync={callAsync}
              onOpenRows={setModalRows} />
          )}
          {view === 'map' && (
            <ActivityMapView summary={summary} onCellSelect={(f) => onFiltersChange({ ...filters, ...f })} />
          )}
          {view === 'signins' && (
            <SignInsView report={sessionsReport} onFocusWindow={focusWindow} />
          )}
          {view === 'coverage' && (
            <CoveragePanel coverage={coverage} rules={rules} onFocusRule={focusRule} />
          )}
          {view === 'rules' && (
            <RulesView callBridge={callBridge} onRerun={rerunAnalysis} refreshKey={rulesVersion} />
          )}
        </div>
      </div>
      {modalRows && (
        <EvidenceModal rows={modalRows} callBridge={callAsync || callBridge}
          onClose={() => setModalRows(null)} bridge={bridge} />
      )}
      {modalEventId && (
        <EvidenceModal eventId={modalEventId} callBridge={callAsync || callBridge}
          onClose={() => setModalEventId(null)} bridge={bridge} />
      )}
    </div>
    </EditionContext.Provider>
    </TimeContext.Provider>
  )
}
