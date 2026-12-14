"""
The evidence machine's own time zone, for the User Behavior window's
"Machine" time choice (uba_bridge.getCaseTimeZone).

Display only. Every time the store holds and the bridge sends stays UTC; the
window converts on the way to the screen (react-uba/src/timepref.js), and this
module tells it what the machine's clock was: its standard offset and, when
the case holds them, the daylight-saving rule's two transitions, so a time in
June and a time in January are each read with the offset in force then.

Read from the case's registry database, which Crow-Eye's registry parsers fill
from SYSTEM\\CurrentControlSet\\Control\\TimeZoneInformation:

  time_zone      the key's raw values (Bias, DaylightBias, DaylightStart,
                 StandardStart, TimeZoneKeyName, ActiveTimeBias). The value
                 column is `row_data` in a current parse and `data` in an
                 older one; the transition rules are decoded with
                 registry_binary_parser.parse_tz_transition_rule, the same
                 decoder the parser uses (and whose docstring says why the
                 16 bytes are NOT a SYSTEMTIME).
  TimeZoneInfo   one decoded row (time_zone_name, bias, active_time_bias,
                 daylight_bias in a current parse). It answers alone when
                 the raw Bias and ActiveTimeBias are missing or unusable (its
                 bias the standard offset only when it agrees with its own
                 active_time_bias); it holds no rule bytes, so that answer
                 has no daylight-saving rule and says so. Beside usable raw
                 values it is read for the agreement only: its bias is the
                 standard offset when the raw Bias is unusable and it agrees
                 with the raw ActiveTimeBias, its active_time_bias is the
                 offset at collection when the raw ActiveTimeBias is unusable
                 and it agrees with the raw Bias, and its daylight_bias stands
                 in for an unusable raw DaylightBias in either check.

A bias is stored unsigned by older parses (4294967176 for -120); it is read
through usable_bias (registry_binary_parser.usable_bias, or this module's
headless copy of it), which gives None, never 0, for a value it cannot use.
Windows keeps UTC = local + bias, so the offset a person reads is -bias
minutes.

What it answers (JSON-safe):
  {"known": true, "name", "offset_minutes" (standard), "active_offset_minutes",
   "dst": {"start", "end", "delta_minutes"} | null, "dst_note",
   "source": "registry/time_zone" | "registry/TimeZoneInfo",
   "active_state_unknown": true when whether daylight saving was in force at
   collection could not be read (the note then says so)}
  {"known": false, "reason": "..."}   - the window then shows UTC and says so.

A rule is {"month", "dow" (0 = Sunday), "occurrence" (1-4, 5 = last), "hour",
"minute", "second"}: "start" is when daylight saving begins, in the zone's
standard time; "end" is when it ends, in its daylight time.

Year by year: a zone whose law changed keeps one rule per year under
`Time Zones\\<name>\\Dynamic DST`, which the registry parsers store in the
time_zone table as rows named "Dynamic DST\\<value>". Windows uses the year's
own entry (a year before FirstEntry takes FirstEntry's, after LastEntry
LastEntry's) unless DynamicDaylightTimeDisabled is 1. The answer then carries

  "years": {"first", "last", "rules": {"<year>": {"offset_minutes",
            "dst": {...} | null}}} | null

and the readers (timepref.machineOffsetAt, workday.MachineZone) take the
year's rule before the static one. Egypt is why: no daylight saving
2015-2022, while the static rule holds only today's.

Headless: no Qt. ASCII only.
"""

import ast
import logging
import struct

logger = logging.getLogger(__name__)

UNKNOWN_REASON = ("This case's registry holds no time zone (TimeZoneInformation "
                  "was not parsed), so times stay in UTC.")

# The values are there (the time_zone rows or a TimeZoneInfo row) but none of
# them gives a usable offset: its own reason, never "not parsed" (round AUD-E,
# E3). The answer carries "unusable": True beside it for its readers.
UNUSABLE_REASON = ("This case's registry holds the time zone's values, but none of them gives a usable "
                   "offset (no Bias or ActiveTimeBias that reads as minutes within 14 hours of UTC), "
                   "so times stay in UTC.")

# Said in dst_note when the offset in force at collection could not be read
# (no usable ActiveTimeBias, and TimeZoneInfo's did not agree) for a zone
# that changes its clocks; the Behavioural engine looks for it (round UBA-R2,
# revisions 15-16, G6, L3)
ACTIVE_UNKNOWN_NOTE = ("Whether daylight saving was in force when the evidence was taken is "
                       "not known (no usable ActiveTimeBias), so the offset at collection is "
                       "read as the standard offset.")


def _parser():
    try:
        from Artifacts_Collectors import registry_binary_parser
        return registry_binary_parser
    except Exception:                       # pragma: no cover - headless host
        return None


MAX_BIAS_MINUTES = 14 * 60     # the widest real offset (Line Islands, +14:00)


def _usable(value):
    """A stored bias as signed minutes, or None when it is not there or
    cannot be used. registry_binary_parser.usable_bias when it can be
    imported; on a headless host without it, this copy of the same rules,
    line for line (round UBA-R2, revisions 10-13, L2 and L7):

      - None or a bool: None;
      - text: trimmed of spaces; text written as a bytes literal ("b'...'",
        the time_zone table's str(bytes) of a REG_BINARY) is read as those
        bytes, any other text as a number (an integer, or a float with no
        fraction such as '-120.0'), else None;
      - bytes: exactly four, read as a little-endian unsigned DWORD, else None;
      - a float: only a whole number;
      - an integer from 0x80000000 to 0xFFFFFFFF is a 32-bit DWORD read as
        signed (4294967176 is -120); anything at or above 2**32 is not wrapped;
      - the result only when within -840..+840 minutes, else None."""
    rbp = _parser()
    if rbp is not None and hasattr(rbp, "usable_bias"):
        return rbp.usable_bias(value)
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if text[:2] in ("b'", 'b"'):
            try:
                value = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                return None
            if not isinstance(value, (bytes, bytearray)):
                return None
        else:
            value = text
    if isinstance(value, (bytes, bytearray)):
        if len(value) != 4:
            return None
        value = int.from_bytes(bytes(value), "little")
    if isinstance(value, float):
        if not value.is_integer():         # NaN and infinity included
            return None
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            try:
                number = float(value)
            except ValueError:
                return None
            if not number.is_integer():
                return None
            value = int(number)
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
    if 0x80000000 <= value <= 0xFFFFFFFF:
        value -= 0x100000000
    return value if -MAX_BIAS_MINUTES <= value <= MAX_BIAS_MINUTES else None


# the one usable check every reader of the case's bias applies (round
# UBA-R2, revision 11, L1: the Behavioural engine too)
usable_bias = _usable


def _blob(value):
    """A REG_BINARY value as stored: bytes, a Python repr "b'...'", or hex."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    text = str(value or "").strip()
    if text[:2] in ("b'", 'b"'):
        try:
            out = ast.literal_eval(text)
            return bytes(out) if isinstance(out, (bytes, bytearray)) else None
        except (ValueError, SyntaxError):
            return None
    hexed = text.replace(" ", "")
    if hexed and len(hexed) % 2 == 0:
        try:
            return bytes.fromhex(hexed)
        except ValueError:
            return None
    return None


def _rule(value):
    """A DaylightStart / StandardStart value as a rule, or None when it is not
    one (or says the zone does not change its clocks)."""
    raw = _blob(value)
    rbp = _parser()
    if raw is None or rbp is None:
        return None
    try:
        r = rbp.parse_tz_transition_rule(raw)
    except Exception:
        return None
    if not r.get("valid") or not r.get("month"):
        return None
    return {"month": int(r["month"]), "dow": int(r["day_of_week"]),
            "occurrence": int(r["occurrence"]), "hour": int(r["hour"] or 0),
            "minute": int(r["minute"] or 0), "second": int(r["second"] or 0)}


def _rule_decodes(value):
    """Whether a DaylightStart / StandardStart value decodes as a transition
    rule, the all-zero 'no seasonal change' included; bytes that are present
    but undecodable are no rule (round UBA-R2, revision 17, note 1)."""
    raw = _blob(value)
    rbp = _parser()
    if raw is None or rbp is None:
        return False
    try:
        return bool(rbp.parse_tz_transition_rule(raw).get("valid"))
    except Exception:
        return False


DYNAMIC_PREFIX = "Dynamic DST\\"


def _tzi_rule(raw, daylight):
    rbp = _parser()
    if rbp is None:
        return None
    try:
        r = rbp.tz_rule_from_tzi(raw, daylight)
    except Exception:
        return None
    if not r or not r.get("month"):
        return None
    if not (1 <= r["month"] <= 12 and 0 <= r["day_of_week"] <= 6
            and 1 <= r["occurrence"] <= 5):
        return None
    return {"month": int(r["month"]), "dow": int(r["day_of_week"]),
            "occurrence": int(r["occurrence"]), "hour": int(r["hour"] or 0),
            "minute": int(r["minute"] or 0), "second": int(r["second"] or 0)}


def _year_rule(value):
    """One year's TZI as {"offset_minutes", "dst"}, or None when it is not a
    TZI. dst is None for a year without daylight saving."""
    raw = _blob(value)
    if raw is None or len(raw) < 44:
        return None
    bias, _std_bias, daylight_bias = struct.unpack_from("<3l", raw, 0)
    start, end = _tzi_rule(raw, True), _tzi_rule(raw, False)
    dst = ({"start": start, "end": end, "delta_minutes": -daylight_bias}
           if start and end and daylight_bias else None)
    return {"offset_minutes": -bias, "dst": dst}


def _int(value):
    try:
        return int(str(value).strip(), 0)
    except (TypeError, ValueError):
        return None


def _years(raw):
    """The Dynamic DST rows of `raw` ({value name: data}) as the answer's
    "years", or None when the case holds none or Windows was told not to use
    them (DynamicDaylightTimeDisabled = 1)."""
    if _int(raw.get("DynamicDaylightTimeDisabled")) == 1:
        return None
    rules = {}
    first = last = None
    for name, data in raw.items():
        if not str(name).lower().startswith(DYNAMIC_PREFIX.lower()):
            continue
        key = name[len(DYNAMIC_PREFIX):]
        if key.lower() == "firstentry":
            first = _int(data)
        elif key.lower() == "lastentry":
            last = _int(data)
        elif key.isdigit() and len(key) == 4:
            rule = _year_rule(data)
            if rule is not None:
                rules[key] = rule
    if not rules:
        return None
    held = sorted(int(y) for y in rules)
    first = first if first is not None and str(first) in rules else held[0]
    last = last if last is not None and str(last) in rules else held[-1]
    return {"first": first, "last": last, "rules": rules}


def _columns(conn, table):
    try:
        return [row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)]
    except Exception:
        return []


class _ValueNames(dict):
    """{value name: data}, looked up by name in any case, as Windows and the
    Behavioural engine match registry value names (round UBA-R2, revision
    12, ruling 2): 'activetimebias' is ActiveTimeBias."""

    def _name(self, name):
        if dict.__contains__(self, name) or not isinstance(name, str):
            return name
        return self._lower().get(name.lower(), name)

    def _lower(self):
        index = {}
        for held in dict.keys(self):
            if isinstance(held, str):
                index.setdefault(held.lower(), held)
        return index

    def __getitem__(self, name):
        return dict.__getitem__(self, self._name(name))

    def __contains__(self, name):
        return dict.__contains__(self, self._name(name))

    def get(self, name, default=None):
        return dict.get(self, self._name(name), default)


def _raw_values(conn):
    """{value name: data} of the time_zone table, or {}; names in any case."""
    cols = _columns(conn, "time_zone")
    if "name" not in cols:
        return _ValueNames()
    value_col = "row_data" if "row_data" in cols else "data" if "data" in cols else None
    if value_col is None:
        return _ValueNames()
    out = _ValueNames()
    for name, data in conn.execute("SELECT name, %s FROM time_zone" % value_col):
        if name and name not in out:
            out[str(name)] = data
    return out


def _decoded_row(conn):
    cols = _columns(conn, "TimeZoneInfo")
    if "bias" not in cols:
        return None
    want = [c for c in ("time_zone_name", "display_name", "bias", "active_time_bias",
                        "daylight_bias", "daylight_name") if c in cols]
    row = conn.execute("SELECT %s FROM TimeZoneInfo LIMIT 1" % ", ".join(want)).fetchone()
    return dict(zip(want, row)) if row else None


def from_connection(conn):
    """The machine's zone from an open registry database connection."""
    if conn is None:
        return {"known": False, "reason": UNKNOWN_REASON}
    try:
        raw = _raw_values(conn)
        row = _decoded_row(conn)
    except Exception as e:
        logger.debug("UBA: time zone read failed", exc_info=True)
        return {"known": False, "reason": "The case's time zone could not be read (%s); "
                                          "times stay in UTC." % e}
    # A bias not read, or read and unusable (not a number, outside
    # -840..+840 minutes), is unknown, never UTC; with ActiveTimeBias usable
    # and Bias not, ActiveTimeBias is the zone's offset, as the Behavioural
    # engine and machine_page read it (round UBA-R2, revisions 9 and 10, L-B)
    raw_bias, raw_active = _usable(raw.get("Bias")), _usable(raw.get("ActiveTimeBias"))
    row_bias = _usable(row.get("bias")) if row is not None else None
    row_active = _usable(row.get("active_time_bias")) if row is not None else None
    # An unusable DaylightBias is a missing one: the same default (revision
    # 11, L3)
    def _daylight(value):
        d = _usable(value)
        return -60 if d is None else d

    if raw_bias is not None or raw_active is not None:
        # the raw Bias unusable but TimeZoneInfo's usable: that is the
        # standard offset (revision 12, ruling 1) only when it agrees with the
        # raw ActiveTimeBias, equal to it or equal once DaylightBias is added
        # (revision 13, L1): an older parse's 0 beside ActiveTimeBias -180 is
        # no standard offset, which stays unknown
        standard = raw_bias
        if standard is None and row_bias is not None:
            daylight = _usable(raw.get("DaylightBias"))
            if daylight is None and row is not None:
                daylight = _usable(row.get("daylight_bias"))
            if raw_active is None or row_bias == raw_active or \
                    (daylight is not None and row_bias + daylight == raw_active):
                standard = row_bias
        bias = standard if standard is not None else raw_active
        # the raw ActiveTimeBias missing or unusable beside a usable raw Bias:
        # TimeZoneInfo's active_time_bias is the offset in force at capture
        # only when it agrees with the raw Bias, equal to it or equal once a
        # usable DaylightBias is added (the raw one first, then
        # TimeZoneInfo's); otherwise the raw Bias, with the daylight-saving
        # state at capture not known (revision 15, G6). An active_time_bias
        # of 0 is never taken here, even where 0 agrees (London's Bias 0, the
        # Azores' 60 - 60): it is what an older parse wrote when it could not
        # read the value (revision 16, L2)
        season = _usable(raw.get("DaylightBias"))
        if season is None and row is not None:
            season = _usable(row.get("daylight_bias"))
        # a non-zero DaylightBias with no transition rule held (not the
        # all-zero rule of a zone that keeps one time, which says it does not
        # change its clocks): the zone changes them, the case keeps no rule
        # for it (revision 16, L3). A rule is held when its bytes decode, not
        # merely when bytes are present: undecodable bytes are no rule
        # (revision 17, note 1)
        rules_held = _rule_decodes(raw.get("DaylightStart")) and \
            _rule_decodes(raw.get("StandardStart"))
        season_unruled = bool(season) and not rules_held
        active_unknown = False
        if raw_active is not None:
            active = raw_active
        elif row_active is not None and row_active != 0 and (row_active == raw_bias or (
                season is not None and raw_bias + season == row_active)):
            active = row_active
        else:
            active = bias
            active_unknown = True
        daylight_bias = _daylight(raw.get("DaylightBias"))
        start = _rule(raw.get("DaylightStart"))
        end = _rule(raw.get("StandardStart"))
        name = str(raw.get("TimeZoneKeyName") or raw.get("StandardName") or "")
        source = "registry/time_zone"
        years = _years(raw)
        standard_known = standard is not None
    elif row_bias is not None or row_active is not None:
        # TimeZoneInfo alone: the same agreement on the row's own values
        # (revision 14, F1): its bias is the standard offset only when it
        # equals its active_time_bias, or equals it once its daylight_bias is
        # added; otherwise active_time_bias alone, the standard not known (an
        # older parse's 0 beside active_time_bias -180 is no standard offset)
        #
        # An active_time_bias of 0 is trusted only where it is consistent:
        # beside a bias of 0, or a present daylight_bias with bias +
        # daylight_bias == 0 (the Azores' summer). Any other 0 is what an
        # older parse wrote when it could not read the value: the standard
        # offset comes from bias, the active offset is the standard one and
        # the state at collection is unknown; with no usable bias there is no
        # zone, never a known UTC (round AUD-E revision 4, R4-T)
        row_daylight = _usable(row.get("daylight_bias"))
        zero_artefact = row_active == 0 and not (
            row_bias == 0 or (row_bias is not None and row_daylight is not None
                              and row_bias + row_daylight == 0))
        if zero_artefact and row_bias is None:
            return {"known": False, "reason": UNUSABLE_REASON, "unusable": True}
        standard = row_bias
        if not zero_artefact and standard is not None and row_active is not None \
                and standard != row_active:
            if row_daylight is None or standard + row_daylight != row_active:
                standard = None
        bias = standard if standard is not None else row_active
        if zero_artefact:
            active = bias
        else:
            active = row_active if row_active is not None else bias
        daylight_bias = _daylight(row.get("daylight_bias"))
        start = end = None
        name = str(row.get("time_zone_name") or row.get("display_name") or "")
        source = "registry/TimeZoneInfo"
        years = None
        standard_known = standard is not None
        # an artefact 0 in a zone whose daylight_bias is 0 (India) is a zone
        # that never changes its clocks: its offset then is its bias, known
        # (revision 5, R5-F2); a non-zero or missing daylight_bias keeps the
        # state unknown
        active_unknown = zero_artefact and row_daylight != 0
        season_unruled = False
    elif raw or row is not None:
        # values present, none usable (round AUD-E, E3)
        return {"known": False, "reason": UNUSABLE_REASON, "unusable": True}
    else:
        return {"known": False, "reason": UNKNOWN_REASON}

    if not standard_known:
        # ActiveTimeBias alone (Bias missing or unusable): the offset in force
        # when the evidence was taken, daylight saving already in it, so none
        # is added on top, and the standard offset is not known (revision 11,
        # L2): +3 in an Egypt summer, never +4
        return {"known": True, "name": name, "offset_minutes": -active,
                "active_offset_minutes": -active, "dst": None, "years": None,
                "dst_note": ("The standard offset is not known (the registry's Bias could not "
                             "be read); every time is read at the offset in force when the "
                             "evidence was taken, with no daylight-saving rule added."),
                "source": source, "active_state_unknown": False}

    dst = None
    if start and end and daylight_bias:
        dst = {"start": start, "end": end, "delta_minutes": -daylight_bias}
    # the zone changes its clocks with no rule held: a usable, non-zero
    # DaylightBias with no rule (season_unruled), or an offset in force at
    # collection that is not the standard one, whatever the DaylightBias
    # (round AUD-E revision 2, R2-F4: Bias -60 beside ActiveTimeBias -120
    # with no DaylightBias is no zone that keeps one time)
    changes_unruled = active != bias or season_unruled
    if years:
        note = ("Daylight saving applied date by date, with the machine's rule for "
                "each year from %d to %d." % (years["first"], years["last"]))
    elif dst:
        note = "Daylight saving applied date by date, from the machine's own rule."
    elif changes_unruled:
        # a usable, non-zero DaylightBias with no rule bytes held, or an
        # offset at collection that is not the standard one: the zone changes
        # its clocks, the case only keeps no rule for it (revision 16, L3;
        # round AUD-E revision 2, R2-F4)
        note = ("The case keeps no daylight-saving rule for this zone, so every time "
                "is read at its standard offset.")
    else:
        note = "This zone does not change its clocks." if source == "registry/time_zone" else \
            "No daylight-saving rule is held for this zone."
    # whether daylight saving was in force at collection is not known: an
    # explicit flag the Behavioural engine reads, beside the note's words
    # (revision 17, note 2)
    # (TimeZoneInfo alone, an artefact 0: whether the zone was in daylight
    # saving then is not known whatever rule it has, revision 4, R4-T)
    state_unknown = bool(active_unknown and (dst or years or season_unruled
                                             or source == "registry/TimeZoneInfo"))
    if state_unknown:
        note += " " + ACTIVE_UNKNOWN_NOTE
    # the zone changes its clocks but the case keeps no rule for it, so
    # every time is read at the standard offset: an explicit flag beside the
    # note's words (round AUD-E revision 1, R1-E2)
    rule_missing = bool(not dst and not years and changes_unruled)
    return {"known": True, "name": name, "offset_minutes": -bias,
            "active_offset_minutes": -active, "dst": dst, "years": years,
            "dst_note": note, "source": source, "active_state_unknown": state_unknown,
            "dst_rule_missing": rule_missing}


def rule_for_year(zone, year):
    """(offset_minutes, dst) for one calendar year of a from_connection()
    answer: the year's own Dynamic DST rule (clamped to first..last, as
    Windows does), else the static rule."""
    years = (zone or {}).get("years") or None
    if years and years.get("rules"):
        y = min(max(int(year), int(years["first"])), int(years["last"]))
        rule = years["rules"].get(str(y))
        if rule is not None:
            return rule["offset_minutes"], rule.get("dst")
    return (zone or {}).get("offset_minutes"), (zone or {}).get("dst")


def case_time_zone(pool):
    """The machine's zone from a uba DbPool (the case's registry database)."""
    try:
        if pool is None or not (pool.has_table("registry", "time_zone")
                                or pool.has_table("registry", "TimeZoneInfo")):
            return {"known": False, "reason": UNKNOWN_REASON}
        return from_connection(pool.get("registry"))
    except Exception as e:
        logger.debug("UBA: time zone unavailable", exc_info=True)
        return {"known": False, "reason": "The case's time zone could not be read (%s); "
                                          "times stay in UTC." % e}
