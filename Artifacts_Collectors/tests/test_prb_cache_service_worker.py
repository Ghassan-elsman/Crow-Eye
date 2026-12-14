"""Round PR-B, P3 and P5: the HTTP cache's url
and key, and CacheStorage's index.

THE CASE:
  * `_cache_key_url` does not strip Chromium's `^\\d+/\\d+/` prefix (the
    upload id and the credentials flag) before `_dk_`, so
    `1/0/_dk_https://top https://top https://cdn/x.js` gives `''`: the url
    is lost, and the top-frame site with it. A blockfile cache's rows all
    share one source_path (the cache folder), so every entry fetched in the
    same second claims one identity (browser_cache_Browsers in a server's
    rejects). `_dk_s_` (a subframe document) and `_dk_cn_` (a cross-site
    main-frame navigation) keys lose theirs the same way.
  * `Service Worker\\CacheStorage\\<origin-hash>\\index.txt` is a binary
    CacheStorageIndex protobuf (cache_storage.proto), but
    `_parse_chromium_service_worker` reads it as UTF-8 text into `scope`:
    NUL bytes and field tags go with it, and PostgreSQL refuses the value
    (a server's 12 browser_service_worker `type_misfit` rejects).

THE CONTRACT (PRB-TEST-CONTRACT.md, P3 and P5):

  * `_cache_key_url` strips the prefix (and the `s_` / `cn_` marks after
    `_dk_`); `url` is the resource, the key's last field.
  * browser_cache gains `cache_key TEXT`: the entry's whole key as stored
    (Simple Cache and blockfile index entries), so the top-frame site is
    recoverable; on a blockfile_scan row the string the scan recovered.
    Identity: source_path, url, cache_key, response_time.
  * The index is decoded: `scope` is the index's origin (field 2; the
    storage key, field 3, when there is no origin); browser_service_worker
    gains `cache_name TEXT`, the name (Cache field 1) of the cache whose
    cache_dir (Cache field 2) is the folder the entry sits in. No text
    column of the table holds a NUL.
"""

import os
import shutil
import tempfile
import unittest

from Artifacts_Collectors.tests import prb_fixture as F

BC = F.BC


class TestCacheKeyUrl(unittest.TestCase):

    def test_the_prefix_before_dk_is_stripped(self):
        self.assertEqual(
            BC._cache_key_url("1/0/_dk_https://top.example https://top.example "
                              "https://cdn.example/x.js"),
            "https://cdn.example/x.js")

    def test_every_key_form_gives_its_resource(self):
        for key, url in F.CACHE_KEYS:
            self.assertEqual(BC._cache_key_url(key), url, key)

    def test_negative_header_text_is_still_refused(self):
        """Passes by design: what is not a key stays empty."""
        self.assertEqual(BC._cache_key_url('<https://a.example/x>; rel="preload"'), "")
        self.assertEqual(BC._cache_key_url("1/0/geolocation=(), camera=()"), "")


class TestBlockfileCache(unittest.TestCase):
    TABLE = "browser_cache"

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="prb_cache_")
        users, prof = F.profile(cls.base)
        F.blockfile_cache(prof)
        _u, simple_prof = F.profile(cls.base, name="Profile 1")
        F.simple_cache(simple_prof)
        cls.users = users
        cls.out = os.path.join(cls.base, "out")
        F.parse(users, cls.out)
        cls.rows = F.rows(cls.out, cls.TABLE)
        cls.indexed = [r for r in cls.rows if r["cache_format"] == "blockfile"]
        cls.simple = [r for r in cls.rows if r["cache_format"] == "simple"]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_cache_key_is_in_the_schema(self):
        self.assertIn("cache_key TEXT", BC.TABLE_SCHEMAS[self.TABLE])

    def test_each_entry_carries_its_whole_key_and_its_resource(self):
        got = sorted((r.get("cache_key"), r["url"]) for r in self.indexed)
        self.assertEqual(got, sorted(F.CACHE_KEYS))

    def test_the_top_frame_site_is_recoverable(self):
        lib = [r for r in self.indexed if r["url"] == "https://cdn.example/lib.js"]
        sites = sorted((r.get("cache_key") or "").split()[0].split("_dk_")[-1] for r in lib)
        self.assertEqual(sites, [F.SITE_A, F.SITE_B])

    def test_entries_fetched_in_the_same_second_stay_distinct(self):
        self.assertEqual(len({r["response_time"] for r in self.indexed}), 1,
                         "the fixture fetches every entry in one second")
        self.assertNotEqual(self.indexed[0]["response_time"], "")
        ident = F.IDENTITY[self.TABLE]
        self.assertEqual(len(F.identities(self.indexed, ident)), len(F.CACHE_KEYS))
        self.assertEqual(F.conflicting_identities(self.rows, ident), {},
                         "two different cache rows claim one identity")

    def test_a_simple_cache_entry_keeps_its_key_and_resource(self):
        got = sorted((r.get("cache_key"), r["url"]) for r in self.simple)
        self.assertEqual(got, sorted(F.CACHE_KEYS[:3]))

    def test_the_desktop_identity_index_covers_the_identity(self):
        self.assertEqual(set(BC._IDENTITY_INDEX[self.TABLE]),
                         set(F.IDENTITY[self.TABLE]) - {"source_path"})


class TestCacheReparse(unittest.TestCase):

    def test_a_second_parse_adds_nothing(self):
        base = tempfile.mkdtemp(prefix="prb_cache2_")
        try:
            users, prof = F.profile(base)
            F.blockfile_cache(prof)
            out = os.path.join(base, "out")
            F.parse(users, out)
            first = F.count(out, "browser_cache")
            F.parse(users, out)
            self.assertEqual(F.count(out, "browser_cache"), first)
            self.assertGreater(first, 0)
        finally:
            shutil.rmtree(base, ignore_errors=True)


class TestCacheStorageIndex(unittest.TestCase):
    TABLE = "browser_service_worker"

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="prb_sw_")
        users, prof = F.profile(cls.base, browser=("Microsoft", "Edge"))
        cls.expected = F.cache_storage(prof)
        cls.users = users
        cls.out = os.path.join(cls.base, "out")
        F.parse(users, cls.out)
        cls.rows = F.rows(cls.out, cls.TABLE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def _by_url(self):
        return {r["resource_url"]: r for r in self.rows}

    def test_cache_name_is_in_the_schema(self):
        self.assertIn("cache_name TEXT", BC.TABLE_SCHEMAS[self.TABLE])

    def test_every_entry_is_read(self):
        self.assertEqual(sorted(self._by_url()),
                         sorted(url for _o, _n, url in self.expected.values()))

    def test_scope_is_the_indexs_origin(self):
        rows = self._by_url()
        for origin, _name, url in self.expected.values():
            self.assertEqual(rows[url]["scope"], origin, url)

    def test_cache_name_is_the_entrys_own_cache(self):
        rows = self._by_url()
        for origin, name, url in self.expected.values():
            self.assertEqual(rows[url].get("cache_name"), name, url)

    def test_no_text_column_holds_a_nul(self):
        for r in self.rows:
            for col, value in r.items():
                if isinstance(value, str):
                    self.assertNotIn("\x00", value, "%s holds a NUL" % col)

    def test_negative_a_folder_with_no_index_still_gives_its_entries(self):
        """Passes by design today, and must keep passing: an index that is
        missing leaves scope and cache_name empty, never the row out."""
        base = tempfile.mkdtemp(prefix="prb_sw2_")
        try:
            users, prof = F.profile(base, browser=("Microsoft", "Edge"))
            expected = F.cache_storage(prof, shapes=(F.GMAIL_SHAPE,))
            for entry in expected:
                index = os.path.join(os.path.dirname(os.path.dirname(entry)), "index.txt")
                if os.path.exists(index):
                    os.remove(index)
            out = os.path.join(base, "out")
            F.parse(users, out)
            rows = F.rows(out, self.TABLE)
            self.assertEqual(len(rows), len(expected))
            for r in rows:
                self.assertIn(r["scope"], (None, ""))
        finally:
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
