"""D152-FIX2 (L1, L2, L3) and FIX2 rev 2 (M-B): the read helper's temporary
partial copy never wedges a copy, never passes for evidence, never breaks a
path that worked - and the evidence is never taken for it.

THE MARKER (the lead's ruling, FIX2 rev 2 M-B)
D152-FIX's `source_read.copy_source` wrote `dest + ".~partial"`. A suspect can
own a file of that name (`movie.mkv.~partial`, a browser's half download), and
in integrated mode the output is the whole case: the collection-start sweep
deleted COLLECTED evidence, and chmod-ed a hard link whose other name lies
outside the output (clearing its read-only attribute there). So the partial
name is now a marker the evidence cannot plausibly carry:

    .<name>.crowclaw-<pid>-<random>.partial

hidden (a leading dot) and in `dest`'s own folder, so `os.replace` stays on
one volume. The helper names it (the tests read it from `source_read`):

  * `source_read.partial_path(dest)` - the temporary sibling for `dest`; a
    new random part on each call.
  * `source_read.is_partial(path)` - True only when the basename is the full
    marker. `x.~partial`, or any other name, is not one.

L1. A partial an earlier run left behind (read-only, from a run that was
    killed) never wedges a copy: the copy lands, and leaves no partial of its
    own.

L2. Nothing takes a partial for evidence, and the next collection clears it.
      * The Offline Importer's type detector calls every marker Unknown,
        wherever it lies and whatever it is named after.
      * The Recycle Bin reader does not parse a marker.
      * Crow-Claw's collection start removes stale markers from its own
        output folder - before the first artifact - and from nowhere else.
    And, rev 2, only the marker:
      * a collected `movie.mkv.~partial` (the output is the whole case) is
        kept, byte for byte;
      * the Recycle Bin reader parses `$IXY78ZW.~partial` (the $I file of a
        deleted `movie.mkv.~partial`), and the importer calls it what it calls
        any other $I file;
      * the sweep never chmods or removes a file with more than one link (a
        hard link whose other name is outside the output keeps its read-only
        attribute and its content).

L3. The marker is longer than `dest`. A destination of 255 characters, which
    shutil.copy2 wrote, copies with long paths disabled (simulated: every path
    of 260 characters or more without the `\\\\?\\` prefix is refused as
    Windows refuses it). And (rev 2) a file NAME of 250 characters copies: a
    name component is at most 255 characters, so the marker must not grow the
    name past it.

Synthetic files in a temporary folder only.
"""
import builtins
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import source_read as sr  # noqa: E402
from Artifacts_Collectors.crow_claw.core import collector as cc  # noqa: E402

WINDOWS = os.name == "nt"
_REAL_OPEN = builtins.open
_REAL_REPLACE = os.replace
BODY = bytes(range(256)) * 256          # 64 KB
STALE = b"half of an earlier copy"
# The ruling's marker: `.<name>.crowclaw-<pid>-<random>.partial`.
MARKER = re.compile(r"^\.(?P<name>.+)\.crowclaw-(?P<pid>\d+)-"
                    r"(?P<random>[0-9A-Za-z_]{6,})\.partial$")
# A run that was killed: a process id no live run of this test holds.
DEAD_PID = 4000001


def _stale(dest, random="q7w8e9r0"):
    """The marker a killed run left for `dest` (written out by the ruling's
    format; each test checks source_read agrees it is a marker)."""
    folder, name = os.path.split(os.fsdecode(dest))
    return os.path.join(folder, ".%s.crowclaw-%d-%s.partial"
                        % (name, DEAD_PID, random))


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _REAL_OPEN(path, "wb") as fh:
        fh.write(data)
    return path


def _read(path):
    with _REAL_OPEN(path, "rb") as fh:
        return fh.read()


def _writable(path):
    try:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass


def _read_only(path):
    return not (os.stat(path).st_mode & stat.S_IWRITE)


def _plain(path):
    text = os.fsdecode(path)
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    return os.path.normcase(os.path.abspath(text))


def _filetime(epoch):
    return (epoch + 11644473600) * 10000000


def _recycle_i_bytes(original, size=4096):
    name = original.encode("utf-16-le") + b"\x00\x00"
    return (struct.pack("<QQQI", 2, size, _filetime(1767225600),
                        len(name) // 2) + name)


class _Replaces(object):
    """Every os.replace the helper makes, as (from, to)."""

    def __init__(self):
        self.calls = []

    def __call__(self, src, dst, *a, **k):
        self.calls.append((os.fsdecode(src), os.fsdecode(dst)))
        return _REAL_REPLACE(src, dst, *a, **k)


# ----------------------------------------------------------------------------
# M-B. The marker
# ----------------------------------------------------------------------------

class TheMarker(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2r2_mark_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = _write(os.path.join(self.tmp, "src", "CMD.EXE-0BD30981.pf"),
                          BODY)
        self.dest = os.path.join(self.tmp, "out", "CMD.EXE-0BD30981.pf")
        os.makedirs(os.path.dirname(self.dest))

    def test_the_helper_names_the_marker_in_the_same_folder(self):
        first = sr.partial_path(self.dest)
        second = sr.partial_path(self.dest)
        for got in (first, second):
            self.assertEqual(_plain(os.path.dirname(self.dest)),
                             _plain(os.path.dirname(got)),
                             "the partial is not in the destination's own "
                             "folder (os.replace may cross volumes): %r" % got)
            m = MARKER.match(os.path.basename(got))
            self.assertIsNotNone(m, "%r is not .<name>.crowclaw-<pid>-"
                                 "<random>.partial" % os.path.basename(got))
            self.assertEqual(os.path.basename(self.dest), m.group("name"))
            self.assertEqual(str(os.getpid()), m.group("pid"))
            self.assertTrue(sr.is_partial(got))
        self.assertNotEqual(first, second, "two partial names for one "
                            "destination are the same: no random part")

    def test_the_copy_is_written_under_the_marker_and_renamed(self):
        spy = _Replaces()
        with mock.patch.object(os, "replace", spy):
            sr.copy_source(self.src, self.dest)
        self.assertEqual(BODY, _read(self.dest))
        into = [(a, b) for a, b in spy.calls
                if _plain(b) == _plain(self.dest)]
        self.assertEqual(1, len(into), "the copy did not take its name by "
                         "one os.replace: %r" % spy.calls)
        partial = into[0][0]
        self.assertEqual(_plain(os.path.dirname(self.dest)),
                         _plain(os.path.dirname(partial)),
                         "the partial was written outside the destination's "
                         "folder: %r" % partial)
        m = MARKER.match(os.path.basename(partial))
        self.assertIsNotNone(m, "the copy was written as %r, not the marker"
                             % os.path.basename(partial))
        self.assertEqual(os.path.basename(self.dest), m.group("name"))
        self.assertEqual(str(os.getpid()), m.group("pid"))
        self.assertEqual([os.path.basename(self.dest)],
                         os.listdir(os.path.dirname(self.dest)),
                         "a partial was left beside the copy")

    @unittest.skipUnless(WINDOWS, "FILE_ATTRIBUTE_HIDDEN is Windows")
    def test_the_copy_itself_is_not_hidden(self):
        """A hidden partial is fine; the evidence copy that takes its place
        must not inherit the attribute."""
        sr.copy_source(self.src, self.dest)
        attrs = getattr(os.stat(self.dest), "st_file_attributes", 0)
        self.assertFalse(attrs & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 2),
                         "the copy is hidden")

    def test_only_the_full_marker_is_a_partial(self):
        folder = os.path.join(self.tmp, "out")
        are = [_stale(os.path.join(folder, "History")),
               _stale(os.path.join(folder, "$IAB12CD.docx")),
               sr.partial_path(os.path.join(folder, "NTUSER.DAT"))]
        are_not = [os.path.join(folder, n) for n in (
            "movie.mkv.~partial", "History.~partial", "$IXY78ZW.~partial",
            "report.partial", ".History.partial", "History.crowclaw.partial",
            ".History.crowclaw-12-.partial", "x.crowclaw-12-q7w8e9r0.partial",
            ".History.crowclaw-12-q7w8e9r0.partial.bak", "History")]
        self.assertEqual([], [os.path.basename(p) for p in are
                              if not sr.is_partial(p)],
                         "a marker was not recognised")
        self.assertEqual([], [os.path.basename(p) for p in are_not
                              if sr.is_partial(p)],
                         "a name that is not the full marker was taken for a "
                         "partial copy")


# ----------------------------------------------------------------------------
# L1. A partial an earlier run left behind
# ----------------------------------------------------------------------------

class ALeftoverPartial(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_l1_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = _write(os.path.join(self.tmp, "src", "CMD.EXE-0BD30981.pf"),
                          BODY)
        self.dest = os.path.join(self.tmp, "out", "CMD.EXE-0BD30981.pf")
        self.left = _write(_stale(self.dest), STALE)
        self.addCleanup(_writable, self.left)
        self.assertTrue(sr.is_partial(self.left))

    def mine(self):
        """What this copy left in the folder besides the copy and the
        earlier run's leftover."""
        return sorted(set(os.listdir(os.path.dirname(self.dest)))
                      - {os.path.basename(self.dest),
                         os.path.basename(self.left)})

    def test_a_read_only_leftover_does_not_wedge_the_copy(self):
        os.chmod(self.left, stat.S_IREAD)
        try:
            sr.copy_source(self.src, self.dest)
        except PermissionError as exc:
            self.fail("a read-only partial left by an earlier run refused the "
                      "copy (%s): this file could never be copied again"
                      % type(exc).__name__)
        self.assertEqual(BODY, _read(self.dest))
        self.assertEqual([], self.mine(), "the copy left its own partial")

    def test_control_a_writable_leftover(self):
        sr.copy_source(self.src, self.dest)
        self.assertEqual(BODY, _read(self.dest))
        self.assertEqual([], self.mine())


# ----------------------------------------------------------------------------
# L3. The partial name and MAX_PATH; the 255-character name component
# ----------------------------------------------------------------------------

class _ShortPaths(object):
    """Long paths disabled, simulated: a path of MAX_PATH (260) characters or
    more, not written with the extended `\\\\?\\` prefix, is refused as
    Windows refuses it (ERROR_PATH_NOT_FOUND). Everything else goes through."""

    LIMIT = 260

    def __init__(self):
        self.refused = []
        self._patches = []

    def _too_long(self, path):
        if isinstance(path, int):
            return False
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            return False
        if text.startswith("\\\\?\\"):
            return False
        return len(os.path.abspath(text)) >= self.LIMIT

    def _guard(self, real, nargs=1):
        def call(*args, **kwargs):
            for path in args[:nargs]:
                if self._too_long(path):
                    self.refused.append(os.path.basename(os.fsdecode(path)))
                    raise FileNotFoundError(
                        2, "The system cannot find the path specified",
                        path, 3)
            return real(*args, **kwargs)
        return call

    def __enter__(self):
        for owner, name, nargs in ((builtins, "open", 1), (os, "open", 1),
                                   (os, "replace", 2), (os, "rename", 2),
                                   (os, "remove", 1), (os, "unlink", 1),
                                   (os, "utime", 1), (os, "stat", 1)):
            p = mock.patch.object(owner, name,
                                  self._guard(getattr(owner, name), nargs))
            p.start()
            self._patches.append(p)
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False


@unittest.skipUnless(WINDOWS, "MAX_PATH is Windows")
class ADestinationNearMaxPath(unittest.TestCase):

    NAME = "LONGNAME-0BD30981.pf"
    LENGTH = 255

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_l3_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = _write(os.path.join(self.tmp, "src", self.NAME), BODY)
        out = os.path.join(self.tmp, "out")
        pad = self.LENGTH - len(os.path.join(out, "", self.NAME)) - 1
        self.assertGreater(pad, 0, "the temporary folder is too deep")
        self.folder = os.path.join(out, "d" * pad)
        os.makedirs(self.folder)
        self.dest = os.path.join(self.folder, self.NAME)
        self.assertEqual(self.LENGTH, len(self.dest))

    def test_control_the_simulation_lets_a_plain_copy_through(self):
        """shutil.copyfile writes a 255-character destination under the
        same simulation: the limit is not what refuses the helper."""
        with _ShortPaths():
            shutil.copyfile(self.src, self.dest)
        self.assertEqual(BODY, _read(self.dest))

    def test_a_255_character_destination_copies(self):
        with _ShortPaths() as limit:
            try:
                sr.copy_source(self.src, self.dest)
            except OSError as exc:
                self.fail("copy_source refused a %d-character destination "
                          "that shutil.copy2 wrote (%s; refused past "
                          "MAX_PATH: %s): its partial name went over the "
                          "limit" % (self.LENGTH, type(exc).__name__,
                                     limit.refused))
        self.assertEqual(BODY, _read(self.dest))
        self.assertEqual([self.NAME], os.listdir(self.folder),
                         "a partial file was left beside the copy")


class ALongFileName(unittest.TestCase):
    """A name component is at most 255 characters (NTFS, and most others).
    The marker adds a dot, `.crowclaw-<pid>-<random>.partial` - about 30
    characters - to the name: a 250-character name the plain copy writes must
    still copy (the marker shortens the name it carries, not the evidence's)."""

    LENGTH = 250

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2r2_name_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.name = ("f" * (self.LENGTH - 4)) + ".bin"
        self.assertEqual(self.LENGTH, len(self.name))
        try:
            self.src = _write(os.path.join(self.tmp, "s", self.name), BODY)
        except OSError:
            self.skipTest("this volume refuses a %d-character name"
                          % self.LENGTH)
        self.dest = os.path.join(self.tmp, "o", self.name)
        os.makedirs(os.path.dirname(self.dest))

    def test_control_a_plain_copy_writes_it(self):
        shutil.copyfile(self.src, self.dest)
        self.assertEqual(BODY, _read(self.dest))

    def test_a_250_character_name_copies(self):
        try:
            sr.copy_source(self.src, self.dest)
        except OSError as exc:
            self.fail("copy_source refused a %d-character file name that a "
                      "plain copy writes (%s): the partial name went past "
                      "the 255-character component limit"
                      % (self.LENGTH, type(exc).__name__))
        self.assertEqual(BODY, _read(self.dest))
        self.assertEqual([self.name], os.listdir(os.path.dirname(self.dest)),
                         "a partial file was left beside the copy")


# ----------------------------------------------------------------------------
# L2. A partial is never evidence - and evidence is never a partial
# ----------------------------------------------------------------------------

EXPORT = "E:\\export\\C"
NAMED_AFTER = (
    EXPORT + r"\Users\alice\AppData\Local\Google\Chrome\User Data\Default\History",
    EXPORT + r"\Users\alice\.claude\projects\d152fix\session.jsonl",
    EXPORT + r"\Users\alice\NTUSER.DAT",
    EXPORT + r"\$Recycle.Bin\S-1-5-21-1-2-3-1001\$IAB12CD.docx",
    EXPORT + r"\$MFT",
    EXPORT + r"\Windows\Prefetch\CMD.EXE-0BD30981.pf",
    EXPORT + r"\Windows\System32\winevt\Logs\Security.evtx",
    EXPORT + r"\Users\alice\AppData\Roaming\Microsoft\Windows\Recent\plan.docx.lnk",
)
RECYCLED = EXPORT + r"\$Recycle.Bin\S-1-5-21-1-2-3-1001"


class TheImporterNeverTakesAPartial(unittest.TestCase):

    def setUp(self):
        from Artifacts_Collectors.Offline_Importer.artifact_type_detector import (
            ArtifactTypeDetector)
        self.detector = ArtifactTypeDetector()

    def kind(self, path):
        return self.detector.detect_artifact_type(path).artifact_type

    def test_a_marker_is_unknown_wherever_it_lies(self):
        taken = []
        for path in NAMED_AFTER:
            marker = _stale(path)
            self.assertTrue(sr.is_partial(marker), marker)
            got = self.kind(marker)
            if got != "Unknown":
                taken.append((os.path.basename(marker), got))
        self.assertEqual([], taken, "the importer would collect and parse a "
                         "half-written copy as evidence")

    def test_control_the_whole_files_are_still_known(self):
        unknown = [os.path.basename(p) for p in NAMED_AFTER
                   if self.kind(p) == "Unknown"]
        self.assertEqual([], unknown)

    def test_a_recycled_tilde_partial_is_a_recycle_bin_file(self):
        """`$IXY78ZW.~partial` is the $I file of a deleted
        `movie.mkv.~partial`: evidence, named as Windows names it."""
        control = self.kind(RECYCLED + r"\$IXY78ZW.mkv")
        self.assertNotEqual("Unknown", control, "control: a $I file is known")
        self.assertEqual(control, self.kind(RECYCLED + r"\$IXY78ZW.~partial"),
                         "a collected $I file whose name ends .~partial was "
                         "taken for Crow-Claw's partial copy")


class TheRecycleBinReaderNeverTakesAPartial(unittest.TestCase):

    SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
    WHOLE = r"C:\Users\alice\Documents\plan.docx"
    HALF = r"C:\Users\alice\Documents\budget.xlsx"
    TILDE = r"C:\Users\suspect\Downloads\movie.mkv.~partial"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_rb_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        folder = os.path.join(self.tmp, "Recycle Bin", self.SID)
        _write(os.path.join(folder, "$IAB12CD.docx"), _recycle_i_bytes(self.WHOLE))
        self.marker = _write(_stale(os.path.join(folder, "$IEF34GH.xlsx")),
                             _recycle_i_bytes(self.HALF))
        _write(os.path.join(folder, "$IXY78ZW.~partial"),
               _recycle_i_bytes(self.TILDE))

    def entries(self):
        from Artifacts_Collectors.recyclebin_claw import RecycleBinParser
        return sorted(e.original_path for e in RecycleBinParser()
                      .parse_recycle_bin_directory(
                          os.path.join(self.tmp, "Recycle Bin")))

    def test_a_marker_i_file_is_not_an_entry(self):
        self.assertTrue(sr.is_partial(self.marker))
        paths = self.entries()
        self.assertIn(self.WHOLE, paths, "control: the whole $I file is read")
        self.assertNotIn(self.HALF, paths, "a half-written $I copy was parsed "
                         "as a deleted file")

    def test_a_recycled_tilde_partial_is_an_entry(self):
        self.assertIn(self.TILDE, self.entries(),
                      "the $I file of a deleted movie.mkv.~partial was "
                      "skipped as Crow-Claw's partial copy: evidence lost")


class _SweepCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2_sweep_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(cc, "_custody", None)
        p.start()
        self.addCleanup(p.stop)

    def collector_into(self, out):
        """A collector whose first artifact records which of self.stale are
        still there when it is collected."""
        self.col = cc.ArtifactCollector(is_admin=False)
        self.at_first_artifact = None

        def first(artifact, output_directory, *a, **k):
            if self.at_first_artifact is None:
                self.at_first_artifact = [os.path.relpath(s, out)
                                          for s in self.stale
                                          if os.path.exists(s)]
            return cc.ArtifactCollectionResult(
                artifact_name=artifact.name, artifact_type="Prefetch",
                source_paths=[], dest_path="",
                status=cc.CollectionStatus.SKIPPED, timestamp=cc._now())
        p = mock.patch.object(self.col, "collect_single_artifact",
                              side_effect=first)
        p.start()
        self.addCleanup(p.stop)
        self.artifacts = [types.SimpleNamespace(
            name="Prefetch", enabled=True, required_admin=False,
            artifact_type=types.SimpleNamespace(value="Prefetch"),
            get_all_paths=lambda: [])]
        return self.col


class CollectionStartSweepsItsOwnPartials(_SweepCase):

    def setUp(self):
        super(CollectionStartSweepsItsOwnPartials, self).setUp()
        self.out = os.path.join(self.tmp, "case", "live_acquisition")
        self.whole = _write(os.path.join(self.out, "Prefetch",
                                         "CMD.EXE-0BD30981.pf"), BODY)
        self.stale = [
            _write(_stale(os.path.join(self.out, "Prefetch",
                                       "NOTEPAD.EXE-D8414F97.pf")), STALE),
            _write(_stale(os.path.join(
                self.out, "Browser", "live", "Users", "alice", "AppData",
                "Local", "Google", "Chrome", "User Data", "Default",
                "History")), STALE),
        ]
        # A killed run's partial left read-only: cleared all the same.
        os.chmod(self.stale[1], stat.S_IREAD)
        self.addCleanup(_writable, self.stale[1])
        self.not_mine = [
            _write(_stale(os.path.join(self.tmp, "case", "notes.txt")), STALE),
            _write(_stale(os.path.join(self.tmp, "case", "live_acquisition2",
                                       "X.pf")), STALE),
            _write(_stale(os.path.join(self.tmp, "evidence", "Y.pf")), STALE),
        ]
        for path in self.stale + self.not_mine:
            self.assertTrue(sr.is_partial(path), path)
        self.collector_into(self.out)

    def test_stale_partials_are_gone_before_the_first_artifact(self):
        self.col.collect_artifacts(self.artifacts, self.out, "C:")
        self.assertIsNotNone(self.at_first_artifact, "no artifact was collected")
        self.assertEqual([], self.at_first_artifact,
                         "stale partial copies were still in the output "
                         "folder when collection began")
        self.assertEqual([], [os.path.relpath(s, self.out) for s in self.stale
                              if os.path.exists(s)],
                         "stale partial copies were left in the output folder")

    def test_nothing_outside_its_own_output_is_touched(self):
        self.col.collect_artifacts(self.artifacts, self.out, "C:")
        self.assertEqual([], [os.path.relpath(p, self.tmp) for p in self.not_mine
                              if not os.path.exists(p)],
                         "the sweep removed a file outside its own output "
                         "folder")
        self.assertEqual(BODY, _read(self.whole), "a whole copy was touched")


class TheSweepKeepsCollectedEvidence(_SweepCase):
    """The reviewer's probe: in integrated mode the output is the whole case,
    and the live tree holds the suspect's own files."""

    def setUp(self):
        super(TheSweepKeepsCollectedEvidence, self).setUp()
        self.case = os.path.join(self.tmp, "case")
        downloads = os.path.join(self.case, "live", "Users", "suspect",
                                 "Downloads")
        self.evidence = [
            _write(os.path.join(downloads, "movie.mkv.~partial"), BODY),
            _write(os.path.join(downloads, "setup.exe.partial"), BODY),
            _write(os.path.join(downloads, ".config.crowclaw.partial"), BODY),
        ]
        # A read-only one too: the sweep must not even chmod it.
        os.chmod(self.evidence[0], stat.S_IREAD)
        self.addCleanup(_writable, self.evidence[0])
        self.stale = [_write(_stale(os.path.join(
            self.case, "live", "Windows", "Prefetch",
            "NOTEPAD.EXE-D8414F97.pf")), STALE)]
        self.assertTrue(sr.is_partial(self.stale[0]))
        self.collector_into(self.case)

    def test_a_collected_tilde_partial_is_kept(self):
        self.col.collect_artifacts(self.artifacts, self.case, "C:")
        gone = [os.path.relpath(p, self.case) for p in self.evidence
                if not os.path.exists(p)]
        self.assertEqual([], gone, "collection start deleted collected "
                         "evidence whose name ends like a partial copy")
        self.assertEqual([BODY] * len(self.evidence),
                         [_read(p) for p in self.evidence])
        self.assertTrue(_read_only(self.evidence[0]),
                        "the sweep cleared the read-only attribute of a "
                        "collected file")

    def test_control_the_marker_beside_it_is_swept(self):
        self.col.collect_artifacts(self.artifacts, self.case, "C:")
        self.assertEqual([], self.at_first_artifact,
                         "a stale marker was still in the case when "
                         "collection began")


class TheSweepLeavesHardLinksAlone(unittest.TestCase):
    """The reviewer's probe: a hard link in the output whose other name lies
    outside it. chmod on one name changes the file, so the outside name lost
    its read-only attribute; removing it changes the output's evidence. The
    sweep never chmods or removes a file with st_nlink > 1."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2r2_link_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "case")
        self.outside = _write(os.path.join(self.tmp, "elsewhere",
                                           "evidence.bin"), BODY)
        folder = os.path.join(self.out, "Prefetch")
        os.makedirs(folder)
        self.tilde = os.path.join(folder, "evidence.bin.~partial")
        self.marked = _stale(os.path.join(folder, "evidence.bin"))
        try:
            os.link(self.outside, self.tilde)
            os.link(self.outside, self.marked)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest("hard links are not available here (%s)"
                          % type(exc).__name__)
        os.chmod(self.outside, stat.S_IREAD)
        self.addCleanup(_writable, self.outside)
        self.lone = _write(_stale(os.path.join(folder, "CMD.EXE-0BD30981.pf"),
                                  random="a1s2d3f4"), STALE)
        for path in (self.marked, self.lone):
            self.assertTrue(sr.is_partial(path), path)
        self.assertEqual(3, os.stat(self.outside).st_nlink)

    def test_a_linked_file_keeps_its_read_only_attribute_and_names(self):
        sr.sweep_partials(self.out)
        self.assertTrue(_read_only(self.outside), "the sweep cleared the "
                        "read-only attribute of a file outside the output, "
                        "through a hard link in it")
        self.assertEqual([], [os.path.basename(p) for p in
                              (self.outside, self.tilde, self.marked)
                              if not os.path.exists(p)],
                         "the sweep removed a name of a file with more than "
                         "one link")
        self.assertEqual(BODY, _read(self.outside))

    def test_control_a_lone_marker_is_swept(self):
        sr.sweep_partials(self.out)
        self.assertFalse(os.path.exists(self.lone),
                         "a stale marker with one link was left")


if __name__ == "__main__":
    unittest.main()
