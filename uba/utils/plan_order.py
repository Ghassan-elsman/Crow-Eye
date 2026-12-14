"""The order a query without ORDER BY returns its rows in, said as an ORDER BY.

A rule that keeps the first row it meets (one per file, the first name of a
folder) depends on the order SQLite returns rows in, and with no ORDER BY that
is the order of its query plan: the table's rowid order for a scan, the index's
key order for a walk of one index. A faster query for the same rows (round
D152-PERF2: a covering index read instead of a 7 GB walk of the table) gives
them in another order, so it is asked with the old order said out loud:
`plan_order` reads the old query's plan and writes that order down.

Only the two plans whose order is the plan's own are read: a scan of the table
(rowid order) and a scan or search of one index with no temporary B-tree (the
index's key columns, each with its own direction and collation, then rowid).
Any other plan answers None, and the caller runs the old query as it was.
"""

import re
import sqlite3
from typing import Optional

_SCAN = re.compile(r"(?:SCAN|SEARCH)(?: TABLE)? (\w+)\Z")
_INDEX = re.compile(r"(?:SCAN|SEARCH)(?: TABLE)? (\w+) USING (?:COVERING )?INDEX (\w+)(?: \(.*\))?\Z")


def _quote(name):
    return '"%s"' % name.replace('"', '""')


def plan_order(conn, sql, params=(), table=None, alias="") -> Optional[str]:
    """The ORDER BY clause (without the words) that gives `sql`'s rows in the
    order its plan returns them, or None when the plan's order is not one of
    the two read here (module docstring). `alias`: the name the table has in
    the query the clause is put in, each column named through it."""
    pre = (alias + ".") if alias else ""
    try:
        plan = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
    except sqlite3.Error:
        return None
    if len(plan) != 1:
        return None
    step = plan[0].strip()
    m = _SCAN.match(step)
    if m and step.startswith("SCAN") and (table is None or m.group(1) == table):
        return pre + "rowid"
    m = _INDEX.match(step)
    if not m or (table is not None and m.group(1) != table):
        return None
    try:
        info = list(conn.execute("PRAGMA index_xinfo(%s)" % _quote(m.group(2))))
    except sqlite3.Error:
        return None
    terms = []
    for _seqno, cid, name, desc, coll, key in info:
        if not key:
            continue
        if cid is None or cid < 0 or not name:
            return None                    # the rowid or an expression as a key
        terms.append("%s%s COLLATE %s%s" % (pre, _quote(name), coll or "BINARY", " DESC" if desc else ""))
    if not terms:
        return None
    return ", ".join(terms + [pre + "rowid"])


def has_index(conn, name) -> bool:
    try:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
                            (name,)).fetchone() is not None
    except sqlite3.Error:
        return False


_IDENT = re.compile(r"[A-Za-z_]\w*\Z")


def through_index(conn, old_sql, table, select, where, index, outer_where="", old_params=()):
    """The rows of `old_sql` - ``SELECT <select> FROM <table> WHERE <where>``
    and, if given, ``AND <outer_where>`` - in the order old_sql returns them,
    found by reading `index` alone for `where` (an index that holds every
    column `where` names) and then the table for those rows only. A cursor,
    or None when `index` is missing or old_sql's order is not one plan_order
    reads: the caller then runs old_sql itself.

    `select`: old_sql's result columns, each a column name, rowid or a
    constant; `outer_where`: conditions on columns the index does not hold,
    each column named as t.<column>; `old_params`: old_sql's parameters
    (`where` and `outer_where` take none)."""
    if not has_index(conn, index):
        return None
    order = plan_order(conn, old_sql, old_params, table=table, alias="t")
    if order is None:
        return None
    cols = ", ".join("t." + c if _IDENT.match(c) and c.upper() != "NULL" else c for c in select)
    # The table read by rowid only (NOT INDEXED), in rowid order (the IN
    # list is a sorted set), so its pages are read forward, each once; the
    # order is then the sorter's, whatever the plan.
    sql = ("SELECT {cols} FROM {table} AS t NOT INDEXED WHERE t.rowid IN "
           "(SELECT rowid FROM {table} INDEXED BY {index} WHERE {where}){outer} ORDER BY {order}").format(
               cols=cols, table=table, index=index, where=where,
               outer=(" AND (" + outer_where + ")") if outer_where else "", order=order)
    try:
        return conn.execute(sql)
    except sqlite3.Error:
        return None
