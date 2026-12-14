"""Round IMGFIX, registry re-review item (0.2.47, base regf2b dbdccfa42).

AmcacheParser.parse() now closes its database connection when the walk fails
part-way (the `except BaseException: self._close_connection(); raise` branch)
and re-raises. No test reached that branch. Pinned (lead ruling: keep what was
read, report the failure), with a mapper that raises after the first subkey -
the reviewer's probe (regf2_break/break6.py) - over the regf2 machine's
Windows-written Amcache.hve:

  * the exception surfaces from parse(), unchanged (type and message);
  * the connection is closed: parse()'s _conn is None and amcache.db can be
    deleted at once;
  * the rows read before the failure are kept: there are some, and every one
    of them is a row the full, unbroken parse of the same hive writes;
  * through the offline entry the image and offline parses use
    (offline_AmCacheClaw.run_offline_amcache, with the same planted mapper in
    the parser module that entry imports), the same failure is reported -
    success False, the planted message in the error - and amcache.db is free.

This is a regression pin for an approved change (it passes on dbdccfa42; on
928bd231c the connection stayed open and the database could not be deleted).
Run in a child process. Run from Crow-Eye/:
    python -m pytest Artifacts_Collectors/tests/test_imgfix_amcache_midwalk.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(HERE))
PLANTED = "planted failure after the first subkey"

CHILD = r'''
import collections, contextlib, io, json, os, shutil, sqlite3, sys, traceback
CE, WORK, OUT, PLANTED = sys.argv[1:5]
sys.path.insert(0, CE)
sys.path.insert(0, os.path.join(CE, "Artifacts_Collectors", "tests"))
os.chdir(WORK)
import regf2_capture as cap
from Artifacts_Collectors import amcacheparser as amc
VOLATILE = {"parsed_at", "created_at", "inserted_at", "rowid"}
res = {}

def rows(db):
    out = collections.Counter()
    con = sqlite3.connect(db)
    try:
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % t)]
            keep = [c for c in cols if c.lower() not in VOLATILE]
            for r in con.execute('SELECT %s FROM "%s"' % (", ".join('"%s"' % c for c in keep), t)):
                out[json.dumps([t] + [str(v) for v in r])] += 1
    finally:
        con.close()
    return out

def broken(orig):
    calls = [0]
    def mapper(key, name):
        calls[0] += 1
        if calls[0] > 1:
            raise RuntimeError(PLANTED)
        return orig(key, name)
    return mapper, calls

case = cap.machine_case(os.path.join(WORK, "m"))
hve = os.path.join(case, "live_acquisition", "AmCache", "Amcache.hve")

# the full parse, the oracle for "rows read before the failure"
full_db = os.path.join(WORK, "full.db")
with contextlib.redirect_stdout(io.StringIO()):
    p = amc.AmcacheParser(hve, full_db, offline_mode=True)
    p.parse()
full = rows(full_db)
res["full_rows"] = sum(full.values())

# the failure in the middle of the walk
mid_db = os.path.join(WORK, "mid.db")
with contextlib.redirect_stdout(io.StringIO()):
    p = amc.AmcacheParser(hve, mid_db, offline_mode=True)
p.mapper, calls = broken(p.mapper)
try:
    with contextlib.redirect_stdout(io.StringIO()):
        p.parse()
    res["raised"] = None
except Exception as exc:
    res["raised"] = [type(exc).__name__, str(exc)]
res["mapper_calls"] = calls[0]
res["conn_after"] = repr(getattr(p, "_conn", "<no attribute>"))
mid = rows(mid_db)
res["mid_rows"] = sum(mid.values())
res["mid_not_in_full"] = sorted((mid - full).elements())[:20]
try:
    os.remove(mid_db)
    res["mid_deletable"] = True
except OSError as exc:
    res["mid_deletable"] = str(exc)

# the offline entry
from Artifacts_Collectors.offline_parsers.offline_AmCacheClaw import run_offline_amcache
# The parser module the offline entry itself uses (it may import it under its
# top-level name, a second module object).
entry = sys.modules[run_offline_amcache.__globals__["amcache_parser"].__module__]
orig_mapper = entry.AmcacheParser.mapper
state = {"calls": 0}
def class_mapper(self, key, name):
    state["calls"] += 1
    if state["calls"] > 1:
        raise RuntimeError(PLANTED)
    return orig_mapper(self, key, name)
entry.AmcacheParser.mapper = class_mapper
with contextlib.redirect_stdout(io.StringIO()):
    r = run_offline_amcache(case)
res["offline"] = {"success": r.get("success"), "error": str(r.get("error")), "calls": state["calls"]}
db = os.path.join(case, "Target_Artifacts", "amcache.db")
res["offline_db_existed"] = os.path.exists(db)
try:
    if os.path.exists(db):
        os.remove(db)
    res["offline_deletable"] = True
except OSError as exc:
    res["offline_deletable"] = str(exc)
with open(OUT, "w", encoding="ascii") as fh:
    json.dump(res, fh, ensure_ascii=True)
'''


class AFailureInTheMiddleOfTheWalk(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        work = tempfile.mkdtemp(prefix="imgfix_amcache_")
        try:
            script = os.path.join(work, "child.py")
            with open(script, "w", encoding="ascii") as fh:
                fh.write(CHILD)
            run_dir = os.path.join(work, "run")
            os.makedirs(run_dir)
            out = os.path.join(work, "out.json")
            proc = subprocess.run([sys.executable, "-I", "-B", script, CROW_EYE, run_dir, out, PLANTED],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600,
                                  env=dict(os.environ, SS_NO_RENDER="1"))
            cls.tail = proc.stdout[-3000:].decode("utf-8", "replace")
            cls.got = None
            if os.path.exists(out):
                with open(out, encoding="ascii") as fh:
                    cls.got = json.load(fh)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        cls.left = os.path.exists(work)

    def setUp(self):
        self.assertIsNotNone(self.got, "the child died: " + self.tail)

    def test_the_exception_surfaces(self):
        self.assertEqual(["RuntimeError", PLANTED], self.got["raised"])
        self.assertEqual(2, self.got["mapper_calls"], "a control: the failure is after the first subkey")

    def test_the_connection_is_closed(self):
        self.assertEqual("None", self.got["conn_after"])
        self.assertIs(True, self.got["mid_deletable"])

    def test_the_rows_read_before_the_failure_are_kept(self):
        self.assertGreater(self.got["full_rows"], self.got["mid_rows"], "a control: the walk was cut")
        self.assertGreater(self.got["mid_rows"], 0, "what was read before the failure was lost")
        self.assertEqual([], self.got["mid_not_in_full"], "rows the full parse does not write")

    def test_the_offline_entry_reports_the_failure_and_frees_the_database(self):
        self.assertEqual(2, self.got["offline"]["calls"], "a control: the planted mapper ran")
        self.assertIs(False, self.got["offline"]["success"])
        self.assertIn(PLANTED, self.got["offline"]["error"])
        self.assertIs(True, self.got["offline_deletable"])

    def test_nothing_is_left(self):
        self.assertFalse(self.left)


if __name__ == "__main__":
    unittest.main()
