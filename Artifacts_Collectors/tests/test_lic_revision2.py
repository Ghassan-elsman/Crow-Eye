"""Round LIC part 3, revision 2 (0.2.47): the decisions on the
review of lic-engine 3400834, each pinned through Crow-Eye's own chain in the
blocked run (no AGPL module importable). LIC-ENGINE-TEST-CONTRACT.md,
"Revision 2", says what each ruling is and why.

  H1  a corrupt E01 chunk is an error naming the image and the chunk, never
      data: an uncompressed chunk with one byte flipped (its Adler-32 no
      longer matches) and a zlib-compressed chunk with one byte flipped; no
      file in it is collected as success; check_image and preflight say so;
      the intact compressed twin reads byte for byte (the control)
  M1  partition_info.json and the partition list carry the GPT entry's TYPE
      GUID (not its unique GUID), its type name, and for a nameless entry the
      type name as its description - checked against the raw entries
  M2  a read that fails part-way leaves no partial file, in every copying
      path (read_file_streaming, ImageSource.copy_file, the collector's tree
      copy, read_directory_recursive), and the failure is reported
  M3  an incomplete image is in the structured result: PartitionInfo.incomplete
      (a reason) on a partition that cannot be read whole, and the collector's
      session_issues carry the image's problem (image_incomplete,
      missing_segments, image_corrupted)
  L1  partition numbers as the old chain gave them: GPT entry index + 1, MBR
      slot number - a GPT with an empty first entry, an MBR with an empty first
      slot
  L4  FAT 8.3 short names are found, case-blind, as dissect.fat found them
  L6  a damaged primary GPT is named as what failed; a primary used without a
      backup is CRC-checked and refused when it does not check
  EXE the desktop build lists exclude every AGPL module (crow_eye.spec and
      build_exe.py, excludes=), and name none of them anywhere else

The open-run proofs here run the e19fbfe engine (lic_fixture.old_engine):
they show which expectations the old chain met (L1, L4, the H1 control).

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_revision2.py
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()
TRUE = fx.expected(GOLDEN, current_chain=False)["images"]
SYSTEM = "/Windows/System32/config/SYSTEM"
WARN = ("WARNING", "ERROR", "CRITICAL")
INCOMPLETE_CODES = {"image_incomplete", "missing_segments"}
GPT_TYPE_NAMES = {"c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI system partition",
                  "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Basic data partition",
                  "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux filesystem"}


def _robust(test, case, blocked=True):
    if not blocked:
        fx.skip_unless_old_engine()
    got = fx.run(blocked, ["robust:" + case], timeout=600)
    test.assertFalse(got.get("timed_out"), "%s: the chain hung" % case)
    test.assertFalse(got.get("crashed"), "%s: the interpreter died:\n%s" % (
        case, fx.say(got.get("output_tail", "").splitlines()[-15:])))
    test.assertFalse(got.get("errors"), "%s: %s" % (case, got.get("errors")))
    return got["robust"][case], got


def _said(got, *words, name=None):
    """WARNING+ log lines holding every word (case-blind), and the image's name."""
    out = []
    for level, _logger, msg in got.get("log") or []:
        low = msg.lower()
        if level in WARN and all(w.lower() in low for w in words) \
                and (name is None or name.lower() in low):
            out.append(msg)
    return out


def _log(got):
    return fx.say("%s %s" % (lv, m) for lv, _lg, m in got.get("log") or [])


def _intact(key):
    return {a["source"]: a["sha256"] for a in (TRUE[key].get("collection") or {}).get("artifacts", [])}


def _chunk():
    _root, images, _cases = fx.session()
    at = fx.hive_offset(images["synth-raw"][0])
    return at // fx.EWF_CHUNK


# --------------------------------------------------------------------------
# H1
# --------------------------------------------------------------------------

class H1ACorruptChunkIsAnErrorNeverData(unittest.TestCase):

    def test_the_compressed_twin_reads_byte_for_byte(self):
        """Control: the hive chunk stored compressed, nothing damaged."""
        rec, _got = _robust(self, "e01z-intact")
        want = TRUE["synth-raw"]["volumes"]["1"]["entries"][SYSTEM]["content"]["sha1"]
        self.assertEqual(want, ((rec.get("image_source") or {}).get("copy") or {}).get("sha1"))
        intact = _intact("synth-e01")
        got = {s: (st, h) for s, st, h in (rec.get("collect") or {}).get("collected") or []}
        for source, sha in intact.items():
            self.assertEqual(("success", sha), got.get(source), source)
        self.assertEqual([], (rec.get("integrity") or {}).get("problems"))

    def test_the_old_chain_reads_the_compressed_twin_too(self):
        """Open run: the twin is an E01 the old chain reads as the same disk."""
        rec, _got = _robust(self, "e01z-intact", blocked=False)
        want = TRUE["synth-raw"]["volumes"]["1"]["entries"][SYSTEM]["content"]["sha1"]
        self.assertEqual(want, ((rec.get("image_source") or {}).get("copy") or {}).get("sha1"))

    def _bad(self, case):
        rec, got = _robust(self, case)
        chunk = _chunk()
        names = ("disk.e01", "disk.e03")
        marks = (str(chunk), str(chunk * fx.EWF_CHUNK), hex(chunk * fx.EWF_CHUNK))
        src = rec.get("image_source") or {}
        copy = src.get("copy") or {}
        err = (copy.get("error") or (src.get("error") or {}).get("text") or "").lower()
        self.assertFalse(copy.get("ok"), "%s: SYSTEM copied from a corrupt chunk (sha1 %s)"
                         % (case, copy.get("sha1")))
        self.assertIn("chunk", err, "%s: the error does not say a chunk is corrupt: %r" % (case, err))
        self.assertTrue(any(m in err for m in marks),
                        "%s: the error does not name chunk %d (byte %d): %r"
                        % (case, chunk, chunk * fx.EWF_CHUNK, err))
        self.assertTrue(any(n in err for n in names), "%s: the error does not name the image: %r"
                        % (case, err))
        coll = rec.get("collect") or {}
        intact = _intact("synth-e01")
        states = {}
        for source, status, sha in coll.get("collected") or []:
            states.setdefault(source, []).append(status)
            if status in ("success", "skipped_duplicate"):
                self.assertEqual(intact.get(source), sha, "%s: %s collected as %s with bytes that "
                                 "are not the image's" % (case, source, status))
        self.assertTrue(states.get("image:" + SYSTEM), "%s: SYSTEM was not tried" % case)
        self.assertNotIn("success", states["image:" + SYSTEM], case)
        self.assertNotIn("skipped_duplicate", states["image:" + SYSTEM], case)
        self.assertIn("chunk", (coll.get("errors") or {}).get("image:" + SYSTEM, "").lower(), case)
        integ = rec.get("integrity") or {}
        self.assertNotEqual(True, integ.get("complete"), "%s: check_image calls it complete" % case)
        self.assertTrue([p for p in integ.get("problems") or [] if "corrupt" in str(p).lower()],
                        "%s: check_image reports no corrupt chunk: %s" % (case, integ.get("problems")))
        self.assertIn("image_corrupted", (rec.get("preflight") or {}).get("issues") or [],
                      "%s: preflight does not say the image is corrupted" % case)
        self.assertIn("image_corrupted", [i.get("code") for i in coll.get("issues") or []],
                      "%s: the collector's session issues do not carry it" % case)

    def test_a_flipped_byte_in_an_uncompressed_chunk(self):
        self._bad("e01-bad-chunk")

    def test_a_flipped_byte_in_a_compressed_chunk(self):
        self._bad("e01z-bad-chunk")


# --------------------------------------------------------------------------
# M1
# --------------------------------------------------------------------------

class M1TheGptTypeIsTheEntrysType(unittest.TestCase):

    def _images(self):
        got = fx.run(True, ["images"])
        if "images" not in got:
            raise AssertionError("the blocked run did not finish: " + fx.say(
                got.get("output_tail", "").splitlines()[-15:]))
        return got["images"]

    def test_gpt_types_names_and_descriptions_against_the_raw_entries(self):
        _root, images, _cases = fx.session()
        raw = fx.gpt_raw_entries(images["win-gpt-raw"][0])
        self.assertEqual(3, len(raw))
        obs = self._images()
        diffs = []
        for key in ("win-gpt-raw", "win-gpt-vhd"):
            table = {q.get("number"): q for q in (obs[key].get("collection") or {}).get("partition_table") or []}
            parts = {p["number"]: p for p in obs[key].get("partitions") or []}
            for e in raw:
                n = e["index"] + 1
                tname = GPT_TYPE_NAMES[e["type"]]
                want_desc = e["name"] or tname
                q = table.get(n) or {}
                if str(q.get("type", "")).lower() != e["type"]:
                    diffs.append("%s partition_info %d type %s, the entry's type %s" % (key, n, q.get("type"), e["type"]))
                if q.get("filesystem") != tname:
                    diffs.append("%s partition_info %d filesystem %r, want %r" % (key, n, q.get("filesystem"), tname))
                if q.get("description") != want_desc:
                    diffs.append("%s partition_info %d description %r, want %r" % (key, n, q.get("description"), want_desc))
                if (parts.get(n) or {}).get("description") != want_desc:
                    diffs.append("%s partition %d description %r, want %r" % (key, n, (parts.get(n) or {}).get("description"), want_desc))
        self.assertEqual([], diffs, fx.say(diffs))

    def test_mbr_types_against_the_raw_table(self):
        _root, images, _cases = fx.session()
        obs = self._images()
        for key in ("win-mbr-raw", "synth-raw"):
            want = fx.mbr_raw_types(images[key][0])
            got = [int(str(q.get("type")), 16) for q in
                   (obs[key].get("collection") or {}).get("partition_table") or []]
            self.assertEqual(want, got, key)


# --------------------------------------------------------------------------
# M2
# --------------------------------------------------------------------------

class M2NoPartialFileIsLeft(unittest.TestCase):

    def _case(self, case):
        got = fx.run(True, ["partial:" + case], timeout=600)
        self.assertFalse(got.get("crashed") or got.get("timed_out"), case)
        self.assertFalse(got.get("errors"), got.get("errors"))
        rec = got["partial"][case]
        file_path, folder = fx.PARTIAL[case]
        rel = "/" + file_path[len(folder.rstrip("/")):].lstrip("/")
        self.assertTrue(rec.get("opened"), case)
        r = rec["read_file_streaming"]
        self.assertTrue(r.get("raised"), "%s: read_file_streaming(%s) did not fail" % (case, file_path))
        self.assertIsNone(r.get("left"), "%s: read_file_streaming left %s bytes" % (case, r.get("left")))
        c = rec["copy_file"]
        self.assertFalse(c.get("ok"), "%s: ImageSource.copy_file reported success" % case)
        self.assertTrue(c.get("error"), "%s: ImageSource.copy_file said nothing" % case)
        self.assertIsNone(c.get("left"), "%s: ImageSource.copy_file left %s bytes" % (case, c.get("left")))
        for path in ("copy_tree", "read_directory_recursive"):
            rows = rec[path].get("left") or []
            partial = [r for r in rows if r[2] is not None and r[1] != r[2]]
            self.assertEqual([], partial, "%s: %s left partial files [path, bytes, size]" % (case, path))
            self.assertNotIn(rel, [r[0] for r in rows], "%s: %s kept %s" % (case, path, rel))
        self.assertGreaterEqual(rec["copy_tree"].get("failed", 0), 1,
                                "%s: the tree copy reported no failure" % case)
        base = os.path.basename(file_path).lower()
        said = _said(got, base)
        self.assertTrue(said, "%s: nothing at WARNING said %s failed:\n%s" % (case, base, _log(got)))

    def test_a_read_past_a_truncated_images_end(self):
        self._case("truncated-half")

    def test_a_read_over_a_corrupt_uncompressed_chunk(self):
        self._case("e01-bad-chunk")

    def test_a_read_over_a_corrupt_compressed_chunk(self):
        self._case("e01z-bad-chunk")


# --------------------------------------------------------------------------
# M3
# --------------------------------------------------------------------------

class M3AnIncompleteImageIsInTheResult(unittest.TestCase):

    def _case(self, case, numbers, codes=INCOMPLETE_CODES):
        rec, got = _robust(self, case)
        parts = {p["number"]: p for p in rec["list_partitions"]} \
            if isinstance(rec["list_partitions"], list) else {}
        for n, flagged in numbers.items():
            self.assertIn(n, parts, "%s: partition %d not listed" % (case, n))
            inc = parts[n].get("incomplete")
            if flagged:
                self.assertTrue(isinstance(inc, str) and inc.strip(),
                                "%s: partition %d carries no incomplete reason (%r)" % (case, n, inc))
            else:
                self.assertFalse(inc, "%s: partition %d is whole but flagged %r" % (case, n, inc))
        issues = [i.get("code") for i in (rec.get("collect") or {}).get("issues") or []]
        self.assertTrue(set(issues) & set(codes), "%s: the collector's session_issues %s carry "
                        "none of %s" % (case, issues, sorted(codes)))
        return rec

    def test_a_partition_running_past_a_truncated_images_end(self):
        self._case("truncated-half", {1: True}, {"image_incomplete"})
        self._case("truncated", {1: False, 2: True}, {"image_incomplete"})

    def test_an_e01_with_a_missing_middle_segment(self):
        rec = self._case("missing-e01-segment", {1: True})
        self.assertTrue((rec.get("integrity") or {}).get("problems"))

    def test_an_e01_with_only_its_last_segment_missing(self):
        rec = self._case("missing-last-e01-segment", {1: True})
        self.assertTrue((rec.get("integrity") or {}).get("problems"))
        self.assertTrue(set((rec.get("preflight") or {}).get("issues") or []) & INCOMPLETE_CODES)

    def test_split_raw_with_a_gap_in_its_pieces(self):
        self._case("split-gap", {1: True}, {"missing_segments"})

    def test_a_whole_image_is_not_flagged(self):
        got = fx.run(True, ["images"])
        flagged = ["%s partition %s: %s" % (k, p["number"], p.get("incomplete"))
                   for k, obs in (got.get("images") or {}).items()
                   for p in obs.get("partitions") or [] if p.get("incomplete")]
        self.assertTrue(got.get("images"), "the blocked run did not finish")
        self.assertEqual([], flagged)


# --------------------------------------------------------------------------
# L1
# --------------------------------------------------------------------------

class L1PartitionNumbersAsTheOldChainGaveThem(unittest.TestCase):
    """Sentinel jobs store the chosen partition numbers across versions."""

    WANT = {"gpt-empty-entry": [(2, 42008576), (3, 75563008)],
            "mbr-empty-slot": [(2, 1048576)]}

    def _case(self, case, blocked):
        rec, _got = _robust(self, case, blocked)
        got = [(p["number"], p["offset"]) for p in rec["list_partitions"]]
        self.assertEqual(self.WANT[case], got, case)
        src = rec.get("image_source") or {}
        self.assertTrue(src.get("opened"), "%s: ImageSource(partition %d) did not open: %s"
                        % (case, self.WANT[case][0][0], src.get("error")))

    def test_a_gpt_with_an_empty_first_entry(self):
        self._case("gpt-empty-entry", True)

    def test_an_mbr_with_an_empty_first_slot(self):
        self._case("mbr-empty-slot", True)

    def test_the_old_chain_numbered_them_so(self):
        for case in self.WANT:
            with self.subTest(case=case):
                self._case(case, False)


# --------------------------------------------------------------------------
# L4
# --------------------------------------------------------------------------

class L4FatShortNames(unittest.TestCase):

    def _check(self, blocked):
        if not blocked:
            fx.skip_unless_old_engine()
        got = fx.run(blocked, ["short_names"])
        self.assertFalse(got.get("errors"), got.get("errors"))
        bad = []
        for name, rec in sorted((got.get("short_names") or {}).items()):
            long_ = rec.get("long_content") or {}
            if not rec.get("exists") or (rec.get("content") or {}).get("sha1") != long_.get("sha1") \
                    or not long_.get("sha1") or rec.get("size") != long_.get("bytes"):
                bad.append("%s: exists %s, %s" % (name, rec.get("exists"), rec.get("content")))
        self.assertTrue(got.get("short_names"), "no lookups were made")
        self.assertEqual([], bad, fx.say(bad))

    def test_short_names_are_found(self):
        self._check(True)

    def test_the_old_chain_found_them(self):
        self._check(False)


# --------------------------------------------------------------------------
# L6
# --------------------------------------------------------------------------

class L6TheGptSaysWhatFailed(unittest.TestCase):

    def test_a_damaged_primary_with_a_good_backup(self):
        rec, got = _robust(self, "gpt-bad-primary")
        want = [(p["number"], p["offset"], p["size"], p["file_system"])
                for p in TRUE["win-gpt-raw"]["partitions"]]
        self.assertEqual(want, [(p["number"], p["offset"], p["size"], p["file_system"])
                                for p in rec["list_partitions"]])
        self.assertTrue(_said(got, "primary", name="win-gpt.raw"),
                        "nothing said the primary GPT of win-gpt.raw failed:\n" + _log(got))

    def test_a_damaged_primary_and_no_backup_is_refused(self):
        rec, got = _robust(self, "gpt-bad-primary-no-backup")
        offsets = {p["offset"] for p in TRUE["win-gpt-raw"]["partitions"]}
        used = [p for p in rec["list_partitions"] if p.get("verified") and p["offset"] in offsets]
        self.assertEqual([], used, "partitions listed from a primary GPT whose CRC does not check")
        self.assertTrue(_said(got, "primary", "crc", name="win-gpt.raw"),
                        "nothing said the primary GPT's CRC does not check:\n" + _log(got))


# --------------------------------------------------------------------------
# The EXE build lists
# --------------------------------------------------------------------------

AGPL_RE = re.compile(r"""['"]((?:dissect\.(?:target|ntfs|volume|evidence|hypervisor|fat|extfs|regf|"""
                     r"""eventlog)|flow\.record)(?:\.[\w.]+)?)['"]""")


def _excludes_block(text):
    """(start, end) of the excludes=[...] list (the first one)."""
    m = re.search(r"excludes\s*=\s*\[", text)
    if not m:
        return None
    depth, i = 1, m.end()
    while depth and i < len(text):
        depth += {"[": 1, "]": -1}.get(text[i], 0)
        i += 1
    return m.start(), i


class TheExeBuildExcludesAgpl(unittest.TestCase):

    def test_crow_eye_spec_and_build_exe_exclude_every_agpl_module(self):
        repo = os.path.dirname(fx.CROW_EYE)
        if not any(os.path.exists(os.path.join(repo, n)) for n in ("crow_eye.spec", "build_exe.py")):
            self.skipTest("neither crow_eye.spec nor build_exe.py is beside Crow-Eye: "
                          "a public clone has no EXE build")
        problems = []
        for name in ("crow_eye.spec", "build_exe.py"):
            path = os.path.join(repo, name)
            if not os.path.exists(path):
                problems.append("%s is missing" % name)
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            block = _excludes_block(text)
            if block is None:
                problems.append("%s has no excludes= list" % name)
                continue
            inside = set(m.group(1) for m in AGPL_RE.finditer(text[block[0]:block[1]]))
            for mod in fx.AGPL_MODULES:
                if mod not in inside:
                    problems.append("%s: %s is not in excludes=" % (name, mod))
            outside = text[:block[0]] + text[block[1]:]
            for line in outside.splitlines():
                code = line.split("#", 1)[0]
                for m in AGPL_RE.finditer(code):
                    problems.append("%s names %s outside excludes=: %s" % (name, m.group(1), line.strip()))
        self.assertEqual([], problems, fx.say(problems))


if __name__ == "__main__":
    unittest.main()
