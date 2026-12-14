// The time preference and the machine's zone, for every view that prints a
// time (the filter bar, the story's cards, the day strip, Replay the day, the
// timeline rail, the Activity Map, the drivers tab and Sign-ins).
// App holds both: the preference from the bridge's getTimePref (saved with
// setTimePref), the zone from getCaseTimeZone. See timepref.js.
import { createContext, useContext } from 'react'
import {
  DEFAULT_PREF, fmtClock, fmtDateTime, fmtDay, zoneWords, zoneTag, parseUtc, rebinHours,
  hourRangeUtc, dayBoundsUtc, filterDay,
} from './timepref.js'

export const TimeContext = createContext({
  pref: DEFAULT_PREF, machine: null, setPref: () => {},
})

// A stored time or epoch ms as ms; undefined (now) for none.
function at(ts) {
  const ms = parseUtc(ts)
  return ms === null ? undefined : ms
}

// {pref, machine, setPref, clock(ts, opts), dateTime(ts, opts), day(ts),
// words(ts), tag(ts), rebin(cells, keyOf), hourRange(day, hour),
// dayRange(day), filterDay(filters)}: times of stored UTC in the chosen zone,
// the zone's name at that time, and hour cells / ranges in that zone.
export function useTime() {
  const ctx = useContext(TimeContext)
  const { pref, machine } = ctx
  return {
    ...ctx,
    clock: (ts, opts) => fmtClock(ts, pref, machine, opts),
    dateTime: (ts, opts) => fmtDateTime(ts, pref, machine, opts),
    day: (ts) => fmtDay(ts, pref, machine),
    words: (ts) => zoneWords(pref, machine, at(ts)),
    tag: (ts) => zoneTag(pref, machine, at(ts)),
    rebin: (cells, keyOf) => rebinHours(cells, pref, machine, keyOf),
    hourRange: (day, hour) => hourRangeUtc(day, hour, pref, machine),
    dayRange: (day) => dayBoundsUtc(day, pref, machine),
    filterDay: (filters) => filterDay(filters, pref, machine),
  }
}
