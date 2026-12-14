"""Round PR-B, P2 and P4: extension storage,
Reporting and NEL, and Network Persistent State keep what tells their rows
apart.

THE CASE:
  * browser_extension_storage and the `reporting_nel` rows of
    browser_network_state come through iter_leveldb like IndexedDB: the key
    is `_printable(key)` (two raw keys that differ in a non-printable byte
    print alike) and every entry of a WriteBatch carries the batch's base
    sequence, so two different entries of one batch claim one identity.
  * Network Persistent State's `servers` and `broken_alternative_services`
    entries each carry the network anonymization key (`anonymization`, or
    `isolation` in older profiles) that partitions them; Browser_Claw drops
    it (`_parse_chromium_network_state`), so one host under two top-frame
    sites is two rows with one identity (browser_network_state_Browsers in
    a server's rejects).

THE CONTRACT (PRB-TEST-CONTRACT.md, P2 and P4):

  * browser_extension_storage gains `key_hex TEXT`; `seq` is the entry's own.
    Identity: source_path, extension_id, key, key_hex, seq.
  * browser_network_state gains `partition_key TEXT`, `key_hex TEXT` and
    `seq INTEGER`. partition_key names the entry's partition: it holds the
    top-frame site in readable form (decoded from the anonymization key's
    pickle, or the older isolation list's site), differs for two different
    partitions of one host (another site, or the same site cross-site), and
    is empty or NULL for an entry with no partition. key_hex / seq are the
    raw key and the entry's sequence on `reporting_nel` rows. Identity:
    source_path, source, host_or_key, partition_key, key_hex, seq.
"""

import os
import shutil
import tempfile
import unittest

from Artifacts_Collectors.tests import prb_fixture as F

BC = F.BC


class _Parsed(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="prb_net_")
        users, prof = F.profile(cls.base)
        cls.ext = F.extension_storage(prof)
        cls.nel = F.reporting_nel(prof)
        F.network_state(prof)
        cls.users = users
        cls.out = os.path.join(cls.base, "out")
        F.parse(users, cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)


class TestExtensionStorage(_Parsed):
    TABLE = "browser_extension_storage"

    def test_key_hex_in_the_schema(self):
        self.assertIn("key_hex TEXT", BC.TABLE_SCHEMAS[self.TABLE])

    def test_each_raw_record_is_its_own_row_and_identity(self):
        rows = F.rows(self.out, self.TABLE)
        want = sorted((k.hex(), s, d) for k, _v, d, s in self.ext["records"])
        self.assertEqual(sorted((r.get("key_hex"), r["seq"], r["is_deleted"]) for r in rows), want)
        self.assertEqual(sorted(r["seq"] for r in rows), [7, 8, 9])
        self.assertEqual(len(F.identities(rows, F.IDENTITY[self.TABLE])), 3)
        self.assertEqual(F.conflicting_identities(rows, F.IDENTITY[self.TABLE]), {})

    def test_key_stays_the_printable_display(self):
        for r in F.rows(self.out, self.TABLE):
            self.assertEqual(r["key"], BC._printable(bytes.fromhex(r["key_hex"])))

    def test_the_desktop_identity_index_covers_the_identity(self):
        self.assertEqual(set(BC._IDENTITY_INDEX[self.TABLE]),
                         set(F.IDENTITY[self.TABLE]) - {"source_path"})


class TestReportingAndNel(_Parsed):
    TABLE = "browser_network_state"

    def test_two_raw_keys_that_print_alike_are_two(self):
        rows = F.rows(self.out, self.TABLE, "WHERE source = 'reporting_nel'")
        self.assertEqual(sorted((r.get("key_hex"), r.get("seq")) for r in rows),
                         sorted((k.hex(), s) for k, _v, _d, s in self.nel["records"]))
        self.assertEqual(F.conflicting_identities(rows, F.IDENTITY[self.TABLE]), {})


class TestNetworkPartitions(_Parsed):
    TABLE = "browser_network_state"

    def test_the_three_columns_are_in_the_schema(self):
        for col, typ in F.NEW_COLUMNS[self.TABLE].items():
            self.assertIn("%s %s" % (col, typ), BC.TABLE_SCHEMAS[self.TABLE])

    def _alt(self, host):
        return F.rows(self.out, self.TABLE, "WHERE source = 'alt_svc' AND host_or_key = ?",
                      (host,))

    def test_one_host_under_two_partitions_is_two_rows(self):
        rows = self._alt(F.CDN)
        self.assertEqual(len(rows), 3, "site A, site B, and site A cross-site")
        keys = [r.get("partition_key") for r in rows]
        self.assertEqual(len(set(keys)), 3, keys)
        self.assertEqual(F.conflicting_identities(rows, F.IDENTITY[self.TABLE]), {})

    def test_the_partition_names_its_top_frame_site(self):
        keys = [r.get("partition_key") or "" for r in self._alt(F.CDN)]
        self.assertEqual(sum(F.SITE_A in k for k in keys), 2, keys)
        self.assertEqual(sum(F.SITE_B in k for k in keys), 1, keys)

    def test_an_older_isolation_list_is_a_partition_too(self):
        (row,) = self._alt("https://old.example:443")
        self.assertIn(F.SITE_C, row.get("partition_key") or "")

    def test_negative_an_entry_with_no_partition_has_none(self):
        (row,) = self._alt("https://nopartition.example:443")
        self.assertIn(row.get("partition_key"), (None, ""))

    def test_a_broken_service_under_two_partitions_is_two_rows(self):
        rows = F.rows(self.out, self.TABLE, "WHERE source = 'broken_alt_svc'")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r.get("partition_key") for r in rows}), 2)
        self.assertEqual(F.conflicting_identities(rows, F.IDENTITY[self.TABLE]), {})

    def test_no_two_different_rows_share_an_identity(self):
        rows = F.rows(self.out, self.TABLE)
        self.assertEqual(F.conflicting_identities(rows, F.IDENTITY[self.TABLE]), {})

    def test_the_desktop_identity_index_covers_the_identity(self):
        self.assertEqual(set(BC._IDENTITY_INDEX[self.TABLE]),
                         set(F.IDENTITY[self.TABLE]) - {"source_path"})



class TestReparse(unittest.TestCase):

    def test_a_second_parse_adds_nothing(self):
        base = tempfile.mkdtemp(prefix="prb_net2_")
        try:
            users, prof = F.profile(base)
            F.extension_storage(prof)
            F.reporting_nel(prof)
            F.network_state(prof)
            out = os.path.join(base, "out")
            F.parse(users, out)
            tables = ("browser_network_state", "browser_extension_storage")
            before = {t: F.count(out, t) for t in tables}
            F.parse(users, out)
            self.assertEqual({t: F.count(out, t) for t in tables}, before)
            self.assertTrue(all(before.values()), before)
        finally:
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
