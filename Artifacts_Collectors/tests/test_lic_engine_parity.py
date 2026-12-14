"""Round LIC part 3 (0.2.47): the image chain without AGPL gives back
what the dissect-based chain gave, by content, field by field.

The contract is LIC-ENGINE-TEST-CONTRACT.md beside this file. In short: every
image of the round (raw, split raw, VHD, VHDX, VMDK, E01 written by qemu and
ewfacquire; GPT and MBR disks written by Windows itself, with FAT, NTFS and
ext4 partitions) is read through Crow-Eye's own chain - ImageParser, the
access strategies, FileSystemAccessor, ImageCollectionCoordinator,
ParserInvoker, image_integrity, image_preflight - and what it says is compared
with lic_images/lic_golden.json, keyed on the path in the volume, the
partition number and the artifact's source path:

  partitions     number, offset, size, file system, boot kind, Windows on it,
                 verified, the active flag, the GPT name
  the media      the disk's bytes through the container (sha1): every format
                 of one disk is one disk
  every entry    folder or file, link target, size, MFT entry (inode) number,
                 created / modified / changed / accessed to the microsecond,
                 the first 16 bytes and the sha1 of its content, and each
                 named stream's size and sha1
  the collector  each artifact collected (type, status, source, size, sha256),
                 the partition_info.json it writes, what the parsers made of
                 it, and the Prefetch rows (executable, run count, last run)
  integrity      E01 stored hashes, declared and covered bytes, completeness,
                 the recomputed MD5 / SHA-1; preflight's verdict

Two runs, each in a child process:

  open      the chain the golden was captured from - the e19fbfe engine,
            with dissect, run from a private copy of its read-only snapshot
            (lic_fixture.old_engine), never from this tree. It must match the
            golden with that chain's known defects put back ("corrections" in
            the golden): this is what proves the golden right. It does not
            depend on this tree, so it holds before and after the change, and
            it skips, saying why, where the snapshot is not.
  blocked   the shipped condition: an import finder refuses every AGPL module
            (dissect.target, ntfs, volume, evidence, hypervisor, fat, extfs,
            regf, eventlog, flow.record). It must match the golden's TRUE
            values. Fails today: nothing opens.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_engine_parity.py
"""
import hashlib
import json
import os
import sys
import tarfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()


def _images(blocked):
    if not blocked:
        fx.skip_unless_old_engine()
    got = fx.run(blocked, ["images"])
    if got.get("crashed") or got.get("timed_out"):
        raise AssertionError("the %s run did not finish: %s" % (
            "blocked" if blocked else "open", fx.say(got.get("output_tail", "").splitlines()[-20:])))
    if got.get("errors"):
        raise AssertionError("the %s run raised: %s" % (
            "blocked" if blocked else "open", fx.say(json.dumps(got["errors"]).splitlines())))
    return got["images"]


class TheFixtureIsTheOneBuilt(unittest.TestCase):
    """Harness controls: they pass by design, on any chain."""

    def test_windows_images_are_the_ones_windows_wrote(self):
        manifest = fx.manifest()
        with open(os.path.join(fx.IMAGES, fx.WINDOWS), "rb") as raw, \
                tarfile.open(fileobj=raw, mode="r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                h = hashlib.sha1()
                with tar.extractfile(member) as fh:
                    for block in iter(lambda: fh.read(1 << 20), b""):
                        h.update(block)
                self.assertEqual(manifest[os.path.basename(member.name)]["sha1"], h.hexdigest(),
                                 member.name)

    def test_golden_holds_every_image_and_was_checked(self):
        self.assertEqual(sorted(fx.IMAGE_KEYS), sorted(GOLDEN["images"]))
        for key, obs in GOLDEN["images"].items():
            self.assertTrue(obs.get("opened"), key)
            self.assertTrue(obs.get("partitions"), key)
            for n, vol in obs["volumes"].items():
                self.assertTrue(vol.get("opened"), "%s partition %s" % (key, n))
                self.assertGreaterEqual(len(vol["entries"]), 3, "%s partition %s" % (key, n))
        # every container of the synthetic disk gives the disk's bytes
        raw = GOLDEN["images"]["synth-raw"]["media"]["sha1"]
        for key in ("synth-split", "synth-vhdx", "synth-vmdk", "synth-e01"):
            self.assertEqual(raw, GOLDEN["images"][key]["media"]["sha1"], key)
        self.assertEqual(GOLDEN["images"]["win-gpt-raw"]["media"]["sha1"],
                         GOLDEN["images"]["win-gpt-vhd"]["media"]["sha1"])

    def test_the_shapes_the_round_needs_are_in_the_golden(self):
        ents = GOLDEN["images"]["win-gpt-raw"]["volumes"]["2"]["entries"]
        docs = "/Users/tester/Documents/"
        self.assertEqual({"hidden", "Zone.Identifier"}, set(ents[docs + "notes.txt"]["streams"]))
        self.assertEqual(65536, ents[docs + "big.bin"]["streams"]["payload"]["bytes"])
        self.assertEqual(26, ents["/Users/tester/Desktop"]["streams"]["folderstream"]["bytes"])
        self.assertEqual(ents[docs + "notes.txt"]["ino"], ents[docs + "notes-hardlink.txt"]["ino"])
        self.assertEqual("Documents", ents["/Users/tester/DocsLink"]["link"])
        self.assertEqual(2097152, ents[docs + "sparse.dat"]["size"])
        self.assertIn("$J", ents["/$Extend/$UsnJrnl"]["streams"])
        for key in ("win-gpt-raw", "win-mbr-raw"):
            kinds = [p["file_system"] for p in GOLDEN["images"][key]["partitions"]]
            self.assertIn("FAT", kinds, key)
            self.assertIn("EXT", kinds, key)
            self.assertIn("NTFS", kinds, key)
        e01 = GOLDEN["images"]["synth-e01"]["integrity"]
        self.assertTrue(e01["stored_hashes"].get("md5"))
        self.assertEqual(9, len(e01["segments"]))


class OpenRunProvesTheGolden(unittest.TestCase):
    """The e19fbfe chain (dissect), with its known defects put back, matches
    the golden field by field: what makes the golden trustworthy. Runs the
    engine snapshot, not this tree; skips where the snapshot is not."""


class BlockedRunMatchesTheGolden(unittest.TestCase):
    """The shipped condition: no AGPL module can be imported. Every image
    gives back the golden's true values."""

    def test_no_agpl_module_was_even_asked_for(self):
        got = fx.run(True, ["images"])
        self.assertEqual([], got.get("agpl_attempts"), fx.say(
            "%s asked by %s" % (name, where) for name, where in got.get("agpl_attempts") or []))
        self.assertEqual([], got.get("agpl_loaded"))


def _make(key, blocked):
    def test(self):
        images = _images(blocked)
        exp = fx.expected(GOLDEN, current_chain=not blocked)["images"][key]
        diffs = fx.compare_image(key, exp, images.get(key) or {}, GOLDEN)
        self.assertEqual([], diffs, "%s differs from the golden:\n%s" % (key, fx.say(diffs)))
    test.__name__ = "test_%s" % key.replace("-", "_")
    test.__doc__ = "%s: partitions, media, every entry, collection, integrity." % key
    return test


for _key in fx.IMAGE_KEYS:
    setattr(OpenRunProvesTheGolden, "test_%s" % _key.replace("-", "_"), _make(_key, False))
    setattr(BlockedRunMatchesTheGolden, "test_%s" % _key.replace("-", "_"), _make(_key, True))


if __name__ == "__main__":
    unittest.main()
