"""Round PR-B, P1 on real stores: the four
Brave IndexedDB stores the investigator copied for round PR.

LOCAL EVIDENCE ONLY. The stores are never in this repository, and neither are
their names: the test reads every `*.indexeddb.leveldb` folder in the folder
PRB_IDB_COPY names (the investigator's local `idb_copy`)
and SKIPS when it is not set. Nothing from them is copied anywhere but a
temporary folder deleted at the end, and no value of theirs is asserted -
only counts and the identity rule.

Today (round UB2, bc23feb) the four stores give 32,007 rows that collapse to
6,623 identities under the identity the server used (source_path, origin,
database_name, object_store, key), and each of the 32,007 is a distinct raw
record (raw key, seq, deleted). After the fix each has its own identity, and
no identity is claimed by two different rows.

    PRB_IDB_COPY=<...>\\idb_copy \\
        python -m pytest -q Artifacts_Collectors/tests/test_prb_local_brave_stores.py
"""

import os
import shutil
import tempfile
import unittest

from Artifacts_Collectors.tests import prb_fixture as F

BC = F.BC
OLD_IDENTITY = ["source_path", "origin", "database_name", "object_store", "key"]


def _stores():
    root = os.environ.get("PRB_IDB_COPY")
    if not root or not os.path.isdir(root):
        return []
    return sorted(os.path.join(root, n) for n in os.listdir(root)
                  if n.endswith(".indexeddb.leveldb"))


@unittest.skipUnless(len(_stores()) == 4, "PRB_IDB_COPY does not name the four copied stores")
class TestTheFourBraveStores(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="prb_brave_")
        users, prof = F.profile(cls.base)
        idb = F._mkdirs(os.path.join(prof, "IndexedDB"))
        raw = set()
        for src in _stores():
            name = os.path.basename(src)
            shutil.copytree(src, os.path.join(idb, name))
            for k, _v, d, s in BC.iter_leveldb(src):
                raw.add((name, bytes(k), s, d))
        cls.raw_records = raw
        cls.out = os.path.join(cls.base, "out")
        F.parse(users, cls.out)
        cls.rows = F.rows(cls.out, "browser_indexeddb")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_negative_the_stores_are_the_investigators(self):
        """Passes by design: the reproduction is what it was."""
        self.assertEqual(len(self.rows), 32007)
        self.assertEqual(len(F.identities(self.rows, OLD_IDENTITY)), 6623)
        self.assertEqual(len(self.raw_records), 32007)

    def test_every_distinct_raw_record_has_its_own_identity(self):
        ident = F.IDENTITY["browser_indexeddb"]
        self.assertEqual(len(F.identities(self.rows, ident)), len(self.raw_records))
        self.assertEqual(len(F.conflicting_identities(self.rows, ident)), 0,
                         "two different rows claim one identity")

    def test_each_row_carries_its_raw_key_and_seq(self):
        got = {(r.get("key_hex"), r.get("seq"), r["is_deleted"]) for r in self.rows}
        want = {(k.hex(), s, d) for _n, k, s, d in self.raw_records}
        self.assertEqual(len(got ^ want), 0)


if __name__ == "__main__":
    unittest.main()
