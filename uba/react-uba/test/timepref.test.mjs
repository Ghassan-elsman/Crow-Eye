// timepref.js: display-only zones and clocks over UTC storage. Run with a
// fixed zone for "mine" (package.json sets TZ=Europe/London), so the
// daylight-saving edges are the same on every machine.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  normalisePref, parseUtc, utcString, machineOffsetAt, offsetAt, offsetWords, zoneWords,
  fmtClock, fmtDay, localToUtc, utcToLocalInput, dayBoundsUtc, workingHoursUtc, clockWords,
} from '../src/timepref.js'

process.env.TZ = 'Europe/London'

// Egypt as a real case's registry records it: Bias -120 (UTC+02:00),
// daylight saving from the last Friday of April at 00:00 to the last
// Thursday of October at 23:59:59, DaylightBias -60.
const EGYPT = {
  known: true, name: 'Egypt Standard Time', offset_minutes: 120,
  dst: {
    start: { month: 4, dow: 5, occurrence: 5, hour: 0, minute: 0, second: 0 },
    end: { month: 10, dow: 4, occurrence: 5, hour: 23, minute: 59, second: 59 },
    delta_minutes: 60,
  },
}
const FIXED = { known: true, name: 'Fixed', offset_minutes: 330, dst: null }
const UNKNOWN = { known: false, reason: 'No time zone in the case registry.' }

const UTC = { zone: 'utc', clock: '24' }
const MACHINE = { zone: 'machine', clock: '24' }
const MINE = { zone: 'mine', clock: '24' }

test('a preference that is not one is the default: machine time (round D152-UBATIME3)', () => {
  assert.deepEqual(normalisePref(null), { zone: 'machine', clock: '24' })
  assert.deepEqual(normalisePref({ zone: 'mars', clock: 13 }), { zone: 'machine', clock: '24' })
  assert.deepEqual(normalisePref({ zone: 'machine', clock: 12 }), { zone: 'machine', clock: '12' })
})

test('UTC in, UTC out: the store shape round-trips', () => {
  const ms = parseUtc('2026-06-12 14:03:22')
  assert.equal(utcString(ms), '2026-06-12 14:03:22')
  assert.equal(parseUtc('not a time'), null)
  assert.equal(parseUtc(''), null)
})

test('12-hour clock at noon and midnight', () => {
  assert.equal(clockWords(0, 0, 0, '12'), '12:00 AM')
  assert.equal(clockWords(12, 0, 0, '12'), '12:00 PM')
  assert.equal(clockWords(23, 59, 0, '12'), '11:59 PM')
  assert.equal(clockWords(0, 5, 0, '24'), '00:05')
  assert.equal(fmtClock('2026-06-12 00:00:00', { zone: 'utc', clock: '12' }), '12:00 AM')
  assert.equal(fmtClock('2026-06-12 12:30:00', { zone: 'utc', clock: '12' }), '12:30 PM')
  assert.equal(fmtClock('2026-06-12 12:30:09', UTC, null, { seconds: true }), '12:30:09')
})

test('the machine zone applies its daylight-saving rule date by date', () => {
  // January: standard, UTC+02:00. June: daylight, UTC+03:00.
  assert.equal(machineOffsetAt(EGYPT, parseUtc('2026-01-15 12:00:00')), 120)
  assert.equal(machineOffsetAt(EGYPT, parseUtc('2026-06-15 12:00:00')), 180)
  // The last Friday of April 2026 is the 24th: 00:00 local = 22:00 UTC the day before.
  assert.equal(machineOffsetAt(EGYPT, parseUtc('2026-04-23 21:59:59')), 120)
  assert.equal(machineOffsetAt(EGYPT, parseUtc('2026-04-23 22:00:00')), 180)
  assert.equal(fmtClock('2026-06-15 12:00:00', MACHINE, EGYPT), '15:00')
  assert.equal(fmtClock('2026-01-15 12:00:00', MACHINE, EGYPT), '14:00')
  assert.equal(fmtClock('2026-01-15 12:00:00', MACHINE, FIXED), '17:30')
  assert.equal(fmtClock('2026-01-15 12:00:00', MACHINE, 60), '13:00')
})

test('an unknown machine zone falls back to UTC and says so', () => {
  assert.equal(machineOffsetAt(UNKNOWN, Date.now()), null)
  assert.equal(machineOffsetAt(null, Date.now()), null)
  assert.equal(fmtClock('2026-06-15 12:00:00', MACHINE, UNKNOWN), '12:00')
  assert.equal(zoneWords(MACHINE, UNKNOWN), 'UTC (machine zone not known)')
  assert.equal(localToUtc('2026-06-15 12:00', MACHINE, UNKNOWN), '2026-06-15 12:00:00')
})

test('every zone names itself', () => {
  const june = parseUtc('2026-06-15 12:00:00')
  const jan = parseUtc('2026-01-15 12:00:00')
  assert.equal(zoneWords(UTC, EGYPT, june), 'UTC')
  assert.equal(zoneWords(MACHINE, EGYPT, june), 'machine time, UTC+03:00')
  assert.equal(zoneWords(MACHINE, EGYPT, jan), 'machine time, UTC+02:00')
  assert.equal(zoneWords(MINE, EGYPT, june), 'your time, UTC+01:00')
  assert.equal(zoneWords(MINE, EGYPT, jan), 'your time, UTC+00:00')
  assert.equal(offsetWords(-330), 'UTC-05:30')
})

test('"mine" is this computer\'s zone, with its daylight saving', () => {
  assert.equal(offsetAt(MINE, parseUtc('2026-06-15 12:00:00')).minutes, 60)
  assert.equal(fmtClock('2026-06-15 12:00:00', MINE), '13:00')
  assert.equal(fmtClock('2026-01-15 12:00:00', { zone: 'mine', clock: '12' }), '12:00 PM')
  assert.equal(fmtDay('2026-06-15 23:30:00', MINE), '2026-06-16')
})

test('a local range is sent as UTC, and round-trips across the daylight-saving edges', () => {
  // London: clocks went forward 2026-03-29 01:00 UTC, back 2026-10-25 01:00 UTC.
  const walls = ['2026-03-28 23:30', '2026-03-29 00:59', '2026-03-29 03:00',
    '2026-10-24 23:00', '2026-10-25 03:00', '2026-12-31 23:59']
  for (const w of walls) {
    const utc = localToUtc(w, MINE)
    assert.match(utc, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/)
    assert.equal(utcToLocalInput(utc, MINE), w.replace(' ', 'T'), w)
  }
  assert.equal(localToUtc('2026-06-15 13:00', MINE), '2026-06-15 12:00:00')
  assert.equal(localToUtc('2026-01-15 13:00', MINE), '2026-01-15 13:00:00')
  // The machine's own edges: the last Friday of April, the last Thursday of October.
  for (const w of ['2026-04-23 23:59', '2026-04-24 01:00', '2026-10-29 22:00', '2026-10-30 12:00']) {
    assert.equal(utcToLocalInput(localToUtc(w, MACHINE, EGYPT), MACHINE, EGYPT), w.replace(' ', 'T'), w)
  }
  assert.equal(localToUtc('2026-06-15 15:00', MACHINE, EGYPT), '2026-06-15 12:00:00')
  assert.equal(localToUtc('2026-01-15 14:00', MACHINE, EGYPT), '2026-01-15 12:00:00')
  // UTC is UTC.
  assert.equal(localToUtc('2026-06-15T15:00', UTC), '2026-06-15 15:00:00')
})

test('a time inside the spring-forward gap moves on by the gap; nothing is invented', () => {
  // 01:30 London on 2026-03-29 never happened on the clock.
  const utc = localToUtc('2026-03-29 01:30', MINE)
  assert.equal(utc, '2026-03-29 01:30:00')
  assert.equal(utcToLocalInput(utc, MINE), '2026-03-29T02:30')
})

test('what is not a time is refused, not guessed', () => {
  assert.equal(localToUtc('', MINE), '')
  assert.equal(localToUtc('yesterday', UTC), '')
  assert.equal(localToUtc('2026-06-15', UTC), '')
  assert.equal(fmtClock(null, UTC), '—')
  assert.equal(utcToLocalInput('', UTC), '')
})

test('a day of the chosen zone is midnight to midnight, 23 hours on the spring day', () => {
  const b = dayBoundsUtc('2026-03-29', MINE)
  assert.equal(b.start, '2026-03-29 00:00:00')
  assert.equal(b.end, '2026-03-29 23:00:00')
  assert.equal((b.endMs - b.startMs) / 3600000, 23)
  assert.equal(b.last, '2026-03-29 22:59:59')
  const m = dayBoundsUtc('2026-06-15', MACHINE, EGYPT)
  assert.equal(m.start, '2026-06-14 21:00:00')
  assert.equal(m.end, '2026-06-15 21:00:00')
  const u = dayBoundsUtc('2026-06-15', UTC)
  assert.equal(u.start, '2026-06-15 00:00:00')
  assert.equal(u.last, '2026-06-15 23:59:59')
})

test('working hours are 09:00 to 17:00 of the chosen zone, sent as UTC', () => {
  assert.deepEqual(workingHoursUtc('2026-06-15', MACHINE, EGYPT),
    { start: '2026-06-15 06:00:00', end: '2026-06-15 13:59:59' })
  assert.deepEqual(workingHoursUtc('2026-06-15', UTC),
    { start: '2026-06-15 09:00:00', end: '2026-06-15 16:59:59' })
})

// ---- Dynamic DST (LO4): the machine's rule year by year -------------------
// Egypt had no daylight saving 2015-2022; the static rule holds only today's.
const EGYPT_YEARS = {
  ...EGYPT,
  years: {
    first: 2014, last: 2023,
    rules: {
      2014: { offset_minutes: 120, dst: { start: { month: 5, dow: 4, occurrence: 3, hour: 23, minute: 59, second: 59 }, end: { month: 9, dow: 4, occurrence: 5, hour: 23, minute: 59, second: 59 }, delta_minutes: 60 } },
      2016: { offset_minutes: 120, dst: null },
      2023: { offset_minutes: 120, dst: { start: { month: 4, dow: 4, occurrence: 5, hour: 23, minute: 59, second: 59 }, end: { month: 10, dow: 4, occurrence: 5, hour: 23, minute: 59, second: 59 }, delta_minutes: 60 } },
    },
  },
}

test('a year without daylight saving reads at the standard offset', () => {
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2016-07-01 12:00:00')), 120)
  // negative: the static rule alone puts the same instant an hour ahead
  assert.equal(machineOffsetAt(EGYPT, parseUtc('2016-07-01 12:00:00')), 180)
})

test("a year with its own rule uses it, and years outside take the nearest end's", () => {
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2023-07-01 12:00:00')), 180)
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2023-01-01 12:00:00')), 120)
  // 2014's rule began in May: 1 May 2014 is still standard time
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2014-05-01 12:00:00')), 120)
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2014-07-01 12:00:00')), 180)
  // 2030 takes 2023 (LastEntry); 2010 takes 2014 (FirstEntry)
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2030-07-01 12:00:00')), 180)
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2010-05-01 12:00:00')), 120)
  // a year absent from rules inside the range falls back to the static rule
  assert.equal(machineOffsetAt(EGYPT_YEARS, parseUtc('2019-07-01 12:00:00')), 180)
})

test('a summer 2016 time is shown and typed in that year\'s offset', () => {
  assert.equal(fmtClock('2016-07-01 12:00:00', MACHINE, EGYPT_YEARS), '14:00')
  assert.equal(localToUtc('2016-07-01 14:00', MACHINE, EGYPT_YEARS), '2016-07-01 12:00:00')
})

// ---- hour cells and ranges in the chosen zone (LO3) ------------------------
import { rebinHours, hourRangeUtc, filterDay, zoneHourOf } from '../src/timepref.js'

test('UTC hour cells move to the machine zone\'s day and hour, and add up', () => {
  const cells = [
    { day: '2026-01-14', hour: 23, events: 2, max_severity: 1 },     // 01:00 on the 15th, Egypt winter
    { day: '2026-01-15', hour: 0, events: 3, max_severity: 3 },      // 02:00
    { day: '2026-07-01', hour: 21, events: 1, max_severity: 1 },     // 00:00 on 2 July, Egypt summer (+3)
  ]
  const got = rebinHours(cells, MACHINE, EGYPT)
  const key = (c) => `${c.day} ${c.hour}`
  assert.deepEqual(got.map(key).sort(), ['2026-01-15 1', '2026-01-15 2', '2026-07-02 0'])
  // negative: in UTC nothing moves
  assert.deepEqual(rebinHours(cells, UTC, EGYPT).map(key).sort(), ['2026-01-14 23', '2026-01-15 0', '2026-07-01 21'])
  // two UTC hours landing in one zone hour are added up, worst severity kept
  const merged = rebinHours([{ day: '2026-01-15', hour: 0, events: 1, max_severity: 1, driver: 'person' },
    { day: '2026-01-15', hour: 0, events: 4, max_severity: 3, driver: 'person' }], MACHINE, EGYPT, (c) => c.driver)
  assert.equal(merged.length, 1)
  assert.equal(merged[0].events, 5)
  assert.equal(merged[0].max_severity, 3)
  assert.deepEqual(zoneHourOf('2026-01-15', 0, MACHINE, UNKNOWN), { day: '2026-01-15', hour: 0 })
})

test('a zone hour and a zone day are sent as UTC ranges, and a day filter is recognised', () => {
  assert.deepEqual(hourRangeUtc('2026-01-15', 2, MACHINE, EGYPT), { start: '2026-01-15 00:00:00', end: '2026-01-15 00:59:59' })
  assert.deepEqual(hourRangeUtc('2026-01-15', 2, UTC, EGYPT), { start: '2026-01-15 02:00:00', end: '2026-01-15 02:59:59' })
  const f = { start: '2026-01-14 22:00:00', end: '2026-01-15 21:59:59' }
  assert.equal(filterDay(f, MACHINE, EGYPT), '2026-01-15')
  // negative: the same range is not a whole UTC day
  assert.equal(filterDay(f, UTC, EGYPT), null)
  assert.equal(filterDay({ start: '', end: '' }, MACHINE, EGYPT), null)
})
