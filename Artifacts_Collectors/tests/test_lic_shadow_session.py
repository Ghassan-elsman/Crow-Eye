"""Round LIC part 3 (0.2.47): the agent's shadow-copy session and
app_acquisition's image source, without dissect.target.

The Sentinel agent opens a shadow copy with crow_eye.open_shadow_copy ->
app_acquisition.sources.HiddenShadowSource({"volume", "shadow_id"}): the copy
is rebuilt by Crow-Eye's own vss_reader over the raw volume, and its NTFS was
opened by dissect.target.filesystem.open over that stream (sources.py
_open_store_fs). A real shadow copy exists only on the test VM, so here the
session is handed what vss_reader would hand it: a seekable read-only stream
(SnapshotStream's surface: read, seek, tell, size) - the NTFS partition of the
Windows-written GPT disk, taken at the offset and size Windows gave it.
shadow_copies.raw_volume and find_store are the only things replaced; the
session, _open_store_fs, snapshot_stream and FileSystemAccessor are the
engine's own.

What the session must give, call by call, as the catalog, footprint, collector
and file browser make them (lic_fixture._source_calls):

  a directory listing   listdir / entries (names, folders, link targets),
                        isdir, isfile, size, user_profiles, walk_files, search
  a file                copy_file: the bytes (sha1), its created / modified /
                        changed / accessed times and size, and the shadow copy
                        it came from; hive_file
  named streams         notes.txt:hidden and :Zone.Identifier (resident),
                        big.bin:payload (non-resident), Desktop:folderstream
                        (on a folder - the current chain cannot read it: a
                        correction in the golden)

and ImageSource over the same partition of the image gives the same.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_shadow_session.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()


def _sources(blocked):
    if not blocked:
        fx.skip_unless_old_engine()
    got = fx.run(blocked, ["sources"])
    if got.get("crashed") or got.get("timed_out") or "sources" not in got:
        raise AssertionError("the %s run did not finish: %s" % (
            "blocked" if blocked else "open",
            fx.say(got.get("output_tail", "").splitlines()[-20:])))
    return got["sources"]


def _diffs(blocked, which, only=None):
    exp = fx.expected(GOLDEN, current_chain=not blocked)["sources"][which]
    obs = _sources(blocked).get(which) or {}
    if "error" in obs:
        return ["%s raised %s\n%s" % (which, obs["error"], obs.get("trace", ""))]
    diffs = fx.compare_source(which, exp, obs)
    if only:
        diffs = [d for d in diffs if any((" %s" % o) in d for o in only)]
    return diffs


class TheShadowCopySession(unittest.TestCase):
    """Blocked run: the shipped agent."""

    def test_the_session_is_the_agents_and_reads_the_stream_it_was_handed(self):
        got = _sources(True)
        self.assertEqual("HiddenShadowSource", got.get("shadow_kind"),
                         got.get("shadow_session", {}).get("error"))
        session = got.get("shadow_session") or {}
        self.assertNotIn("error", session, session.get("trace"))
        self.assertGreaterEqual(session.get("store_opened", 0), 1)
        self.assertTrue(got.get("shadow_raw_closed"), "the raw volume was not closed")

    def test_a_directory_listing(self):
        diffs = _diffs(True, "shadow_session", ["listdir", "entries", "isdir", "isfile", "size",
                                                "user_profiles", "walk_files", "search"])
        self.assertEqual([], diffs, fx.say(diffs))

    def test_a_file_its_times_and_where_it_came_from(self):
        diffs = _diffs(True, "shadow_session", ["copy_file", "times", "hive_file"])
        self.assertEqual([], diffs, fx.say(diffs))

    def test_named_streams(self):
        diffs = _diffs(True, "shadow_session", ["stream"])
        self.assertEqual([], diffs, fx.say(diffs))

    def test_everything_else_the_session_says(self):
        diffs = _diffs(True, "shadow_session")
        self.assertEqual([], diffs, fx.say(diffs))


class TheImageSource(unittest.TestCase):
    """Blocked run: app_acquisition over a partition of an image."""

    def test_image_source(self):
        diffs = _diffs(True, "image_source")
        self.assertEqual([], diffs, fx.say(diffs))


class OpenRunProvesTheGolden(unittest.TestCase):
    """The e19fbfe chain from its snapshot, its known defects put back."""

    def test_shadow_session(self):
        got = _sources(False)
        self.assertEqual("HiddenShadowSource", got.get("shadow_kind"))
        diffs = _diffs(False, "shadow_session")
        self.assertEqual([], diffs, fx.say(diffs))

    def test_image_source(self):
        diffs = _diffs(False, "image_source")
        self.assertEqual([], diffs, fx.say(diffs))


if __name__ == "__main__":
    unittest.main()
