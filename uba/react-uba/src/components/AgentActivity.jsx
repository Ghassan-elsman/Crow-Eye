import { useEffect, useMemo, useState } from 'react'
import { useTime } from '../timeContext.js'
import { parseUtc, localParts, normalisePref } from '../timepref.js'
import { workdayDays, callRanges, workdayPerson } from '../workday.js'
import { agentFacts, agentSpanWords } from '../agentday.js'

// THE AI AGENT ACTIVITY AND THE TIME IN FRONT (the slim edition's own views,
// edition.js; round D152-SLIM): one day at a time, each from its own record.
//
//   AgentActivityView  the AI agents' own session records (getAgentSessions,
//                      ai_agents.db): each session on the day's axis, the
//                      programs its commands ran, and every request, command
//                      and file change as a line of text with its time.
//   TimeInFrontView    Windows' own per-program record (getInputLayer, SRUM
//                      App Timeline): when each program was the window in
//                      front, how much of that time had keyboard or mouse
//                      input (active) and how much had none (idle).
//
// Days are the zone the window reads times in (the filter bar's Time
// choice): the day picker lists the case's days in that zone, and the chosen
// day is its midnight to midnight sent as UTC. Every row opens its own record.
// No flex `gap` in this view's own styles: QtWebEngine's Chromium 83.

const fmt = (n) => (n || 0).toLocaleString()
const dur = (s) => (s >= 3600 ? `${(s / 3600).toFixed(1)} h` : s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s || 0)} s`)
const base = (p) => String(p || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop()

// Each kind of step in a session record, as the record says it
export const STEP_WORDS = {
  request: 'Request',
  instruction: 'Instruction to a sub-agent',
  command: 'Ran a command',
  own_command: 'Command typed in the session',
  file: 'Changed a file',
  notice: 'Notice',
  sent: 'Prompt sent by a program or a schedule',
  peer: 'Message from another agent session',
}
const STEP_CLASS = {
  request: 'm-request', instruction: 'm-instruction', command: 'm-command', own_command: 'm-own',
  file: 'm-file', notice: 'm-notice', sent: 'm-sent', peer: 'm-peer',
}

// A program's time in front, split as the engine splits it: {front, active,
// idle} in seconds. The bridge sends each program's active_s and idle_s
// (uba/engine/input_windows.active: a window in front with enough keyboard and
// mouse is active for its whole time in front, any other is idle), so active
// and idle add up to the time in front.
export function frontTime(p) {
  const front = Math.max(0, Number((p && p.focus_s) || 0))
  if (p && p.active_s != null) {
    const active = Math.min(front, Math.max(0, Number(p.active_s) || 0))
    return { front, active, idle: Math.max(0, front - active) }
  }
  // an answer from before the bridge sent active_s: input time as active
  const active = Math.min(front, Math.max(0, Number((p && p.input_s) || 0)))
  return { front, active, idle: Math.max(0, front - active) }
}

// Whose rows Time in front shows (round D152-UBATIME3, M1): the account the
// filter names, as the Workday reads it, or every account.
export function frontWho(person, data) {
  if (!person) return 'All accounts.'
  const names = (data && data.accounts) || []
  // a name two profiles share: both are read, as the Workday reads them
  if (data && data.account_count > 1) return `${data.account_count} accounts named ${/^s-1-/i.test(person) ? names[0] || person : person}.`
  return `${names.length ? names.join(', ') : person}'s account only.`
}

// A program's words under its name: in front at times, in a call (it used the
// microphone, round D152-UBATIME) though never in front, or only behind.
export function laneWords(p) {
  if (p && p.in_front) return 'in front at times'
  if (p && p.call_s > 0) return 'in a call, never in front'
  if (p && p.mic_s > 0) return 'used the microphone, never in front'
  return 'only in the background'
}

// Time in front's two lists (round D152-UBA6B): the programs with a figure to
// show - time in front, a call or the microphone - in the bridge's order
// (busiest first), and the ones that only ran behind other windows. Every
// figure of those reads 0 s, so they sit under one folded line, "Ran only in
// the background (N)", instead of between the programs that were used.
export function frontGroups(programs) {
  const shown = []
  const behind = []
  for (const p of programs || []) {
    const used = Math.round(frontTime(p).front) > 0 || Number((p && p.call_s) || 0) > 0
      || Number((p && p.mic_s) || 0) > 0
    ;(used ? shown : behind).push(p)
  }
  return { shown, behind }
}

// "Find a program": its file name, its label or any full path SRUM recorded
// for it holds the text, case ignored. No text matches every program.
// The background group open or folded: the reader's own click wins; until
// they click (null), it is open while a search matches one of its
// programs (round D152-UBA6B review: it could not be folded mid-search).
export function behindIsOpenFor(choice, searching, matches) {
  if (choice === true || choice === false) return choice
  return Boolean(searching && matches > 0)
}

export function frontMatches(p, text) {
  const q = String(text || '').trim().toLowerCase()
  if (!q) return true
  return [p && p.label, p && p.app, ...((p && p.paths) || [])]
    .some((s) => String(s || '').toLowerCase().includes(q))
}

// The figures' tooltip: where they come from, and a call or sound that the
// program had besides its time in front.
export function numsTitle(p) {
  const parts = ['Over this day only (an hourly record across midnight counts its share), each record counted once']
  if (p && p.call_s > 0) {
    parts.push(`In a call ${dur(p.call_s)}: the microphone was in use, in front or not`)
  }
  if (p && p.mic_s > 0) {
    parts.push(`Used the microphone ${dur(p.mic_s)}: not a meetings or messaging app, so not a call and not counted as use`)
  }
  if (p && p.sound_s > 0) {
    parts.push(`Playing sound ${dur(p.sound_s)}: sound out with no microphone, not counted as use`)
  }
  return parts.join('\n')
}

// The chosen zone's day as a span of UTC: {start, last, end, startMs, spanS,
// at(ts) -> seconds into the day, ticks every three hours}.
function useZoneDay(day) {
  const time = useTime()
  return useMemo(() => {
    const b = time.dayRange(day)
    const startMs = b.startMs
    const spanS = Math.max(3600, ((b.endMs || startMs + 86400000) - startMs) / 1000)
    const at = (ts) => {
      const ms = parseUtc(ts)
      return ms === null ? 0 : Math.min(spanS, Math.max(0, (ms - startMs) / 1000))
    }
    const ticks = []
    for (let s = 0; s <= spanS; s += 3 * 3600) {
      const p = localParts(startMs + s * 1000, time.pref, time.machine)
      const h = s >= spanS ? 24 : (p ? p.h : 0)
      const label = normalisePref(time.pref).clock === '12'
        ? `${h % 12 === 0 ? 12 : h % 12} ${h < 12 || h === 24 ? 'AM' : 'PM'}` : String(h).padStart(2, '0')
      ticks.push({ label, left: (100 * s) / spanS })
    }
    return { start: b.start, last: b.last, end: b.end, startMs, spanS, at, ticks }
  }, [day, time.pref, time.machine])
}

// The case's days in the window's zone, newest first, and the day shown: the
// filter's one day when it names one, else the newest.
function useDay(summary, filters) {
  const time = useTime()
  const days = useMemo(() => workdayDays(summary, time.pref, time.machine), [summary, time.pref, time.machine])
  const filterDay = time.filterDay(filters || {})
  const [picked, setPicked] = useState('')
  useEffect(() => { setPicked('') }, [filterDay])
  const day = (picked && days.includes(picked)) ? picked : (filterDay && days.includes(filterDay)) ? filterDay : days[0] || ''
  return { days, day, setDay: setPicked }
}

function DayPicker({ days, day, onDay }) {
  const i = days.indexOf(day)
  return (
    <div className="sa-day">
      <button type="button" className="sa-btn" disabled={i < 0 || i >= days.length - 1}
        onClick={() => onDay(days[i + 1])} title="The day before">‹</button>
      <select className="sa-sel" value={day} onChange={(e) => onDay(e.target.value)} aria-label="Day">
        {days.map((d) => <option key={d} value={d}>{d}</option>)}
      </select>
      <button type="button" className="sa-btn" disabled={i <= 0} onClick={() => onDay(days[i - 1])}
        title="The day after">›</button>
    </div>
  )
}

function Head({ title, sub, right }) {
  return (
    <div className="wd-head">
      <div>
        <h3>{title}</h3>
        {sub && <p className="wd-sub">{sub}</p>}
      </div>
      {right}
    </div>
  )
}

// ---------------------------------------------------------------- AI agent activity
export function AgentActivityView({ summary, filters, callAsync, onOpenRows }) {
  const time = useTime()
  const { days, day, setDay } = useDay(summary, filters)
  const zd = useZoneDay(day)
  const [data, setData] = useState(null)
  useEffect(() => {
    if (!day || !callAsync) return undefined
    let live = true
    setData(null)
    callAsync('getAgentSessions', JSON.stringify({ start: zd.start, end: zd.last }))
      .then((r) => { if (live) setData(r || { available: false, sessions: [], reason: 'The AI agent sessions could not be read.' }) })
      .catch(() => { if (live) setData({ available: false, sessions: [], reason: 'The AI agent sessions could not be read.' }) })
    return () => { live = false }
  }, [day, zd.start, zd.last, callAsync])
  const open = (rows) => { if (onOpenRows) onOpenRows(rows) }
  if (!summary) return <div className="wd-loading">Loading…</div>
  const sessions = (data && data.sessions) || []
  const parents = new Set(sessions.map((s) => s.session_id))
  return (
    <div className="who-drove sa-view" data-ua="agents">
      <div className="wd-intro">
        <h2>AI agent activity</h2>
        <p>
          What each AI agent session recorded itself doing (Claude Code, Gemini CLI, Codex and the other agents
          Crow-Eye reads): the requests it was given, the commands it ran, the programs those commands started
          and the files it changed. Every line opens its own row of the session record.
        </p>
      </div>
      <section className="wd-section">
        <Head title={day ? `AI agent sessions on ${day}` : 'AI agent sessions'}
          sub={day ? `Times are ${time.words(`${day} 12:00:00`)}.` : ''}
          right={days.length > 0 && <DayPicker days={days} day={day} onDay={setDay} />} />
        {!day && <div className="wd-empty">The case holds no day with activity.</div>}
        {day && !data && <div className="wd-loading">Reading the AI agent sessions…</div>}
        {day && data && (!data.available || !sessions.length) && (
          <div className="wd-empty">{data.reason || 'No AI agent session on this day.'}</div>
        )}
        {day && data && sessions.length > 0 && (
          <div className="wd-lanes">
            <div className="wd-axis">{zd.ticks.map((t) => <span key={t.left} style={{ left: `${t.left}%` }}>{t.label}</span>)}</div>
            {sessions.map((s) => {
              const a = s.first_ts ? zd.at(s.first_ts) : 0
              const b = s.last_ts ? zd.at(s.last_ts) : zd.spanS
              const sub = s.parent && parents.has(s.parent)
              return (
                <div className={'wd-lane' + (sub ? ' sub' : '')} key={s.session_id}>
                  <button type="button" className="wd-lane-label"
                    onClick={() => open({ db: 'ai_agents', table: 'ai_agent_sessions', rowids: [s.rowid], title: `${s.agent} session ${s.session_id}` })}>
                    <b>{sub ? `${s.agent} (sub-agent)` : s.agent}</b>
                    <span>{s.title || base(s.project) || String(s.session_id || '').slice(0, 8)}</span>
                  </button>
                  <div className="wd-track">
                    <div className="wd-span" style={{ left: `${(100 * a) / zd.spanS}%`, width: `${Math.max(0.3, (100 * (b - a)) / zd.spanS)}%` }} />
                    {(s.marks || []).map((m) => (
                      <button type="button" key={m.rowid} className={'wd-mark ' + (STEP_CLASS[m.kind] || 'm-notice')}
                        style={{ left: `${(100 * zd.at(m.ts)) / zd.spanS}%` }}
                        title={`${time.clock(m.ts, { seconds: true })} ${time.tag(m.ts)} - ${STEP_WORDS[m.kind] || m.kind}${m.words ? ':\n' + m.words : ''}`}
                        onClick={() => open({ db: 'ai_agents', table: 'ai_agent_steps', rowids: [m.rowid], title: `${s.agent}: ${STEP_WORDS[m.kind] || m.kind}` })} />
                    ))}
                  </div>
                  <span className="wd-lane-n">{fmt(s.marks_total)} steps</span>
                </div>
              )
            })}
            <div className="wd-keys">
              {Object.entries(STEP_WORDS).map(([k, words]) => <span key={k}><i className={'wd-mark static ' + STEP_CLASS[k]} />{words}</span>)}
            </div>
            {data.total_sessions > data.shown_sessions && (
              <p className="wd-note">The {fmt(data.shown_sessions)} busiest of {fmt(data.total_sessions)} sessions on this day are shown.</p>
            )}
          </div>
        )}
      </section>
      {sessions.map((s) => {
        // the day's own figures, the session's lifetime ones apart and
        // labelled; a time off the day carries its date (round D152-UBAFACTS)
        const facts = agentFacts(s, day, time.day)
        return (
        <section className="wd-section sa-session" key={'t' + s.session_id} data-ua-session={s.session_id}>
          <Head title={`${s.agent}${s.title ? ': ' + s.title : ''}`}
            sub={[s.user ? `Account ${s.user}` : '', s.project ? `in ${s.project}` : '', s.model ? `model ${s.model}` : '',
              agentSpanWords(s.first_ts, s.last_ts, day, (ts) => time.clock(ts), time.day)].filter(Boolean).join(' · ')} />
          <p className="sa-facts" data-ua="agent-day">{facts.day}</p>
          {facts.since && <p className="wd-note" data-ua="agent-since">{facts.since}</p>}
          <p className="sa-programs">
            <span className="sa-k">Programs its commands ran:</span>{' '}
            {(s.programs || []).length ? s.programs.join(', ') : 'none recorded'}
          </p>
          {(s.marks || []).length > 0 ? (
            <ol className="sa-steps">
              {s.marks.map((m) => (
                <li key={m.rowid}>
                  <button type="button" className="sa-step"
                    onClick={() => open({ db: 'ai_agents', table: 'ai_agent_steps', rowids: [m.rowid], title: `${s.agent}: ${STEP_WORDS[m.kind] || m.kind}` })}>
                    <span className="sa-clock">{time.clock(m.ts, { seconds: true })}</span>
                    <span className="sa-kind" data-kind={m.kind}>{STEP_WORDS[m.kind] || m.kind}</span>
                    {m.words ? <span className="sa-words">{m.words}</span> : null}
                  </button>
                </li>
              ))}
            </ol>
          ) : <p className="wd-note">No step of this session falls on this day.</p>}
          {s.marks_total > (s.marks || []).length && (
            <p className="wd-note">{fmt((s.marks || []).length)} of its {fmt(s.marks_total)} steps on this day are listed.</p>
          )}
        </section>
        )
      })}
    </div>
  )
}

// ---------------------------------------------------------------- time in front
export function TimeInFrontView({ summary, filters, callAsync, onOpenRows }) {
  const time = useTime()
  const { days, day, setDay } = useDay(summary, filters)
  const zd = useZoneDay(day)
  const [data, setData] = useState(null)
  const [all, setAll] = useState(false)
  // "Find a program" over every program of the day, and the folded line of
  // the programs that only ran in the background (round D152-UBA6B)
  const [find, setFind] = useState('')
  const [behindOpen, setBehindOpen] = useState(null)
  // the Workday's account: the filter's person, or every account (round D152-UBATIME3, M1)
  const person = workdayPerson(filters)
  useEffect(() => {
    if (!day || !callAsync) return undefined
    let live = true
    setData(null)
    setBehindOpen(null)
    callAsync('getInputLayer', JSON.stringify({ day, start: zd.start, end: zd.end, person }))
      .then((r) => { if (live) setData(r || { available: false, programs: [], reason: 'The input record could not be read.' }) })
      .catch(() => { if (live) setData({ available: false, programs: [], reason: 'The input record could not be read.' }) })
    return () => { live = false }
  }, [day, zd.start, zd.end, callAsync, person])
  const hh = (s) => time.clock(zd.startMs + s * 1000)
  const open = (p) => {
    if (onOpenRows) onOpenRows({ db: 'srum', table: 'srum_app_timeline', rowids: p.rowids, title: `${p.label} on ${day}` })
  }
  if (!summary) return <div className="wd-loading">Loading…</div>
  const programs = (data && data.programs) || []
  // the programs with a figure, and the ones that only ran behind (folded)
  const { shown, behind } = frontGroups(programs)
  const behindSet = new Set(behind)
  const searching = Boolean(find.trim())
  const progs = searching ? shown.filter((p) => frontMatches(p, find)) : all ? shown : shown.slice(0, 12)
  const behindShown = searching ? behind.filter((p) => frontMatches(p, find)) : behind
  const behindIsOpen = behindIsOpenFor(behindOpen, searching, behindShown.length)
  const totals = programs.reduce((t, p) => {
    const f = frontTime(p)
    return { front: t.front + f.front, active: t.active + f.active, idle: t.idle + f.idle }
  }, { front: 0, active: 0, idle: 0 })
  const seg = (a, b) => ({ left: `${(100 * a) / zd.spanS}%`, width: `${Math.max(0.12, (100 * (b - a)) / zd.spanS)}%` })
  // one program's lane: its name and words, its stretches and runs on the
  // day's axis, and its figures (wrapping, never cut: round D152-UBA6B)
  const lane = (p) => {
    const f = frontTime(p)
    return (
      <div className="wd-lane" key={p.app} data-ua-program={base(p.label)}>
        <button type="button" className="wd-lane-label" onClick={() => open(p)}
          title={`${p.label}\n${(p.users || []).join(', ')}\nOpen its ${(p.rowids || []).length} SRUM rows`}>
          <b>{base(p.label)}</b>
          <span>{laneWords(p)}</span>
        </button>
        <div className="wd-track" onClick={() => open(p)}>
          {(p.stretches || []).map(([a, b, fg], i) => <span key={'s' + i} className={'wd-stretch' + (fg ? ' fg' : '')} style={seg(a, b)} />)}
          {(p.focus_runs || []).map(([a, b], i) => <span key={'f' + i} className="wd-run focus" style={seg(a, b)} title={`In front ${hh(a)} to ${hh(b)}`} />)}
          {(p.input_runs || []).map(([a, b], i) => <span key={'i' + i} className="wd-run input" style={seg(a, b)} title={`Input ${hh(a)} to ${hh(b)}`} />)}
        </div>
        {behindSet.has(p) ? (
          // a program that only ran behind: no figures that all read 0 s
          <span className="wd-lane-nums" title={numsTitle(p)}><i>not in front</i></span>
        ) : (
        <span className="wd-lane-nums" title={numsTitle(p)}>
          <b>{dur(f.front)}</b> in front
          <i>active {dur(f.active)} · idle {dur(f.idle)}</i>
          {p.call_s > 0 && <i data-ua="front-call">in a call {dur(p.call_s)}{p.calls && p.calls.length ? `, ${callRanges(p.calls, time.clock)}` : ''}</i>}
          {p.mic_s > 0 && <i data-ua="front-mic">used the microphone {dur(p.mic_s)}</i>}
        </span>
        )}
      </div>
    )
  }
  return (
    <div className="who-drove sa-view" data-ua="in_front">
      <div className="wd-intro">
        <h2>Time in front</h2>
        <p>
          Which program was the window in front, and when, from Windows' own record (SRUM App Timeline). Time in
          front with keyboard or mouse input is active; time in front with none is idle. A meetings or messaging
          app that used the microphone was in a call for that time, even when its window was not in front; any
          other program only used the microphone, which is not counted as use. Each program opens its own rows.
        </p>
      </div>
      <section className="wd-section">
        <Head title={day ? `Programs in front on ${day}` : 'Programs in front'}
          sub={day ? `Times are ${time.words(`${day} 12:00:00`)}. ${frontWho(person, data)}` : ''}
          right={days.length > 0 && <DayPicker days={days} day={day} onDay={setDay} />} />
        {!day && <div className="wd-empty">The case holds no day with activity.</div>}
        {day && !data && <div className="wd-loading">Reading Windows' focus, keyboard and mouse record…</div>}
        {day && data && (!data.available || !programs.length) && (
          <div className="wd-empty">{data.reason || 'SRUM recorded no program on this day.'}</div>
        )}
        {day && data && programs.length > 0 && (
          <>
            <p className="sa-facts" data-ua="front-totals">
              In front: {dur(totals.front)} · active {dur(totals.active)} · idle {dur(totals.idle)}
            </p>
            <div className="wd-lanes input">
              {programs.length > 12 && (
                <div className="wd-find-row">
                  <input type="search" className="wd-find" value={find} onChange={(e) => { setFind(e.target.value); setBehindOpen(null) }}
                    placeholder={`Find a program among the ${fmt(programs.length)}`} aria-label="Find a program"
                    data-ua="front-find" />
                  {searching && (
                    <span className="wd-find-n">
                      {progs.length + behindShown.length === 0 ? 'No program matches.'
                        : `${fmt(progs.length + behindShown.length)} ${progs.length + behindShown.length === 1 ? 'program matches' : 'programs match'}`}
                    </span>
                  )}
                </div>
              )}
              <div className="wd-axis">{zd.ticks.map((t) => <span key={t.left} style={{ left: `${t.left}%` }}>{t.label}</span>)}</div>
              {progs.map((p) => lane(p))}
              {behindShown.length > 0 && (
                <div className="wd-behind" data-ua="front-behind">
                  <button type="button" className="wd-behind-head" aria-expanded={behindIsOpen}
                    onClick={() => setBehindOpen(!behindIsOpen)}>
                    <span className="wd-behind-caret">{behindIsOpen ? '▾' : '▸'}</span>
                    Ran only in the background ({fmt(behindShown.length)})
                    <span className="wd-behind-why">never the window in front, no call and no microphone on this day</span>
                  </button>
                  {behindIsOpen && behindShown.map((p) => lane(p))}
                </div>
              )}
              <div className="wd-keys">
                <span><i className="wd-run static focus" />In front (4-second record)</span>
                <span><i className="wd-run static input" />Keyboard or mouse input</span>
                <span><i className="wd-stretch static fg" />A stretch with focus</span>
                <span><i className="wd-stretch static" />A stretch only in the background</span>
              </div>
              <p className="wd-note">
                Windows keeps the second-by-second record only for the last minutes of each stretch, so the runs are
                samples; the numbers are the stretch totals. Input sent by software counts as input here too.
                {!searching && shown.length > 12 && (
                  <> <button type="button" className="wd-link" data-ua="front-all" onClick={() => setAll(!all)}>
                    {all ? 'Show the busiest 12' : `Show all ${fmt(shown.length)}`}
                  </button></>
                )}
                {data.total_programs > programs.length && (
                  <> The busiest {fmt(programs.length)} of the day's {fmt(data.total_programs)} programs are listed.</>
                )}
              </p>
            </div>
          </>
        )}
      </section>
    </div>
  )
}
