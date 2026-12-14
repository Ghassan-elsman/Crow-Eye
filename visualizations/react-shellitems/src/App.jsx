import React, { useEffect, useMemo, useRef, useState } from 'react'
import { call, latest } from './bridge.js'
import SourceTimeline from './SourceTimeline.jsx'
import OverviewPanel from './OverviewPanel.jsx'
import DaySection from './DaySection.jsx'
import DateDropdown from './DateDropdown.jsx'
import { SOURCES, LOCATIONS, SOURCE_LABEL } from './format.js'
import { IconDatabase } from './Icons.jsx'
import InsightPanel from './InsightPanel.jsx'
import ItemDetailPanel from './ItemDetailPanel.jsx'
import LoadingOverlay, { LoadingScreen } from './LoadingOverlay.jsx'
import { usePending, useLoadingScreens, useLoadError } from './loading.js'
import HourDetailPanel from './HourDetailPanel.jsx'
import AllItemsSection from './AllItemsSection.jsx'


const INSIGHT_TITLE = {
  network: 'Places browsed on a network share',
  removable: 'Places browsed on removable or other volumes',
  macMismatch: 'Shellbags whose FAT time disagrees with the registry write',
}
const INSIGHT_HINT = {
  network: 'Folders the user navigated to over the network. Shell items record where someone looked, not only what they opened.',
  removable: 'Navigation on a volume that was not the system disk - corroborate with the device history below.',
  macMismatch: 'The folder time stored inside the shellbag does not match when the registry key was written. Worth reading carefully: it can be ordinary (a copied folder keeps its own times) or it can be tampering.',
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
  const [source, setSource] = useState('')
  const [location, setLocation] = useState('')
  const [volume, setVolume] = useState('')

  const [timeline, setTimeline] = useState(null)
  const [overview, setOverview] = useState(null)
  const [ovLoading, setOvLoading] = useState(true)

  const [selectedDay, setSelectedDay] = useState(null)
  const [dayDetail, setDayDetail] = useState(null)
  const [dayLoading, setDayLoading] = useState(false)
  const [dayActivity, setDayActivity] = useState(null)

  const [openItem, setOpenItem] = useState(null)
  const [openInsight, setOpenInsight] = useState(null)
  const [openHour, setOpenHour] = useState(null)
  const [itemDetail, setItemDetail] = useState(null)
  const [itemLoading, setItemLoading] = useState(false)

  // The table whose Charts button opened (or re-focused) the dashboard. It is
  // HIGHLIGHTED, not filtered: every source stays on the one strip, so the
  // user-activity sources are read together. "Show only" filters on request.
  const [focusSrc, setFocusSrc] = useState('')

  // One count of what is in flight drives the loading screens (loading.js),
  // in place of a flag per request that each switched the overlay off on
  // its own. `firstDay` holds the default day's place from the moment the
  // strip is asked for, so the strip answering does not end the load before
  // the day under it has started.
  const [busy, begin] = usePending()
  const firstDay = useRef(null)
  const { booting, overlay, hold } = useLoadingScreens(busy, !!(bounds && timeline))
  // Retry runs again what failed: the main loads (reloadKey), or the side
  // call that recorded its own rerun with setLoadErr(message, rerun).
  const [loadErr, setLoadErr, retry, reloadKey] = useLoadError(hold)
  // A side panel (a record's detail) that failed loads again on Retry:
  // its effect depends on sideTry.
  const [sideTry, setSideTry] = useState(0)
  const sideRetry = () => setSideTry((k) => k + 1)

  const debounce = useRef(null)
  const filterArgs = useMemo(() => ({ terms, mode, ...range, source, location, volume }), [terms, mode, range, source, location, volume])

  // Opened from a table's Charts button: start on that table's source.
  useEffect(() => {
    // Not a data query: if it fails the dashboard simply opens unfiltered,
    // so it is logged rather than raised as a load error over the data.
    (async () => {
      try {
        const f = await call('getShellItemsFocus')
        if (f?.source) setFocusSrc(f.source)
      } catch (e) { console.warn('[shellitems] focus source unavailable', e) }
    })()
    // A second Charts click re-focuses this window instead of opening another
    // (ShellItemsDialog.set_focus runs this).
    window.__crowFocus = (src) => { setSource(''); setFocusSrc(src || '') }
    return () => { delete window.__crowFocus }
  }, [])

  // Bounds once; again only on a Retry after they failed. A failure leaves
  // bounds unset, so the first-load screen says so and offers Retry.
  useEffect(() => {
    if (bounds) return
    const end = begin('bounds')
    call('getShellItemsBounds').then((b) => {
      setBounds(b)
      if (b?.minDate) setRange({ start: b.minDate, end: b.maxDate })
    }).catch((e) => { setLoadErr(String(e && e.message || e) || 'that query failed') }).finally(end)
  }, [reloadKey])

  useEffect(() => {
    if (bounds && !bounds.hasData) { setOvLoading(false); return }
    if (!bounds) return
    const endTl = begin('timeline')
    const endOv = begin('overview')
    // The default day loads with the strip, under the same screen.
    if (!selectedDay) firstDay.current = begin('day')
    let fired = false
    setOvLoading(true)
    setLoadErr('')
    setLoadMsg('Re-reading the case for this range…')
    clearTimeout(debounce.current)
    debounce.current = setTimeout(() => {
      fired = true
      latest('getShellItemsTimeline', JSON.stringify(filterArgs)).then(setTimeline).catch((e) => { setTimeline({ sources: {}, combined: [] }); setLoadErr(String(e && e.message || e) || 'that query failed') }).finally(endTl)
      latest('getShellItemsOverview', JSON.stringify(filterArgs)).then(setOverview).catch((e) => { setOverview(null); setLoadErr(String(e && e.message || e) || 'that query failed') }).finally(() => { setOvLoading(false); endOv() })
    }, 180)
    return () => {
      clearTimeout(debounce.current)
      if (!fired) { endTl(); endOv() }
    }
  }, [filterArgs, bounds, reloadKey])

  useEffect(() => {
    if (!timeline || selectedDay) return
  // Open on the most recent activity: the last cell that carries anything.
  // The strip scrolls to its recent end, so a selection from years back would
  // leave the panel below describing a period that is not on screen.
    const latest = [...(timeline.combined || [])].reverse().find(d => d.value > 0) || (timeline.combined || [])[(timeline.combined || []).length - 1]
    if (latest) setSelectedDay(latest.day)
    else if (firstDay.current) { firstDay.current(); firstDay.current = null }
  }, [timeline])

  useEffect(() => {
    if (!selectedDay) { setDayDetail(null); setDayActivity(null); return }
    firstDay.current = null
    const end = begin('day')
    setDayLoading(true)
    setLoadMsg('Loading the selected period…')
    const detail = latest('getShellItemsDayDetail', JSON.stringify({ day: selectedDay, ...filterArgs })).then(setDayDetail).catch((e) => setLoadErr(String(e && e.message || e) || 'that query failed')).finally(() => setDayLoading(false))
    const activity = latest('getShellItemsDayActivity', JSON.stringify({ day: selectedDay, ...filterArgs })).then(setDayActivity).catch((e) => { setDayActivity(null); setLoadErr(String(e && e.message || e) || 'that query failed') })
    Promise.all([detail, activity]).finally(end)
  }, [selectedDay, filterArgs, reloadKey])

  useEffect(() => {
    if (openItem === null || openItem === undefined) { setItemDetail(null); return }
    setItemLoading(true)
    latest('getShellItemsItemDetail', JSON.stringify({ id: openItem })).then(setItemDetail).catch((e) => setLoadErr(String(e && e.message || e) || 'that query failed', sideRetry)).finally(() => setItemLoading(false))
  }, [openItem, sideTry])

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
        <h2>No shell-item or registry activity data in this case</h2>
        <p>Parse the Registry for the current case (Shellbags, RecentDocs, the ComDlg32 MRUs…), then reopen this chart.</p>
      </div></div>
    )
  }

  if (booting) {
    return (
      <LoadingScreen brand={['USER ACTIVITY', 'shell items & registry']}
        message="Reading what the user browsed, opened and ran…"
        error={bounds === null && !busy ? loadErr : ''} onRetry={retry} />
    )
  }

  const activeDays = new Set((timeline.combined || []).map(c => c.day))

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">USER ACTIVITY</span>
          <span className="brand-title">shell items &amp; registry</span>
          {bounds?.minDate && <span className="brand-range">{bounds.minDate} &rarr; {bounds.maxDate}</span>}
        </div>
        <div className="filters inline">
          <div className="search">
            {terms.map(t => (
              <span className="chip" key={t}>{t}<button onClick={() => setTerms(terms.filter(x => x !== t))}>&times;</button></span>
            ))}
            <input value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={addTerm}
              placeholder={terms.length ? '' : 'Search target, path, user, volume…'} />
          </div>
          {terms.length > 1 && (
            <div className="mode-toggle">
              <button className={mode === 'or' ? 'on' : ''} onClick={() => setMode('or')}>ANY</button>
              <button className={mode === 'and' ? 'on' : ''} onClick={() => setMode('and')}>ALL</button>
            </div>
          )}
          <select className="vol-select" value={source} onChange={e => setSource(e.target.value)}>
            <option value="">All sources</option>
            {SOURCES.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
          </select>
          <select className="vol-select" value={location} onChange={e => setLocation(e.target.value)}>
            <option value="">All locations</option>
            {LOCATIONS.map(l => <option key={l.key} value={l.key}>{l.label}</option>)}
          </select>
          {(bounds.volumes || []).length > 1 && (
            <select className="vol-select" value={volume} onChange={e => setVolume(e.target.value)}>
              <option value="">All volumes</option>
              {bounds.volumes.map(v => <option key={v} value={v}>{v}</option>)}
            </select>
          )}
          {bounds?.minDate && (
            <DateDropdown bounds={{ minDate: bounds.minDate, maxDate: bounds.maxDate }} activeDays={activeDays} range={range} onChange={setRange} />
          )}
        </div>
      </header>

      <div className="dash">
        <LoadingOverlay show={overlay} error={loadErr} onRetry={retry}
          brand={['USER ACTIVITY', 'shell items & registry']}
          message={loadMsg} />
        <div className="dash-left">
          <section className="hm-section">
            {focusSrc && (
              <div className="focus-banner">
                <span>
                  Opened from <b>{SOURCE_LABEL[focusSrc] || focusSrc}</b>
                  {(timeline?.sources?.[focusSrc]?.max || 0) > 0
                    ? ' - highlighted below, with every other source on the same timeline.'
                    : ' - it has no dated items in this range; its rows are listed under All items.'}
                </span>
                {source !== focusSrc
                  ? <button className="focus-btn" onClick={() => setSource(focusSrc)}>Show only {SOURCE_LABEL[focusSrc] || focusSrc}</button>
                  : <button className="focus-btn" onClick={() => setSource('')}>Show all sources</button>}
                <button className="focus-btn ghost" onClick={() => setFocusSrc('')}>Clear highlight</button>
              </div>
            )}
            <SourceTimeline timeline={timeline} selectedDay={selectedDay} focus={focusSrc}
              onSelectDay={(d) => { setOpenItem(null); setSelectedDay(d) }} />
          </section>

          <DaySection day={selectedDay} detail={dayDetail} loading={dayLoading} activity={dayActivity}
            onOpenItem={setOpenItem} onPickHour={setOpenHour} />

          <AllItemsSection filterArgs={filterArgs} onOpenItem={setOpenItem} />
        </div>

        {/* The detail modal used to live inside DaySection, which returns
            early when no day is selected - so opening a record from an
            insight closed the insight panel and showed nothing at all. It
            is not part of a day, so it renders here. */}
        {openItem !== null && openItem !== undefined && (
          <div className="modal-overlay" onClick={() => setOpenItem(null)}>
            <div className="modal-card" onClick={(e) => e.stopPropagation()}>
              <ItemDetailPanel detail={itemDetail} loading={itemLoading} onClose={() => setOpenItem(null)} />
            </div>
          </div>
        )}

        {openHour !== null && (
          <div className="modal-overlay" onClick={() => setOpenHour(null)}>
            <div className="modal-card" onClick={(e) => e.stopPropagation()}>
              <HourDetailPanel hour={openHour} day={selectedDay} detail={dayDetail}
                onOpenItem={(id) => { setOpenHour(null); setOpenItem(id) }}
                onClose={() => setOpenHour(null)} />
            </div>
          </div>
        )}

        {openInsight && overview?.insights?.[openInsight] ? (
          <InsightPanel
            title={INSIGHT_TITLE[openInsight] || 'Insight'}
            hint={INSIGHT_HINT[openInsight]}
            data={overview.insights[openInsight]}
            onOpen={(id) => { setOpenInsight(null); setOpenItem(id) }}
            onClose={() => setOpenInsight(null)} />
        ) : null}

        <aside className="dash-right">
          <OverviewPanel overview={overview} loading={ovLoading}
            onOpenInsight={setOpenInsight}
            emptyNotes={bounds?.emptyNotes} sourceErrors={bounds?.sourceErrors} />
        </aside>
      </div>
    </div>
  )
}
