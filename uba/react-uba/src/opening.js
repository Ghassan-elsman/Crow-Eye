// The window's opening screen (round D152-UBA6B): the story is drawn under it
// and it lifts when the Workday has its first answer - or that answer failed,
// or there is no day to read - and after OPENING_MAX_MS whatever happened.
// A read whose slot raised comes back null (callAsync logs __asyncError): a
// failure, said at once, never an answer still to come.

export const OPENING_MAX_MS = 15000

// One reader's answer: 'answer', 'pending' (the analysis is running again;
// the reload after it asks again) or 'failed' (no answer, or an error).
export function readOutcome(r) {
  if (!r) return { state: 'failed', error: '' }
  if (r.pending) return { state: 'pending', error: '' }
  if (r.error) return { state: 'failed', error: String(r.error) }
  return { state: 'answer', error: '' }
}

// The Workday card has settled: the answer for the day and zone shown is in,
// or the read failed, or the case has no day to read.
export function workdaySettled({ ans, failed, summary, days, day, zone }) {
  const shown = Boolean(ans && ans.day === day && ans.zone && ans.zone.kind === zone && !ans.loading)
  return Boolean(shown || failed || (summary && !(days && days.length)))
}

// The opening screen covers the window: the story's first answer is not in
// yet and the time limit has not passed. Other views are drawn as they come.
export function gateHeld({ opened, view }) {
  return !opened && view === 'storyline'
}

// The newest read of a kind wins (round D152-UBA6C): start() gives a check
// that holds only while no later read of that kind started and the kind was
// not cancelled - a summary read retried and then overtaken by a new
// analysis must not land.
export function newestOnly() {
  let n = 0
  return {
    start() { const id = ++n; return () => id === n },
    cancel() { n += 1 },
  }
}

// One such read: `call()` asks; its answer reaches `on.answer`, its failure
// (no answer, an error, a throw) `on.failed`, only while it is the newest.
// Resolves to 'answer', 'pending', 'failed' or 'stale'.
export function readNewest(newest, call, on = {}) {
  const live = newest.start()
  return Promise.resolve()
    .then(() => call())
    .catch(() => null)
    .then((r) => {
      if (!live()) return 'stale'
      const got = readOutcome(r)
      if (got.state === 'failed' && on.failed) on.failed(got.error)
      if (got.state === 'answer' && on.answer) on.answer(r)
      return got.state
    })
}

// The Workday card's read: its answer, whether it failed and why. A new read
// (another day, zone or account, or Retry) clears an old failure at once, so
// the amber line never stays up over a day being read (round D152-UBA6C);
// the answer on screen is kept, marked loading, until the new one is in.
export const WORKDAY_IDLE = { ans: null, failed: false, error: '' }

export function workdayRead(state, ev) {
  switch (ev && ev.type) {
    case 'start':
      return { ans: state.ans ? { ...state.ans, loading: true } : null, failed: false, error: '' }
    case 'answer':
      return { ans: ev.answer, failed: false, error: '' }
    case 'failed':
      return { ans: null, failed: true, error: String(ev.error || '') }
    default:
      return state
  }
}
