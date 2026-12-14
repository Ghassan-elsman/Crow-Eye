"""D152-PERF2: viewing never writes to any file under Target_Artifacts.

Opening the AI Agents dashboard built two indexes into the case's ai_agents.db (D152-PERF): on
a 2.9 GB database that changed its hash and mtime, and with its size the UBA's stored analysis
went stale ("the store is stale (engine_code, sources)", a 3-minute re-analysis). Every other
dashboard opened its databases read-write too, and a database in WAL mode read even with
mode=ro gets a -wal and a -shm made beside it.

What is checked, on one synthetic case holding every dashboard's databases (two of them in WAL
mode, one with the empty -wal a finished parse leaves):

* every dashboard bridge, the timeline's included, asked every data question it answers, and
  the UBA run and loaded, leave every file under Target_Artifacts as it was - the same names (no
  -wal, -shm or -journal made), sizes, mtimes and SHA-1s;
* the UBA's stored analysis is still fresh after the dashboards were viewed: its sources'
  fingerprint is the same, and the next opening loads it instead of running again;
* utils/evidence_db opens read-only, immutable only where the database file holds everything;
* the evidence database files are never modified; SQLite may create its -shm / -wal beside a WAL
  database while it is read during a parse or by a long-lived view (review N3): those views open
  plain mode=ro, and a short read on an immutable connection is read again when the database
  changed under it - a writer in another process included;
* a Database Search or another section that writes no evidence leaves the reads immutable (N1),
  and a UBA pool connection retired after a write keeps its open cursor reading (N2).
"""
import hashlib
import inspect
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    # the timeline package imports the web view, which Qt wants before any QApplication
    from PyQt5 import QtWebEngineWidgets  # noqa: F401
    from PyQt5.QtWidgets import QApplication
    HAVE_QT = True
except Exception:                                     # pragma: no cover
    HAVE_QT = False


def _files(d):
    """{relative path: (size, mtime_ns, sha1)} of every file under `d`."""
    out = {}
    for root, _dirs, names in os.walk(d):
        for name in names:
            p = os.path.join(root, name)
            st = os.stat(p)
            with open(p, "rb") as handle:
                out[os.path.relpath(p, d)] = (st.st_size, st.st_mtime_ns,
                                              hashlib.sha1(handle.read()).hexdigest())
    return out


_SIDECARS = ("-wal", "-shm")


def _databases_unchanged(test, before, after):
    """The evidence database files are never modified; SQLite may create its -shm / -wal beside
    a WAL database while it is read by a long-lived view (review N3). Never a -journal."""
    for name, state in before.items():
        if not name.endswith(_SIDECARS):
            test.assertEqual(after.get(name), state, "%s was written" % name)
    made = sorted(set(after) - set(before))
    test.assertEqual([n for n in made if not n.endswith(_SIDECARS)], [], "files made in Target_Artifacts")


def _remove(*dirs):
    """Remove the test's folders. A connection a bridge's worker thread still holds keeps a file
    open on Windows, so the garbage is collected first and a locked file tried again; what is
    left is said, never ignored silently."""
    import gc
    import time
    left = []
    for d in dirs:
        for attempt in range(20):
            gc.collect()
            shutil.rmtree(d, ignore_errors=True)
            if not os.path.exists(d):
                break
            time.sleep(0.25)
        else:
            left.append(d)
    if left:
        raise AssertionError("test folders left behind: %s %s" % (
            left, [os.path.join(r, n) for d in left for r, _ds, ns in os.walk(d) for n in ns][:10]))


def _fixture_dirs():
    """The fixtures each dashboard's own tests build, first one wins on a shared name."""
    from visualizations.tests import (test_browser_bridge, test_d152_perf_ai_overview, test_lnkjl_bridge,
                                      test_mftusn_bridge, test_prefetch_bridge,
                                      test_shellitems_bridge, test_viz_bridge)
    made = []
    for cls in (test_prefetch_bridge.TestPrefetchBridge, test_mftusn_bridge.TestMftUsnBridgeRealShape,
                test_browser_bridge.TestBrowserBridge, test_shellitems_bridge.TestShellItemsBridge):
        cls.setUpClass()
        made.append(cls.tmp)
    d = tempfile.mkdtemp(prefix="d152perf2_fx_")
    test_lnkjl_bridge._make_new(d)
    test_viz_bridge._make_db(os.path.join(d, "srum_data.db"))
    made.append(d)
    d = tempfile.mkdtemp(prefix="d152perf2_fx_")
    test_d152_perf_ai_overview._build(os.path.join(d, "ai_agents.db"))
    test_d152_perf_ai_overview._presence_dbs(d)
    made.append(d)
    return made


def _wal(path, leave_empty_wal):
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() == "wal"
    finally:
        conn.close()
    if leave_empty_wal:
        open(path + "-wal", "wb").close()            # what a finished parse can leave


def _ask_everything(bridge):
    """Every get* slot of a bridge, '{}' for each argument; the answers are not checked here."""
    asked = 0
    for name in sorted(dir(type(bridge))):
        if not name.startswith("get"):
            continue
        fn = getattr(bridge, name, None)
        if not callable(fn):
            continue
        try:
            params = [p for p in inspect.signature(fn).parameters.values()
                      if p.default is inspect.Parameter.empty
                      and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        except (TypeError, ValueError):
            continue
        try:
            fn(*["{}"] * len(params))
            asked += 1
        except Exception:
            asked += 1
    return asked


@unittest.skipUnless(HAVE_QT, "PyQt5 unavailable")
class ViewingNeverWritesTheEvidence(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.root = tempfile.mkdtemp(prefix="d152perf2_case_")
        cls.case = os.path.join(cls.root, "Target_Artifacts")
        os.makedirs(cls.case)
        cls._made = _fixture_dirs()
        for d in cls._made:
            for name in os.listdir(d):
                src, dst = os.path.join(d, name), os.path.join(cls.case, name)
                if os.path.isfile(src) and name.endswith(".db") and not os.path.exists(dst):
                    shutil.copy2(src, dst)
        _wal(os.path.join(cls.case, "prefetch_data.db"), leave_empty_wal=True)
        _wal(os.path.join(cls.case, "mft_usn_correlated_analysis.db"), leave_empty_wal=False)

    @classmethod
    def tearDownClass(cls):
        _remove(cls.root, *cls._made)

    def _bridges(self):
        from timeline.timeline_bridge import TimelineBridge
        from visualizations.aiagents_bridge import AiAgentsBridge
        from visualizations.browser_bridge import BrowserBridge
        from visualizations.lnkjl_bridge import LnkJlBridge
        from visualizations.mftusn_bridge import MftUsnBridge
        from visualizations.prefetch_bridge import PrefetchBridge
        from visualizations.shellitems_bridge import ShellItemsBridge
        from visualizations.viz_bridge import VizBridge
        return [cls(self.case) for cls in (AiAgentsBridge, BrowserBridge, LnkJlBridge, MftUsnBridge,
                                           PrefetchBridge, ShellItemsBridge, VizBridge, TimelineBridge)]

    def test_every_dashboard_and_the_uba_leave_the_case_as_it_was(self):
        from uba.engine.behavior_engine import BehaviorEngine
        names = set(os.listdir(self.case))
        self.assertIn("ai_agents.db", names)
        self.assertIn("prefetch_data.db-wal", names)
        self.assertNotIn("mft_usn_correlated_analysis.db-wal", names)
        before = _files(self.case)

        engine = BehaviorEngine(self.case)
        engine.run_or_load()
        stamp = engine.current_stamp()

        bridges = self._bridges()
        for b in bridges:
            b.clear_cache()
            with self.subTest(bridge=type(b).__name__):
                self.assertGreater(_ask_everything(b), 0)
        for b in bridges:
            self.assertTrue(b.wait_for_calls(30000))
        # and once more, as a reopened dashboard asks
        for b in self._bridges():
            _ask_everything(b)
            self.assertTrue(b.wait_for_calls(30000))

        after = _files(self.case)
        self.assertEqual(sorted(after), sorted(before), "files made or removed in Target_Artifacts")
        for name in before:
            self.assertEqual(after[name], before[name], "%s was written" % name)

        # the UBA's stored analysis is still the case's: the same sources, loaded not rebuilt
        again = BehaviorEngine(self.case)
        self.assertEqual(again.current_stamp().get("sources"), stamp.get("sources"))
        ran = []
        again.run = lambda *a, **k: ran.append(1)
        again.run_or_load()
        self.assertEqual(ran, [], "the stored analysis went stale after viewing")
        self.assertEqual(_files(self.case), before)

    def test_no_bridge_opens_a_database_read_write(self):
        """Every connection a bridge opens on the case is a read-only URI."""
        seen = []
        real = sqlite3.connect

        def connect(database, *a, **k):
            seen.append((str(database), bool(k.get("uri"))))
            return real(database, *a, **k)
        sqlite3.connect = connect
        try:
            bridges = self._bridges()
            for b in bridges:
                b.clear_cache()
                _ask_everything(b)
            for b in bridges:
                b.wait_for_calls(30000)
        finally:
            sqlite3.connect = real
        case = os.path.normcase(os.path.abspath(self.case))
        opened = [(db, uri) for db, uri in seen
                  if not db.startswith("file:") and os.path.normcase(os.path.abspath(db)).startswith(case)]
        self.assertEqual(opened, [], "opened read-write")
        on_case = [db for db, uri in seen if db.startswith("file:") and "Target_Artifacts" in db]
        self.assertTrue(on_case)
        for db in on_case:
            self.assertIn("mode=ro", db)

    def test_the_table_view_search_export_and_linking_leave_the_case_as_it_was(self):
        """The viewers outside the dashboards (review F3), as far as they run headless: the main
        table view's own reads, Database Search's open-row, the export's rows and a Dynamic
        Linking rule, on a WAL database (prefetch, with its empty -wal) and a rollback one."""
        import logging
        from types import SimpleNamespace
        from dynamic_mapping.rules.base import CustomRule
        from ui import export_dialog
        from ui import virtual_table_widget as vtw
        from ui.database_search_integration import DatabaseSearchIntegration
        before = _files(self.case)
        seen = []
        real = sqlite3.connect

        def connect(database, *a, **k):
            seen.append(str(database))
            return real(database, *a, **k)
        sqlite3.connect = connect
        try:
            for name in ("prefetch_data.db", "srum_data.db"):
                p = os.path.join(self.case, name)
                probe = real("file:%s?mode=ro&immutable=1" % p.replace("\\", "/"), uri=True)
                table = probe.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                      "ORDER BY name LIMIT 1").fetchone()[0]
                col = probe.execute('PRAGMA table_info("%s")' % table).fetchall()[0][1]
                n = probe.execute('SELECT COUNT(*) FROM "%s"' % table).fetchone()[0]
                probe.close()
                with self.subTest(db=name):
                    vtw._ro_connect(p).close()
                    model = SimpleNamespace(data_loader=SimpleNamespace(db_path=p), columns=[col],
                                            table_name='"%s"' % table, where_clause=None,
                                            order_by=None, where_params=None)
                    self.assertEqual(len(list(vtw.VirtualTableWidget.iter_records(model))), n)
                    self.assertEqual(len(list(export_dialog.source_rows(
                        {"db": p, "sql": 'SELECT * FROM "%s"' % table}))), n)
                    search = SimpleNamespace(parent=SimpleNamespace(case_paths={"artifacts_dir": self.case}),
                                             logger=logging.getLogger("d152perf2"))
                    DatabaseSearchIntegration._fetch_record_data(search, name, '"%s"' % table, 1)
                    CustomRule("d152perf2", "Test", name, table, col, col).execute(self.case)
        finally:
            sqlite3.connect = real
        case = os.path.normcase(os.path.abspath(self.case))
        opened = [db for db in seen
                  if not db.startswith("file:") and os.path.normcase(os.path.abspath(db)).startswith(case)]
        self.assertEqual(opened, [], "opened read-write")
        self.assertTrue([db for db in seen if db.startswith("file:")])
        for db in seen:
            if db.startswith("file:") and "Target_Artifacts" in db:
                self.assertIn("mode=ro", db)
        # the table view and the export stream on a plain mode=ro connection (review N3): the
        # database files are as they were; SQLite may make its -shm / -wal beside a WAL one
        _databases_unchanged(self, before, _files(self.case))

    def test_every_other_viewer_opens_the_evidence_through_the_helper(self):
        """What cannot run headless (Crow Eye.py's table loaders, the Dynamic Linking window):
        no plain read-write open of a case database is left in them (review F3)."""
        import re
        plain = re.compile(r"sqlite3\.connect\((db_path|str\(db_path\))\)")
        built = re.compile(r"sqlite3\.connect\(\s*[\"']file:%s|sqlite3\.connect\(f[\"']file:\{")
        for rel in ("Crow Eye.py", "dynamic_mapping/gui/dynamic_linking_window.py",
                    "dynamic_mapping/rules/base.py", "ui/database_search_integration.py",
                    "ui/virtual_table_widget.py", "ui/export_dialog.py", "ui/investigator_tools.py"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
                text = handle.read()
            with self.subTest(file=rel):
                self.assertEqual(plain.findall(text), [], "a read-write open of the evidence")
                self.assertEqual(built.findall(text), [], "a URI built by hand (no network share)")
        with open(os.path.join(ROOT, "Crow Eye.py"), encoding="utf-8") as handle:
            loaders = handle.read().count("conn = evidence_db.connect(db_path)")
        self.assertGreaterEqual(loaders, 31)


class EvidenceUri(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="d152perf2 uri #")
        self.dir = os.path.join(self.root, "Target_Artifacts")
        os.makedirs(self.dir)

    def tearDown(self):
        _remove(self.root)

    def test_a_network_share_path_is_an_empty_authority(self):
        """SQLite refuses file://server/... - a case on a share read nothing (review F1)."""
        from utils import evidence_db
        self.assertEqual(evidence_db.file_uri(r"\\server\share\case a#1\x.db"),
                         "file:////server/share/case%20a%231/x.db")
        self.assertEqual(evidence_db.file_uri(r"\\127.0.0.1\C$\cases\x.db"),
                         "file:////127.0.0.1/C$/cases/x.db")
        self.assertEqual(evidence_db.file_uri(r"\\localhost\C$\cases\x.db"),
                         "file:////localhost/C$/cases/x.db")
        self.assertEqual(evidence_db.file_uri(r"\\?\UNC\server\share\x.db"),
                         "file:////server/share/x.db")
        self.assertEqual(evidence_db.file_uri("\\\\?\\C:\\cases\\x.db"), "file:///C:/cases/x.db")
        self.assertEqual(evidence_db.file_uri("C:\\cases\\x.db"), "file:///C:/cases/x.db")
        self.assertTrue(evidence_db.is_evidence(r"\\?\UNC\server\share\Target_Artifacts\x.db"))

    def test_a_case_on_an_admin_share_is_read(self):
        """Through \\\\localhost\\C$ and \\\\127.0.0.1\\C$, where this computer serves them."""
        from utils import evidence_db
        p = self._db("share.db", wal=True)
        drive, rest = os.path.splitdrive(os.path.abspath(p))
        if len(drive) != 2:
            self.skipTest("not on a drive letter")
        tried = 0
        for host in ("localhost", "127.0.0.1"):
            unc = "\\\\%s\\%s$%s" % (host, drive[0], rest)
            if not os.path.exists(unc):
                continue
            tried += 1
            for path in (unc, "\\\\?\\UNC\\" + unc[2:]):
                before = _files(self.dir)
                conn = evidence_db.connect(path)
                try:
                    self.assertEqual(conn.execute("SELECT x FROM t").fetchall(), [(1,)])
                finally:
                    conn.close()
                self.assertEqual(_files(self.dir), before)
        if not tried:
            self.skipTest("no administrative share on this computer")
        conn = evidence_db.connect("\\\\?\\" + os.path.abspath(p))
        try:
            self.assertEqual(conn.execute("SELECT x FROM t").fetchall(), [(1,)])
        finally:
            conn.close()

    def test_an_unfinished_write_is_said_once(self):
        from utils import evidence_db
        p = self._db("hot.db", wal=False)
        with open(p + "-journal", "wb") as handle:
            handle.write(b"\0" * 512)
        with self.assertLogs("utils.evidence_db", "WARNING") as said:
            evidence_db.uri(p)
            evidence_db.uri(p)
        self.assertEqual(len(said.records), 1)
        self.assertIn("database has an unfinished write (hot journal); shown empty", said.output[0])
    def test_a_database_outside_the_evidence_is_never_immutable(self):
        """The correlation engine's output, in WAL mode and written while it runs."""
        from utils import evidence_db
        other = os.path.join(self.root, "Correlation")
        os.makedirs(other)
        p = os.path.join(other, "out.db")
        conn = sqlite3.connect(p)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (x)")
        conn.commit()
        conn.close()
        self.assertTrue(evidence_db.immutable_uri(p).endswith("?mode=ro"), evidence_db.immutable_uri(p))

    def _db(self, name, wal):
        p = os.path.join(self.dir, name)
        conn = sqlite3.connect(p)
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (x)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        conn.close()
        return p

    def test_rollback_mode_is_read_only(self):
        from utils import evidence_db
        p = self._db("a.db", wal=False)
        u = evidence_db.uri(p)
        self.assertTrue(u.endswith("?mode=ro"), u)
        before = _files(self.dir)
        conn = evidence_db.connect(p)
        try:
            self.assertEqual(conn.execute("SELECT x FROM t").fetchall(), [(1,)])
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE INDEX i ON t (x)")
        finally:
            conn.close()
        self.assertEqual(_files(self.dir), before)

    def test_wal_mode_with_nothing_in_its_wal_is_immutable_and_makes_no_sidecar(self):
        from utils import evidence_db
        p = self._db("b.db", wal=True)
        for leave in (False, True):
            if leave:
                open(p + "-wal", "wb").close()
            self.assertIn("&immutable=1", evidence_db.immutable_uri(p))
            before = _files(self.dir)
            conn = evidence_db.connect(p)
            try:
                self.assertEqual(conn.execute("SELECT x FROM t").fetchall(), [(1,)])
            finally:
                conn.close()
            self.assertEqual(_files(self.dir), before)

    def test_wal_mode_with_frames_in_its_wal_reads_them(self):
        """A parse still writing (or one stopped before its checkpoint): its rows are read."""
        from utils import evidence_db
        p = self._db("c.db", wal=True)
        writer = sqlite3.connect(p)
        try:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO t VALUES (2)")
            writer.commit()
            self.assertGreater(os.path.getsize(p + "-wal"), 32)
            u = evidence_db.immutable_uri(p)
            self.assertNotIn("immutable", u)
            conn = evidence_db.connect(p)
            try:
                self.assertEqual(sorted(conn.execute("SELECT x FROM t").fetchall()), [(1,), (2,)])
            finally:
                conn.close()
        finally:
            writer.close()

    def test_a_short_read_after_a_commit_still_in_the_wal_reads_it(self):
        """Review N3: a connection opened immutable, then a parse commits (its rows in the -wal,
        which an immutable reader never reads): the next statement is read plain, with them."""
        from utils import evidence_db
        p = self._db("e.db", wal=True)
        conn = evidence_db.connect(p)
        try:
            self.assertEqual(type(conn).__name__, "_CheckedConnection")
            self.assertEqual(conn.execute("SELECT x FROM t").fetchall(), [(1,)])
            writer = sqlite3.connect(p)
            try:
                writer.execute("PRAGMA wal_autocheckpoint=0")
                writer.execute("INSERT INTO t VALUES (2)")
                writer.commit()
                cur = conn.execute("SELECT x FROM t ORDER BY x")
                self.assertEqual(cur.description[0][0], "x")
                self.assertEqual(cur.fetchall(), [(1,), (2,)])
            finally:
                writer.close()
        finally:
            conn.close()

    def test_a_space_or_hash_in_the_folder_does_not_cut_the_path(self):
        from utils import evidence_db
        p = self._db("d.db", wal=False)
        self.assertIn(" ", p)
        self.assertIn("#", p)
        conn = evidence_db.connect(p)
        try:
            self.assertEqual(conn.execute("SELECT x FROM t").fetchall(), [(1,)])
        finally:
            conn.close()



def _rows_db(path, n):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x)")
    conn.executemany("INSERT INTO t (x) VALUES (?)", [("old",)] * n)
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def _write(path, sql, params=()):
    """A parse writing the case: commit, then checkpoint into the database file."""
    conn = sqlite3.connect(path)
    conn.execute(sql, params)
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


@unittest.skipUnless(HAVE_QT, "PyQt5 unavailable")
class ReadsWhileAParseWrites(unittest.TestCase):
    """Review F2: an immutable reader never sees a later write (it stayed at 1000 rows after 500
    more were committed and checkpointed), and a cursor read across a write mixed old and new
    rows. A kept connection is plain mode=ro (review N3; the UBA's pool opens again once its
    database changed), and no reader is
    immutable while a Crow-Eye parse writes."""

    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.root = tempfile.mkdtemp(prefix="d152perf2_f2_")
        self.dir = os.path.join(self.root, "Target_Artifacts")
        os.makedirs(self.dir)
        self.db = os.path.join(self.dir, "prefetch_data.db")
        _rows_db(self.db, 1000)

    def tearDown(self):
        import gc
        gc.collect()
        _remove(self.root)

    def _more(self):
        _write(self.db, "INSERT INTO t (x) SELECT 'new' FROM t LIMIT 500")

    def test_a_kept_connection_sees_the_rows_written_since(self):
        from utils import evidence_db
        from data.base_loader import BaseDataLoader
        from data.database_manager import DatabaseManager
        from timeline.data.power_event_extractor import PowerEventExtractor
        from timeline.data.timeline_data_manager import TimelineDataManager
        from uba.utils.db_access import DbPool
        self.assertIn("immutable=1", evidence_db.immutable_uri(self.db))

        loader = BaseDataLoader(self.db)
        self.assertTrue(loader.connect())
        manager = DatabaseManager(self.dir)
        pool = DbPool(self.dir)
        power = PowerEventExtractor(self.db)
        timeline = TimelineDataManager({"case_root": self.root, "artifacts_dir": self.dir})
        readers = {
            "BaseDataLoader.connection": lambda: loader.connection.execute("SELECT COUNT(*) FROM t").fetchone()[0],
            "DatabaseManager.connections": lambda: manager.execute_query(
                "prefetch_data.db", "SELECT COUNT(*) AS n FROM t")[0]["n"],
            "UBA ctx.pool": lambda: pool.get("prefetch").execute("SELECT COUNT(*) FROM t").fetchone()[0],
            "PowerEventExtractor._connection": lambda: power._get_connection().execute(
                "SELECT COUNT(*) FROM t").fetchone()[0],
            "TimelineDataManager pool": lambda: timeline._get_connection("Prefetch").execute(
                "SELECT COUNT(*) FROM t").fetchone()[0],
        }
        seen = []
        real = sqlite3.connect

        def connect(database, *a, **k):
            seen.append(str(database))
            return real(database, *a, **k)
        sqlite3.connect = connect
        try:
            loader.disconnect()
            self.assertTrue(loader.connect())
            for name, count in readers.items():
                self.assertEqual(count(), 1000, name)
        finally:
            sqlite3.connect = real
        # the long-lived viewers open plain mode=ro, never immutable (review N3); the UBA's pool
        # alone is immutable, checked at the start and the end of its run
        on_db = [u for u in seen if u.startswith("file:") and u.split("?")[0].endswith("prefetch_data.db")]
        self.assertEqual(len([u for u in on_db if "immutable" in u]), 1, on_db)
        self.assertGreaterEqual(len([u for u in on_db if u.endswith("?mode=ro")]), 4, on_db)
        self._more()
        for name, count in readers.items():
            with self.subTest(reader=name):
                self.assertEqual(count(), 1500)
        _write(self.db, "UPDATE t SET x = 'changed' WHERE id = 1")     # same size, same pages
        self.assertEqual(loader.connection.execute("SELECT x FROM t WHERE id = 1").fetchone()[0], "changed")
        self.assertEqual(pool.get("prefetch").execute("SELECT x FROM t WHERE id = 1").fetchone()[0], "changed")
        loader.disconnect()
        manager.close_all()
        pool.close()
        power._connection.close()
        timeline.close_all_connections() if hasattr(timeline, "close_all_connections") else None

    def test_no_reader_is_immutable_while_a_parse_writes_and_a_cursor_reads_one_state(self):
        from ui import busy_guard
        from utils import evidence_db
        token = busy_guard.begin("Parsing offline artifacts", writer=True, writes_case=True)
        try:
            self.assertNotIn("immutable", evidence_db.immutable_uri(self.db))
            reader = evidence_db.connect(self.db)
            try:
                cur = reader.execute("SELECT id, x FROM t ORDER BY id")
                first = cur.fetchmany(300)
                writer = sqlite3.connect(self.db)
                writer.execute("UPDATE t SET x = 'new'")
                writer.execute("INSERT INTO t (x) SELECT 'new' FROM t LIMIT 500")
                writer.commit()
                writer.execute("PRAGMA wal_checkpoint(PASSIVE)")
                writer.close()
                rows = first + cur.fetchall()
            finally:
                reader.close()
            self.assertEqual(len(rows), 1000)
            self.assertEqual({x for _id, x in rows}, {"old"})
        finally:
            busy_guard.end(token)
        self.assertIn("immutable", evidence_db.immutable_uri(_settled(self.db)))

    def test_a_database_search_or_a_copy_leaves_the_reads_immutable(self):
        """Review N1: a Database Search, a File Browser copy or a case open is a busy section that
        writes (its own files), never the evidence: a read meanwhile stays immutable and makes no
        -wal or -shm. Only a parse, a re-parse or an import (writes_case) turns it off."""
        from ui import busy_guard
        from utils import evidence_db
        before = _files(self.dir)
        for reason in ("Database Search", "File Browser is copying files"):
            token = busy_guard.begin(reason)
            try:
                self.assertTrue(busy_guard.is_writing())
                self.assertFalse(busy_guard.is_writing_case())
                self.assertIn("immutable=1", evidence_db.immutable_uri(self.db))
                conn = evidence_db.connect(self.db)
                try:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 1000)
                finally:
                    conn.close()
            finally:
                busy_guard.end(token)
            self.assertEqual(_files(self.dir), before, reason)
        with busy_guard.busy("Importing case data", writes_case=True):
            self.assertTrue(busy_guard.is_writing_case())
            self.assertNotIn("immutable", evidence_db.immutable_uri(self.db))
        self.assertFalse(busy_guard.is_writing_case())

    def test_only_the_sections_that_write_the_case_say_so(self):
        """The parse, re-parse, import and acquisition sections carry writes_case; the Database
        Search and the File Browser do not."""
        def read(rel):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
                return handle.read()
        main = read("Crow Eye.py")
        for reason in ("Parsing and loading an artifact", "Parsing offline artifacts",
                       "Correlating MFT and USN data", "Importing case data"):
            self.assertIn('@busy_section("%s", writes_case=True)' % reason, main)
        live = main.index('"Parsing live artifacts"')
        self.assertIn("writes_case=True)", main[live:live + 200])
        for rel in ("Artifacts_Collectors/Forensics_Image_parsing/image_parsing_dialog.py",
                    "Artifacts_Collectors/Offline_Importer/parse_artifacts_dialog.py",
                    "ui/app_acquisition_dialog.py"):
            self.assertIn("writes_case=True", read(rel), rel)
        for rel in ("ui/database_search_dialog.py", "ui/file_browser_dialog.py"):
            self.assertNotIn("writes_case=True", read(rel), rel)


class ACheckedConnectionKeepsItsState(unittest.TestCase):
    """Review R3-1: a checked (immutable) connection that switches to a plain one after the
    database changed carries every state it holds - or reads plain from the first statement that
    leaves state a new connection would not have - and never silently drops any (review L1: one
    plain connection for the rest of its life)."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="d152perf2_r31_")
        self.dir = os.path.join(self.root, "Target_Artifacts")
        os.makedirs(self.dir)
        self.db = os.path.join(self.dir, "prefetch_data.db")
        conn = sqlite3.connect(self.db)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.executemany("INSERT INTO t VALUES (?)", [(1,), (2,)])
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        self.intel = os.path.join(self.root, "intel.db")
        conn = sqlite3.connect(self.intel)
        conn.execute("CREATE TABLE Mapping (value INTEGER, source TEXT)")
        conn.executemany("INSERT INTO Mapping VALUES (?, ?)", [(1, "a"), (2, "b"), (3, "c")])
        conn.commit()
        conn.close()
        self.writer = None

    def tearDown(self):
        if self.writer is not None:
            self.writer.close()
        import gc
        gc.collect()
        _remove(self.root)

    def _open(self):
        from utils import evidence_db
        conn = evidence_db.connect(self.db)
        self.assertEqual(type(conn).__name__, "_CheckedConnection")
        return conn

    def _change(self):
        """A parse commits row 3; it stays in the -wal (no checkpoint)."""
        if self.writer is None:
            self.writer = sqlite3.connect(self.db)
            self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.execute("INSERT INTO t VALUES (3)")
        self.writer.commit()

    def _attach(self, conn):
        from utils import evidence_db
        conn.execute("ATTACH DATABASE ? AS Intel", (evidence_db.file_uri(self.intel) + "?mode=ro",))

    def _joined(self, conn):
        return conn.execute("SELECT COUNT(*) FROM t JOIN Intel.Mapping AS m ON m.value = t.x").fetchone()[0]

    def test_an_attach_before_the_change_is_kept(self):
        conn = self._open()
        try:
            self._attach(conn)
            self.assertEqual(self._joined(conn), 2)
            self._change()
            self.assertEqual(self._joined(conn), 3)
        finally:
            conn.close()

    def test_an_attach_after_the_change_is_kept(self):
        conn = self._open()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 2)
            self._change()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 3)
            self._attach(conn)
            self.assertEqual(self._joined(conn), 3)
        finally:
            conn.close()

    def test_a_temp_table_is_kept(self):
        conn = self._open()
        try:
            conn.execute("CREATE TEMP TABLE tt AS SELECT x FROM t")
            conn.execute("CREATE TABLE temp.tu (y)")
            conn.executemany("INSERT INTO tu VALUES (?)", [(7,), (8,)])
            self._change()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tt").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT SUM(y) FROM tu").fetchone()[0], 15)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 3)
        finally:
            conn.close()

    def test_a_collation_an_aggregate_a_window_and_a_function_are_kept(self):
        class Total:
            def __init__(self):
                self.n = 0

            def step(self, v):
                self.n += v

            def finalize(self):
                return self.n

        class Running(Total):
            def inverse(self, v):
                self.n -= v

            def value(self):
                return self.n

        conn = self._open()
        try:
            conn.create_collation("rev", lambda a, b: (a < b) - (a > b))
            conn.create_aggregate("total_of", 1, Total)
            conn.create_function("twice", 1, lambda v: 2 * v)
            if hasattr(conn, "create_window_function"):
                conn.create_window_function("running", 1, Running)
            self._change()
            self.assertEqual([r[0] for r in conn.execute(
                "SELECT CAST(x AS TEXT) AS s FROM t ORDER BY s COLLATE rev")], ["3", "2", "1"])
            self.assertEqual(conn.execute("SELECT total_of(x) FROM t").fetchone()[0], 6)
            self.assertEqual(conn.execute("SELECT SUM(twice(x)) FROM t").fetchone()[0], 12)
            if hasattr(conn, "create_window_function"):
                self.assertEqual([r[0] for r in conn.execute(
                    "SELECT running(x) OVER (ORDER BY x ROWS BETWEEN UNBOUNDED PRECEDING "
                    "AND CURRENT ROW) FROM t")], [1, 3, 6])
        finally:
            conn.close()

    def test_the_progress_budget_and_the_authorizer_are_kept(self):
        conn = self._open()
        try:
            conn.set_progress_handler(lambda: 1, 1)            # a budget already spent
            self._change()
            with self.assertRaisesRegex(sqlite3.OperationalError, "interrupt"):
                conn.execute("SELECT COUNT(*) FROM t").fetchall()
            conn.set_progress_handler(None, 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 3)
            conn.set_authorizer(lambda action, a1, *rest: sqlite3.SQLITE_DENY if a1 == "t" else sqlite3.SQLITE_OK)
            with self.assertRaisesRegex(sqlite3.DatabaseError, "prohibited|not authorized"):
                conn.execute("SELECT x FROM t").fetchall()
        finally:
            conn.close()

    def test_state_it_cannot_carry_is_an_error_never_a_silent_read(self):
        """A temp table made past the checks (a statement form they do not know)."""
        conn = self._open()
        try:
            sqlite3.Connection.cursor(conn, sqlite3.Cursor).execute("CREATE TEMP TABLE z (a)")
            self._change()
            with self.assertRaisesRegex(sqlite3.OperationalError, "live_connect"):
                conn.execute("SELECT COUNT(*) FROM z").fetchall()
        finally:
            conn.close()

    def test_every_form_of_a_temp_object_switches_at_once(self):
        """Review D152-PERF2b: a quoted temp schema, a comment inside the statement and a
        virtual table in temp read plain from the statement on, not only by an error on a change."""
        forms = [("CREATE TABLE 'temp'.q1 (a)", "q1"),
                 ("CREATE /*x*/ TEMP TABLE q2 (a)", "q2"),
                 ("CREATE TABLE temp/*x*/.q3 (a)", "q3"),
                 ("-- note\nCREATE TABLE [temp].q4 (a)", "q4"),
                 ("CREATE VIRTUAL TABLE temp.q5 USING fts5(a)", "q5")]
        for sql, name in forms:
            with self.subTest(sql=sql):
                conn = self._open()
                try:
                    try:
                        conn.execute(sql)
                    except sqlite3.OperationalError as e:
                        if "no such module" in str(e):
                            continue                        # fts5 not built in
                        raise
                    self.assertIsNotNone(conn._ev_live, "did not switch at once")
                    self._change()
                    self.assertEqual(conn.execute('SELECT COUNT(*) FROM "%s"' % name).fetchone()[0], 0)
                finally:
                    conn.close()
                    if self.writer is not None:          # the parse ends: its -wal checkpointed
                        self.writer.close()
                        self.writer = None

    def test_a_pragma_on_the_temp_schema_switches_at_once(self):
        """D152-PERF2c: PRAGMA temp.x opens the temp database - state a new connection would not
        have - so it reads plain from there, instead of an error at the next change."""
        for i, sql in enumerate(("PRAGMA temp.cache_size", "PRAGMA temp.cache_size = 50",
                                 "PRAGMA 'temp'.page_count")):
            with self.subTest(sql=sql):
                conn = self._open()
                try:
                    conn.execute(sql).fetchall()
                    self.assertIsNotNone(conn._ev_live, "did not switch at once")
                    self._change()
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 3 + i)
                    if "= 50" in sql:
                        self.assertEqual(conn.execute("PRAGMA temp.cache_size").fetchone()[0], 50)
                finally:
                    conn.close()
                    if self.writer is not None:
                        self.writer.close()
                        self.writer = None

    def test_a_pragma_with_a_comment_or_a_schema_is_kept(self):
        conn = self._open()
        try:
            conn.execute("-- case matters here\nPRAGMA case_sensitive_like = ON")
            conn.execute("PRAGMA main.cache_size = 123")
            self._change()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 3)
            self.assertIsNotNone(conn._ev_live)
            self.assertEqual(conn.execute("SELECT 'a' LIKE 'A'").fetchone()[0], 0)
            self.assertEqual(conn.execute("PRAGMA main.cache_size").fetchone()[0], 123)
        finally:
            conn.close()

    def test_after_a_change_every_read_goes_through_one_plain_connection(self):
        """Review L1: 200 point reads after the change open one plain connection, not 200."""
        from utils import evidence_db
        conn = self._open()
        opened = []
        real = sqlite3.connect

        def connect(database, *a, **k):
            opened.append(str(database))
            return real(database, *a, **k)
        try:
            self._change()
            sqlite3.connect = connect
            try:
                for i in range(200):
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM t WHERE x <= ?", (3,)).fetchone()[0], 3)
            finally:
                sqlite3.connect = real
            self.assertEqual(opened, [evidence_db.uri(self.db)])
        finally:
            conn.close()


_WRITER = '''import sqlite3, sys
w = sqlite3.connect(sys.argv[1], timeout=0.5)
w.execute("UPDATE t SET x = 'new'")
w.executemany("INSERT INTO t (x) VALUES (?)", [("new",)] * 500)
w.commit()
w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
w.close()
'''


@unittest.skipUnless(HAVE_QT, "PyQt5 unavailable")
class ATornReadIsNeverShown(unittest.TestCase):
    """Review N3: a writer in another process (a second Crow-Eye, a parse) commits and checkpoints
    while one statement reads. On an immutable connection that statement reads pages rewritten
    under it - old and new rows mixed, or "database disk image is malformed". A bridge's short read
    is read again on a plain mode=ro connection when the database changed under it; a long-lived
    viewer is plain mode=ro, which SQLite keeps on one state of the database."""

    ROWS = 20000

    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.root = tempfile.mkdtemp(prefix="d152perf2_n3_")
        self.dir = os.path.join(self.root, "Target_Artifacts")
        os.makedirs(self.dir)
        self.db = os.path.join(self.dir, "prefetch_data.db")
        conn = sqlite3.connect(self.db)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT)")
        conn.executemany("INSERT INTO t (x) VALUES (?)", [("old" * 50,)] * self.ROWS)
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        self.writer = os.path.join(self.root, "writer.py")
        with open(self.writer, "w", encoding="utf-8") as handle:
            handle.write(_WRITER)
        self.wrote = []

    def tearDown(self):
        import gc
        gc.collect()
        _remove(self.root)

    def _mid_query(self, conn):
        """Start the other process's write once, in the middle of the next statement."""
        import subprocess

        def step():
            if not self.wrote:
                self.wrote.append(subprocess.run([sys.executable, "-I", "-B", self.writer, self.db],
                                                 timeout=120).returncode)
            return 0
        conn.set_progress_handler(step, 20000)

    def _one_state(self, values, n):
        self.assertEqual(self.wrote, [0], "the other process did not write")
        self.assertEqual(len(set(values)), 1, "old and new rows mixed")
        self.assertEqual(n, {"old": self.ROWS, "new": self.ROWS + 500}[values[0]])

    def test_a_bridge_read_across_a_write_is_read_again(self):
        from utils import evidence_db
        from visualizations.mftusn_bridge import MftUsnBridge
        real = evidence_db.connect
        opened = []

        def connect(path, **kwargs):
            conn = real(path, **kwargs)
            opened.append(type(conn).__name__)
            self._mid_query(conn)
            return conn
        evidence_db.connect = connect
        try:
            rows = MftUsnBridge(self.dir)._query("prefetch_data.db", "SELECT substr(x, 1, 3) AS x FROM t")
        finally:
            evidence_db.connect = real
        self.assertEqual(opened, ["_CheckedConnection"], "the read was not immutable")
        values = [r["x"] for r in rows]
        self._one_state(values, len(values))
        self.assertEqual(values[0], "new")

    def test_a_long_lived_viewer_reads_one_state_across_a_write(self):
        from data.base_loader import BaseDataLoader
        loader = BaseDataLoader(self.db)
        self.assertTrue(loader.connect())
        try:
            self._mid_query(loader.connection)
            values = [r[0] for r in loader.connection.execute("SELECT substr(x, 1, 3) FROM t")]
            loader.connection.set_progress_handler(None, 0)
            self._one_state(values, len(values))
            # and the next statement sees the write
            self.assertEqual(loader.connection.execute("SELECT COUNT(*) FROM t").fetchone()[0],
                             self.ROWS + 500)
        finally:
            loader.disconnect()
        with open(self.db, "rb") as handle:
            self.assertEqual(handle.read(16), b"SQLite format 3\0")


def _settled(path):
    """Checkpoint what the parse left, as its end does."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return path


if __name__ == "__main__":
    unittest.main()
