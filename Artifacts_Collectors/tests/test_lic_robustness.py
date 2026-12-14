"""Round LIC part 3 (0.2.47): a damaged image fails in words that name
it, and never crashes or hangs the parse - with C readers (libyal) inside the
process, where a crash would take Sentinel's image child down with it.

Each damaged image is read in its own child process, in the blocked run (no
AGPL module importable), through the calls Sentinel and the desktop make:
ImageParser.list_partitions, app_acquisition's ImageSource (open, list the
root, copy the SYSTEM hive) and ImageCollectionCoordinator.collect_from_image,
plus image_preflight and image_integrity.

  truncated            the GPT disk cut 256 KiB into its NTFS partition: the
                       boot sector is there, the MFT is not
  truncated-half       the synthetic disk cut to 4 MiB of 8
  bad-e01-segment      disk.E05 of nine: header and first section overwritten
  missing-e01-segment  disk.E05 of nine: gone
  corrupt-ntfs-boot    the NTFS boot sector says NTFS but has 0 bytes per
                       sector, 0 sectors per cluster and no MFT cluster

For every case:
  * the child finishes (no crash, no hang) and list_partitions returns a list;
  * every exception the chain raises names the image's file;
  * nothing is collected as "success" that differs from what the intact image
    gives for the same source (no short or zero-filled copy passed off as
    evidence);
  * a file system that cannot be opened is said so: ImageSource raises in
    words naming the image, and the collector returns a no_filesystem issue
    for the partition (or raises in words naming the image);
  * a damaged E01 is said so before the parse: preflight reports it
    (image_incomplete, missing_segments or image_corrupted) and the integrity
    check lists a problem; what is still readable is either read correctly or
    refused in words naming the image.

A control in each case: the intact twin, in the blocked run of the parity
tests, reads the SYSTEM hive byte for byte. That is what fails today (the
blocked chain opens nothing), so these tests fail now for the right reason.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_robustness.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()
TRUE = fx.expected(GOLDEN, current_chain=False)["images"]
SYSTEM = "/Windows/System32/config/SYSTEM"
FS_GONE = ("truncated", "corrupt-ntfs-boot")
E01 = ("bad-e01-segment", "missing-e01-segment")


def _intact_sha256(key):
    return {a["source"]: a["sha256"] for a in (TRUE[key].get("collection") or {}).get("artifacts", [])}


def check_case(test, case, blocked=True):
    if not blocked:
        fx.skip_unless_old_engine()
    _root, _images, cases = fx.session()
    key, paths, number = cases[case]
    name = os.path.basename(paths[0])
    if blocked:
        images = fx.run(True, ["images"]).get("images") or {}
        twin = ((images.get(key) or {}).get("volumes") or {}).get(str(number)) or {}
        got_sha = ((twin.get("entries") or {}).get(SYSTEM) or {}).get("content", {}).get("sha1")
        want_sha = TRUE[key]["volumes"][str(number)]["entries"][SYSTEM]["content"]["sha1"]
        test.assertEqual(want_sha, got_sha, "control: the intact %s does not read its SYSTEM hive "
                         "in the blocked run" % key)
    got = fx.run(blocked, ["robust:" + case], timeout=600)
    test.assertFalse(got.get("timed_out"), "%s: the chain hung on %s" % (case, name))
    test.assertFalse(got.get("crashed"), "%s: the interpreter died on %s:\n%s" % (
        case, name, fx.say(got.get("output_tail", "").splitlines()[-15:])))
    test.assertFalse(got.get("errors"), "%s: %s" % (case, got.get("errors")))
    rec = got["robust"][case]
    test.assertIsInstance(rec["list_partitions"], list,
                          "%s: list_partitions raised %s" % (case, rec["list_partitions"]))

    # every exception names the image
    for where in ("image_source", "collect"):
        err = (rec.get(where) or {}).get("error")
        if err:
            test.assertIn(name.lower(), (err.get("text") or "").lower(),
                          "%s: %s failed in words that do not name %s: %s: %s"
                          % (case, where, name, err.get("type"), err.get("text")))
    # nothing wrong passed off as collected
    intact = _intact_sha256(key)
    for source, status, sha in (rec.get("collect") or {}).get("collected") or []:
        if status == "success":
            test.assertEqual(intact.get(source), sha, "%s: %s collected with content that is not "
                             "the image's" % (case, source))
    src = rec.get("image_source") or {}
    if src.get("opened") and (src.get("copy") or {}).get("ok"):
        want = TRUE[key]["volumes"][str(number)]["entries"][SYSTEM]["content"]["sha1"]
        test.assertEqual(want, src["copy"]["sha1"], "%s: SYSTEM copied with the wrong bytes" % case)

    if case in FS_GONE:
        test.assertIn("error", src, "%s: ImageSource opened a partition with no file system" % case)
        coll = rec.get("collect") or {}
        if "error" not in coll:
            codes = [i.get("code") for i in coll.get("issues") or []]
            test.assertIn("no_filesystem", codes, "%s: the collector did not say the partition "
                          "could not be opened: %s" % (case, coll))
            test.assertFalse([c for c in coll.get("collected") or [] if c[1] == "success"],
                             "%s: collected from a partition that did not open" % case)
        listed = [p for p in rec["list_partitions"] if p["offset"] == TRUE[key]["partitions"][number - 1]["offset"]]
        test.assertTrue(listed, "%s: the partition is no longer listed" % case)
        test.assertNotEqual(True, listed[0].get("has_windows"), case)
    if case in E01:
        codes = (rec.get("preflight") or {}).get("issues") or []
        test.assertTrue(set(codes) & {"image_incomplete", "missing_segments", "image_corrupted"},
                        "%s: preflight did not say the E01 is damaged: %s" % (case, codes))
        test.assertTrue((rec.get("integrity") or {}).get("problems"),
                        "%s: the integrity check found nothing wrong" % case)
        test.assertTrue(src.get("opened") or "error" in src, case)
    return rec


class DamagedImagesBlocked(unittest.TestCase):
    """The shipped condition."""

    def test_truncated_into_the_ntfs_partition(self):
        check_case(self, "truncated")

    def test_truncated_in_the_middle(self):
        check_case(self, "truncated-half")

    def test_a_bad_e01_segment(self):
        check_case(self, "bad-e01-segment")

    def test_a_missing_e01_segment(self):
        check_case(self, "missing-e01-segment")

    def test_a_corrupt_ntfs_boot_sector(self):
        check_case(self, "corrupt-ntfs-boot")


class DamagedImagesOpenRun(unittest.TestCase):
    """The same expectations hold for the e19fbfe chain (from its snapshot):
    they ask nothing the old stack could not do."""

    def test_all_cases(self):
        for case in ("truncated", "truncated-half", "bad-e01-segment", "missing-e01-segment",
                     "corrupt-ntfs-boot"):
            with self.subTest(case=case):
                check_case(self, case, blocked=False)


if __name__ == "__main__":
    unittest.main()
