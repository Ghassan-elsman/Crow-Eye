"""D152-FIX2 rev 2 (L-c): a read-only medium is one custody note per volume
per run, and the notes cost little however many files are refused.

On a write-blocked or read-only medium (a hardware write blocker, a volume
mounted read-only) the read helper's held open - GENERIC_READ |
FILE_WRITE_ATTRIBUTES, the handle SetFileTime can hold - is refused with
WinError 19 (ERROR_WRITE_PROTECT), and the plain read goes on. D152-FIX2 L5
then noted every file, every run: "Last-access time could not be held for
<file> ... reading it may have updated it." - wrong on such a medium (the
access time CANNOT change there) and one line per file on an evidence drive
of a million files.

THE RULE PINNED HERE (the lead's ruling)
  * On a write-protected medium (WinError 19 on the held open), the custody
    record holds ONE note for the volume in the run - it says the medium is
    read-only, so the access time cannot change, and it names the volume -
    and no note for each file. Each run notes it again (one per volume per
    run).
  * Any other refusal keeps L5's note for each file, once per file per run.
  * The notes' de-duplication is not quadratic: 5,000 refusals on a
    read-only medium take under a second, the reads included; on a writable
    one (4,000 files, 1,000 of them read twice) at most 3 s, room for a
    loaded PC; and the record's warn() keeps 20,000 notes, each given twice,
    in under a second.

The medium is simulated at the helper's own Win32 seam (`source_read._create`,
the CreateFileW call): the held open of a file in the test's "medium" folder
is refused with 19 (or, for the control, 5); every other open is real. The
files are empty, synthetic and in a temporary folder.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import source_read as sr  # noqa: E402

WINDOWS = os.name == "nt"
ERROR_WRITE_PROTECT = 19
ERROR_ACCESS_DENIED = 5
READ_ONLY = re.compile(r"(?i)read[- ]only|write[- ]protected|write[- ]blocked")
CANNOT_CHANGE = re.compile(r"(?i)(cannot|can ?not|could not|can't|does not|"
                           r"did not|will not|won't) (be )?change|unchanged|"
                           r"not changed")
PER_FILE = "access time could not be held"
# What separates a file's name from the words and folders around it in a note.
_WORDS = re.compile(r"[\\/\s'\"()]+")
MANY = 4000
AGAIN = 1000
BUDGET = 1.0
# The writable-medium reads: room for a loaded PC (Defender, low memory).
LOADED_BUDGET = 3.0


def _texts(data):
    """Every entry of the record's list sections, as text."""
    out = []
    for value in data.values():
        if isinstance(value, list):
            out.extend(json.dumps(item, default=str) for item in value)
    return out


@unittest.skipUnless(WINDOWS, "the held open is Win32")
class ReadOnlyMedia(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="d152fix2r2_ro_")
        cls.medium = os.path.join(cls.tmp, "medium")
        cls.few = []
        cls.many = []
        os.makedirs(os.path.join(cls.medium, "many"))
        for name in ("SYSTEM", "SOFTWARE", "NTUSER.DAT"):
            path = os.path.join(cls.medium, name)
            with open(path, "wb") as fh:
                fh.write(b"regf" + b"\x00" * 60)
            cls.few.append(path)
        for i in range(MANY):
            path = os.path.join(cls.medium, "many", "f%05d.bin" % i)
            open(path, "wb").close()
            cls.many.append(path)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        from utils import custody
        self.custody = custody
        self.case = tempfile.mkdtemp(prefix="d152fix2r2_case_")
        self.addCleanup(shutil.rmtree, self.case, True)

    def medium_refuses(self, code):
        """The held open of a file on the medium is refused with `code`;
        every other open is the real one."""
        real = sr._create
        root = os.path.normcase(self.medium)

        def create(name, access):
            if access & sr.FILE_WRITE_ATTRIBUTES and \
                    os.path.normcase(os.fsdecode(name)).startswith(root):
                return None, code
            return real(name, access)
        p = mock.patch.object(sr, "_create", create)
        p.start()
        self.addCleanup(p.stop)

    def run_reading(self, paths):
        """One custody run reading `paths` through the helper: (the record's
        data, seconds the reads took)."""
        rec = self.custody.begin(self.case, "d152fix2 rev 2 read-only medium")
        try:
            started = time.perf_counter()
            for path in paths:
                with sr.open_source(path) as reader:
                    reader.read(4)
            took = time.perf_counter() - started
        finally:
            self.custody.end("completed", rec=rec)
        return rec.data, took

    def read_only_notes(self, data):
        return [t for t in _texts(data) if READ_ONLY.search(t)]

    def per_file_notes(self, data, paths):
        names = set(os.path.basename(p) for p in paths)
        return [t for t in _texts(data) if PER_FILE in t.lower()
                and not READ_ONLY.search(t)
                and names.intersection(_WORDS.split(t))]

    # -- the note ---------------------------------------------------------------

    def test_a_write_protected_medium_is_one_note_per_run(self):
        self.medium_refuses(ERROR_WRITE_PROTECT)
        first, _ = self.run_reading(self.few)
        second, _ = self.run_reading(self.few[:1])
        for where, data in (("run 1", first), ("run 2", second)):
            notes = self.read_only_notes(data)
            self.assertEqual(1, len(notes), "%s: %d read-only notes for one "
                             "volume: %r" % (where, len(notes), notes))
            self.assertEqual([], self.per_file_notes(data, self.few),
                             "%s: a note for each file on a read-only medium"
                             % where)

    def test_the_note_says_the_time_cannot_change_and_names_the_volume(self):
        self.medium_refuses(ERROR_WRITE_PROTECT)
        data, _ = self.run_reading(self.few)
        notes = self.read_only_notes(data)
        self.assertEqual(1, len(notes), notes)
        note = notes[0]
        self.assertIn("access time", note.lower(), note)
        self.assertRegex(note, CANNOT_CHANGE, "the note does not say the "
                         "access time cannot change")
        self.assertNotIn("may have updated", note.lower(), "a read-only "
                         "medium's note says the time may have changed")
        drive = os.path.splitdrive(self.medium)[0]
        self.assertIn(drive.lower(), note.lower(), "the note does not name "
                      "the volume (%s)" % drive)

    def test_control_another_refusal_is_noted_for_each_file(self):
        self.medium_refuses(ERROR_ACCESS_DENIED)
        data, _ = self.run_reading(self.few)
        self.assertEqual([], self.read_only_notes(data),
                         "an access-denied refusal was called read-only")
        self.assertEqual(len(self.few),
                         len(self.per_file_notes(data, self.few)),
                         "L5: a refused hold is noted for each file")

    # -- the cost ---------------------------------------------------------------

    def refusals(self):
        return self.many + self.many[:AGAIN]

    def test_5000_refusals_on_a_read_only_medium_take_under_a_second(self):
        self.medium_refuses(ERROR_WRITE_PROTECT)
        paths = self.refusals()
        self.assertEqual(5000, len(paths))
        data, took = self.run_reading(paths)
        self.assertEqual(1, len(self.read_only_notes(data)))
        self.assertLess(took, BUDGET, "5,000 refusals on a read-only medium "
                        "took %.2f s" % took)

    def test_5000_refusals_on_a_writable_medium_take_a_few_seconds_at_most(self):
        """The reads dominate here (0.7-0.9 s at 14d30a637, over a second on
        a loaded PC), so this only catches a gross regression; the quadratic
        de-duplication is pinned by the record's own warn() below."""
        self.medium_refuses(ERROR_ACCESS_DENIED)
        paths = self.refusals()
        data, took = self.run_reading(paths)
        self.assertEqual(MANY, len(self.per_file_notes(data, self.many)),
                         "each refused file is noted once in the run")
        self.assertLess(took, LOADED_BUDGET, "5,000 refusals took %.2f s"
                        % took)

    def test_the_record_dedupes_its_notes_in_linear_time(self):
        """At 5,000 the reads cost more than the de-duplication, so a
        quadratic check (every note compared with every earlier one) still
        fits the second. The record's own warn(), 20,000 distinct notes and
        each again, shows it: a few hundredths of a second when looked up,
        about five seconds (measured at 14d30a637) when compared one by
        one."""
        rec = self.custody.begin(self.case, "d152fix2 rev 2 note cost")
        try:
            notes = ["Last-access time could not be held for %s (SetFileTime "
                     "refused): reading it may have updated it."
                     % os.path.join(self.medium, "many", "g%06d.bin" % i)
                     for i in range(20000)]
            started = time.perf_counter()
            for note in notes + notes:
                rec.warn(note)
            took = time.perf_counter() - started
            given = set(notes)
            kept = sum(1 for w in rec.data["warnings"] if w in given)
        finally:
            self.custody.end("completed", rec=rec)
        self.assertEqual(20000, kept, "a note was lost or kept twice")
        self.assertLess(took, BUDGET, "20,000 notes, each given twice, took "
                        "%.2f s in the record's de-duplication" % took)


if __name__ == "__main__":
    unittest.main()
