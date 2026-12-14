"""D152-FIX2 rev 2 (L-a, L-b): no path survives in a stored error.

L-a. `source_read.scrub_paths` took a bare path to its first space, then
only words that still held a separator: `C:\\Users\\John Smith` left
"Smith", `D:\\Cases\\Smith v Jones 2026 failed` left "v Jones 2026 failed".
A relative `Users\\bob\\NTUSER.DAT` was kept whole, and
`\\Device\\HarddiskVolume3\\Users\\bob\\NTUSER.DAT` lost only its profile part.

THE RULE PINNED HERE (the lead's suggestion, taken)
  * A path STARTS at a drive (`C:\\`, `C:/`), a UNC share (`\\\\server\\`), a
    device prefix (`\\\\?\\`, `\\\\.\\`), an NT device path (`\\Device\\`), or a
    relative profile folder (`Users\\`) at the start of a word.
  * It runs to the END OF ITS CLAUSE: ": " (a colon and a space), " (", a
    line end, the end of the text - or, for a path that opens with a quote,
    the same quote again. The whole of it becomes "<path>" (the quotes of a
    quoted path included).
  * Two things inside a Windows path do not end it, because Windows names
    carry them: a "(x86)"-style part followed by a separator
    (`C:\\Program Files (x86)\\...`) and an apostrophe in a bare path
    (`C:\\Users\\O'Brien\\...`). An ADS colon with no space after it
    (`file.txt:Zone.Identifier`) is part of the path.
  * Nothing else is taken: WinError text, "volume C:", times, URLs and
    registry keys stay as they are.

L-b. Every error the collector STORES (result.errors, the statistics, the
report, the custody record) goes through `_error_words` / `scrub_paths`.
These still held `str(exc)`, so the examiner's own copy path (under the
examiner's profile) reached the record:
  * the validation exception (collector.py about line 914) and the
    validator's own "Validation failed: <str(e)>" (validator.py about 663),
    which the collector stores as "Validation error for <name>: ...";
  * "Error copying directory <source>: ..." (about 963),
    "Error processing <source>: ..." (976), "Critical error in collection
    loop: ..." (984), "Critical error collecting <artifact>: ..." (1007);
  * "Error collecting partition information: ..." (1385);
  * and "Invalid output directory: <the examiner's output folder>" (about
    542), which names the examiner's path outright.
The SOURCE path in a "<what> <source>: " prefix stays (ruling 2 of
D152-FIX); after it, nothing names a path or a user.

Synthetic data in a temporary folder; nothing outside it is read.
"""
import builtins
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import collector as cc  # noqa: E402
from Artifacts_Collectors.crow_claw.core import source_read as sr  # noqa: E402
from Artifacts_Collectors.crow_claw.core.standard_copy_strategy import StandardCopyStrategy  # noqa: E402
from Artifacts_Collectors.crow_claw.core.validator import ArtifactValidator  # noqa: E402

_REAL_OPEN = builtins.open
USER = "alice.d152fix"
EXAMINER = "examiner.d152fix"
COPY = (r"C:\Users\%s smith\Cases\Smith v Jones 2026\Prefetch"
        r"\CMD.EXE-0BD30981.pf" % EXAMINER)
DENIED = "Access is denied"
NOT_FOUND = "The system cannot find the path specified"
HOST_PROFILE = os.path.basename(os.path.expanduser("~").rstrip("\\/"))

_DRIVE_PATH = re.compile(r"(?i)(?<![a-z0-9])[a-z]:[\\/]")
_USERS_DIR = re.compile(r"(?i)(^|[\\/\s'\"(])(users|documents and settings)[\\/]")
_DEVICE = re.compile(r"(?i)\\device\\")


# ----------------------------------------------------------------------------
# L-a. The rule
# ----------------------------------------------------------------------------

SCRUBBED = (
    # Unquoted, the last component holding spaces.
    ("Access is denied: C:\\Users\\John Smith",
     "Access is denied: <path>"),
    ("Could not open D:\\Cases\\Smith v Jones 2026 failed",
     "Could not open <path>"),
    ("The copy of C:\\Users\\John Smith\\NTUSER.DAT: The process cannot "
     "access the file",
     "The copy of <path>: The process cannot access the file"),
    # Relative, from the profile folder.
    ("cannot read Users\\bob\\NTUSER.DAT (WinError 5)",
     "cannot read <path> (WinError 5)"),
    ("cannot read Users\\John Smith\\NTUSER.DAT: bad header",
     "cannot read <path>: bad header"),
    # An NT device path, as a whole.
    ("\\Device\\HarddiskVolume3\\Users\\bob\\NTUSER.DAT: The process cannot "
     "access the file",
     "<path>: The process cannot access the file"),
    ("read \\Device\\HarddiskVolume12\\Cases\\Smith v Jones\\out.db (WinError 19)",
     "read <path> (WinError 19)"),
    # Device, shadow and UNC paths with spaces.
    ("opened \\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy7\\Users"
     "\\John Smith\\NTUSER.DAT (WinError 32)",
     "opened <path> (WinError 32)"),
    ("\\\\fileserver\\cases\\Smith v Jones\\out.db: Access is denied",
     "<path>: Access is denied"),
    # Quoted, as str(OSError) gives it.
    ("[WinError 32] The process cannot access the file because it is being "
     "used by another process: 'C:\\\\Users\\\\John Smith\\\\NTUSER.DAT'",
     "[WinError 32] The process cannot access the file because it is being "
     "used by another process: <path>"),
    ("\"D:\\Cases\\Smith v Jones\\x.db\" is locked", "<path> is locked"),
    # Windows names that carry a parenthesis, an apostrophe, a stream colon.
    ("C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe "
     "(WinError 5)",
     "<path> (WinError 5)"),
    ("Access is denied: C:\\Users\\O'Brien\\NTUSER.DAT",
     "Access is denied: <path>"),
    ("C:\\Users\\John Smith\\Downloads\\setup.exe:Zone.Identifier: Access "
     "is denied",
     "<path>: Access is denied"),
    # A line end ends the clause.
    ("first C:\\Users\\John Smith\\a.txt\nsecond line",
     "first <path>\nsecond line"),
)

KEPT = (
    "The process cannot access the file because it is being used by another "
    "process (WinError 32)",
    "[WinError 5] Access is denied",
    "PermissionError: Access is denied (WinError 5) - disk full (code 112)",
    "OSError: No space left on device (errno 28)",
    "Shadow copy of volume C: is not available",
    "no shadow copy for volume C:",
    "volume D: (NTFS) is read-only",
    "started 2026-12-11 10:42:07, ended 2026-12-11T10:42:09.123+00:00",
    "see https://crow-eye.com/docs/collection#errors for help",
    "proxy http://10.0.0.5:8080/api refused the request",
    "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\ProfileList",
    "HKEY_USERS\\S-1-5-21-1-2-3-1001\\Software\\Microsoft\\Windows"
    "\\CurrentVersion\\Explorer\\RecentDocs",
    "\\REGISTRY\\MACHINE\\SYSTEM\\ControlSet001\\Services\\VSS",
    "HKLM\\SYSTEM\\CurrentControlSet\\Enum\\USBSTOR",
)


class TheScrubRule(unittest.TestCase):

    maxDiff = None

    def test_every_path_is_taken_whole(self):
        wrong = [(text, sr.scrub_paths(text), want)
                 for text, want in SCRUBBED if sr.scrub_paths(text) != want]
        self.assertEqual([], wrong, "(text, got, wanted): a path, or part "
                         "of one, survived - or the words around it went")

    def test_nothing_else_is_taken(self):
        wrong = [(text, sr.scrub_paths(text)) for text in KEPT
                 if sr.scrub_paths(text) != text]
        self.assertEqual([], wrong, "over-scrubbed (text, got)")

    def test_the_collector_words_a_non_oserror_by_the_rule(self):
        got = cc._error_words(ValueError(
            "bad header in D:\\Cases\\Smith v Jones 2026 failed"))
        self.assertEqual("ValueError: bad header in <path>", got)

    # -- D152-FIX3 Low 1: a name in brackets ---------------------------------
    # The lead's ruling: " (" ends a bare path's clause only when no "\" or
    # "/" follows it before the next ": " or line end.

    def test_fix3_a_bracketed_name_is_taken_whole(self):
        wrong = [(text, sr.scrub_paths(text), want)
                 for text, want in BRACKETED if sr.scrub_paths(text) != want]
        self.assertEqual([], wrong, "(text, got, wanted): a name in brackets "
                         "leaked the rest of the path")

    def test_fix3_a_bracket_after_a_path_still_ends_it(self):
        wrong = [(text, sr.scrub_paths(text), want)
                 for text, want in BRACKET_ENDS if sr.scrub_paths(text) != want]
        self.assertEqual([], wrong, "(text, got, wanted): over-scrubbed")


# D152-FIX3 Low 1: bracketed parts of a name, with a separator after them.
BRACKETED = (
    ("Access is denied: C:\\Users\\John (Contractor) Smith\\NTUSER.DAT",
     "Access is denied: <path>"),
    ("C:\\Users\\John (Contractor) Smith\\NTUSER.DAT",
     "<path>"),
    ("Could not open D:\\Cases\\Smith (Jones) v Doe\\out.db",
     "Could not open <path>"),
    ("Could not open D:\\Cases\\Smith (Jones) v Doe\\out.db: Access is "
     "denied",
     "Could not open <path>: Access is denied"),
)

# ...and the guards: a bracket with no separator after it in its clause still
# ends the path, and a bare drive is not a path.
BRACKET_ENDS = (
    ("C:\\Users\\bob\\NTUSER.DAT (WinError 5)", "<path> (WinError 5)"),
    ("C:\\Users\\bob\\NTUSER.DAT (WinError 5): Access is denied",
     "<path> (WinError 5): Access is denied"),
    ("read C:\\Users\\John Smith\\NTUSER.DAT (WinError 32)\nnext line",
     "read <path> (WinError 32)\nnext line"),
    ("the case drive C: (NTFS) is full", "the case drive C: (NTFS) is full"),
    ("volume C: (NTFS)", "volume C: (NTFS)"),
)


# ----------------------------------------------------------------------------
# L-b. Every stored error
# ----------------------------------------------------------------------------

def _denied():
    """Access denied on the examiner's own copy, as Windows raises it."""
    return PermissionError(13, DENIED, COPY, 5)


class _Custody(object):

    def __init__(self):
        self.failures = []

    def active(self):
        return self

    def add_failure(self, source, reason, method=None, **extra):
        self.failures.append(reason)

    def file_times(self, _path):
        return {}

    def __getattr__(self, name):
        return lambda *a, **k: None


class StoredCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix2r2_store_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "case")
        os.makedirs(self.out)
        self.custody = _Custody()
        p = mock.patch.object(cc, "_custody", self.custody)
        p.start()
        self.addCleanup(p.stop)
        self.col = cc.ArtifactCollector(is_admin=False)
        p = mock.patch.object(self.col.file_accessor, "strategies",
                              [StandardCopyStrategy()])
        p.start()
        self.addCleanup(p.stop)
        self.src = os.path.join(self.tmp, "src", "CMD.EXE-0BD30981.pf")
        os.makedirs(os.path.dirname(self.src))
        with _REAL_OPEN(self.src, "wb") as fh:
            fh.write(b"MAM\x04" + b"\x00" * 64)
        self.srcdir = os.path.join(self.tmp, "src", "Tasks")
        os.makedirs(self.srcdir)

    def artifact(self, paths, kind="Prefetch"):
        p = mock.patch.object(self.col, "expand_artifact_paths",
                              lambda _p, partition="C:": paths)
        p.start()
        self.addCleanup(p.stop)
        return types.SimpleNamespace(
            name=kind, preserve_tree=False,
            artifact_type=types.SimpleNamespace(value=kind),
            get_all_paths=lambda: list(list.__iter__(paths)))

    def assert_clean(self, stored, where, words=DENIED, sources=()):
        """Each stored text: no path, no user once the sources it names (the
        "<what> <source>: " prefix) are taken out; Windows' words kept."""
        self.assertTrue(stored, "%s: nothing was stored" % where)
        for text in stored:
            self.assertNotIn(EXAMINER, text, "%s names the examiner's own "
                             "copy path: %r" % (where, text))
            rest = text
            for source in sources:
                rest = rest.replace(source, "<source>")
            for name in (USER, "Smith v Jones"):
                self.assertNotIn(name, rest, "%s: %r" % (where, text))
            if len(HOST_PROFILE) >= 3:
                self.assertNotIn(HOST_PROFILE.lower(), rest.lower(),
                                 "%s names this computer's profile: %r"
                                 % (where, text))
            for pattern in (_DRIVE_PATH, _USERS_DIR, _DEVICE):
                self.assertIsNone(pattern.search(rest), "%s holds a path: %r"
                                  % (where, text))
        if words:
            self.assertTrue(any(words in t for t in stored),
                            "%s dropped Windows' words %r: %r"
                            % (where, words, stored))


class TheValidator(StoredCase):

    def test_a_validator_failure_names_no_path(self):
        """validator.py about line 663: "Validation failed: <str(e)>"."""
        validator = ArtifactValidator()
        with mock.patch.object(validator, "compute_sha256",
                               side_effect=_denied()):
            result = validator.validate_artifact(self.src, "Prefetch")
        self.assert_clean(list(result.errors), "the validator's error")

    def test_the_collector_stores_a_validator_failure_without_paths(self):
        art = self.artifact([self.src])
        with mock.patch.object(self.col.validator, "compute_sha256",
                               side_effect=_denied()):
            result = self.col.collect_single_artifact(art, self.out, "C:")
        stored = [e for e in result.errors if e.startswith("Validation")]
        self.assert_clean(stored, "the stored validation error",
                          sources=(self.src,))

    def test_the_collector_stores_a_validation_exception_without_paths(self):
        """collector.py about line 914: validate_artifact itself raising."""
        art = self.artifact([self.src])
        with mock.patch.object(self.col.validator, "validate_artifact",
                               side_effect=_denied()):
            result = self.col.collect_single_artifact(art, self.out, "C:")
        stored = [e for e in result.errors if e.startswith("Validation")]
        self.assert_clean(stored, "the stored validation exception",
                          sources=(self.src,))


class TheCollectionLoop(StoredCase):

    def test_a_directory_error_names_no_path(self):
        """About line 963: copy_directory_safe raising."""
        art = self.artifact([self.srcdir], "ScheduledTasks")
        with mock.patch.object(self.col, "copy_directory_safe",
                               side_effect=_denied()):
            result = self.col.collect_single_artifact(art, self.out, "C:")
        self.assert_clean(list(result.errors), "the directory error",
                          sources=(self.srcdir,))

    def test_an_error_processing_a_path_names_no_path(self):
        """About line 976: an error between the per-path branches."""
        art = self.artifact([self.srcdir], "ScheduledTasks")
        real_log = self.col.log

        def log(message, *a, **k):
            if str(message).startswith("[COLLECTOR] Processing directory"):
                raise _denied()
            return real_log(message, *a, **k)
        with mock.patch.object(self.col, "log", side_effect=log):
            result = self.col.collect_single_artifact(art, self.out, "C:")
        self.assert_clean(list(result.errors), "the processing error",
                          sources=(self.srcdir,))

    def test_an_error_in_the_loop_names_no_path(self):
        """About line 984: the walk over the paths itself failing."""
        class _Paths(list):
            def __iter__(self):
                raise _denied()
        art = self.artifact(_Paths([self.src]))
        result = self.col.collect_single_artifact(art, self.out, "C:")
        self.assert_clean(list(result.errors), "the collection-loop error")

    def test_a_critical_error_names_no_path(self):
        """About line 1007: the artifact failing before its loop."""
        art = self.artifact([self.src])
        with mock.patch.object(self.col, "expand_artifact_paths",
                               side_effect=FileNotFoundError(
                                   2, NOT_FOUND, COPY, 3)):
            result = self.col.collect_single_artifact(art, self.out, "C:")
        self.assert_clean(list(result.errors), "the critical error",
                          words=NOT_FOUND)


class ThePartitionInfo(StoredCase):

    def test_a_partition_error_names_no_path(self):
        """About line 1385."""
        class _Analyzer(object):
            def get_disks_with_partitions(self):
                raise _denied()
        fake = types.ModuleType("partition_analyzer")
        fake.PartitionAnalyzer = _Analyzer
        art = types.SimpleNamespace(
            name="PartitionInfo", preserve_tree=False,
            artifact_type=types.SimpleNamespace(value="PartitionInfo"),
            get_all_paths=lambda: [])
        with mock.patch.dict(sys.modules, {"partition_analyzer": fake}):
            result = self.col.collect_single_artifact(art, self.out, "C:")
        self.assert_clean(list(result.errors), "the partition error")


class TheOutputFolder(StoredCase):

    def test_an_invalid_output_folder_is_stored_without_its_path(self):
        """About line 542: the examiner's own output folder, named."""
        with mock.patch.object(self.col, "validate_output_directory",
                               return_value=False):
            ok, stats = self.col.collect_artifacts([], COPY, "C:")
        self.assertFalse(ok)
        self.assert_clean(list(stats.errors), "the output-folder error",
                          words="Invalid output directory")


# ----------------------------------------------------------------------------
# D152-FIX4: scrubbing a long line stays linear
# ----------------------------------------------------------------------------
# FIX3's _CLAUSE_END looked ahead from every " (" to the next ": " or line end
# for a separator: a long bare path with many " (" was read again from each
# of them. The reviewer measured "C:\\x" + " (a" * 3333 + "\\" at 0.48 s, a
# 32k path with " (" in every folder at 3.15 s, 100k characters at 48.7 s.

def _worst_cases(size):
    """The two shapes the reviewer found, each about `size` characters: one
    folder of " (a" ending in a separator, and " (" in every folder."""
    return {
        "one folder of ' (a'": "C:\\x" + " (a" * ((size - 5) // 3) + "\\",
        "' (' in every folder": "C:" + "\\d (1)" * ((size - 2) // 6),
    }


def _time_scrub(texts):
    import time
    took = {}
    for name, text in texts.items():
        started = time.perf_counter()
        sr.scrub_paths(text)
        took[name] = time.perf_counter() - started
    return took


# The outputs of FIX3's rule on these, kept exactly by a faster one.
BRACKET_OUTPUTS = (
    ("Access is denied: C:\\Users\\John (Contractor) Smith\\NTUSER.DAT",
     "Access is denied: <path>"),
    ("Could not open D:\\Cases\\Smith (Jones) v Doe\\out.db: Access is denied",
     "Could not open <path>: Access is denied"),
    ("C:\\Users\\bob\\NTUSER.DAT (WinError 5): Access is denied",
     "<path> (WinError 5): Access is denied"),
    ("C:\\Users\\bob\\NTUSER.DAT (WinError 5)", "<path> (WinError 5)"),
    ("C:\\a (1)\\b (2)\\c.txt: denied (WinError 5)",
     "<path>: denied (WinError 5)"),
    ("C:\\a\\b.txt (WinError 5) then C:/x/y.txt (WinError 3)",
     "<path> (WinError 3)"),
    ("C:\\a\\b.txt (WinError 5)\nD:\\c (d)\\e.txt (x)",
     "<path> (WinError 5)\n<path> (x)"),
    ("volume C: (NTFS) and C:\\Program Files (x86)\\a.exe (WinError 2)",
     "volume C: (NTFS) and <path> (WinError 2)"),
    ("C:\\x (a (a (a", "<path> (a (a (a"),
    ("C:\\x (a (a (a\\", "<path>"),
    ("\\\\server\\share\\a (b)/c (d): e (f)", "<path> (d): e (f)"),
    ("read \\Device\\HarddiskVolume3\\Smith (Jones)\\x.db (WinError 19)",
     "read <path> (WinError 19)"),
    ("'C:\\Users\\John (Contractor) Smith\\a.txt' (WinError 32)",
     "<path> (WinError 32)"),
)


class TheScrubCost(unittest.TestCase):

    maxDiff = None
    SMALL = 10000
    SMALL_BUDGET = 0.05
    LARGE = 100000
    LARGE_BUDGET = 0.5
    # The 100k case runs in a child process, killed after this long: at
    # 1a9031788 it takes about half a minute, and a regex cannot be stopped
    # from inside.
    LARGE_KILL = 20

    def test_fix4_the_bracket_outputs_are_unchanged(self):
        wrong = [(text, sr.scrub_paths(text), want)
                 for text, want in BRACKET_OUTPUTS
                 if sr.scrub_paths(text) != want]
        self.assertEqual([], wrong, "(text, got, wanted)")

    def test_fix4_10k_characters_take_under_50_ms(self):
        cases = _worst_cases(self.SMALL)
        self.assertTrue(all(len(t) >= self.SMALL - 6 for t in cases.values()))
        _time_scrub({"warm-up": "C:\\x (a\\"})
        took = _time_scrub(cases)
        slow = {k: round(v, 3) for k, v in took.items()
                if v >= self.SMALL_BUDGET}
        self.assertEqual({}, slow, "10,000 characters scrubbed too slowly: "
                         "the clause rule reads the line again from every "
                         "' ('")

    def test_fix4_100k_characters_take_under_half_a_second(self):
        import json
        import subprocess
        try:
            run = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--scrub-cost",
                 str(self.LARGE)],
                capture_output=True, timeout=self.LARGE_KILL, cwd=ROOT)
        except subprocess.TimeoutExpired:
            self.fail("scrubbing a 100,000-character line took more than "
                      "%d s (killed)" % self.LARGE_KILL)
        self.assertEqual(0, run.returncode, run.stderr[-2000:])
        took = json.loads(run.stdout.decode("utf-8").strip().splitlines()[-1])
        self.assertEqual(sorted(_worst_cases(10)), sorted(took))
        slow = {k: round(v, 3) for k, v in took.items()
                if v >= self.LARGE_BUDGET}
        self.assertEqual({}, slow, "100,000 characters: over half a second")


if __name__ == "__main__":
    if "--scrub-cost" in sys.argv:
        import json
        size = int(sys.argv[sys.argv.index("--scrub-cost") + 1])
        print(json.dumps(_time_scrub(_worst_cases(size))))
        sys.exit(0)
    unittest.main()
