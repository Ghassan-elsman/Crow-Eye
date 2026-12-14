"""Round IMGFIX item 4: a file past its valid data length is recovered, and flagged.

A file's bytes past its NTFS valid data length (the initialized size) are
zeros: Windows never wrote them, and the image readers give zeros there - the
NTFS-correct answer, kept. On the real image CMD.EXE-4A81B364.pf has a size of
3082 and a valid data length of 0, so the copy is 3082 zeros and the Prefetch
parse fails ('Invalid signature: 00000000'); the 0.2.46 engine read the stale
clusters there and parsed a run count of 6.

Pinned, for Prefetch only (the contract says why no other family):
  * the collected copy stays what the volume says (zeros past the valid data
    length): the evidence copy is never changed;
  * when a Prefetch file whose valid data length is short of its size fails to
    parse, its clusters past the valid data length are read and parsed, and
    the row is stored with recovered_beyond_valid_length = 1 (every other row
    of the run 0);
  * never silently: a custody-record line names the file, "valid data length",
    its size, its valid data length and the SHA-256 of the bytes recovered;
    the Prefetch parse-status outcome names the file and "valid data length";
  * never for a registry hive (stale clusters there are other files' data),
    nor for an event log or the SRUM database: their copies keep the zeros.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_imgfix_valid_length.py
"""
import hashlib
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402

NOTEPAD = "NOTEPAD.EXE-D8414F97.pf"
CALC = "CALC.EXE-77EF9DB4.pf"
SYNTH_NEEDLES = (NOTEPAD, CALC, "SOFTWARE")


def _rows(got):
    pf = got.get("prefetch") or {}
    cols = pf.get("columns") or []
    return [dict(zip(cols, r)) for r in (pf.get("rows") or [])]


def _row(got, filename):
    hits = [r for r in _rows(got) if str(r.get("filename", "")).lower() == filename.lower()]
    return hits


def _note(strings, name, size, vdl, sha):
    """The strings that say all of it: name, the phrase, size, valid length, SHA-256."""
    out = []
    for s in strings:
        low = s.lower()
        if not (name.lower() in low and fx.VDL_PHRASE in low and sha.lower() in low):
            continue
        rest = low.replace(sha.lower(), " ").replace(name.lower(), " ")
        if re.search(r"(?<![0-9a-f])%d(?![0-9])" % size, rest) and \
                re.search(r"(?<![0-9a-f])%d(?![0-9])" % vdl, re.sub(r"(?<![0-9])%d(?![0-9])" % size, " ", rest)):
            out.append(s)
    return out


def _copy_bytes(test, got, path, kind=None):
    hits = [c for c in fx.collected(got, path, kind) if c[3] == "success" and c[2]]
    test.assertEqual(1, len(hits), "one collected copy of %s: %r" % (path, hits))
    with open(fx.case_file(got["_case"], hits[0][2]), "rb") as fh:
        return hits[0], fh.read()


class SyntheticValidLength(unittest.TestCase):
    """vdl.raw (win-mbr.raw, partition 1 rewritten): NOTEPAD's 600 bytes sit in
    a cluster past a valid data length of 0; CALC's valid data length is its
    size; SOFTWARE's is 4096 of 8192, its real bytes still in the stale clusters."""

    @classmethod
    def setUpClass(cls):
        _root, images = fx.session()
        cls.facts = images["facts"]["vdl"]
        cls.got = fx.chain(images["vdl"], "1", SYNTH_NEEDLES)

    def setUp(self):
        fx.finished(self, self.got)

    def test_the_copy_stays_what_the_volume_says(self):
        rec, data = _copy_bytes(self, self.got, "/Windows/Prefetch/" + NOTEPAD, "Prefetch")
        self.assertEqual(b"\0" * self.facts["notepad_size"], data, "the evidence copy was changed")
        self.assertEqual(fx.sha256_bytes(data), rec[5], "the collection record's SHA-256 is the copy's")

    def test_the_failed_prefetch_file_is_recovered_and_flagged(self):
        rows = _row(self.got, NOTEPAD)
        self.assertEqual(1, len(rows), "no row (or more than one) for %s: %r" % (NOTEPAD, _rows(self.got)))
        r = rows[0]
        self.assertIn(fx.PF_RECOVERED_COLUMN, r, "prefetch_data has no %s column" % fx.PF_RECOVERED_COLUMN)
        self.assertEqual(1, r[fx.PF_RECOVERED_COLUMN])
        self.assertEqual(("NOTEPAD.EXE", "D8414F97", 7, "2026-03-01 12:00:00"),
                         (r["executable_name"], r["hash"], r["run_count"], r["last_executed"]))

    def test_a_file_that_parses_is_not_flagged(self):
        rows = _rows(self.got)
        self.assertEqual(2, len(rows), rows)
        calc = _row(self.got, CALC)
        self.assertEqual(1, len(calc))
        self.assertEqual(0, calc[0].get(fx.PF_RECOVERED_COLUMN))
        self.assertEqual((3, "2026-03-02 08:30:00"), (calc[0]["run_count"], calc[0]["last_executed"]))
        self.assertEqual([], [s for s in fx.strings_naming(self.got, CALC) if fx.VDL_PHRASE in s.lower()])

    def test_never_silently(self):
        custody = list((self.got.get("custody") or {}).get(NOTEPAD, []))
        self.assertTrue(_note(custody, NOTEPAD, self.facts["notepad_size"], 0, self.facts["notepad_sha256"]),
                        "no custody line naming the file, %r, its size, its valid data length and the "
                        "SHA-256 of the recovered bytes: %s" % (fx.VDL_PHRASE, fx.say(custody)))
        status = fx.parse_status_strings(self.got, "prefetch")
        self.assertTrue([s for s in status if NOTEPAD.lower() in s.lower() and fx.VDL_PHRASE in s.lower()],
                        "the Prefetch parse status does not name it: %s" % fx.say(status))

    def test_never_for_a_registry_hive(self):
        _rec, data = _copy_bytes(self, self.got, "/Windows/System32/config/SOFTWARE", "Registry")
        self.assertEqual(self.facts["software_size"], len(data))
        self.assertEqual(b"\0" * (len(data) - 4096), data[4096:], "SOFTWARE's copy is not zero past "
                                                                   "its valid data length")
        stale = []
        for top, _dirs, names in os.walk(self.got["_case"]):
            for n in names:
                with open(os.path.join(top, n), "rb") as fh:
                    if hashlib.sha256(fh.read()).hexdigest() == self.facts["software_sha256"]:
                        stale.append(os.path.relpath(os.path.join(top, n), self.got["_case"]))
        self.assertEqual([], stale, "the hive's stale clusters were read into the case")
        claims = [s for s in fx.strings_naming(self.got, "SOFTWARE")
                  if "recovered" in s.lower() and "not recovered" not in s.lower()]
        self.assertEqual([], claims)


class RealImageValidLength(unittest.TestCase):
    """The real image, partitions 1 and 2 (the run the other IMGFIX real-image
    tests share): CMD.EXE-4A81B364.pf, size 3082, valid data length 0."""

    @classmethod
    def setUpClass(cls):
        image = fx.real_image_or_skip()
        cls.got = fx.chain(image, "1,2", fx.REAL_NEEDLES)

    def setUp(self):
        fx.finished(self, self.got)

    def test_the_copy_stays_zeros(self):
        rec, data = _copy_bytes(self, self.got, "/Windows/Prefetch/" + fx.REAL_CMD_PF, "Prefetch")
        self.assertEqual(b"\0" * fx.REAL_CMD_PF_SIZE, data)
        self.assertEqual(fx.sha256_bytes(data), rec[5])

    def test_cmd_is_recovered_as_the_old_engine_read_it_and_flagged(self):
        rows = _row(self.got, fx.REAL_CMD_PF)
        self.assertEqual(1, len(rows), "no row for %s" % fx.REAL_CMD_PF)
        r = rows[0]
        self.assertEqual(1, r.get(fx.PF_RECOVERED_COLUMN), "not flagged: %r" % r)
        want = {k: v for k, v in fx.REAL_CMD_ROW.items() if k != "run_times"}
        self.assertEqual(want, {k: r.get(k) for k in want})
        self.assertEqual(json.loads(fx.REAL_CMD_ROW["run_times"]), json.loads(r["run_times"]))

    def test_every_other_row_is_not_flagged(self):
        rows = _rows(self.got)
        self.assertEqual(fx.REAL_PREFETCH_FILES, len(rows))
        flagged = sorted(r["filename"] for r in rows if r.get(fx.PF_RECOVERED_COLUMN) != 0)
        self.assertEqual([fx.REAL_CMD_PF], flagged)

    def test_never_silently(self):
        custody = list((self.got.get("custody") or {}).get(fx.REAL_CMD_PF, []))
        self.assertTrue(_note(custody, fx.REAL_CMD_PF, fx.REAL_CMD_PF_SIZE, 0, fx.REAL_CMD_RECOVERED_SHA256),
                        "no custody line naming the file, %r, 3082, 0 and the SHA-256 of the "
                        "recovered bytes: %s" % (fx.VDL_PHRASE, fx.say(custody)))
        status = fx.parse_status_strings(self.got, "prefetch")
        self.assertTrue([s for s in status if fx.REAL_CMD_PF.lower() in s.lower()
                         and fx.VDL_PHRASE in s.lower()], fx.say(status))

    def test_hives_event_logs_and_srum_keep_their_zeros(self):
        kinds = {"/Windows/System32/config/SAM": "Registry",
                 "/Windows/System32/winevt/Logs/Security.evtx": "EVTX",
                 "/Windows/System32/sru/SRUDB.dat": "SRUM"}
        problems = []
        for path, vdl in sorted(fx.REAL_SHORT_VDL.items()):
            _rec, data = _copy_bytes(self, self.got, path, kinds[path])
            if data[vdl:] != b"\0" * (len(data) - vdl):
                problems.append("%s: not zero past its valid data length %d" % (path, vdl))
            name = path.rsplit("/", 1)[1]
            for s in fx.strings_naming(self.got, name):
                if fx.VDL_PHRASE in s.lower() and "recovered" in s.lower() and "not recovered" not in s.lower():
                    problems.append("%s: said recovered: %s" % (path, s))
        self.assertEqual([], problems, fx.say(problems))


if __name__ == "__main__":
    unittest.main()
