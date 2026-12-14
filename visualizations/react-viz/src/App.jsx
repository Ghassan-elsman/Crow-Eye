import React, { useEffect, useMemo, useRef, useState } from 'react'
import { call, latest } from './bridge.js'
import HeatmapStack from './HeatmapStack.jsx'
import OverviewPanel from './OverviewPanel.jsx'
import DayActivitySection from './DayActivitySection.jsx'
import DateDropdown from './DateDropdown.jsx'
import { IconDatabase } from './Icons.jsx'
import InsightPanel from './InsightPanel.jsx'
import AppDetailPanel from './AppDetailPanel.jsx'
import LoadingOverlay, { LoadingScreen } from './LoadingOverlay.jsx'
import { usePending, useLoadingScreens, useLoadError } from './loading.js'


const INSIGHT_TITLE = {
  netSkew: 'Applications that sent far more than they received',
  oneDay: 'Applications seen on one day only',
}
const INSIGHT_HINT = {
  netSkew: 'Most software receives more than it sends. The reverse is the shape of an upload - a backup client, a sync agent, or data leaving the machine. Open an application for its per-hour traffic and the accounts it ran under.',
  oneDay: 'An application SRUM recorded on a single day. Installers and update packages look like this; so does something that ran once, did its work, and was removed.',
}

export default function App() {
  const [bounds, setBounds] = useState(null)
  // A failed bridge call used to be swallowed by a .catch() that
  // substituted empty data, so "the query failed" and "this case has
  // no data" looked identical on screen.
  const [loadMsg, setLoadMsg] = useState('')
  const [terms, setTerms] = useState([])
  const [mode, setMode] = useState('or')
  const [range, setRange] = useState({ start: '', end: '' })
  const [draft, setDraft] = useState('')

  const [heatmaps, setHeatmaps] = useState(null)
  const [overview, setOverview] = useState(null)
  const [overviewLoading, setOverviewLoading] = useState(true)

  const [selectedDay, setSelectedDay] = useState(null)
  const [companion, setCompanion] = useState(null)
  const [dayActivity, setDayActivity] = useState(null)
  const [dayLoading, setDayLoading] = useState(false)

  const [selectedApp, setSelectedApp] = useState(null)
  // The period the app modal should cover. An insight spans the whole filter,
  // a heat-map cell is one day; null means "the selected day".
  const [appRange, setAppRange] = useState(null)
  const [appDetail, setAppDetail] = useState(null)
  const [appDetailLoading, setAppDetailLoading] = useState(false)
  const [openInsight, setOpenInsight] = useState(null)

  // One count of what is in flight drives the loading screens (loading.js),
  // in place of a flag per request that each switched the overlay off on
  // its own. `firstDay` holds the default day's place from the moment the
  // strip is asked for, so the strip answering does not end the load before
  // the day under it has started.
  const [busy, begin] = usePending()
  const firstDay = useRef(null)
  const { booting, overlay, hold } = useLoadingScreens(busy, !!(bounds && heatmaps))
  // Retry runs again what failed: the main loads (reloadKey), or the side
  // call that recorded its own rerun with setLoadErr(message, rerun).
  const [loadErr, setLoadErr, retry, reloadKey] = useLoadError(hold)
  // A side panel (a record's detail) that failed loads again on Retry:
  // its effect depends on sideTry.
  const [sideTry, setSideTry] = useState(0)
  const sideRetry = () => setSideTry((k) => k + 1)

  const debounce = useRef(null)
  const filterArgs = useMemo(() => ({ terms, mode, ...range }), [terms, mode, range])
  const activeDays = useMemo(
    () => new Set((heatmaps?.combined || []).filter(d => d.value > 0).map(d => d.day)),
    [heatmaps])

  // Bounds once; again only on a Retry after they failed. A failure leaves
  // bounds unset, so the first-load screen says so and offers Retry.
  useEffect(() => {
    if (bounds) return
    const end = begin('bounds')
    call('getSrumBounds').then((b) => {
      setBounds(b)
      if (b?.minDate) setRange({ start: b.minDate, end: b.maxDate })
    }).catch((e) => { setLoadErr(String(e && e.message || e) || 'that query failed') }).finally(end)
  }, [reloadKey])

  // heatmaps + overview reload on filter change
  useEffect(() => {
    if (bounds && !bounds.hasData) { setOverviewLoading(false); return }
    // Wait for bounds: they set the range, and loading before them read
    // the whole case once for nothing and then again for the range.
    if (!bounds) return
    const endHeat = begin('heatmaps')
    const endOverview = begin('overview')
    // The default day loads with the strip, under the same screen.
    if (!selectedDay) firstDay.current = begin('day')
    let fired = false
    setOverviewLoading(true)
    setLoadErr('')
    setLoadMsg('Re-reading the case for this range…')
    clearTimeout(debounce.current)
    debounce.current = setTimeout(() => {
      fired = true
      latest('getSrumHeatmaps', JSON.stringify({ ...filterArgs }))
        .then(setHeatmaps).catch((e) => { setHeatmaps({ providers: {}, combined: [] }); setLoadErr(String(e && e.message || e) || 'that query failed') }).finally(endHeat)
      latest('getSrumOverview', JSON.stringify({ ...filterArgs }))
        .then(setOverview).catch((e) => { setOverview(null); setLoadErr(String(e && e.message || e) || 'that query failed') }).finally(() => { setOverviewLoading(false); endOverview() })
    }, 180)
    return () => {
      clearTimeout(debounce.current)
      if (!fired) { endHeat(); endOverview() }
    }
  }, [filterArgs, bounds, reloadKey])

  // Open on the most recent activity: the last cell that carries anything.
  // The strip scrolls to its recent end, so a selection from years back would
  // leave the panel below describing a period that is not on screen.
  useEffect(() => {
    if (!heatmaps || selectedDay) return
    const latest = [...(heatmaps.combined || [])].reverse().find(d => d.value > 0) || (heatmaps.combined || [])[(heatmaps.combined || []).length - 1]
    if (latest) setSelectedDay(latest.day)
    else if (firstDay.current) { firstDay.current(); firstDay.current = null }
  }, [heatmaps])

  // day detail + day activity when the selected day or filters change
  useEffect(() => {
    if (!selectedDay) { setCompanion(null); setDayActivity(null); return }
    firstDay.current = null
    const end = begin('day')
    setDayLoading(true)
    setLoadMsg('Loading the selected period…')
    Promise.all([
      latest('getSrumDayDetail', JSON.stringify({ day: selectedDay, ...filterArgs })).then(setCompanion),
      latest('getSrumDayActivity', JSON.stringify({ day: selectedDay, topN: 40, ...filterArgs })).then(setDayActivity),
    ]).catch((e) => setLoadErr(String(e && e.message || e) || 'that query failed'))
      .finally(() => { setDayLoading(false); end() })
  }, [selectedDay, filterArgs, reloadKey])

  // App modal, scoped to whatever period opened it.
  //
  // `appRange` is null when the app was opened from something that spans the
  // whole filter rather than one cell - an insight tile. Scoping that to the
  // selected day would open an empty modal underneath a tile that had just
  // counted records across months, so the range the tile used wins.
  useEffect(() => {
    if (!selectedApp) { setAppDetail(null); return }
    setAppDetailLoading(true)
    const scope = appRange || { start: selectedDay, end: selectedDay }
    latest('getSrumAppDetail', JSON.stringify({ app: selectedApp, ...scope, terms, mode }))
      .then(setAppDetail)
      .catch((e) => { setAppDetail(null); setLoadErr(String(e && e.message || e) || 'that query failed', sideRetry) })
      .finally(() => setAppDetailLoading(false))
  }, [selectedApp, appRange, selectedDay, terms, mode, sideTry])

  function addTerm(e) {
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault()
      const t = draft.trim().replace(/,$/, '')
      if (t && !terms.includes(t)) setTerms([...terms, t])
      setDraft('')
    } else if (e.key === 'Backspace' && !draft && terms.length) setTerms(terms.slice(0, -1))
  }

  if (bounds && !bounds.hasData) {
    return (
      <div className="app empty-state"><div>
        <div className="empty-icon"><IconDatabase size={54} /></div>
        <h2>No SRUM data in this case</h2>
        <p>Parse SRUM for the current case, then reopen this chart.</p>
      </div></div>
    )
  }

  // One polished loading screen for the whole initial load — until bounds, the
  // first heat-maps and the default day are in — instead of flashing a
  // half-built dashboard. If the bounds fail it says so, with Retry.
  if (booting) {
    return (
      <LoadingScreen brand={['SRUM', 'activity']} message="Reading SRUM providers…"
        error={bounds === null && !busy ? loadErr : ''} onRetry={retry} />
    )
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">SRUM</span>
          <span className="brand-title">activity</span>
          {bounds?.minDate && <span className="brand-range">{bounds.minDate} &rarr; {bounds.maxDate}</span>}
        </div>
        <div className="filters inline">
          <div className="search">
            {terms.map(t => (
              <span className="chip" key={t}>{t}<button onClick={() => setTerms(terms.filter(x => x !== t))}>&times;</button></span>
            ))}
            <input value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={addTerm}
              placeholder={terms.length ? '' : 'Search apps, paths, users…'} />
          </div>
          {terms.length > 1 && (
            <div className="mode-toggle">
              <button className={mode === 'or' ? 'on' : ''} onClick={() => setMode('or')}>ANY</button>
              <button className={mode === 'and' ? 'on' : ''} onClick={() => setMode('and')}>ALL</button>
            </div>
          )}
          {bounds?.minDate && (
            <DateDropdown bounds={bounds} activeDays={activeDays} range={range} onChange={setRange} />
          )}
        </div>
      </header>

      <div className="dash">
        <LoadingOverlay show={overlay} error={loadErr} onRetry={retry}
          brand={['SRUM', 'activity']}
          message={loadMsg} />
        <div className="dash-left">
          <section className="hm-section">
            <HeatmapStack heatmaps={heatmaps} selectedDay={selectedDay}
              onSelect={(d) => { setSelectedApp(null); setAppRange(null); setSelectedDay(d) }} />
          </section>

          <DayActivitySection
            day={selectedDay} activity={dayActivity} companion={companion} loading={dayLoading}
            selectedApp={selectedApp}
            onSelectApp={(a) => { setAppRange(null); setSelectedApp(a) }} />
        </div>

        <aside className="dash-right">
          <OverviewPanel overview={overview} loading={overviewLoading}
            onOpenApp={(a) => { setAppRange(null); setSelectedApp(a) }}
            onOpenInsight={setOpenInsight} />
        </aside>
      </div>

      {/* Both modals live here, not in DayActivitySection: that section returns
          early when no day is selected, so an insight opened with nothing
          selected would set the state and render nothing at all. */}
      {selectedApp && (
        <div className="modal-overlay" onClick={() => setSelectedApp(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <AppDetailPanel app={selectedApp} detail={appDetail} loading={appDetailLoading}
              onClose={() => setSelectedApp(null)} />
          </div>
        </div>
      )}

      {openInsight && overview?.insights?.[openInsight] ? (
        <InsightPanel
          title={INSIGHT_TITLE[openInsight] || 'Insight'}
          hint={INSIGHT_HINT[openInsight]}
          data={overview.insights[openInsight]}
          onOpen={(app) => {
            setOpenInsight(null)
            // An insight counted records across the whole filter, so the modal
            // it opens has to cover that - scoping it to the selected cell
            // would show an empty profile under a tile that just counted rows.
            setAppRange({ start: range.start, end: range.end })
            setSelectedApp(app)
          }}
          onClose={() => setOpenInsight(null)} />
      ) : null}
    </div>
  )
}
