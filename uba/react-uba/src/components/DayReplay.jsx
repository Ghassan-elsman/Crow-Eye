import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ACTION_GROUPS, SEVERITY_STYLE } from '../styles/tokens.js'
import { useTime } from '../timeContext.js'
import { useEdition, slimLaneOf } from '../edition.js'
import { flaggedCount } from '../filters.js'
import { word } from '../editionParts.js'
import { ActivityIcon } from './icons.jsx'
import { dayBoundsUtc, fmtDay, utcString } from '../timepref.js'
import {
  replayModel, replayIndex, stepTo, nextOfGroup, advance, replayTicks, brushSpan, hourAround,
  replayStatus, REPLAY_SPEEDS, REPLAY_SPEED,
} from '../replay.js'

// REPLAY THE DAY, on the Activity Story (ported from Crow-Eye Sentinel's
// console; the model is replay.js).
//
// One day of the story - the chosen zone's midnight to midnight, with the
// story's filters - on one axis, a lane per actor group (the full edition's
// driver mode, its words its own: editionParts.js) or per person. Play sweeps a playhead across the day; each activity lands as it is
// reached and the story below follows it. Step, next of a kind, speed, a drag
// across the hours to zoom (and to use as the time range), the sign-in
// sessions and the keyboard and mouse band under the lanes.
//
// Colour keeps its meaning (tokens.js): an activity's mark is its actor's
// colour as an OUTLINE (an actor colour is never a fill); a flagged one is
// ringed red; the playhead, the current activity and the drag are the
// selection blue; sign-ins and input are neutral (context and a measure).
// Under prefers-reduced-motion there is no Play: the whole day is drawn and
// Next / Previous move the playhead activity by activity.
//
// No flex `gap` anywhere here: QtWebEngine's Chromium 83 predates it.

const reduced = () => typeof window !== 'undefined' && window.matchMedia
  && window.matchMedia('(prefers-reduced-motion: reduce)').matches
const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

// The drawing's width follows its pane (measured), so its words keep their
// size at every window width; 1000 until measured.
const W_DEFAULT = 1000
const X0 = 168
const TOP = 26
const LANE_H = 24
const SESS_H = 14
const IN_H = 12
const SESS_MAX = 4
const clip = (s, n) => (String(s).length > n ? String(s).slice(0, n - 1) + '…' : String(s))

// The days the replay can show: those the story's summary holds activity on,
// read as days of the chosen zone, newest first.
function replayDays(summary, pref, machine) {
  const days = new Set()
  for (const c of (summary && summary.heatmap) || []) {
    if (!c.events) continue
    const h = String(c.hour).padStart(2, '0')
    days.add(fmtDay(`${c.day} ${h}:00:00`, pref, machine))
    days.add(fmtDay(`${c.day} ${h}:59:59`, pref, machine))
  }
  days.delete('')
  return [...days].sort().reverse()
}

// The data side: which day, read through getDayEvents with the story's
// filters, the newest answer winning.
export default function StoryReplay({ filters, summary, sessions, read, onAt, onOpen, follow, onFollow, onRange, missing }) {
  const time = useTime()
  const { pref, machine } = time
  // The story's own day when its range is one day of the chosen zone. It is
  // offered even when nothing in it matches, so the replay says so rather
  // than vanishing.
  const rangeDay = filters.start && filters.end
    && fmtDay(filters.start, pref, machine) === fmtDay(filters.end, pref, machine)
    ? fmtDay(filters.start, pref, machine) : ''
  const days = useMemo(() => {
    const list = replayDays(summary, pref, machine)
    return rangeDay && !list.includes(rangeDay) ? [...list, rangeDay].sort().reverse() : list
  }, [summary, pref, machine, rangeDay])
  const [picked, setPicked] = useState('')
  const day = (picked && days.includes(picked)) ? picked
    : (rangeDay && days.includes(rangeDay)) ? rangeDay : days[0] || ''
  const bounds = useMemo(() => (day ? dayBoundsUtc(day, pref, machine) : null), [day, pref, machine])
  const [answer, setAnswer] = useState(null)
  const seq = useRef(0)
  useEffect(() => {
    if (!bounds || !read) { setAnswer(null); return }
    const id = ++seq.current
    setAnswer((prev) => (prev && prev.day === day ? { ...prev, loading: true } : null))
    read('getDayEvents', JSON.stringify({ day, start: bounds.start, end: bounds.end, filters: { ...filters, order: 'asc' } }))
      .then((r) => {
        if (id !== seq.current) return
        setAnswer(r && !r.pending ? { ...r, day } : { day, events: [], total: 0, failed: !r })
      })
      .catch(() => { if (id === seq.current) setAnswer({ day, events: [], total: 0, failed: true }) })
  }, [day, bounds, filters, read])

  if (!days.length || !bounds) return null
  const i = days.indexOf(day)
  return (
    <DayReplay day={day} days={days} onPickDay={setPicked}
      prevDay={i < days.length - 1 ? days[i + 1] : null} nextDay={i > 0 ? days[i - 1] : null}
      bounds={bounds} answer={answer} sessions={sessions} flagged={flaggedCount(summary) > 0}
      onAt={onAt} onOpen={onOpen} follow={follow} onFollow={onFollow} onRange={onRange} missing={missing} />
  )
}

export function DayReplay({ day, days, onPickDay, prevDay, nextDay, bounds, answer, sessions, onAt, onOpen,
  follow, onFollow, onRange, missing, flagged = false }) {
  const time = useTime()
  const events = answer && answer.day === day ? answer.events : null
  const [mode, setMode] = useState('driver')
  // the slim edition (edition.js): its two lanes, AI agent and Other
  const edition = useEdition()
  const slimLanes = edition.slim ? edition.lanes : null
  const startMs = bounds.startMs
  const clockAt = (ms) => `${time.clock(ms)} ${time.tag(ms)}`
  const dayTotal = answer && answer.day === day ? answer.total : undefined
  // the day's routine activities, which the bridge thins (round D152-UBAFACTS)
  const routineTotal = answer && answer.day === day ? answer.routine_total : undefined
  // ... and its notable, suspicious and critical ones, which past the
  // bridge's ceiling are thinned too (round D152-UBAFACTS review, 4)
  const notableTotal = answer && answer.day === day ? answer.notable_total : undefined
  const flaggedTotal = answer && answer.day === day ? answer.flagged_total : undefined
  const counts = { total: dayTotal, routineTotal, notableTotal, flaggedTotal }
  const model = useMemo(() => replayModel(events || [], bounds, slimLanes
    ? { mode: 'driver', sessions, clockAt, ...counts, lanes: slimLanes, laneOf: slimLaneOf }
    : { mode, sessions, clockAt, ...counts }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [events, bounds, mode, sessions, dayTotal, routineTotal, notableTotal, flaggedTotal, time.pref, time.machine,
      slimLanes])
  const items = model.items
  const SPAN = model.span
  const [range, setRange] = useState({ from: 0, to: SPAN })
  const [t, setT] = useState(SPAN)
  const [idx, setIdx] = useState(-1)
  const [playing, setPlaying] = useState(false)
  const [touched, setTouched] = useState(false)
  const [speed, setSpeed] = useState(REPLAY_SPEED)
  const [drag, setDrag] = useState(null)
  const [hot, setHot] = useState(null)
  const [stripSeen, setStripSeen] = useState(true)
  const [nextPick, setNextGroup] = useState('signins')
  const [W, setW] = useState(W_DEFAULT)
  const X1 = W - 16
  const box = useRef(null)
  const wrap = useRef(null)
  const svg = useRef(null)
  const head = useRef(null)
  const clock = useRef(null)
  const slider = useRef(null)
  const pill = useRef(null)
  const tRef = useRef(SPAN)
  const idxRef = useRef(-1)
  const dragRef = useRef(null)
  const still = reduced()
  const span = Math.max(1, range.to - range.from)
  const x = (s) => X0 + ((Math.max(range.from, Math.min(range.to, s)) - range.from) / span) * (X1 - X0)
  const sAt = (s) => time.clock(startMs + s * 1000)
  const sWords = (s) => clockAt(startMs + s * 1000)

  // the rows under the lanes: a sign-in row per account (at most SESS_MAX),
  // then the keyboard and mouse band
  const sessRows = useMemo(() => {
    const by = new Map()
    for (const s of model.sessions) {
      if (!by.has(s.who)) by.set(s.who, [])
      by.get(s.who).push(s)
    }
    return [...by.entries()].slice(0, SESS_MAX)
  }, [model.sessions])
  const LANES_END = TOP + model.lanes.length * LANE_H
  const sessTop = LANES_END + 10
  const inTop = sessTop + sessRows.length * SESS_H + (sessRows.length ? 6 : 0)
  const showIn = model.input.length > 0
  const BODY_END = showIn ? inTop + IN_H : sessTop + sessRows.length * SESS_H
  const H = BODY_END + 26

  // A new day, new activities or new lanes: the whole day at rest.
  useEffect(() => {
    setPlaying(false); setTouched(false); setRange({ from: 0, to: SPAN })
    tRef.current = SPAN; setT(SPAN)
    const i = replayIndex(items, SPAN); idxRef.current = i; setIdx(i)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [day, events, SPAN, mode])
  useEffect(() => {
    if (onAt) onAt(touched && idx >= 0 && items[idx] ? items[idx].id : null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idx, touched, day])

  // Where the playhead stands, written straight to the drawing so a frame
  // moves one line and re-renders nothing until the activity changes.
  const place = (s) => {
    tRef.current = s
    if (head.current) head.current.setAttribute('transform', `translate(${x(s).toFixed(1)},0)`)
    if (clock.current) {
      clock.current.textContent = sAt(s)
      const f = (s - range.from) / span
      clock.current.setAttribute('text-anchor', f > 0.93 ? 'end' : f < 0.07 ? 'start' : 'middle')
    }
    if (pill.current) pill.current.textContent = sWords(s)
    if (slider.current) slider.current.value = String(Math.round(s))
    const i = replayIndex(items, s)
    if (i !== idxRef.current) { idxRef.current = i; setIdx(i) }
  }
  const moveTo = (s) => { setTouched(true); place(s); setT(s) }

  // The play: a frame loop while playing, in a visible window.
  useEffect(() => {
    if (!playing) return undefined
    if (still) { setPlaying(false); return undefined }
    let raf = 0
    let last = 0
    const per = (REPLAY_SPEEDS.find((s) => s.key === speed) || REPLAY_SPEEDS[1]).perSecond
    const tick = (now) => {
      if (hidden()) { last = 0; raf = requestAnimationFrame(tick); return }
      const dt = last ? Math.min(100, now - last) : 0
      last = now
      const next = advance(tRef.current, dt, per, range)
      place(next.t)
      if (next.done) { setPlaying(false); setT(next.t); return }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => { cancelAnimationFrame(raf); setT(tRef.current) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, speed, range.from, range.to, still])

  // While the story scrolls the replay away as it follows, a small bar at the
  // foot of the window carries the time and Pause.
  useEffect(() => {
    const el = box.current
    if (!el || typeof IntersectionObserver === 'undefined') return undefined
    const own = new IntersectionObserver((xs) => setStripSeen(xs.some((v) => v.isIntersecting)), { threshold: 0.2 })
    own.observe(el)
    return () => own.disconnect()
  }, [])

  useLayoutEffect(() => { place(tRef.current) }) // keeps the imperative playhead on the redrawn axis

  // the pane's width, now and whenever the window is resized
  useLayoutEffect(() => {
    const el = wrap.current
    if (!el) return undefined
    // the rail's own width (about 300 px inside it) is drawn at its size, so
    // the lane labels stay readable there (round UBA-R4, revision 17, J4)
    const measure = () => { const w = Math.round(el.clientWidth); if (w > 200) setW(w) }
    measure()
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure)
      return () => window.removeEventListener('resize', measure)
    }
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const play = () => {
    if (playing) { setPlaying(false); return }
    setTouched(true)
    if (tRef.current >= range.to - 1 || tRef.current < range.from) place(range.from)
    setPlaying(true)
  }
  const inRange = items.filter((it) => it.t >= range.from && it.t <= range.to)
  // At rest the whole day is drawn and the playhead stands at its end: the
  // first Next goes to the first activity, the first Previous to the last.
  const step = (dir) => {
    setPlaying(false)
    if (!touched && inRange.length) { moveTo(dir > 0 ? inRange[0].t : inRange[inRange.length - 1].t); return }
    const s = stepTo(inRange, tRef.current, dir)
    if (s !== null) moveTo(s)
  }
  const stepGroup = () => {
    setPlaying(false)
    const s = nextOfGroup(inRange, touched ? tRef.current : range.from - 1, nextGroup)
    if (s !== null) moveTo(s)
  }
  const zoom = (r) => {
    setPlaying(false); setRange(r)
    if (tRef.current < r.from || tRef.current > r.to) { tRef.current = r.from; setT(r.from) }
  }
  const share = (e) => {
    const r = svg.current.getBoundingClientRect()
    const px = ((e.clientX - r.left) / r.width) * W
    return Math.min(1, Math.max(0, (px - X0) / (X1 - X0)))
  }
  const brush = (d) => { dragRef.current = d; setDrag(d) }
  const down = (e) => {
    if (e.button !== 0 || (e.target.closest && e.target.closest('.rp-dot'))) return
    const a = share(e)
    brush({ a, b: a })
  }
  const move = (e) => { if (dragRef.current) brush({ ...dragRef.current, b: share(e) }) }
  const up = () => {
    const d = dragRef.current
    if (!d) return
    const r = brushSpan(range, d.a, d.b, SPAN)
    if (r) zoom(r); else moveTo(Math.round(range.from + d.a * span))
    brush(null)
  }
  const onKey = (e) => {
    if (e.target !== e.currentTarget) return
    if (e.key === ' ' || e.key === 'k') { e.preventDefault(); if (!still) play() }
    else if (e.key === 'ArrowRight') { e.preventDefault(); step(1) }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); step(-1) }
    else if (e.key === 'Home') { e.preventDefault(); setPlaying(false); moveTo(range.from) }
    else if (e.key === 'End') { e.preventDefault(); setPlaying(false); moveTo(range.to) }
    else if (e.key === 'z' || e.key === 'Z') { e.preventDefault(); zoom(hourAround(tRef.current, SPAN)) }
    else if (e.key === 'Escape' && (range.from > 0 || range.to < SPAN)) { e.preventDefault(); zoom({ from: 0, to: SPAN }) }
  }

  const cur = idx >= 0 ? items[idx] : null
  const view = hot !== null && items[hot] ? items[hot] : cur && touched ? cur : null
  const zoomed = range.from > 0 || range.to < SPAN
  const groupsHere = ACTION_GROUPS.filter((g) => items.some((it) => it.group === g.id))
  // the group step ("Next sign-in", ...) steps through a kind the day holds
  const nextGroup = groupsHere.some((g) => g.id === nextPick) ? nextPick : (groupsHere[0] || {}).id || nextPick
  const loading = !answer || answer.day !== day || answer.loading
  const failed = answer && answer.day === day && answer.failed
  const total = answer && answer.day === day ? answer.total : 0
  const zoneWords = time.words(startMs + 12 * 3600 * 1000)
  const sevRing = SEVERITY_STYLE.suspicious.color

  return (
    <section className={'rp' + (playing ? ' is-playing' : '') + (touched ? ' is-touched' : '')} ref={box}
      aria-label="Replay the day">
      <div className="rp-head">
        <span className="rp-title">Replay the day</span>
        <span className="rp-daypick">
          <button type="button" className="rp-btn rp-mini" disabled={!prevDay} onClick={() => onPickDay(prevDay)}
            aria-label="The day before" title={prevDay ? 'The day before: ' + prevDay : 'No earlier day with activity'}>‹</button>
          <select className="rp-select" value={day} onChange={(e) => onPickDay(e.target.value)} aria-label="The day to replay">
            {days.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
          <button type="button" className="rp-btn rp-mini" disabled={!nextDay} onClick={() => onPickDay(nextDay)}
            aria-label="The day after" title={nextDay ? 'The day after: ' + nextDay : 'No later day with activity'}>›</button>
        </span>
        <span className="rp-help">
          {loading ? 'Reading the day…'
            : failed ? 'The day could not be read.'
              : `${items.length.toLocaleString()} ${items.length === 1 ? 'activity' : 'activities'} drawn`
                + (total > items.length + model.input.length ? ` of the ${(total - model.input.length).toLocaleString()} this day holds` : '')
                + (model.input.length ? `, ${model.input.length} keyboard and mouse stretch${model.input.length === 1 ? '' : 'es'}` : '')}
        </span>
        <span className="rp-zone" title="Every time in the replay is read in this zone">{zoneWords}</span>
      </div>
      <p className="rp-help rp-caption">
        Each activity of the day at its time, on {slimLanes ? "its lane: the AI agent's own session record, or Other"
          : mode === 'person' ? 'the lane of the person the evidence names' : 'the lane of what drove it'}.
        Play sweeps the day and the story below follows; drag across the hours to zoom.
      </p>
      <div className="rp-strip" ref={wrap} tabIndex={0} role="group" onKeyDown={onKey}
        aria-label={`The replay of ${day}. Space plays or pauses, the arrows move an activity, Home and End go to the start and the end, Z zooms to two hours around the playhead, Escape shows the whole day.`}>
        <svg ref={svg} className="rp-svg" viewBox={`0 0 ${W} ${H}`} role="img"
          aria-label={`Activities of ${day} by time and by ${slimLanes ? 'lane' : mode === 'person' ? 'person' : word('driver_lanes_aria', 'lane')}: ${items.length} drawn`}
          onPointerDown={down} onPointerMove={move} onPointerUp={up}
          onPointerLeave={() => { brush(null); setHot(null) }}>
          <g key={range.from + '-' + range.to} className="rp-body">
            {replayTicks(range, sAt, SPAN).map((k) => (
              <g key={k.s}>
                <line className="rp-grid" x1={x(k.s)} x2={x(k.s)} y1={TOP - 4} y2={BODY_END} />
                <text className="rp-tick" x={x(k.s)} y={TOP - 10}
                  textAnchor={x(k.s) > X1 - 30 ? 'end' : x(k.s) < X0 + 30 ? 'start' : 'middle'}>{k.words}</text>
              </g>
            ))}
            {model.lanes.map((l, i) => {
              const cy = TOP + i * LANE_H + LANE_H / 2
              return (
                <g key={l.key} style={{ '--actor': l.color }}>
                  <title>{l.sid ? `${l.words} (SID ${l.sid})` : l.members ? `${l.words}: ${l.members.join(', ')}` : l.words}</title>
                  <circle className="rp-lane-dot" cx={X0 - 10} cy={cy} r="4" />
                  <text className="rp-lane-t" x={X0 - 20} y={cy + 4} textAnchor="end">{clip(l.words, 22)}</text>
                  <line className="rp-lane" x1={X0} x2={X1} y1={cy} y2={cy} />
                </g>
              )
            })}
            {sessRows.map(([who, list], r) => {
              const y = sessTop + r * SESS_H
              return (
                <g key={'s' + who} className="rp-sess">
                  <text className="rp-row-t" x={X0 - 20} y={y + 10} textAnchor="end">{clip('Signed in: ' + who, 24)}</text>
                  {list.map((s, k) => (
                    <rect key={k} className={'rp-sess-bar' + (s.open ? ' is-open' : '')} x={x(s.from)} y={y + 2}
                      width={Math.max(2, x(s.to) - x(s.from))} height={SESS_H - 5} rx="2">
                      <title>{`${who} signed in ${sWords(s.from)} to ${s.open ? 'no sign-out recorded' : sWords(s.to)} (context, not proof of who acted)`}</title>
                    </rect>
                  ))}
                </g>
              )
            })}
            {showIn && (
              <g className="rp-input">
                <text className="rp-row-t" x={X0 - 20} y={inTop + 10} textAnchor="end">Keyboard and mouse</text>
                {model.input.map((b) => (
                  <rect key={b.id} className="rp-in-bar" x={x(b.from)} y={inTop + 2}
                    width={Math.max(1.5, x(b.to) - x(b.from))} height={IN_H - 4} rx="1">
                    <title>{`${sWords(b.from)} to ${sWords(b.to)}: ${b.words}`}</title>
                  </rect>
                ))}
              </g>
            )}
            {items.map((it, k) => {
              if (it.t < range.from || it.t > range.to) return null
              const cy = TOP + it.lane * LANE_H + LANE_H / 2
              return (
                <g key={it.id + ':' + k}
                  className={'rp-dot' + (k <= idx ? ' is-in' : '') + (touched && k === idx ? ' is-cur' : '') + (hot === k ? ' is-hot' : '')}
                  style={{ '--actor': it.color }} onMouseEnter={() => setHot(k)} onMouseLeave={() => setHot(null)}
                  onClick={() => { setPlaying(false); moveTo(it.t); if (onOpen) onOpen(it.id) }}>
                  {it.end !== null && <line className="rp-dur" x1={x(it.t)} x2={x(it.end)} y1={cy} y2={cy} />}
                  {it.flagged && <circle className="rp-ring" cx={x(it.t)} cy={cy} r="8" style={{ stroke: sevRing }} />}
                  <circle className="rp-hit" cx={x(it.t)} cy={cy} r="9" />
                  <circle className="rp-mark" cx={x(it.t)} cy={cy} r="4.5" />
                  <title>{it.words + '. Opens it in the story.'}</title>
                </g>
              )
            })}
          </g>
          <g ref={head} className="rp-playhead" transform={`translate(${x(t).toFixed(1)},0)`} aria-hidden="true">
            <line y1={TOP - 4} y2={BODY_END + 8} />
            <text ref={clock} className="rp-clock" y={H - 4}
              textAnchor={(t - range.from) / span > 0.93 ? 'end' : (t - range.from) / span < 0.07 ? 'start' : 'middle'}>{sAt(t)}</text>
          </g>
          {drag && (
            <rect className="rp-brush" x={X0 + Math.min(drag.a, drag.b) * (X1 - X0)} y={TOP - 6}
              width={Math.abs(drag.b - drag.a) * (X1 - X0)} height={BODY_END - TOP + 8} />
          )}
        </svg>
      </div>
      <div className="rp-controls">
        {!still && (
          <button type="button" className="rp-btn rp-play" onClick={play} aria-pressed={playing} disabled={!inRange.length}>
            {playing ? 'Pause' : touched && tRef.current < range.to - 1 ? '▶ Play on' : '▶ Play the day'}
          </button>
        )}
        <button type="button" className="rp-btn" onClick={() => step(-1)} aria-label="The previous activity">‹ Previous</button>
        <button type="button" className="rp-btn" onClick={() => step(1)} aria-label="The next activity">Next ›</button>
        <span className="rp-next">
          <select className="rp-select" value={nextGroup} onChange={(e) => setNextGroup(e.target.value)}
            aria-label="The kind of action the step finds">
            {ACTION_GROUPS.map((g) => (
              <option key={g.id} value={g.id} disabled={!groupsHere.some((h) => h.id === g.id)}>{g.words}</option>
            ))}
          </select>
          <button type="button" className="rp-btn" onClick={stepGroup}
            disabled={!groupsHere.some((h) => h.id === nextGroup)}
            title="The next activity of this kind after the playhead">
            {(ACTION_GROUPS.find((g) => g.id === nextGroup) || { next: 'Next of this kind' }).next} ›
          </button>
        </span>
        <input ref={slider} type="range" className="rp-scrub" min={range.from} max={range.to} step="60"
          defaultValue={String(Math.round(t))} aria-label="The time on the day" aria-valuetext={sWords(t)}
          onInput={(e) => { setPlaying(false); moveTo(Number(e.currentTarget.value)) }} />
        {!still && (
          <span className="seg" role="radiogroup" aria-label="Speed">
            {REPLAY_SPEEDS.map((s) => (
              <button key={s.key} type="button" role="radio" aria-checked={speed === s.key}
                className={'seg-opt' + (speed === s.key ? ' on' : '')} onClick={() => setSpeed(s.key)}>{s.words}</button>
            ))}
          </span>
        )}
        {!slimLanes && (
        <span className="seg" role="radiogroup" aria-label="Lanes">
          <span className="seg-label">Lanes</span>
          <button type="button" role="radio" aria-checked={mode === 'driver'} className={'seg-opt' + (mode === 'driver' ? ' on' : '')}
            onClick={() => setMode('driver')} title="A lane per actor group: people, AI agents, apps and automation">{word('driver_tab', 'Lanes')}</button>
          <button type="button" role="radio" aria-checked={mode === 'person'} className={'seg-opt' + (mode === 'person' ? ' on' : '')}
            onClick={() => setMode('person')} title="A lane per person the evidence names (at most 8; the rest as Other people)">Person</button>
        </span>
        )}
        {zoomed && <button type="button" className="rp-btn" onClick={() => zoom({ from: 0, to: SPAN })}>Whole day</button>}
        {zoomed && onRange && (
          <button type="button" className="rp-btn" title="Narrow the story and the filters to the hours zoomed to"
            onClick={() => onRange(utcString(startMs + range.from * 1000), utcString(startMs + range.to * 1000 - 1000))}>
            Use as the time range
          </button>
        )}
        {onFollow && (
          <label className="rp-follow">
            <input type="checkbox" checked={!!follow} onChange={(e) => onFollow(e.target.checked)} />
            <span>The story follows</span>
          </label>
        )}
      </div>
      <p className="rp-readout" role="status" aria-live="polite">
        {view ? (
          <>
            <span className="rp-icon"><ActivityIcon activity={view.e.activity} userRule={Boolean(view.e.user_rule)} size={20} /></span>
            <b className="rp-at">{clockAt(startMs + view.t * 1000)}</b>
            {' · ' + view.label + ' · '}
            <span className="rp-actor" style={{ '--actor': view.color }}>
              {(model.lanes[view.lane] || {}).words}
            </span>
            {' · ' + (view.e.description || '')}
            {view === cur && missing && (
              <span className="rp-note"> · not in the story below as it stands (a filter hides it, or it is not read yet); pressing its mark opens its evidence</span>
            )}
          </>
        ) : (
          <span className="rp-help">
            {touched ? replayStatus(model, t, playing, sWords)
              : 'The whole day is drawn. ' + (still ? 'Next and Previous move the playhead activity by activity.'
                : `Play the day sweeps it from ${sWords(range.from)}.`)}
          </span>
        )}
      </p>
      {model.cut && <p className="rp-help">{model.cut}</p>}
      <ul className="rp-legend" aria-label="Legend">
        {mode === 'driver'
          ? model.lanes.map((l) => <li key={l.key} style={{ '--actor': l.color }}><i className="rp-key" />{l.words}</li>)
          : <li style={{ '--actor': model.lanes[0] ? model.lanes[0].color : undefined }}><i className="rp-key" />{word('driver_colour', 'the colour of its lane')}</li>}
        <li><i className="rp-key is-ghost" />not reached yet</li>
        {/* the slim edition keys the ring only when a row is flagged */}
        {(!edition.slim || flagged || items.some((it) => it.flagged)) && (
          <li><i className="rp-key is-ring" style={{ borderColor: sevRing }} />needs review</li>
        )}
        <li><i className="rp-key is-cur" />the playhead and the activity it is on</li>
        {sessRows.length > 0 && <li><i className="rp-key is-session" />someone signed in</li>}
        {showIn && <li><i className="rp-key is-input" />keyboard and mouse</li>}
      </ul>
      <ol className="sr-only">
        {items.map((it) => <li key={it.id}>{it.words}</li>)}
      </ol>
      {playing && !stripSeen && (
        <div className="rp-pill" role="status">
          <span className="rp-help">Replaying {day}</span>
          <b ref={pill} className="rp-pill-t">{sWords(tRef.current)}</b>
          <button type="button" className="rp-btn" onClick={() => setPlaying(false)}>Pause</button>
          <button type="button" className="rp-btn"
            onClick={() => { if (box.current && box.current.scrollIntoView) box.current.scrollIntoView({ block: 'nearest' }) }}>
            Show the replay
          </button>
        </div>
      )}
    </section>
  )
}
