"""Round PR-B, the review's findings 7 and 8 (the
rulings on the coder's b77f71d): the cache key's other prefixes,
and a Simple Cache key read whole.

THE CASE:
  * Finding 7. Chromium puts more in front of a key than `<n>/<n>/` and
    `_dk_`: a byte-range request's entry is `Range_` + the key
    (`Range_1/0/_dk_<top> <frame> <url>`), and `_sk_` marks a single-keyed
    entry (`_sk_<url>`). The url came out empty for the first, and for a URL
    that carries another URL in its query the cut at the LAST scheme gave
    the query's URL (`_sk_https://x?u=http://y` -> `http://y`) instead of
    the resource.
  * Finding 8. The Simple Cache reader read the entry file's first 1,024
    bytes, so a key past 1,004 bytes (a long query string; 1,556 bytes on a
    real profile) was cut: `cache_key` held a fragment and `url` a truncated
    URL.

THE CONTRACT (PRB-TEST-CONTRACT.md, the review's findings):
  * `_cache_key_url` strips `Range_` as it strips `<n>/<n>/`, and `_sk_`
    as it strips `_dk_`; the resource URL is the whole last field, its own
    query included, never cut at a scheme inside it.
  * A Simple Cache entry's `cache_key` is its WHOLE key (key_len bytes from
    offset 20), and `url` the whole resource URL.
"""

import os
import shutil
import tempfile
import unittest

from Artifacts_Collectors.tests import prb_fixture as F

BC = F.BC

_HEAD = "1/0/_dk_%s %s " % (F.SITE_A, F.SITE_A)
LONG_TAIL = ("https://cdn.example/assets/bundle.js?v=" + "a1b2c3d4" * 200)[:1556 - len(_HEAD)]
LONG_KEY = _HEAD + LONG_TAIL


class TestTheOtherPrefixes(unittest.TestCase):

    def test_a_range_entry_gives_its_resource(self):
        self.assertEqual(
            BC._cache_key_url("Range_1/0/_dk_%s %s https://cdn.example/video.mp4"
                              % (F.SITE_A, F.SITE_A)),
            "https://cdn.example/video.mp4")

    def test_a_single_keyed_entry_gives_its_whole_url(self):
        self.assertEqual(BC._cache_key_url("_sk_https://x.example/?u=http://y.example/"),
                         "https://x.example/?u=http://y.example/")

    def test_a_url_carrying_a_url_is_never_cut_at_the_inner_one(self):
        self.assertEqual(
            BC._cache_key_url("1/0/_dk_%s %s https://x.example/r?next=https://y.example/p"
                              % (F.SITE_A, F.SITE_A)),
            "https://x.example/r?next=https://y.example/p")

    def test_negative_gecko_s_prefix_is_still_cut(self):
        """Passes by design: `a,:https://...` (Firefox) still gives the URL."""
        self.assertEqual(BC._cache_key_url("a,:https://gecko.example/x.js"),
                         "https://gecko.example/x.js")


class TestALongSimpleCacheKey(unittest.TestCase):

    def test_the_fixture_key_is_1556_bytes(self):
        self.assertEqual(len(LONG_KEY.encode("utf-8")), 1556)

    def test_cache_key_and_url_are_whole(self):
        base = tempfile.mkdtemp(prefix="prb_long_")
        try:
            users, prof = F.profile(base)
            F.simple_cache(prof, keys=[(LONG_KEY, LONG_TAIL)])
            out = os.path.join(base, "out")
            F.parse(users, out)
            (row,) = F.rows(out, "browser_cache")
            self.assertEqual(row.get("cache_key"), LONG_KEY)
            self.assertEqual(row["url"], LONG_TAIL)
        finally:
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
