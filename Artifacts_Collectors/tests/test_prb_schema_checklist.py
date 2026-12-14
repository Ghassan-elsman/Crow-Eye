"""Round PR-B, P7: every schema change of the
round goes the whole way (docs/changing-a-parser.md), and the two type fixes.

THE CONTRACT (PRB-TEST-CONTRACT.md, P7):

  * An older case (the five tables as round UB2 left them) gains every new
    column, with its type, on its next parse - through the generic column
    pass over TABLE_SCHEMAS (`_add_missing_columns`), checked by behaviour -
    and keeps every row it held; the parse after that adds nothing. Each new
    column is in its table's CREATE text in TABLE_SCHEMAS, where a schema
    reader reads it. (Re-taken 2026-12-11: the written-out ALTERs were checked as source text, and D152-FIX2 removed
    them as dead code.) (The first parse
    after the upgrade may store a row the older parse already holds once
    more, because the old row has NULL where the new one has its raw key -
    or claim the old row, filling its NULLs. Either is accepted; growth on
    the parse after is not.)
  * The identity index of each changed table is rebuilt over the new
    identity in an older case too (the "_v3" index).
  * browser_network_predictor.url_id and browser_extensions.state are TEXT
    (shared with round PR-A): Chromium's network_action_predictor `id` is a
    TEXT GUID, and _ext_state returns "enabled" / "disabled:<n>".
  * Eye: parser_mappings.json's version above round UB2's 3.25;
    browser_knowledge.md and Global_schema_database_Reference.md name every
    new column.
  * The source tree beside this repository carries the same columns
    (skipped when it is not beside this repository).
"""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import unittest

from Artifacts_Collectors.tests import prb_fixture as F

BC = F.BC
CROW = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KB = os.path.join(CROW, "configs", "knowledge_base")


def _all_new_columns():
    return sorted({c for cols in F.NEW_COLUMNS.values() for c in cols})


class TestAnOlderCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="prb_old_")
        users, prof = F.profile(cls.base)
        F.indexeddb(prof)
        F.extension_storage(prof)
        F.reporting_nel(prof)
        F.network_state(prof)
        F.blockfile_cache(prof)
        F.cache_storage(prof)
        cls.users = users
        cls.out = os.path.join(cls.base, "out")
        F.old_case(cls.out)
        cls.first = F.parse(users, cls.out)
        cls.after_first = {t: F.count(cls.out, t) for t in F.OLD_SCHEMAS}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_every_new_column_is_added(self):
        for table, cols in F.NEW_COLUMNS.items():
            have = set(F.columns(self.out, table))
            self.assertEqual(set(cols) - have, set(), table)

    def test_the_parse_wrote_its_rows(self):
        for table in F.NEW_COLUMNS:
            self.assertGreater(self.after_first[table], 1, table)

    def test_every_row_the_older_parse_held_is_kept(self):
        for table in F.OLD_SCHEMAS:
            self.assertEqual(len(F.rows(self.out, table, "WHERE parsed_at = 'old-parsed_at'")),
                             1, table)

    def test_the_parse_after_adds_nothing(self):
        F.parse(self.users, self.out)
        self.assertEqual({t: F.count(self.out, t) for t in F.OLD_SCHEMAS}, self.after_first)

    def test_the_identity_index_covers_the_new_identity(self):
        con = sqlite3.connect(F.db_path(self.out))
        try:
            for table, ident in F.IDENTITY.items():
                covered = False
                for idx in con.execute("PRAGMA index_list(%s)" % table):
                    cols = {r[2] for r in con.execute("PRAGMA index_info(%s)" % idx[1])}
                    if set(ident) <= cols:
                        covered = True
                self.assertTrue(covered, "%s: no index over %s" % (table, ident))
        finally:
            con.close()

    def test_every_new_column_has_its_type(self):
        """The generic column pass (`_add_missing_columns`) gives each column
        the type its CREATE text in TABLE_SCHEMAS declares."""
        con = sqlite3.connect(F.db_path(self.out))
        try:
            for table, cols in F.NEW_COLUMNS.items():
                decl = {r[1]: r[2] for r in con.execute("PRAGMA table_info(%s)" % table)}
                for col, typ in cols.items():
                    self.assertEqual(decl.get(col), typ, "%s.%s" % (table, col))
        finally:
            con.close()

    def test_the_v3_identity_indexes_are_built(self):
        """The identity index under its new name (`_IDENTITY_INDEX_NAME`, the
        "_v3" ones) is built in an older case, over the new identity."""
        con = sqlite3.connect(F.db_path(self.out))
        try:
            for table, ident in F.IDENTITY.items():
                name = BC._IDENTITY_INDEX_NAME.get(table)
                self.assertTrue(name and name.endswith("_v3"), table)
                have = [r[1] for r in con.execute("PRAGMA index_list(%s)" % table)]
                self.assertIn(name, have, table)
                cols = {r[2] for r in con.execute("PRAGMA index_info(%s)" % name)}
                self.assertLessEqual(set(ident), cols, "%s: %s" % (table, name))
        finally:
            con.close()

    def test_every_new_column_is_in_its_create_text(self):
        """A schema reader reads the columns from the
        CREATE text in TABLE_SCHEMAS (written out ALTERs are needed only for a
        column the CREATE does not list): each PR-B column is there, with its
        type."""
        for table, cols in F.NEW_COLUMNS.items():
            create = BC.TABLE_SCHEMAS[table]
            for col, typ in cols.items():
                self.assertRegex(create, r"(^|,)\s*%s\s+%s\b" % (col, typ),
                                 "%s.%s" % (table, col))


class TestTypeFixes(unittest.TestCase):

    def test_predictor_url_id_and_extension_state_are_text(self):
        self.assertRegex(BC.TABLE_SCHEMAS["browser_network_predictor"], r"\burl_id TEXT\b")
        self.assertRegex(BC.TABLE_SCHEMAS["browser_extensions"], r"\bstate TEXT\b")

    def test_a_guid_id_and_a_state_word_are_stored_as_text(self):
        base = tempfile.mkdtemp(prefix="prb_types_")
        try:
            users, prof = F.profile(base)
            con = sqlite3.connect(os.path.join(prof, "Network Action Predictor"))
            con.execute("CREATE TABLE network_action_predictor (id TEXT PRIMARY KEY, "
                        "user_text TEXT, url TEXT, number_of_hits INTEGER, "
                        "number_of_misses INTEGER)")
            con.execute("INSERT INTO network_action_predictor VALUES "
                        "('6F1D3A52-0B7C-4E1A-9C3B-1A2B3C4D5E6F', 'exa', "
                        "'https://example.com/', 3, 1)")
            con.commit()
            con.close()
            with open(os.path.join(prof, "Preferences"), "w", encoding="utf-8") as fh:
                json.dump({"extensions": {"settings": {F.EXT_ID: {
                    "manifest": {"name": "Example", "version": "1.0"},
                    "disable_reasons": 0}}}}, fh)
            out = os.path.join(base, "out")
            F.parse(users, out)
            con = sqlite3.connect(F.db_path(out))
            try:
                self.assertEqual(con.execute("SELECT url_id, typeof(url_id) FROM "
                                             "browser_network_predictor").fetchall(),
                                 [("6F1D3A52-0B7C-4E1A-9C3B-1A2B3C4D5E6F", "text")])
                self.assertEqual(con.execute("SELECT state FROM browser_extensions "
                                             "WHERE extension_id = ?", (F.EXT_ID,)).fetchall(),
                                 [("enabled",)])
                decl = {r[1]: r[2] for r in con.execute("PRAGMA table_info(browser_network_predictor)")}
                self.assertEqual(decl["url_id"], "TEXT")
                decl = {r[1]: r[2] for r in con.execute("PRAGMA table_info(browser_extensions)")}
                self.assertEqual(decl["state"], "TEXT")
            finally:
                con.close()
        finally:
            shutil.rmtree(base, ignore_errors=True)


class TestEye(unittest.TestCase):

    def test_parser_mappings_version_is_bumped(self):
        with open(os.path.join(KB, "parser_mappings.json"), encoding="utf-8") as fh:
            version = json.load(fh)["version"]
        major, minor = (int(p) for p in version.split(".")[:2])
        self.assertGreater((major, minor), (3, 25),
                           "round UB2 is 3.25; the lead renumbers at assembly")

    def test_the_knowledge_base_names_every_new_column(self):
        for name in ("browser_knowledge.md", "Global_schema_database_Reference.md"):
            with open(os.path.join(KB, name), encoding="utf-8") as fh:
                text = fh.read()
            for col in _all_new_columns():
                if col == "seq":
                    continue                          # a word too common to test for
                self.assertIn(col, text, "%s does not name %s" % (name, col))

    def test_the_knowledge_base_says_what_key_hex_and_partition_key_are(self):
        with open(os.path.join(KB, "browser_knowledge.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertRegex(text, r"key_hex[^\n]*(raw|hex)")
        self.assertRegex(text, r"partition_key[^\n]*(partition|site|anonymi)")


class TestTheSourceTree(unittest.TestCase):
    """The EXE repository is the source of truth; the source tree mirrors it."""

    @staticmethod
    def source():
        """CROW_EYE_SRC, else the `Crow-Eye` folder beside `Crow-Eye EXE dev`
        in the first parent that holds both (a worktree sits deeper)."""
        if os.environ.get("CROW_EYE_SRC"):
            return os.path.join(os.environ["CROW_EYE_SRC"], "Artifacts_Collectors",
                                "Browser_Claw.py")
        here = CROW
        while True:
            parent = os.path.dirname(here)
            if parent == here:
                return None
            if os.path.isdir(os.path.join(parent, "Crow-Eye EXE dev")):
                return os.path.join(parent, "Crow-Eye", "Artifacts_Collectors",
                                    "Browser_Claw.py")
            here = parent

    def test_the_source_tree_carries_the_same_columns(self):
        path = self.source()
        if not path or not os.path.isfile(path):
            self.skipTest("the Crow-Eye source tree is not beside this repository")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        for table, cols in F.NEW_COLUMNS.items():
            m = re.search(r'"%s":\s*\((.*?)\),\n' % table, src, re.S)
            self.assertIsNotNone(m, table)
            for col, typ in cols.items():
                self.assertIn("%s %s" % (col, typ), m.group(1), "%s.%s" % (table, col))


if __name__ == "__main__":
    unittest.main()
