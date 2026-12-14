"""
Built-in rules written as data (round MX42, LO6).

A rule whose "extractor" is "data_rule" carries a "data" block in
config/behavior_rules.json, and this one module reads it - so a rule over one
parsed table (which table, which rows, who, when, the words) is added or
changed in the rules file, not in Python. The block:

  db, table           the logical database (uba/utils/db_access.DB_CANDIDATES)
                      and the table. Optional columns a case may lack are
                      read as empty (has_column), never failing the query.
  where               {column: [values]} - the row is kept when the column's
                      value (lower case) is one of them;
  present             [columns] that must hold something;
  time, time_end      the columns of the start and end (none: a timeless
                      observation, as a presence record is);
  time_basis          "exact" | "at_or_before" (a write time: the caveat says so);
  actor               {"sid": col, "name": col}: the SID first, else the name
                      (a profile folder or account), through the case's
                      ActorResolver - never a guess; no column = the machine's;
  app                 a column naming the program (a browser name or a path);
  group_by            columns whose values make one event (rows of the same
                      person and browser are one card); "day" groups by the
                      start's day. Without it every row is its own event;
  order_by            a column the listed values follow (a rank);
  list                {"column", "host": bool, "max"}: the values the
                      description lists ({list}), as hosts when "host";
  words               {column: {value: word}} - Windows' names in plain words
                      ("webcam" -> "camera");
  description         the sentence, with {actor} {count} {list} {first} {last}
                      {app} and any read column (words applied);
  description_machine the sentence when the row names no person (a machine
                      store's record);
  details             {key: column} put on the event's details;
  confidence          "artifact-only" (default) | "presence";
  caveat              a sentence on every event.

Headless. ASCII output only.
"""

import logging
import re
from collections import OrderedDict
from typing import List

from uba.engine import description as _description
from uba.engine.attribution import Actor
from uba.engine.models import BehaviorEvent, EvidenceRef, CONF_ARTIFACT_ONLY, CONF_PRESENCE
from uba.utils.timeparse import normalize_ts

logger = logging.getLogger(__name__)

MAX_ROWIDS = 50
_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_CONFIDENCE = {"artifact-only": CONF_ARTIFACT_ONLY, "presence": CONF_PRESENCE}
CAVEAT_WRITE_TIME = (
    "The time is when the record was last written, so the behaviour happened at "
    "or before it - read it as 'at or before', not as when this happened.")


def _host(url):
    text = str(url or "")
    if "://" in text:
        text = text.split("://", 1)[1]
    return text.split("/", 1)[0].split("?", 1)[0]


def _short(value, limit=120):
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _columns(spec) -> List[str]:
    cols = []
    actor = spec.get("actor") or {}
    for c in (list((spec.get("where") or {}).keys()) + list(spec.get("present") or [])
              + [spec.get("time"), spec.get("time_end"), spec.get("app"), spec.get("order_by"),
                 actor.get("sid"), actor.get("name"), (spec.get("list") or {}).get("column")]
              + [g for g in spec.get("group_by") or [] if g != "day"]
              + list((spec.get("details") or {}).values())
              + _PLACEHOLDER.findall(spec.get("description") or "")
              + _PLACEHOLDER.findall(spec.get("description_machine") or "")):
        if c and c not in cols and c not in ("actor", "count", "list", "first", "last", "app"):
            cols.append(c)
    return cols


def _actor(ctx, spec, rec, label):
    actor = spec.get("actor") or {}
    sid = str(rec.get(actor.get("sid")) or "").strip() if actor.get("sid") else ""
    name = str(rec.get(actor.get("name")) or "").strip() if actor.get("name") else ""
    if sid:
        return ctx.resolver.from_sid(sid, label)
    if name and not name.startswith("("):
        owned = ctx.resolver.from_user_hive(label, owner=name.split("\\")[-1])
        if owned[0]:
            return owned
        return ctx.resolver.from_account_name(name, label)
    return Actor()


def _render(template, values):
    lower = {str(k).lower(): v for k, v in values.items()}

    def sub(m):
        key = m.group(1).lower()
        return _short(lower[key]) if key in lower and lower[key] not in (None, "") else ""
    return re.sub(r"\s+", " ", _PLACEHOLDER.sub(sub, str(template or ""))).strip()


def run_rule(ctx, rule) -> List[BehaviorEvent]:
    """The events of one data rule; [] when the case lacks its table."""
    spec = rule.get("data") or {}
    db, table = str(spec.get("db") or ""), str(spec.get("table") or "")
    pool = ctx.pool
    if not db or not table or not pool.has_table(db, table):
        return []
    conn = pool.get(db)
    cols = _columns(spec)
    have = ['"%s"' % c if pool.has_column(db, table, c) else "NULL" for c in cols]
    order = spec.get("order_by")
    sql = 'SELECT rowid, %s FROM "%s"' % (", ".join(have) or "NULL", table)
    if order and pool.has_column(db, table, order):
        sql += ' ORDER BY "%s", rowid' % order
    else:
        sql += " ORDER BY rowid"
    try:
        rows = conn.execute(sql).fetchall()
    except Exception as e:
        logger.warning("UBA: data rule %s query failed (%s)", rule.get("id"), type(e).__name__)
        return []
    words = spec.get("words") or {}
    where = {c: {str(v).lower() for v in vals} for c, vals in (spec.get("where") or {}).items()}
    groups = OrderedDict()
    for row in rows:
        rec = {c: row[i + 1] for i, c in enumerate(cols)}
        if any(str(rec.get(c) or "").lower() not in vals for c, vals in where.items()):
            continue
        if any(rec.get(c) in (None, "") for c in spec.get("present") or []):
            continue
        ts = normalize_ts(rec.get(spec["time"])) if spec.get("time") else None
        ts_end = normalize_ts(rec.get(spec["time_end"])) if spec.get("time_end") else None
        key = tuple("day:" + (ts or "")[:10] if g == "day" else rec.get(g)
                    for g in spec.get("group_by") or []) or ("row", row[0])
        groups.setdefault(key, []).append((row[0], rec, ts, ts_end))
    label = "the {} record".format(table)
    confidence = _CONFIDENCE.get(spec.get("confidence"), CONF_ARTIFACT_ONLY)
    caveat = spec.get("caveat") or (CAVEAT_WRITE_TIME if spec.get("time_basis") == "at_or_before" else "")
    lst = spec.get("list") or {}
    events = []
    for items in groups.values():
        rowid, rec, _ts, _te = items[0]
        actor = _actor(ctx, spec, rec, label)
        starts = [i[2] for i in items if i[2]]
        ends = [i[3] or i[2] for i in items if (i[3] or i[2])]
        first = min(starts) if starts else None
        last = max(ends) if ends else first
        shown = []
        if lst.get("column"):
            for _r, rr, _a, _b in items:
                v = rr.get(lst["column"])
                v = _host(v) if lst.get("host") else v
                if v not in (None, "") and v not in shown:
                    shown.append(v)
        cap = int(lst.get("max") or 8)
        listed = ", ".join(_short(v, 60) for v in shown[:cap]) + (", ..." if len(shown) > cap else "")
        values = {}
        for c in cols:
            v = rec.get(c)
            values[c] = (words.get(c) or {}).get(str(v or "").lower(), v)
        app = rec.get(spec["app"]) if spec.get("app") else ""
        app_words = _description.app_display_name(app) if app and ("\\" in str(app) or "_" in str(app)) else (app or "")
        values.update({"actor": actor[1] or "Someone", "count": len(items), "list": listed,
                       "first": first or "", "last": last or "", "app": app_words})
        template = spec.get("description") if actor[1] or not spec.get("description_machine") \
            else spec.get("description_machine")
        details = {k: values.get(c) for k, c in (spec.get("details") or {}).items()}
        details.update({"source": "{}:{}".format(db, table), "rows": len(items)})
        if shown:
            details["listed"] = shown[:cap]
        events.append(BehaviorEvent(
            rule_id=rule["id"], behavior_class=rule["behavior_class"],
            activity=rule["activity"], ts_start=first, ts_end=last or first,
            actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
            actor_sid=getattr(actor, "sid", ""),
            description=_render(template, values), severity=rule["severity"],
            confidence=confidence, caveat=caveat, app_name=app_words,
            session_context=ctx.session_context(first) if first else "",
            aggregate_count=len(items), details=details,
            evidence=[EvidenceRef(db=db, table=table,
                                  rowids=[i[0] for i in items][:MAX_ROWIDS], count=len(items))]))
    return events


def data_rule(ctx, rules) -> List[BehaviorEvent]:
    """Every rule that names this extractor, each from its own data block."""
    events = []
    for rule in rules:
        try:
            events.extend(run_rule(ctx, rule))
        except Exception as e:
            logger.warning("UBA: data rule %s failed (%s)", rule.get("id"), type(e).__name__)
    return events
