// AI AGENT SESSIONS, ONE DAY AT A TIME (round D152-UBAFACTS, #6): the words
// AgentActivity.jsx shows under "AI agent sessions on <day>", pure, so
// test/ubafacts.test.mjs holds them without a page.
//
// A session can run for weeks. Under one day the figures are that day's: the
// requests, commands and file changes of its steps within the day in the
// view's zone (uba/engine/drivers.agent_sessions, `day`). The session's
// lifetime figures stay as a secondary line, labelled with the date it began.

const fmt = (n) => Number(n || 0).toLocaleString('en-US')
const plural = (n, one, many) => `${fmt(n)} ${Number(n) === 1 ? one : many}`

// "31 requests · 120 commands · 4 file changes" from {prompts, commands, file_changes}
export function factWords(f) {
  const x = f || {}
  return [plural(x.prompts, 'request', 'requests'), plural(x.commands, 'command', 'commands'),
    plural(x.file_changes, 'file change', 'file changes')].join(' · ')
}

// {day, since}: the day's figures, and the lifetime line ('' when the session
// lies within the day and its lifetime figures are the day's own). `dayOf(ts)`
// is the view zone's day of a stored time. A session answer without `day`
// figures (an older bridge) shows its lifetime figures, labelled so.
export function agentFacts(s, day, dayOf) {
  const x = s || {}
  const life = { prompts: x.prompts || 0, commands: x.commands || 0, file_changes: x.file_changes || 0 }
  const began = x.first_ts && dayOf ? dayOf(x.first_ts) : ''
  const since = began ? `since ${began}` : 'over the whole session'
  if (!x.day) return { day: `${since}: ${factWords(life)}`, since: '' }
  const own = { prompts: x.day.prompts || 0, commands: x.day.commands || 0, file_changes: x.day.file_changes || 0 }
  const ended = x.last_ts && dayOf ? dayOf(x.last_ts) : ''
  const within = began === day && (!ended || ended === day)
  const same = own.prompts === life.prompts && own.commands === life.commands && own.file_changes === life.file_changes
  return { day: `On this day: ${factWords(own)}`, since: within && same ? '' : `${since}: ${factWords(life)}` }
}

// "13:55 to 14:02", with the date before a time that is not on `day`:
// "2026-11-16 08:26 to 14:02". `clock(ts)` and `dayOf(ts)` read the view's zone.
export function agentSpanWords(first, last, day, clock, dayOf) {
  if (!first) return ''
  const at = (ts) => {
    const d = dayOf ? dayOf(ts) : ''
    return d && d !== day ? `${d} ${clock(ts)}` : clock(ts)
  }
  return `${at(first)} to ${at(last || first)}`
}
