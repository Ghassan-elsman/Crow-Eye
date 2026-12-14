// Round D152-UBATIME3, review L3: the Workday's "mine" zone is the reader's
// zone through the whole day, as Time in front reads its day, so the two
// agree on a daylight-saving day. The page's zone is set to New York here.
// Run: node --test test/ubatime3dst.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { dayBoundsUtc } from '../src/timepref.js'
import { mineZone, workdayPerson } from '../src/workday.js'

process.env.TZ = 'America/New_York'

test('the page reads New York time here', () => {
  assert.equal(new Date(Date.UTC(2026, 0, 15, 12)).getTimezoneOffset(), 300)
})

test('spring forward: the offset at midnight and its change at 2 AM, to the minute', () => {
  assert.deepEqual(mineZone('2026-03-08', null),
    { offset_minutes: -300, offset_changes: [{ at: '2026-03-08 07:00:00', minutes: -240 }] })
  // the same 23-hour day Time in front reads (dayBoundsUtc), and the engine's Zone gives for it
  const b = dayBoundsUtc('2026-03-08', { zone: 'mine' }, null)
  assert.deepEqual([b.start, b.end], ['2026-03-08 05:00:00', '2026-03-09 04:00:00'])
})

test('fall back: the change at 2 AM daylight time, on a 25-hour day', () => {
  assert.deepEqual(mineZone('2026-11-01', null),
    { offset_minutes: -240, offset_changes: [{ at: '2026-11-01 06:00:00', minutes: -300 }] })
  const b = dayBoundsUtc('2026-11-01', { zone: 'mine' }, null)
  assert.deepEqual([b.start, b.end], ['2026-11-01 04:00:00', '2026-11-02 05:00:00'])
})

test('an ordinary day sends one offset and no change', () => {
  assert.deepEqual(mineZone('2026-03-09', null), { offset_minutes: -240, offset_changes: [] })
  assert.deepEqual(mineZone('2026-12-12', null), { offset_minutes: -300, offset_changes: [] })
})

test("the Workday and Time in front ask for the filter's one person", () => {
  assert.equal(workdayPerson({ actor_sids: ['S-1-5-21-1-1001'], actors: ['alice'] }), 'S-1-5-21-1-1001')
  assert.equal(workdayPerson({ actors: ['alice'] }), 'alice')
  assert.equal(workdayPerson({}), '')
  assert.equal(workdayPerson(undefined), '')
})
