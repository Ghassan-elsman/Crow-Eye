"""Round LIC part 3 (0.2.47): partition tables without dissect.volume.

MBR is read by Crow-Eye's own parser (libvsmbr has no Linux wheel for the
server image) and GPT by pyvsgpt. What both must give, through
ImageParser.list_partitions (the call Sentinel's image child, the desktop's
image window and app_acquisition make), checked in the blocked run (no AGPL
module importable):

  a primary table       the synthetic disk (one entry, active) and the
                        Windows MBR disk's primary NTFS (active)
  an extended chain     the Windows MBR disk: primary NTFS, then an extended
                        partition holding logical FAT16, NTFS and ext4 - the
                        container is not listed, the logicals are, numbered on
                        from the primaries (1, 2, 3, 4) as today
  a protective MBR      the Windows GPT disk: sector 0 is the 0xEE protective
                        entry, and the partitions listed are the GPT's three
                        (ESP FAT32, NTFS, Linux ext4), never the 0xEE entry
  FAT and ext beside    found, listed with their file system (FAT, EXT) and
  NTFS                  read: every entry, its content and modified time
  a corrupt table       an EBR chain that loops back on itself, and an entry
                        that starts past the end of the disk: refused, in a
                        log record that names the image and says partition;
                        the good partitions still listed; never a crash or a
                        hang, never a partition outside the disk

Offsets, sizes and the active flag are Windows' own (Get-Partition while the
disk was attached, lic_images/windows-images.json): the current chain gives
GPT partitions one sector short and never reports the active flag, so those
fields are the golden's "corrections" and the open run is held to its own
values there.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_partitions.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()
TRUE = fx.expected(GOLDEN, current_chain=False)["images"]


def _blocked_images():
    got = fx.run(True, ["images"])
    if got.get("crashed") or got.get("timed_out") or "images" not in got:
        raise AssertionError("the blocked run did not finish: " + fx.say(
            got.get("output_tail", "").splitlines()[-20:]))
    return got["images"]


def _part_diffs(keys):
    images = _blocked_images()
    diffs = []
    for key in keys:
        diffs += fx.compare_partitions(key, TRUE[key], images.get(key) or {})
    return diffs


def _volume_diffs(key, numbers):
    images = _blocked_images()
    obs = images.get(key) or {}
    diffs = []
    for n in numbers:
        exp = TRUE[key]["volumes"][str(n)]
        fs = next(p["file_system"] for p in TRUE[key]["partitions"] if p["number"] == n)
        diffs += fx.compare_volume("%s p%s" % (key, n), exp,
                                   (obs.get("volumes") or {}).get(str(n)) or {}, fs,
                                   fx.ignored_entries(GOLDEN, key, n))
    return diffs


class TheTablesAreReadWithoutDissect(unittest.TestCase):

    def test_a_primary_mbr_table(self):
        diffs = _part_diffs(["synth-raw", "synth-vhdx", "synth-e01"])
        self.assertEqual([], diffs, fx.say(diffs))
        self.assertTrue(TRUE["synth-raw"]["partitions"][0]["bootable"])

    def test_an_extended_partition_and_its_logical_chain(self):
        diffs = _part_diffs(["win-mbr-raw", "win-mbr-vhd"])
        self.assertEqual([], diffs, fx.say(diffs))
        self.assertEqual([1, 2, 3, 4], [p["number"] for p in TRUE["win-mbr-raw"]["partitions"]])
        self.assertEqual(["NTFS", "FAT", "NTFS", "EXT"],
                         [p["file_system"] for p in TRUE["win-mbr-raw"]["partitions"]])

    def test_a_protective_mbr_is_handed_to_the_gpt(self):
        root, images, _cases = fx.session()
        with open(images["win-gpt-raw"][0], "rb") as fh:
            mbr = fh.read(512)
        self.assertEqual(0xEE, mbr[446 + 4], "the fixture's sector 0 is a protective MBR")
        diffs = _part_diffs(["win-gpt-raw", "win-gpt-vhd", "win-dyn-vhdx"])
        self.assertEqual([], diffs, fx.say(diffs))
        got = _blocked_images()["win-gpt-raw"].get("partitions") or []
        self.assertNotIn(512, [p["offset"] for p in got], "the 0xEE entry listed as a partition")
        manifest = fx.manifest()["win-gpt.vhd"]["partitions"]
        self.assertEqual([(r["offset"], r["size"]) for r in manifest],
                         [(p["offset"], p["size"]) for p in got])

    def test_fat_and_ext_partitions_beside_ntfs_are_listed_and_read(self):
        diffs = _volume_diffs("win-gpt-raw", [1, 3]) + _volume_diffs("win-mbr-raw", [2, 4]) \
            + _volume_diffs("win-mbr-vhd", [2, 4])
        self.assertEqual([], diffs, fx.say(diffs))


class ACorruptTableIsRefusedInWords(unittest.TestCase):
    """New behaviour (the current chain fails these too: an EBR loop makes it
    drop the whole table and offer the disk as one unverified partition; an
    entry past the end is listed, under a number already taken)."""

    def _case(self, case):
        _root, _images, cases = fx.session()
        key, paths, _n = cases[case]
        got = fx.run(True, ["robust:" + case], timeout=600)
        self.assertFalse(got.get("timed_out"), "%s: the chain hung" % case)
        self.assertFalse(got.get("crashed"), "%s: the interpreter died: %s" % (
            case, fx.say(got.get("output_tail", "").splitlines()[-15:])))
        self.assertFalse(got.get("errors"), got.get("errors"))
        rec = got["robust"][case]
        parts = rec["list_partitions"]
        self.assertIsInstance(parts, list, "%s: list_partitions raised %s" % (case, parts))
        size = os.path.getsize(paths[0])
        outside = [p for p in parts if p["offset"] + p["size"] > size or p["offset"] >= size]
        self.assertEqual([], outside, "%s: partitions outside the disk" % case)
        offsets = [p["offset"] for p in parts]
        self.assertEqual(len(offsets), len(set(offsets)), "%s: a partition listed twice" % case)
        numbers = [p["number"] for p in parts]
        self.assertEqual(len(numbers), len(set(numbers)), "%s: a number given twice" % case)
        good = [(p["number"], p["offset"], p["size"], p["file_system"], p["has_windows"])
                for p in TRUE[key]["partitions"]]
        self.assertEqual(good, [(p["number"], p["offset"], p["size"], p["file_system"],
                                 p["has_windows"]) for p in parts],
                         "%s: the table's good partitions are not all listed" % case)
        name = os.path.basename(paths[0]).lower()
        said = [m for level, _logger, m in got.get("log") or []
                if level in ("WARNING", "ERROR", "CRITICAL")
                and name in m.lower() and "partition" in m.lower()]
        self.assertTrue(said, "%s: nothing said the partition table of %s was refused; "
                        "the log was:\n%s" % (case, name, fx.say(
                            "%s %s" % (lv, m) for lv, _lg, m in got.get("log") or [])))

    def test_an_ebr_chain_that_loops(self):
        self._case("mbr-loop")

    def test_an_entry_past_the_end_of_the_disk(self):
        self._case("mbr-beyond-end")


if __name__ == "__main__":
    unittest.main()
