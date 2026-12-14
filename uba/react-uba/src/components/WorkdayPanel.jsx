import { useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { useTime } from '../timeContext.js'
import { useEdition } from '../edition.js'
import { HELD_STYLE } from '../styles/tokens.js'
import { word } from '../editionParts.js'
import { editionPart } from '../editionViews.js'
import { fmtDay, ZONES, CLOCKS } from '../timepref.js'
import { readOutcome, workdaySettled, workdayRead, WORKDAY_IDLE } from '../opening.js'
import {
  kindColours, stripWindow, xOf, clockAt, shareText, printHtml, generatedWords, workdayDays, stepDay,
  workTimeMethod, GENERATED_BY, workdayPerson, mineZone, secondsWords, durationWords, appActiveWords,
} from '../workday.js'

// THE WORKDAY (round WD, 2026-11-12): the day told as a working day, at the
// top of the Activity Story. It replaces "The day in short" and keeps its
// numbers. The words are the engine's (uba/engine/workday.py, getWorkday):
// actual work time, the time in each app by kind of work, the web, the files,
// then what is worth a look, and (the full edition) the computer's line.
//
// Its zone is the UBA window's one zone (the filter bar's Time choice, round
// D152-UBATIME3): machine time by default, and switching it here switches it
// for every view of the window (the story, Replay, Time in front and the AI
// agent page). Its clock is its own, AM/PM by default. Every sentence opens the
// story filter it stands for. Copy summary gives the plain text; Save as PDF
// and Print give a one-page view of the summary only (through the window, Qt).
//
// No flex `gap` anywhere: QtWebEngine's Chromium 83 predates it.

// What the Workday's times measure (round UBA-R4, revision 7, R7-10): its
// working time, never the story's time in front; workday.py MEASURE_WORDS
const WORKDAY_MEASURE = 'working time, from keyboard and mouse'

const FAMILY_ORDER = ['security', 'signin', 'data', 'unusual']
// Who it was (round 6, one count): Windows' own work and the applications'
// own, each opening its lane (the store's actor), never a class; their
// words are the full edition's (editionParts.js).
const ACTOR_NUMBERS = [
  { key: 'computer', label: word('windows_itself', 'Windows'), lanes: ['computer'] },
  { key: 'apps_by_themselves', label: word('apps_by_themselves_lower', 'apps'), lanes: ['apps'] },
]
// The other lanes (round 7, R1): the person, an AI agent and not decided,
// each the lane's count (numbers.people, ai, undecided) opening that lane;
// the apps' figure is the applications' own above. The AI number counts
// the AI tools' own session records alone (round 11, R11-9)
const DRIVER_NUMBERS = [
  { key: 'people', label: 'by the person', lanes: ['person'] },
  { key: 'ai', label: "from AI agents' own session records", lanes: ['ai'] },
  { key: 'undecided', label: 'not decided', lanes: ['undecided'] },
]
// The held lane (round UBA-R4, revision 20d, the lead's ruling B): a lane
// of its own, the day's count of held rows opening lanes ['held'], so
// not decided means missing evidence only; its words are the lane's
// (tokens.js HELD_STYLE)

export default function WorkdayPanel({ filters, summary, read, callBridge, onFilters, onOpenEvidence, onShowComputer,
  onSettled }) {
  const time = useTime()
  // the slim edition (edition.js): the day's facts and its two lanes, no
  // computer's line and no reasons (workday.py _slim)
  const edition = useEdition()
  const machine = time.machine
  const [clock, setClock] = useState('12')
  const zone = time.pref && time.pref.zone
  const pref = useMemo(() => ({ zone: zone || 'machine', clock }), [zone, clock])
  const setZone = (z) => time.setPref({ ...time.pref, zone: z })
  // the account: the filter's person, the one Time in front is asked for too
  const person = workdayPerson(filters)
  // The days, the picker, its arrows and the title are all in the zone shown.
  const days = useMemo(() => workdayDays(summary, pref, machine), [summary, pref, machine])
  // "Jump to a day" sets the filter to one day of the STORY's zone (the
  // rail's), so that day is read in the story's zone first; read in this
  // panel's own zone, a UTC day spans two machine days and the Workday stayed
  // on the newest one. A range that is one day of this panel's zone counts too.
  const rangeDay = time.filterDay(filters) || (filters.start && filters.end
    && fmtDay(filters.start, pref, machine) === fmtDay(filters.end, pref, machine)
    ? fmtDay(filters.start, pref, machine) : '')
  const [picked, setPicked] = useState('')
  // A new jump to a day wins over a day picked here by hand before it. A
  // filter that names no day (a sentence opened without times) keeps it.
  useEffect(() => { if (rangeDay) setPicked('') }, [rangeDay, filters.start, filters.end])
  const inRange = (d) => d && days.length && d <= days[0] && d >= days[days.length - 1]
  const day = inRange(picked) ? picked : (rangeDay && days.includes(rangeDay)) ? rangeDay : days[0] || ''
  // the answer, and a read that failed: the amber line and its Retry (round
  // D152-UBA6B); a new read clears the failure as it starts (D152-UBA6C)
  const [{ ans, error, failed }, dispatch] = useReducer(workdayRead, WORKDAY_IDLE)
  const [attempt, setAttempt] = useState(0)
  const [note, setNote] = useState('')
  const seq = useRef(0)

  useEffect(() => {
    if (!day || !read) return
    const id = ++seq.current
    const req = { day, person, zone: pref.zone, clock: pref.clock }
    if (pref.zone === 'mine') {
      // the reader's zone through the day, as Time in front reads its day: the
      // offset at midnight and each change on a daylight-saving day
      const z = mineZone(day, machine)
      req.offset_minutes = z.offset_minutes
      if (z.offset_changes.length) req.offset_changes = z.offset_changes
    }
    dispatch({ type: 'start' })
    read('getWorkday', JSON.stringify(req)).then((r) => {
      if (id !== seq.current) return
      // no answer (the slot raised) is a failure, said now: the opening
      // screen waited 15 s on it, then "Reading the day" stayed for good
      const got = readOutcome(r)
      if (got.state === 'pending') return
      if (got.state === 'failed') { dispatch({ type: 'failed', error: got.error }); return }
      dispatch({ type: 'answer', answer: r })
    }).catch((e) => {
      if (id === seq.current) dispatch({ type: 'failed', error: String(e || '') })
    })
  }, [day, person, pref, read, machine, attempt])
  const retry = () => setAttempt((n) => n + 1)

  // Settled: the first answer for the day and zone shown is in, or it failed,
  // or there is no day to read - the window's opening screen waits for this
  // (round D152-UBA6B)
  const settled = workdaySettled({ ans, failed, summary, days, day, zone: pref.zone })
  useEffect(() => { if (settled && onSettled) onSettled() }, [settled, onSettled])

  if (!days.length) return null
  const before = stepDay(day, -1, days)
  const after = stepDay(day, 1, days)
  const options = days.includes(day) ? days : [...days, day].sort().reverse()
  // The answer on screen is for the day the picker shows, in the zone shown,
  // or it is still coming: the title never names another day.
  const w = ans && ans.day === day && ans.zone && ans.zone.kind === pref.zone ? ans : null
  // The machine's zone not known: its times are UTC (workday.py says "UTC (the
  // computer's time zone is not known)"), so the switch highlights UTC too.
  const zoneOn = pref.zone === 'machine' && machine && machine.known === false ? 'utc' : pref.zone
  const colours = w ? kindColours(w.kinds, 'dark') : {}
  const when = generatedWords()

  const open = (filter, ids) => {
    if (filter && Object.keys(filter).length && onFilters) onFilters(filter)
    else if (ids && ids.length && onOpenEvidence) onOpenEvidence(ids[0])
  }
  const copy = async () => {
    const text = shareText(w, when)
    let ok = false
    try {
      const r = callBridge ? await callBridge('copyWorkdayText', JSON.stringify({ text })) : null
      ok = Boolean(r && r.copied)
    } catch (e) { ok = false }
    if (!ok && navigator.clipboard) {
      try { await navigator.clipboard.writeText(text); ok = true } catch (e) { ok = false }
    }
    setNote(ok ? 'The summary was copied as plain text.' : 'The summary could not be copied here.')
  }
  const print = async (mode) => {
    const html = printHtml(w, when)
    let r = null
    try {
      r = callBridge ? await callBridge('printWorkday', JSON.stringify({
        html, mode, name: `Workday ${w.account || ''} ${w.day}`.trim() })) : null
    } catch (e) { r = null }
    if (!r) {
      const win = window.open('', '_blank')
      if (win) { win.document.write(html); win.document.close(); win.print() }
      setNote('The printable page was opened.')
      return
    }
    setNote(r.opening ? (mode === 'pdf' ? 'Choose where to save the PDF.' : 'The print dialog is opening.') : '')
  }

  return (
    <section className="wkd" aria-label="Workday">
      <div className="wkd-head">
        <div className="wkd-title">
          <span className="wkd-name">Workday</span>
          {w && <span className="wkd-who">{w.account || 'No account named'}{w.machine ? ` on ${w.machine}` : ''} · {w.date_words}</span>}
        </div>
        <div className="wkd-day">
          <button className="wkd-btn" disabled={!before} onClick={() => setPicked(before)}
            title="The day before">‹</button>
          <select className="wkd-sel" value={day} onChange={(e) => setPicked(e.target.value)} aria-label="Day">
            {options.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
          <button className="wkd-btn" disabled={!after} onClick={() => setPicked(after)} title="The day after">›</button>
        </div>
        <div className="wkd-seg" role="group" aria-label="Time zone">
          {ZONES.map((z) => (
            <button key={z.id} className={'wkd-segb' + (zoneOn === z.id ? ' on' : '')} title={z.title}
              onClick={() => setZone(z.id)}>{z.words}</button>
          ))}
        </div>
        <div className="wkd-seg" role="group" aria-label="Clock">
          {CLOCKS.map((c) => (
            <button key={c.id} className={'wkd-segb' + (pref.clock === c.id ? ' on' : '')} title={c.title}
              onClick={() => setClock(c.id)}>{c.words}</button>
          ))}
        </div>
        <div className="wkd-share">
          <button className="wkd-btn wkd-act" disabled={!w} onClick={copy} title="Copy the summary as plain text">Copy summary</button>
          <button className="wkd-btn wkd-act" disabled={!w} onClick={() => print('pdf')} title="A one-page PDF of the summary only">Save as PDF</button>
          <button className="wkd-btn wkd-act" disabled={!w} onClick={() => print('print')} title="Print the summary only">Print</button>
        </div>
      </div>
      {w && <div className="wkd-zone">Times: {w.zone.words}{w.loading ? ' · reading…' : ''}</div>}
      {w && <div className="wkd-measure" data-ua="workday-measure">Measures: {w.measure || WORKDAY_MEASURE}</div>}
      {failed && (
        <p className="wkd-error" data-ua="workday-failed">
          The Workday could not be read{error ? `: ${error}` : '.'}
          <button type="button" className="retry-btn" onClick={retry}>Retry</button>
        </p>
      )}
      {note && <p className="wkd-note">{note}</p>}
      {!w && !failed && <p className="wkd-dim">Reading the day…</p>}
      {w && w.shared && w.shared.shared && (
        <div className="wkd-shared" data-ua="shared-banner" role="note" title={w.shared.basis || ''}>
          <strong>{w.shared.words}</strong>
          {w.shared.basis ? <span className="wkd-shared-basis"> ({w.shared.basis})</span> : null}
        </div>
      )}
      {w && (
        <div className="wkd-body">
          <div className="wkd-lines">
            {(w.lines || []).map((l) => (
              <div key={l.id} className={'wkd-line wkd-line-' + l.id}>
                <button className="wkd-linebtn" onClick={() => open(l.filter, l.event_ids)}
                  title={`Show these in the story below (from ${l.evidence})`}>
                  {l.text}
                </button>
                {l.id === 'hours' && (
                  <span className="wkd-q" tabIndex={0} title={workTimeMethod(w.hours.idle_minutes)}
                    aria-label={workTimeMethod(w.hours.idle_minutes)}>?</span>
                )}
              </div>
            ))}
          </div>
          <AppBars w={w} colours={colours} onOpen={open} />
          <Strip w={w} colours={colours} onOpenEvidence={onOpenEvidence} />
          <Worth items={w.worth_a_look || []} onOpen={open} onOpenEvidence={onOpenEvidence} slim={edition.slim} />
          {!edition.slim && w.computer && (
          <div className="wkd-computer">
            <button className="wkd-linebtn wkd-dimbtn" onClick={() => { if (onShowComputer) onShowComputer(); open(w.computer.filter) }}
              title={word('computer_line_title', 'Show these activities in the story below')}>
              {w.computer.text}
            </button>
          </div>
          )}
          {edition.slim ? <SlimNumbers w={w} onOpen={open} /> : <Numbers w={w} onOpen={open} />}
          <div className="wkd-foot">{w.generated_by || GENERATED_BY}. Each line opens the activities it rests on.</div>
        </div>
      )}
    </section>
  )
}

// An app's time in front and its active time, as Time in front counts them
// (workday.py apps(), round D152-UBATIME3, ruling B); an answer from before
// them gives its work time as both.
export function appFigures(a) {
  const front = a && a.front_seconds != null ? Number(a.front_seconds) || 0 : Number((a && a.seconds) || 0)
  const active = a && a.active_seconds != null ? Number(a.active_seconds) || 0 : front
  return { front, active: Math.min(front, active), call: Number((a && a.call_seconds) || 0) }
}

// An app bar's tooltip: its time in front and active time, as Time in front
// counts them, its time in a call, and its share of the work time - in the
// card text's own words (workday.py, round D152-DAYBARS). The second
// argument, a minutes formatter the bars once passed, is no longer read.
export function appTitle(a, _unused) {
  const programs = (a.programs || []).join(', ')
  const f = appFigures(a)
  const call = f.call > 0 ? `, in a call ${durationWords(f.call)}` : ''
  return `${a.name}: ${secondsWords(f.front)} in front, ${appActiveWords(f.active)}${call}, `
    + `as Time in front counts them; ${durationWords(a.seconds)} counted in the work time (${programs})`
}

// Time in each app, by kind of work, as ranked bars: every app with time,
// the bar its time in front (or in a call, when longer).
// Whose per-app figures these are (round D152-UBATIME3, M1): the account the
// Workday reads, and when it chose the busiest account on its own, that Time
// in front counts every account until one is chosen in the filter.
export function appsWho(w) {
  // the account's name, or its SID when no record names it: never "Every
  // account" for one SID asked (round D152-UBATIME3, final review)
  const who = w && (w.account || w.account_sid)
  if (!who) return 'Every account'
  // a name two profiles share: both are read, in both views
  if (w.account_count > 1) return `${w.account_count} accounts named ${who}`
  return w.account_picked
    ? `${who}'s account, the busiest this day (Time in front counts every account until one is chosen)`
    : `${who}'s account`
}

function AppBars({ w, colours, onOpen }) {
  const size = (a) => { const f = appFigures(a); return Math.max(f.front, f.call) }
  const max = Math.max(1, ...(w.kinds || []).flatMap((k) => k.apps.map(size)))
  if (!(w.kinds || []).length) return null
  // Each bar says what the card's text says (workday.py _app_words): under a
  // minute in seconds, "not active" only with no active use at all, a call
  // to the nearest minute (round D152-DAYBARS)
  const filter = (w.lines.find((l) => l.id === 'apps') || {}).filter
  return (
    <div className="wkd-apps" aria-label="Time in front and active time in each app over the whole day, not only in work time, and time in a call">
      <div className="wkd-kindname" data-ua="workday-apps-who">{appsWho(w)}</div>
      {w.kinds.map((k) => {
        const c = colours[k.id] || {}
        return (
          <div key={k.id} className="wkd-kind">
            <div className="wkd-kindname">
              {k.label}
            </div>
            {k.apps.map((a) => (
              <div key={a.name}>
                <button className="wkd-app" onClick={() => onOpen(filter)} title={appTitle(a)}>
                  <span className="wkd-appname">{a.name}</span>
                  <span className="wkd-bar">
                    <span className={'wkd-fill' + (c.outlined ? ' outlined' : '')}
                      style={{ width: `${Math.max(1.5, (100 * size(a)) / max)}%`,
                        background: c.outlined ? 'transparent' : c.color, borderColor: c.color }} />
                  </span>
                  <span className="wkd-appmin" data-ua="workday-front">{secondsWords(appFigures(a).front)} in front</span>
                </button>
                <div className="wkd-appnote" data-ua="workday-active">
                  {appActiveWords(appFigures(a).active)}
                  {a.call_seconds > 0 && <span data-ua="workday-call"> · in a call {durationWords(a.call_seconds)}</span>}
                </div>
              </div>
            ))}
          </div>
        )
      })}
    </div>
  )
}

// The work-block strip: the sign-in sessions, the work time (its gaps are the
// time without input), a row per kind of work with its blocks, and a mark for
// each thing worth a look. A kind is its labelled row: the blocks take no hue
// (workday.js says why), so colour keeps the meanings it already has.
function Strip({ w, colours, onOpenEvidence }) {
  const win = stripWindow(w)
  if (!win) return null
  const off = w.zone.offset_minutes
  const clock = w.zone.clock
  const pos = (a, b) => {
    const x0 = xOf(win, a)
    const x1 = xOf(win, b)
    return { left: `${x0 * 100}%`, width: `${Math.max(0.25, (x1 - x0) * 100)}%` }
  }
  const kinds = (w.kinds || []).map((k) => k.id)
  const label = (a, b) => `${clockAt(a, off, clock)} – ${clockAt(b, off, clock)}`
  const lastRecord = w.hours.last_record
  return (
    <div className="wkd-strip" aria-label="The day's work, block by block">
      <div className="wkd-row">
        <div className="wkd-rl">Signed in</div>
        <div className="wkd-track">
          {(w.sessions || []).map((s, i) => {
            const end = s.end || lastRecord || w.bounds.end
            return (
              <span key={i} className={'wkd-sess' + (s.open ? ' open' : '')} style={pos(s.start, end)}
                title={`Signed in ${label(s.start, end)}${s.open ? ', still signed in at the last record' : ''}`} />
            )
          })}
          {(w.sessions || []).flatMap((s) => s.pauses || []).map((p, i) => (
            <span key={'p' + i} className="wkd-pause" style={pos(p.start, p.end)} title={`Signed out and back in, ${label(p.start, p.end)}`} />
          ))}
        </div>
      </div>
      <div className="wkd-row">
        <div className="wkd-rl">Working</div>
        <div className="wkd-track">
          {(w.hours.work || []).map((s, i) => (
            <span key={i} className="wkd-work" style={pos(s.start, s.end)} title={`Working ${label(s.start, s.end)}`} />
          ))}
        </div>
      </div>
      {kinds.map((kid) => {
        const k = w.kinds.find((x) => x.id === kid)
        const c = colours[kid] || {}
        return (
          <div className="wkd-row" key={kid}>
            <div className="wkd-rl" title={k.label}>{k.label}</div>
            <div className="wkd-track">
              {(w.blocks || []).filter((b) => b.kind === kid).map((b, i) => (
                <span key={i} className={'wkd-block' + (c.outlined ? ' outlined' : '')}
                  style={{ ...pos(b.start, b.end), background: c.outlined ? 'transparent' : c.color, borderColor: c.color }}
                  title={`${b.apps.join(', ')} · ${label(b.start, b.end)}`} />
              ))}
            </div>
          </div>
        )
      })}
      <div className="wkd-row">
        <div className="wkd-rl">Worth a look</div>
        <div className="wkd-track">
          {(w.worth_a_look || []).filter((x) => x.time).map((x, i) => (
            <button key={i} className="wkd-mark" style={{ left: `${xOf(win, x.time) * 100}%` }}
              title={`${x.clock}: ${x.text}`} onClick={() => x.event_ids.length && onOpenEvidence && onOpenEvidence(x.event_ids[0])} />
          ))}
        </div>
      </div>
      <div className="wkd-row wkd-axisrow">
        <div className="wkd-rl" />
        <div className="wkd-track wkd-axis">
          {win.ticks.map((t) => (
            <span key={t.ms} className="wkd-tick" style={{ left: `${xOf(win, t.ms) * 100}%` }}>{t.label}</span>
          ))}
        </div>
      </div>
    </div>
  )
}

function Worth({ items, onOpen, onOpenEvidence, slim }) {
  // the full edition's why line (components/private, editionViews.js)
  const WorkdayWhy = editionPart('WorkdayWhy')
  if (!items.length) return <p className="wkd-dim">Nothing on this day is worth a look.</p>
  const fams = FAMILY_ORDER.filter((f) => items.some((i) => i.family === f))
  return (
    <div className="wkd-worth">
      <div className="wkd-h">Worth a look</div>
      {fams.map((f) => (
        <div key={f} className="wkd-fam">
          <div className="wkd-famname">{items.find((i) => i.family === f).family_label}</div>
          {items.filter((i) => i.family === f).map((it, n) => (
            <div key={n} className="wkd-item">
              <button className="wkd-linebtn" onClick={() => onOpen(it.filter && it.filter.start ? it.filter : null, it.event_ids)}
                title={`From ${it.evidence}`}>{it.text}</button>
              {it.why && !slim && WorkdayWhy && <WorkdayWhy why={it.why} />}
              {(it.steps || []).length > 0 && (
                <ol className="wkd-steps">
                  {it.steps.map((s, k) => (
                    <li key={k}>
                      <button className="wkd-step" onClick={() => s.event_ids && s.event_ids[0] && onOpenEvidence && onOpenEvidence(s.event_ids[0])}>
                        <span className="wkd-stepclock">{s.clock}</span>{s.text}
                      </button>
                    </li>
                  ))}
                </ol>
              )}
              <div className="wkd-src">From {it.evidence} · {it.confidence}</div>
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}

// The slim edition's numbers (workday.py _slim): the day's activities, its
// two lanes (w.lanes: AI agent and Other), what is to review and the rows
// without a time, each opening what it counts.
function SlimNumbers({ w, onOpen }) {
  const n = w.numbers || {}
  const range = { start: w.bounds.start, end: w.bounds.end }
  const timelessN = Number(n.without_time || 0)
  return (
    <div className="wkd-numbers">
      <button className="wkd-num" onClick={() => onOpen({ ...range })}>{(n.activities || 0).toLocaleString()} activities</button>
      {(w.lanes || []).map((l) => (
        <button key={l.key} className="wkd-num" data-workday-lane={l.key} disabled={!l.count}
          onClick={() => onOpen({ ...range, lanes: [l.key] })}>
          {Number(l.count || 0).toLocaleString()} {l.label}
        </button>
      ))}
      {/* what is to review, only when a row is: the slim edition's flag marks */}
      {Number(n.needs_review || 0) > 0 && (
        <button className="wkd-num" onClick={() => onOpen({ ...range, severities: ['suspicious', 'critical'] })}>
          {Number(n.needs_review).toLocaleString()} to review
        </button>
      )}
      {timelessN > 0 && (
        <span className="wkd-num" data-ua-number="without_time"
          title="Rows that record no time (auto-starts, installs) on the whole machine, in no lane of the day">
          Without a time (whole machine): {timelessN.toLocaleString()}
        </span>
      )}
    </div>
  )
}

// The numbers "The day in short" carried, each opening what it counts.
function Numbers({ w, onOpen }) {
  const n = w.numbers || {}
  const range = { start: w.bounds.start, end: w.bounds.end }
  const heldN = Number(n.held_for_review || 0)
  // the rows without a time, in no lane of the day (round UBA-R4, revision
  // 25, H4: numbers.without_time)
  const timelessN = Number(n.without_time || 0)
  return (
    <div className="wkd-numbers">
      <button className="wkd-num" onClick={() => onOpen({ ...range })}>{(n.activities || 0).toLocaleString()} activities</button>
      {ACTOR_NUMBERS.map((d) => (
        <button key={d.key} className="wkd-num" data-ua-number={d.key} disabled={!n[d.key]}
          onClick={() => onOpen({ ...range, lanes: d.lanes })}>
          {(n[d.key] || 0).toLocaleString()} {d.label}
        </button>
      ))}
      {DRIVER_NUMBERS.map((d) => (
        <button key={d.key} className="wkd-num" disabled={!n[d.key]} onClick={() => onOpen({ ...range, lanes: d.lanes })}>
          {(n[d.key] || 0).toLocaleString()} {d.label}
        </button>
      ))}
      <button className="wkd-num" disabled={!n.needs_review} onClick={() => onOpen({ ...range, severities: ['suspicious', 'critical'] })}>
        {(n.needs_review || 0).toLocaleString()} to review
      </button>
      {heldN > 0 && (
        <button className="wkd-num" data-ua-number="held_for_review" onClick={() => onOpen({ ...range, lanes: ['held'] })}
          title={word('held_workday_title', 'Rows set apart for a closer look, a lane of their own')}>
          {heldN.toLocaleString()} {HELD_STYLE.label.toLowerCase()}
        </button>
      )}
      {timelessN > 0 && (
        <span className="wkd-num" data-ua-number="without_time"
          title="Rows that record no time (auto-starts, installs) on the whole machine, in no lane of the day">
          Without a time (whole machine): {timelessN.toLocaleString()}
        </span>
      )}
    </div>
  )
}
