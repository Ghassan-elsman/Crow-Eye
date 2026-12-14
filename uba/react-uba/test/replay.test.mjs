// replay.js: what the desktop's Replay the day draws, in what order, on which
// lane, and what its controls do - without a page.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  replayModel, replayIndex, stepTo, nextOfGroup, advance, replayTicks, brushSpan, hourAround,
  replayStatus, personLanes, driverLane, DRIVER_LANES, REPLAY_MAX, PERSON_LANES_MAX, ZOOM_MIN_S,
} from '../src/replay.js'
import { dayBoundsUtc } from '../src/timepref.js'

const UTC = { zone: 'utc', clock: '24' }
const DAY = dayBoundsUtc('2026-06-12', UTC)
const ev = (id, ts, extra) => ({
  event_id: id, ts_start: ts, ts_end: null, activity: 'program_run', description: 'ran ' + id,
  severity: 'routine', actor_type: 'User', actor_name: 'alice', actor_sid: 'S-1-5-21-1', operator: 'person',
  ...extra,
})

// Round UA round 7 (re-locked by the UA test author, the coordinator's R1):
// the replay's lanes are the lanes, an activity on its own (the store's
// `actor`); who-drove's "automation" on a row with no label is not decided.
// Round 11 (amended by the UA test author, R11-8 and R11-9: the
// record-based lane is kept): the AI agents' lane holds
// the AI tool's own session record, and a row with no stored lane is not
// decided, never the person from its stored verdict.
test('the driver lanes are the five lanes, "not decided" last', () => {
  assert.deepEqual(DRIVER_LANES.map((l) => l.key), ['person', 'ai', 'apps', 'computer', 'undecided'])
  assert.equal(driverLane({ actor: 'person', operator: 'person' }), 'person')
  assert.equal(driverLane({ operator: 'person' }), 'undecided')
  assert.equal(driverLane({ operator: 'remote_person' }), 'undecided')
  assert.equal(driverLane({ rule_id: 'ai_agent_turn', actor: 'ai' }), 'ai')
  assert.equal(driverLane({ rule_id: 'ai_agent_turn' }), 'undecided')
  assert.equal(driverLane({ operator: 'automation' }), 'undecided')
  assert.equal(driverLane({ operator: 'automation', actor: 'apps' }), 'apps')
  assert.equal(driverLane({ operator: 'program', actor: 'computer' }), 'computer')
  assert.equal(driverLane({}), 'undecided')
})

test('only the day\'s activities are placed, oldest first, in seconds since its midnight', () => {
  const m = replayModel([
    ev('b', '2026-06-12 10:00:00'), ev('a', '2026-06-12 09:00:30'),
    ev('x', '2026-06-11 23:59:59'), ev('y', '2026-06-13 00:00:00'), ev('z', null),
  ], DAY)
  assert.deepEqual(m.items.map((i) => i.id), ['a', 'b'])
  assert.equal(m.items[0].t, 9 * 3600 + 30)
  assert.equal(m.read, 2)
  assert.equal(m.span, 86400)
  assert.equal(m.cut, null)
})

test('a machine day is placed from the machine\'s midnight', () => {
  const egypt = { known: true, offset_minutes: 120, dst: null }
  const day = dayBoundsUtc('2026-06-12', { zone: 'machine', clock: '24' }, egypt)
  const m = replayModel([ev('a', '2026-06-11 22:30:00'), ev('b', '2026-06-12 21:59:00'),
    ev('c', '2026-06-12 22:00:00')], day)
  assert.deepEqual(m.items.map((i) => [i.id, i.t]), [['a', 30 * 60], ['b', 86340]])
})

// Round D152-UBAFACTS (#7): the bound thins the routine activities evenly over
// the whole day instead of drawing only its first ones, and says so.
test('the bound is drawn and said', () => {
  const many = []
  for (let i = 0; i < REPLAY_MAX + 5; i++) {
    many.push(ev('e' + String(i).padStart(4, '0'), '2026-06-12 ' + String(Math.floor(i / 60) % 24).padStart(2, '0') + ':' + String(i % 60).padStart(2, '0') + ':00'))
  }
  const m = replayModel(many, DAY)
  assert.ok(m.items.length <= REPLAY_MAX)
  assert.equal(m.read, REPLAY_MAX + 5)
  assert.ok(m.items.at(-1).t >= 10 * 3600, 'the last hour of the day is drawn')
  assert.match(m.cut, /of the 605 activities of this day, across the whole day/)
  assert.match(m.cut, /routine events thinned: 1 in 2 shown/)
})

test('input is a band, not a dot; a session is clipped to the day', () => {
  const m = replayModel([
    ev('i', '2026-06-12 08:00:00', { activity: 'input', ts_end: '2026-06-12 08:30:00' }),
    ev('a', '2026-06-12 09:00:00'),
  ], DAY, { sessions: [
    { username: 'alice', start_ts: '2026-06-11 20:00:00', end_ts: '2026-06-12 02:00:00' },
    { username: 'bob', start_ts: '2026-06-12 22:00:00', end_ts: null },
    { username: 'carol', start_ts: '2026-06-10 08:00:00', end_ts: '2026-06-10 09:00:00' },
  ] })
  assert.deepEqual(m.items.map((i) => i.id), ['a'])
  assert.deepEqual(m.input.map((b) => [b.from, b.to]), [[8 * 3600, 8.5 * 3600]])
  assert.deepEqual(m.sessions.map((s) => [s.who, s.from, s.to, s.open]),
    [['alice', 0, 2 * 3600, false], ['bob', 22 * 3600, 86400, true]])
})

test('lanes by driver put each activity on its group\'s lane', () => {
  const m = replayModel([ev('p', '2026-06-12 01:00:00', { actor: 'person' }),
    ev('s', '2026-06-12 02:00:00', { operator: 'automation' }),
    ev('ai', '2026-06-12 03:00:00', { rule_id: 'ai_agent_turn', operator: '', actor: 'ai' }),
    ev('u', '2026-06-12 04:00:00', { operator: '' }),
    ev('n', '2026-06-12 05:00:00')], DAY)
  // round 7 (R1): the five lanes; an unlabelled automation is not decided.
  // Round 11 (R11-8, R11-9): the AI tool's own record on the AI lane, and the
  // person's verdict with no stored lane ('n') not decided
  assert.deepEqual(m.items.map((i) => [i.id, i.laneKey, i.lane]),
    [['p', 'person', 0], ['s', 'undecided', 4], ['ai', 'ai', 1], ['u', 'undecided', 4], ['n', 'undecided', 4]])
})

test('lanes by person: the busiest first, at most eight, the rest as others', () => {
  const people = []
  for (let p = 0; p < PERSON_LANES_MAX + 2; p++) {
    for (let k = 0; k <= p; k++) people.push(ev(`p${p}-${k}`, '2026-06-12 10:00:00', { actor_name: 'user' + p, actor_sid: 'S-' + p }))
  }
  people.push(ev('sys', '2026-06-12 11:00:00', { actor_type: 'System', actor_name: '' }))
  // signed in is context, not the person who acted: no lane of its own
  people.push(ev('ctx', '2026-06-12 11:30:00', { actor_type: '', actor_name: '', session_user: 'zed' }))
  const lanes = personLanes(people)
  assert.equal(lanes.length, PERSON_LANES_MAX + 2)
  assert.equal(lanes[0].words, 'user9')
  assert.equal(lanes[PERSON_LANES_MAX].key, 'others')
  assert.equal(lanes[PERSON_LANES_MAX + 1].key, 'none')
  assert.ok(!lanes.some((l) => l.words === 'zed'))
  const m = replayModel(people, DAY, { mode: 'person' })
  const by = Object.fromEntries(m.items.map((i) => [i.id, i.laneKey]))
  assert.equal(by['p9-0'], 'sid:S-9')
  assert.equal(by['p0-0'], 'others')
  assert.equal(by.sys, 'none')
  assert.equal(by.ctx, 'none')
})

test('a person is one person under one SID, whatever names they had', () => {
  const lanes = personLanes([ev('a', '2026-06-12 10:00:00', { actor_name: 'al' }), ev('b', '2026-06-12 10:00:00')])
  assert.equal(lanes.length, 1)
  assert.equal(lanes[0].sid, 'S-1-5-21-1')
})

test('step, next of a group, and the index the story follows', () => {
  const m = replayModel([ev('a', '2026-06-12 01:00:00'),
    ev('b', '2026-06-12 02:00:00', { activity: 'logon' }), ev('c', '2026-06-12 03:00:00')], DAY)
  const items = m.items
  assert.equal(replayIndex(items, 0), -1)
  assert.equal(replayIndex(items, 7200), 1)
  assert.equal(stepTo(items, 3600, 1), 7200)
  assert.equal(stepTo(items, 7200, -1), 3600)
  assert.equal(stepTo(items, 3600, -1), null)
  assert.equal(stepTo(items, 10800, 1), null)
  assert.equal(nextOfGroup(items, 0, 'signins'), 7200)
  assert.equal(nextOfGroup(items, 7200, 'signins'), null)
  assert.equal(items[1].group, 'signins')
})

test('play holds at the end of the range', () => {
  assert.deepEqual(advance(0, 1000, 3600, { from: 0, to: 86400 }), { t: 3600, done: false })
  assert.deepEqual(advance(86000, 1000, 3600, { from: 0, to: 86400 }), { t: 86400, done: true })
  assert.deepEqual(advance(100, -50, 3600, { from: 0, to: 200 }), { t: 100, done: false })
})

test('ticks follow the zoom and carry the chosen clock\'s words', () => {
  assert.equal(replayTicks({ from: 0, to: 86400 }, null, 86400).length, 9)
  assert.equal(replayTicks({ from: 0, to: 4 * 3600 }).length, 5)
  const fine = replayTicks({ from: 3600, to: 7200 }, (s) => 'at ' + s)
  assert.equal(fine[1].words, 'at 4500')
  // a 23-hour day ends at its own end
  assert.equal(replayTicks({ from: 0, to: 82800 }, null, 82800).at(-1).s, 75600)
  assert.equal(replayTicks({ from: 0, to: 90000 }, null, 82800).at(-1).s, 75600)
})

test('a drag zooms; a click or a sliver does not', () => {
  assert.deepEqual(brushSpan({ from: 0, to: 86400 }, 0.5, 0.25), { from: 21600, to: 43200 })
  assert.equal(brushSpan({ from: 0, to: 86400 }, 0.5, 0.5), null)
  assert.equal(brushSpan({ from: 0, to: 3600 }, 0, (ZOOM_MIN_S - 60) / 3600), null)
  assert.deepEqual(hourAround(600), { from: 0, to: 7200 })
  assert.deepEqual(hourAround(86000), { from: 79200, to: 86400 })
})

test('the readout says where the playhead is, and when nothing matches', () => {
  const m = replayModel([ev('a', '2026-06-12 01:00:00')], DAY, { clockAt: () => '01:00 UTC' })
  assert.match(replayStatus(m, 0, false, () => 'T'), /before the first activity/)
  assert.match(replayStatus(m, 4000, true, () => 'T'), /playing: activity 1 of the 1 drawn\. 01:00 UTC, App execution: ran a/)
  assert.match(replayStatus(replayModel([], DAY), 0, false, () => 'T'), /no activity .* matches the filters/)
})
