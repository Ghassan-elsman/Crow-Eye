"""D152 round 3, item 6: `description.humanize_duration` reads like English for every input.

Round D152 (2acaad1) moved spans past two days into days and weeks, but the function still:

* says "1 seconds", "1 minutes" ("within 1 minutes" on a burst card);
* prints whole numbers with ".0" ("1.0 hours", "13.0 days") and exactly two days as "48.0 hours";
* raises OverflowError on infinity (int(float("inf"))), so a span read from a damaged
  timestamp takes the card - or the whole extractor - down;
* prints a negative span as "-5 seconds".

Expected:

* a number and a unit: "<n> <unit>" where the unit is singular exactly when n is 1 ("1 second",
  "1 minute", "1 hour", "1 day", "1 week") and plural otherwise ("0 seconds", "1.5 hours");
* a whole number carries no decimal (".0" never appears); exactly two days reads "2 days";
* infinity and NaN (and anything that is not a number) give a phrase in words - never an
  exception, never "inf" or "nan";
* a negative span gives no minus sign: a phrase in words (the coder may choose "an unknown
  duration", or the size of the span); never an exception;
* what the locked D152 tests already require stays: seconds / minutes / hours for short spans,
  days or weeks past two days, within one unit of the real span.

Callers: `span_phrase` (the only one; every burst card's "within ...") reads "within 1 minute",
"within 2 days".

Locked by correlation_engine/tests/D152-LOCK3.sha256 (test author). Fails on rel-0152-fix 02f7a64.
"""
import math
import re

import pytest

from uba.engine import description

_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400}
_PHRASE = re.compile(r"^(?:about )?(\d{1,3}(?:,\d{3})*|\d+)(\.\d+)? (second|minute|hour|day|week)(s?)$")


def _parse(text):
    m = _PHRASE.match(text)
    assert m, "not '<number> <unit>': %r" % text
    whole, frac, unit, plural = m.groups()
    value = float(whole.replace(",", "") + (frac or ""))
    return value, frac, unit, plural


@pytest.mark.parametrize("seconds,expected", [
    (1, "1 second"), (60, "1 minute"), (3600, "1 hour"), (86400, "1 day"),
    (2 * 86400, "2 days"), (7200, "2 hours"), (120, "2 minutes"), (2, "2 seconds"),
    (0, "0 seconds"),
])
def test_exact_values_read_naturally(seconds, expected):
    assert description.humanize_duration(seconds) == expected


@pytest.mark.parametrize("seconds", [
    0, 0.4, 1, 1.6, 2, 59, 59.9, 60, 61, 90, 119, 3599, 3600, 3601, 5400, 7200, 36 * 3600,
    47 * 3600, 2 * 86400, 2 * 86400 + 1, 3 * 86400, 3.25 * 86400, 13 * 86400, 13.5 * 86400,
    14 * 86400, 30 * 86400, 55.9 * 86400, 56 * 86400, 365 * 86400, 10 * 365 * 86400,
])
def test_every_value_is_a_number_and_a_unit_in_agreement(seconds):
    text = description.humanize_duration(seconds)
    value, frac, unit, plural = _parse(text)
    assert not (frac and set(frac[1:]) == {"0"}), "a whole number with a decimal: %r" % text
    if value == 1 and not frac:
        assert plural == "", "one of a unit is singular: %r" % text
    else:
        assert plural == "s", "not one of a unit is plural: %r" % text
    # still within one unit of the real span (the locked D152 rule)
    assert abs(value * _UNITS[unit] - seconds) <= _UNITS[unit], (seconds, text)
    if seconds > 2 * 86400:
        assert unit in ("day", "week"), (seconds, text)


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), "inf", "nan",
                                   None, "x", "", [], 1e308])
def test_infinity_nan_and_non_numbers_give_words_never_an_exception(value):
    text = description.humanize_duration(value)
    assert isinstance(text, str) and text.strip(), repr(text)
    if not (isinstance(value, float) and math.isfinite(value)):
        assert re.search(r"[A-Za-z]{3,}", text), text
        assert not re.search(r"\b(?:inf|nan|infinity)\b", text, re.I), text


@pytest.mark.parametrize("value", [-1, -5, -59.5, -3600, -2 * 86400])
def test_a_negative_span_has_no_minus_sign(value):
    text = description.humanize_duration(value)
    assert isinstance(text, str) and text.strip(), repr(text)
    assert "-" not in text, text


def test_span_phrase_reads_naturally():
    assert description.span_phrase("2026-01-01 10:00:00", "2026-01-01 10:00:01") \
        == "within 1 second"
    assert description.span_phrase("2026-01-01 10:00:00", "2026-01-01 10:01:00") \
        == "within 1 minute"
    assert description.span_phrase("2026-01-01 10:00:00", "2026-01-01 11:00:00") \
        == "within 1 hour"
    assert description.span_phrase("2026-01-01 10:00:00", "2026-01-03 10:00:00") \
        == "within 2 days"
    assert description.span_phrase("2026-01-01 10:00:00", "2026-01-01 12:00:00") \
        == "within 2 hours"
