"""Round IMGFIX revision 1 (0.2.47): the review's findings on item 4,
the Prefetch file recovered past its valid data length (F1, F2, F5, F6, F7).

  F1  the name / hash / executable check holds for every copy: a name-conflict
      copy (NOTEPAD.EXE-D8414F97_1.pf) is checked as its file's name, so its own
      bytes are recovered and another file's bytes are not; a name that is not
      NAME-HASH.pf at all is not recovered (a note says so); bytes whose header
      names another executable are not recovered even with the right hash.
  F2  a run outside the volume (before the partition, past the volume's last
      cluster) is never read; a partition's stream never reads before its
      offset.
  F5  an old case (no kept bytes, no Prefetch row; the zeros copy already
      there) extracted again gets its flagged row back.
  F6  a second extraction of the same image, the row already stored, says it
      already existed - not that it stored it.
  F7  two images whose copies share a name both keep their recovered bytes and
      both rows are stored, flagged.

Images: imgfix_rev1_fixture.py (synthetic, built per run) and vdl.raw
(imgfix_fixture.py). Run from Crow-Eye/:
    python -m pytest Artifacts_Collectors/tests/test_imgfix_rev1_prefetch.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402
import imgfix_rev1_fixture as rf  # noqa: E402

NOTEPAD_STEM, CALC_STEM = "NOTEPAD.EXE-D8414F97", "CALC.EXE-77EF9DB4"
NEEDLES = (NOTEPAD_STEM, CALC_STEM, rf.RENAMED)
NOTEPAD_ANY = r"^NOTEPAD\.EXE-D8414F97(_\d+)?\.pf$"
CALC_ANY = r"^CALC\.EXE-77EF9DB4(_\d+)?\.pf$"


def _key(r):
    return (r.get("executable_name"), r.get("hash"), r.get("run_count"), r.get("last_executed"))


def _about(got, name):
    """Every custody and parse-status string naming exactly this copy name."""
    pool = []
    for needle in NEEDLES:
        pool += list((got.get("custody") or {}).get(needle, []))
    for _art, o in (got.get("parse_status") or {}).items():
        if isinstance(o, dict):
            pool += [o.get("message") or ""] + list(o.get("details") or [])
    return [s for s in pool if name.lower() in s.lower()]


def _claims_stored(strings):
    return [s for s in strings if rf.STORED_CLAIM in " ".join(s.lower().split())]


def _chain(name, image_key, partitions, rev=True):
    _root, images, rev1 = rf.session()
    image = rev1[image_key] if rev else images[image_key]
    return rf.chain_into(image, rf.new_case(name), partitions, NEEDLES, "Prefetch")


class _Run(unittest.TestCase):
    got = None

    def setUp(self):
        fx.finished(self, self.got)

    def rows_say(self):
        return fx.say([json.dumps({k: r.get(k) for k in ("filename", "executable_name", "hash", "run_count",
                                                         "last_executed", fx.PF_RECOVERED_COLUMN)})
                       for r in rf.rows(self.got)])


# --------------------------------------------------------------------------- F1
class F1ConflictCopyIsChecked(_Run):
    """dup.raw: both partitions hold NOTEPAD.EXE-D8414F97.pf; partition 2's is
    zeros past a valid data length of 0, its own bytes (run count 7) in its
    cluster. Its copy is the name-conflict copy ..._1.pf: still its file's
    name, so the bytes are checked against it and recovered."""

    @classmethod
    def setUpClass(cls):
        cls.got = _chain("dup", "dup", "1,2")

    def test_partition_2s_copy_is_the_conflict_copy(self):
        """A control: partition 2's NOTEPAD is the zeros copy, named ..._1.pf."""
        self.assertEqual(["NOTEPAD.EXE-D8414F97_1.pf"], rf.zero_copies(self.got, NOTEPAD_ANY))

    def test_the_conflict_copy_is_recovered_and_flagged(self):
        rows = rf.flagged(self.got)
        self.assertEqual(["NOTEPAD.EXE-D8414F97_1.pf"], [r["filename"] for r in rows], self.rows_say())
        self.assertEqual(("NOTEPAD.EXE", "D8414F97") + rf.NOTEPAD_RC7, _key(rows[0]))

    def test_partition_1s_notepad_keeps_its_own_row(self):
        rows = rf.rows_named(self.got, rf.NOTEPAD)
        self.assertEqual(1, len(rows), self.rows_say())
        self.assertEqual(0, rows[0].get(fx.PF_RECOVERED_COLUMN))
        self.assertEqual(("NOTEPAD.EXE", "D8414F97") + rf.NOTEPAD_RC2, _key(rows[0]))


class F1AnotherFilesBytesAreNotRecovered(_Run):
    """calc.raw: partition 2's CALC.EXE-77EF9DB4.pf is zeros past a valid data
    length of 0, and its cluster holds NOTEPAD's Prefetch bytes (hash D8414F97).
    Its copy is CALC.EXE-77EF9DB4_1.pf - the hash in its name is CALC's, so
    NOTEPAD's bytes are not this file: no row, and a note."""

    @classmethod
    def setUpClass(cls):
        cls.got = _chain("calc", "calc", "1,2")

    def test_partition_2s_calc_is_the_conflict_copy(self):
        """A control."""
        self.assertEqual(["CALC.EXE-77EF9DB4_1.pf"], rf.zero_copies(self.got, CALC_ANY))

    def test_no_row_for_it(self):
        self.assertEqual([], rf.rows_named(self.got, "CALC.EXE-77EF9DB4_1.pf"), self.rows_say())
        self.assertEqual([], [r["filename"] for r in rf.flagged(self.got)], self.rows_say())

    def test_a_note_says_it_was_not_recovered(self):
        about = _about(self.got, "CALC.EXE-77EF9DB4_1.pf")
        self.assertTrue([s for s in about if fx.VDL_PHRASE in s.lower()],
                        "no custody / parse-status line names CALC.EXE-77EF9DB4_1.pf with %r: %s"
                        % (fx.VDL_PHRASE, fx.say(about)))
        self.assertEqual([], _claims_stored(about))


class F1ANameThatIsNotNameHashIsNotRecovered(_Run):
    """renamed.raw: NOTEPAD renamed in place to NOTEPAD.EXE_D8414F97.pf (not
    NAME-HASH.pf), valid data length 0, its own bytes in its cluster. The name
    gives nothing to check the bytes against: not recovered, a note says so."""

    @classmethod
    def setUpClass(cls):
        cls.got = _chain("renamed", "renamed", "1")

    def test_the_renamed_file_is_collected_as_zeros(self):
        """A control: the rename took, the copy is the volume's zeros."""
        self.assertEqual([rf.RENAMED], rf.zero_copies(self.got, re.escape(rf.RENAMED) + "$"))

    def test_no_row_for_it(self):
        self.assertEqual([], rf.rows_named(self.got, rf.RENAMED), self.rows_say())
        self.assertEqual([], [r["filename"] for r in rf.flagged(self.got)], self.rows_say())

    def test_a_note_says_it_was_not_recovered(self):
        about = _about(self.got, rf.RENAMED)
        self.assertTrue([s for s in about if fx.VDL_PHRASE in s.lower()],
                        "no custody / parse-status line names %s with %r: %s"
                        % (rf.RENAMED, fx.VDL_PHRASE, fx.say(about)))
        self.assertEqual([], _claims_stored(about))


class F1AnotherExecutableIsNotRecovered(_Run):
    """evil.raw: CALC.EXE-77EF9DB4.pf is zeros past a valid data length of 0,
    and its cluster holds a Prefetch file of EVIL.EXE carrying CALC's hash
    77EF9DB4. The header's executable is not the file name's: not recovered."""

    @classmethod
    def setUpClass(cls):
        cls.got = _chain("evil", "evil", "1")

    def test_calc_is_collected_as_zeros(self):
        """A control."""
        self.assertEqual([rf.CALC], rf.zero_copies(self.got, CALC_ANY))

    def test_no_row_for_it(self):
        self.assertEqual([], rf.rows_named(self.got, rf.CALC), self.rows_say())
        self.assertEqual([], [r for r in rf.rows(self.got) if str(r.get("executable_name")).upper() == "EVIL.EXE"],
                         self.rows_say())
        self.assertEqual([], [r["filename"] for r in rf.flagged(self.got)], self.rows_say())
        self.assertEqual([], _claims_stored(_about(self.got, rf.CALC)))


# --------------------------------------------------------------------------- F2
class _OutsideTheVolume(object):
    """The checks of the two F2 images (a mixin: no tests of its own)."""
    image_key = None

    @classmethod
    def setUpClass(cls):
        cls.got = _chain(cls.image_key, cls.image_key, "1")

    def test_notepad_is_collected_as_zeros(self):
        """A control: the copy is the volume's view (600 zeros)."""
        self.assertEqual([rf.NOTEPAD], rf.zero_copies(self.got, NOTEPAD_ANY))

    def test_the_bytes_outside_the_volume_are_never_used(self):
        self.assertEqual([], rf.rows_named(self.got, rf.NOTEPAD), self.rows_say())
        self.assertEqual([], [r["filename"] for r in rf.flagged(self.got)], self.rows_say())
        self.assertEqual([], _claims_stored(_about(self.got, rf.NOTEPAD)))
        planted = rf.session()[2]["facts"]["sha256"]["rc7"]
        self.assertEqual([], rf.sha256_files(self.got["_case"]).get(planted, []),
                         "the bytes planted outside the volume are in the case")


class F2RunBeforeThePartition(_OutsideTheVolume, _Run):
    """gap.raw: NOTEPAD's run points at LCN -15 (the gap after the MBR, before
    the partition), where NOTEPAD's own bytes are planted."""
    image_key = "gap"


class F2RunPastTheVolume(_OutsideTheVolume, _Run):
    """end.raw: the partition's table entry is 1 MiB longer than its NTFS
    volume; NOTEPAD's run points 16 clusters past the volume's last cluster,
    where NOTEPAD's own bytes are planted."""
    image_key = "end"


_SLICE_PROBE = r"""
import json, os, sys
engine, path = sys.argv[1], sys.argv[2]
sys.path.insert(0, engine)
from Artifacts_Collectors.Forensics_Image_parsing.disk_streams import FileStream, SliceStream
disk = FileStream(path)
part = SliceStream(disk, 4096, 8192, "partition 1")
out = {}
for name, (off, n) in {"before": (-4096, 4096), "straddle": (-100, 200), "inside": (0, 16)}.items():
    try:
        data = part.read_at(off, n)
        out[name] = {"data": data.hex()}
    except Exception as exc:
        out[name] = {"raised": type(exc).__name__}
disk.close()
print(json.dumps(out))
"""


class F2SliceStreamStaysInsideItsPartition(unittest.TestCase):
    """disk_streams.SliceStream (a partition of a disk stream) never hands back
    a byte before its partition's offset: a read at a negative offset raises,
    or gives nothing of the disk before the partition."""

    def test_never_reads_before_its_offset(self):
        root = fx.session()[0]
        path = os.path.join(root, "slice-probe.raw")
        with open(path, "wb") as fh:
            fh.write(b"A" * 4096 + b"B" * 8192 + b"C" * 4096)
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", _SLICE_PROBE, fx.CROW_EYE, path],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        text = proc.stdout.decode("utf-8", "replace")
        out = json.loads(text.strip().splitlines()[-1])
        self.assertEqual(b"B" * 16, bytes.fromhex(out["inside"]["data"]), "a control: %s" % text)
        for name in ("before", "straddle"):
            got = out[name]
            if "raised" in got:
                continue
            data = bytes.fromhex(got["data"])
            self.assertNotIn(b"A", data, "%s: SliceStream.read_at gave the disk's bytes before the "
                                         "partition: %r" % (name, data[:32]))


# --------------------------------------------------------------------------- F5
class F5AnOldCaseExtractedAgainGetsItsRow(_Run):
    """vdl.raw into a case; then the case made old - its Prefetch database and
    the recovered bytes (Target_Artifacts/recovered_beyond_valid_length/ and any
    file holding them) removed, as a case parsed before the fix has neither;
    the zeros copy stays. The same image extracted into it again: the zeros
    copy is a duplicate of the one there, and the flagged row comes back."""

    @classmethod
    def setUpClass(cls):
        _root, images, _rev = rf.session()
        cls.facts = images["facts"]["vdl"]
        case = rf.new_case("old")
        cls.first = rf.chain_into(images["vdl"], case, "1", NEEDLES, "Prefetch")
        ta = os.path.join(case, "Target_Artifacts")
        shutil.rmtree(os.path.join(ta, "recovered_beyond_valid_length"), ignore_errors=True)
        for name in ("prefetch_data.db", "prefetch_data.db-wal", "prefetch_data.db-shm",
                     "failed_prefetch_files.txt"):
            try:
                os.remove(os.path.join(ta, name))
            except OSError:
                pass
        for rel in rf.sha256_files(case).get(cls.facts["notepad_sha256"], []):
            if not rel.startswith("live_acquisition/"):
                os.remove(os.path.join(case, *rel.split("/")))
        cls.left = rf.sha256_files(case).get(cls.facts["notepad_sha256"], [])
        cls.got = rf.chain_into(images["vdl"], case, "1", NEEDLES, "Prefetch")

    def test_the_case_was_made_old(self):
        """Controls: the first run stored the flagged row; nothing of it is left."""
        fx.finished(self, self.first)
        self.assertEqual([rf.NOTEPAD], [r["filename"] for r in rf.flagged(self.first)])
        self.assertEqual([], self.left)

    def test_the_flagged_row_comes_back(self):
        rows = rf.flagged(self.got)
        self.assertEqual([rf.NOTEPAD], [r["filename"] for r in rows], self.rows_say())
        self.assertEqual(("NOTEPAD.EXE", "D8414F97") + rf.NOTEPAD_RC7, _key(rows[0]))

    def test_the_zeros_copy_is_not_copied_again(self):
        names = sorted(p.rsplit("/", 1)[-1] for p in rf.files_under(self.got["_case"])
                       if re.match(NOTEPAD_ANY, p.rsplit("/", 1)[-1], re.I))
        self.assertEqual([rf.NOTEPAD], names)


# --------------------------------------------------------------------------- F6
class F6ARowAlreadyStoredIsNotStoredAgain(_Run):
    """vdl.raw extracted twice into one case: the second run finds NOTEPAD's
    flagged row already stored. It says so - it does not say it stored it."""

    @classmethod
    def setUpClass(cls):
        _root, images, _rev = rf.session()
        case = rf.new_case("again")
        cls.first = rf.chain_into(images["vdl"], case, "1", NEEDLES, "Prefetch")
        cls.got = rf.chain_into(images["vdl"], case, "1", NEEDLES, "Prefetch")

    def test_one_flagged_row(self):
        fx.finished(self, self.first)
        self.assertEqual([rf.NOTEPAD], [r["filename"] for r in rf.flagged(self.first)], "a control")
        rows = rf.rows_named(self.got, rf.NOTEPAD)
        self.assertEqual(1, len(rows), self.rows_say())
        self.assertEqual(1, rows[0].get(fx.PF_RECOVERED_COLUMN))

    def test_the_second_run_says_it_already_existed(self):
        said = rf.new_custody_strings(self.first, self.got, NOTEPAD_STEM)
        said += [s for s in fx.parse_status_strings(self.got, "prefetch") if rf.NOTEPAD.lower() in s.lower()]
        self.assertEqual([], _claims_stored(said),
                         "the second run says it stored the row it found already there")
        self.assertTrue([s for s in said if "already" in s.lower()],
                        "nothing of the second run says NOTEPAD's row already existed: %s" % fx.say(said))


# --------------------------------------------------------------------------- F7
class F7TwoImagesSharingACopyName(_Run):
    """vdl.raw, then vdl2.raw, into one case: both NOTEPAD.EXE-D8414F97.pf are
    zeros past a valid data length of 0; vdl.raw's own bytes say run count 7,
    vdl2.raw's run count 9. Each is recovered: two flagged rows, each with its
    custody line, and neither's recovered bytes replace the other's."""

    @classmethod
    def setUpClass(cls):
        _root, images, rev = rf.session()
        cls.sha = rev["facts"]["sha256"]
        case = rf.new_case("two")
        cls.first = rf.chain_into(images["vdl"], case, "1", NEEDLES, "Prefetch")
        cls.got = rf.chain_into(rev["vdl2"], case, "1", NEEDLES, "Prefetch")

    def test_both_rows_are_stored_flagged(self):
        fx.finished(self, self.first)
        rows = [r for r in rf.flagged(self.got) if r.get("hash") == "D8414F97"]
        self.assertEqual([rf.NOTEPAD_RC7, rf.NOTEPAD_RC9],
                         sorted((r["run_count"], r["last_executed"]) for r in rows), self.rows_say())
        names = [r["filename"] for r in rows]
        self.assertEqual(len(names), len(set(names)))
        for n in names:
            self.assertRegex(n, NOTEPAD_ANY)

    def test_each_has_its_custody_line(self):
        said = list((self.got.get("custody") or {}).get(NOTEPAD_STEM, []))
        for which in ("rc7", "rc9"):
            self.assertTrue([s for s in said if self.sha[which] in s.lower() and fx.VDL_PHRASE in s.lower()],
                            "no custody line with %r and the SHA-256 of the %s bytes: %s"
                            % (fx.VDL_PHRASE, which, fx.say(said)))

    def test_neither_kept_copy_replaces_the_other(self):
        held = rf.sha256_files(self.got["_case"])
        kept = sorted(w for w in ("rc7", "rc9") if self.sha[w] in held)
        self.assertIn(kept, ([], ["rc7", "rc9"]),
                      "the case keeps the recovered bytes of one image only: %r" % {
                          w: held.get(self.sha[w]) for w in ("rc7", "rc9")})


if __name__ == "__main__":
    unittest.main()
