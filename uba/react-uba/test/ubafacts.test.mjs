// Round D152-UBAFACTS: the facts the slim UBA's views report, on synthetic
// days. #7 Replay the day covers the whole day; #6 the AI agent page shows the
// day's own figures under "AI agent sessions on <day>".
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { replayModel, thinEvenly, isNotable, isFlaggedSeverity, REPLAY_MAX, REPLAY_NOTABLE_MAX } from '../src/replay.js'
import { agentFacts, agentSpanWords, factWords } from '../src/agentday.js'
import { dayBoundsUtc } from '../src/timepref.js'

const DAY = dayBoundsUtc('2026-12-12', { zone: 'utc', clock: '24' })
const pad = (n) => String(n).padStart(2, '0')
const at = (s) => `2026-12-12 ${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`
const ev = (id, s, severity = 'routine') => ({
  event_id: id, ts_start: at(s), ts_end: null, activity: 'program_run', description: 'ran ' + id,
  severity, actor_type: 'User', actor_name: 'alice', actor: 'person',
})

// #7: 5,000 routine activities from 06:00 to 20:00 and 40 notable ones
// spread over the day; before, the first 600 by time were drawn: nothing
// after about 07:41.
function busyDay() {
  const out = []
  for (let i = 0; i < 5000; i++) out.push(ev('r' + String(i).padStart(5, '0'), 6 * 3600 + Math.floor(i * 14 * 3600 / 5000)))
  for (let k = 0; k < 40; k++) out.push(ev('n' + pad(k), 6 * 3600 + k * 1200 + 7, k % 2 ? 'notable' : 'suspicious'))
  return out
}

test('#7 replay draws every hour of a 5,000-activity day, not its first 600', () => {
  const m = replayModel(busyDay(), DAY, { total: 5040, routineTotal: 5000 })
  const hours = new Set(m.items.map((i) => Math.floor(i.t / 3600)))
  for (let h = 6; h < 20; h++) assert.ok(hours.has(h), 'hour ' + h + ' is drawn')
  assert.ok(m.items.at(-1).t >= 19 * 3600, 'the evening is drawn')
  assert.ok(m.items.length <= REPLAY_MAX + 40)
})

test('#7 every notable activity is drawn; routine ones are thinned evenly and said', () => {
  const m = replayModel(busyDay(), DAY, { total: 5040, routineTotal: 5000 })
  const drawn = new Set(m.items.map((i) => i.id))
  for (let k = 0; k < 40; k++) assert.ok(drawn.has('n' + pad(k)), 'notable n' + pad(k) + ' is drawn')
  const routineShown = m.items.filter((i) => !isNotable(i.e)).length
  assert.equal(m.thinned.routineShown, routineShown)
  assert.equal(m.thinned.step, Math.round(5000 / routineShown))
  assert.match(m.cut, /routine events thinned: 1 in \d+ shown/)
  assert.match(m.cut, /of the 5,040 activities of this day/)
  // each hour keeps about the same share
  const per = new Map()
  for (const i of m.items) if (!isNotable(i.e)) per.set(Math.floor(i.t / 3600), (per.get(Math.floor(i.t / 3600)) || 0) + 1)
  const counts = [...per.values()]
  assert.ok(Math.max(...counts) - Math.min(...counts) <= 2, counts.join(','))
})

test('#7 the bridge\'s routine total sets the share said', () => {
  // the bridge sent 2,000 of 8,000 routine activities; the replay draws 600
  const sent = []
  for (let i = 0; i < 2000; i++) sent.push(ev('r' + i, Math.floor(i * 86000 / 2000)))
  const m = replayModel(sent, DAY, { total: 8000, routineTotal: 8000 })
  assert.equal(m.thinned.step, Math.round(8000 / m.thinned.routineShown))
  assert.ok(m.thinned.step >= 13)
})

test('#7 a day that fits is drawn whole and says nothing', () => {
  const m = replayModel([ev('a', 3600), ev('b', 7200, 'notable')], DAY, { total: 2, routineTotal: 1 })
  assert.equal(m.items.length, 2)
  assert.equal(m.thinned, null)
  assert.equal(m.cut, null)
})

test('#7 thinEvenly keeps each hour\'s first and fits the budget', () => {
  const list = []
  for (let i = 0; i < 1000; i++) list.push({ t: i * 30 })
  const { kept, step } = thinEvenly(list, 100)
  assert.ok(kept.length <= 100 && step >= 10)
  assert.ok(kept.some((x) => x.t === 0) && kept.some((x) => x.t === 3600 * 8))
})

// #6: a session begun on 16 Nov, 798 requests over its life, 31 on the day
const DAYOF = (ts) => String(ts).slice(0, 10)
const CLOCK = (ts) => String(ts).slice(11, 16)
const long = {
  agent: 'Claude Code', first_ts: '2026-11-16 06:26:52', last_ts: '2026-12-12 12:04:47',
  prompts: 798, commands: 4217, file_changes: 193, day: { prompts: 31, commands: 240, file_changes: 1 },
}

test('#6 the day\'s figures come first; the lifetime ones are labelled with the start date', () => {
  const f = agentFacts(long, '2026-12-12', DAYOF)
  assert.equal(f.day, 'On this day: 31 requests · 240 commands · 1 file change')
  assert.equal(f.since, 'since 2026-11-16: 798 requests · 4,217 commands · 193 file changes')
})

test('#6 a session within the day says its figures once', () => {
  const s = { first_ts: '2026-12-12 08:09:38', last_ts: '2026-12-12 12:08:41', prompts: 0, commands: 151,
    file_changes: 3, day: { prompts: 0, commands: 151, file_changes: 3 } }
  const f = agentFacts(s, '2026-12-12', DAYOF)
  assert.equal(f.day, 'On this day: 0 requests · 151 commands · 3 file changes')
  assert.equal(f.since, '')
})

test('#6 the header\'s times carry a date when they are not on the day', () => {
  assert.equal(agentSpanWords(long.first_ts, long.last_ts, '2026-12-12', CLOCK, DAYOF), '2026-11-16 06:26 to 12:04')
  assert.equal(agentSpanWords('2026-12-12 08:09:38', '2026-12-13 01:00:00', '2026-12-12', CLOCK, DAYOF),
    '08:09 to 2026-12-13 01:00')
  assert.equal(agentSpanWords('2026-12-12 08:09:38', '2026-12-12 12:08:41', '2026-12-12', CLOCK, DAYOF), '08:09 to 12:08')
  assert.equal(factWords({ prompts: 1, commands: 1, file_changes: 1 }), '1 request · 1 command · 1 file change')
})

// Review 4: a day of 50,000 notable activities. The bridge sent at most
// 5,000 rows; the replay draws every suspicious and critical one, the notable
// ones evenly across the day up to REPLAY_NOTABLE_MAX, and says how many
// notable ones it left out.
test('review 4: a day of 50,000 notable events draws them evenly and says the cut', () => {
  const sent = []
  for (let i = 0; i < 4960; i++) sent.push(ev('n' + i, Math.floor(i * 86399 / 4960), 'notable'))
  for (let k = 0; k < 40; k++) sent.push(ev('s' + k, k * 2000 + 11, k % 4 ? 'suspicious' : 'critical'))
  const m = replayModel(sent, DAY, { total: 50040, routineTotal: 0, notableTotal: 50000, flaggedTotal: 40 })
  const drawn = new Set(m.items.map((i) => i.id))
  for (let k = 0; k < 40; k++) assert.ok(drawn.has('s' + k), 'suspicious or critical s' + k + ' is drawn')
  const notable = m.items.filter((i) => isNotable(i.e) && !isFlaggedSeverity(i.e))
  assert.ok(notable.length <= REPLAY_NOTABLE_MAX)
  assert.ok(notable.length >= REPLAY_NOTABLE_MAX / 2)  // every step-th of each hour: 1,248 here
  const hours = new Set(notable.map((i) => Math.floor(i.t / 3600)))
  assert.equal(hours.size, 24)
  assert.equal(m.notableMissing, 50000 - notable.length)
  const fmt = (n) => n.toLocaleString('en-US')
  assert.ok(m.cut.includes(`${fmt(50000 - notable.length)} notable events not drawn; see the event list.`), m.cut)
  // the only "of the N" is the day's total (the locked d152 test reads it so)
  assert.deepEqual([...m.cut.matchAll(/of the ([\d,]+)(?! drawn)/g)].map((x) => x[1]), ['50,040'])
})

test('review 4: suspicious or critical events the bridge could not send are said too', () => {
  const sent = [ev('s1', 3600, 'suspicious'), ev('c1', 7200, 'critical')]
  const m = replayModel(sent, DAY, { total: 9000, routineTotal: 0, notableTotal: 0, flaggedTotal: 9000 })
  assert.equal(m.flaggedMissing, 8998)
  assert.match(m.cut, /8,998 suspicious or critical events not drawn; see the event list\./)
  // re-review 3: never "every suspicious and critical one" when some are missing
  assert.doesNotMatch(m.cut, /every suspicious/)
  assert.match(m.cut, /across the whole day: 2 suspicious or critical ones spread evenly over the day, /)
  assert.deepEqual([...m.cut.matchAll(/of the ([\d,]+)(?! drawn)/g)].map((x) => x[1]), ['9,000'])
})
