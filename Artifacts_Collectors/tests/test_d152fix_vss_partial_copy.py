"""D152-FIX: a shadow-copy read that fails leaves no partial file behind.

`VSSAccessStrategy.access_file` (crow_claw/core/vss_access_strategy.py, the
copy and its `except` branches, about lines 1046-1172) opens the destination
'wb', copies in 1 MB chunks, falls back to `shutil.copy` when that raises,
and on any failure returns `success=False` with the destination as far as it
got. The collectors list what is under their destination folders, and the
browser tree records every file there as collected, so a truncated copy
became "collected" evidence. Sentinel's agent (sourceread.copy_source, agent
0.1.52) removes what its own copy wrote and nothing else.

THE RULE PINNED HERE
  * A copy that fails after it began writing leaves no file at the
    destination (a fresh destination), and no stray partial file (a
    temporary sibling, if the fix writes through one) in the folder.
  * A destination that existed before the call (an earlier run's copy) is
    never left half-written: after a failure it is either exactly as it was,
    or gone because this call's own write had already replaced it. It is
    never a mix.
  * A failure before anything was written (the file is not in the shadow
    copy) leaves an existing destination exactly as it was.
  * Nothing else in the destination folder is touched.
  * The failure is still reported as one (`success` False).

The failures are real, not mocked reads: a byte-range lock held on the
shadow file by another handle makes the second 1 MB read fail with
ERROR_LOCK_VIOLATION, whoever reads it and however. A full disk is the one
simulated failure: writes under the destination folder raise ENOSPC after
the first block. The "shadow copy" is a temporary folder standing in for the
device path (`get_most_recent_shadow_copy` is patched to name it); no real
shadow copy is made or read.
"""
import builtins
import datetime
import errno
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors.crow_claw.core import vss_access_strategy as vas  # noqa: E402
from Artifacts_Collectors.crow_claw.core.shadow_copy import ShadowCopy  # noqa: E402

WINDOWS = os.name == "nt"
MB = 1024 * 1024
LIVE = r"C:\Windows\Prefetch\D152FIX-0BD30981.pf"
EARLIER = b"an earlier run's whole copy" * 100
SIBLING = b"another file the collector already holds"
_REAL_OPEN = builtins.open


def _body(size=3 * MB):
    block = bytes(range(256)) * 4096          # 1 MB
    return (block * (size // MB + 1))[:size]


@unittest.skipUnless(WINDOWS, "byte-range locks and drive-letter paths are Windows")
class VssCopyCleanup(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="d152fix_vss_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.shadow_root = os.path.join(self.root, "shadow")
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out)
        self.dest = os.path.join(self.out, "D152FIX-0BD30981.pf")
        self.sibling = os.path.join(self.out, "OTHER-11111111.pf")
        with _REAL_OPEN(self.sibling, "wb") as fh:
            fh.write(SIBLING)
        self.strategy = vas.VSSAccessStrategy()
        self.strategy._enumerated = True
        self.strategy.allow_snapshot_creation = False
        self.strategy._creation_attempted = {}
        self.snapshot = ShadowCopy(
            shadow_copy_id="{d152f1x0-0000-0000-0000-000000000001}",
            shadow_copy_volume=self.shadow_root,
            creation_time=datetime.datetime.now(),
            original_volume="C:\\")
        patcher = mock.patch.object(self.strategy, "get_most_recent_shadow_copy",
                                    return_value=self.snapshot)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shadow_file = self.strategy.get_vss_path(LIVE, self.snapshot)
        self.assertTrue(self.shadow_file.startswith(self.shadow_root))

    # -- helpers ------------------------------------------------------------

    def put_shadow_file(self, data=None):
        os.makedirs(os.path.dirname(self.shadow_file), exist_ok=True)
        with _REAL_OPEN(self.shadow_file, "wb") as fh:
            fh.write(_body() if data is None else data)

    def lock_from(self, offset, length=MB):
        """Hold a byte-range lock on the shadow file from `offset` through
        another handle until the test ends."""
        import msvcrt
        holder = _REAL_OPEN(self.shadow_file, "rb")
        holder.seek(offset)
        msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, length)

        def release():
            try:
                holder.seek(offset)
                msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, length)
            finally:
                holder.close()
        self.addCleanup(release)

    def put_earlier_copy(self):
        with _REAL_OPEN(self.dest, "wb") as fh:
            fh.write(EARLIER)

    def read(self, path):
        with _REAL_OPEN(path, "rb") as fh:
            return fh.read()

    def assert_folder_holds(self, names):
        self.assertEqual(sorted(names), sorted(os.listdir(self.out)),
                         "the destination folder holds a stray file after a "
                         "failed copy")

    def assert_sibling_kept(self):
        self.assertEqual(SIBLING, self.read(self.sibling),
                         "another file in the destination folder changed")

    # -- the pins -----------------------------------------------------------

    def test_a_copy_that_fails_mid_file_leaves_no_partial_file(self):
        self.put_shadow_file()
        self.lock_from(MB + MB // 2)
        result = self.strategy.access_file(LIVE, self.dest)
        self.assertFalse(result.success, "a locked region was read as whole")
        self.assertFalse(os.path.exists(self.dest),
                         "the failed shadow-copy read left %d bytes at the "
                         "destination" % (os.path.getsize(self.dest)
                                          if os.path.exists(self.dest) else 0))
        self.assert_folder_holds([os.path.basename(self.sibling)])
        self.assert_sibling_kept()

    def test_a_failed_copy_over_an_earlier_one_is_never_half_written(self):
        self.put_shadow_file()
        self.put_earlier_copy()
        self.lock_from(MB + MB // 2)
        result = self.strategy.access_file(LIVE, self.dest)
        self.assertFalse(result.success)
        if os.path.exists(self.dest):
            self.assertEqual(EARLIER, self.read(self.dest),
                             "the earlier copy was replaced by a partial one")
            self.assert_folder_holds([os.path.basename(self.sibling),
                                      os.path.basename(self.dest)])
        else:
            self.assert_folder_holds([os.path.basename(self.sibling)])
        self.assert_sibling_kept()

    def test_a_full_disk_mid_copy_leaves_no_partial_file(self):
        self.put_shadow_file()
        out = os.path.normcase(os.path.abspath(self.out))

        class _Full(object):
            def __init__(self, real):
                self._real = real
                self._written = 0

            def write(self, data):
                if self._written >= MB:
                    raise OSError(errno.ENOSPC, "No space left on device")
                self._written += len(data)
                return self._real.write(data)

            def __getattr__(self, name):
                return getattr(self._real, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._real.close()
                return False

        def full_open(file, mode="r", *args, **kwargs):
            real = _REAL_OPEN(file, mode, *args, **kwargs)
            if isinstance(file, (str, bytes, os.PathLike)) and \
                    any(c in mode for c in "wax+"):
                where = os.path.normcase(os.path.abspath(os.fsdecode(file)))
                if os.path.dirname(where) == out:
                    return _Full(real)
            return real

        with mock.patch("builtins.open", full_open):
            result = self.strategy.access_file(LIVE, self.dest)
        self.assertFalse(result.success, "a full disk was reported as a copy")
        self.assertFalse(os.path.exists(self.dest),
                         "the copy the full disk stopped was left behind")
        self.assert_folder_holds([os.path.basename(self.sibling)])
        self.assert_sibling_kept()

    def test_control_not_in_the_shadow_copy_keeps_an_earlier_copy(self):
        """Nothing was written: the earlier copy and the folder are as
        they were."""
        self.put_earlier_copy()
        result = self.strategy.access_file(LIVE, self.dest)
        self.assertFalse(result.success)
        self.assertEqual(EARLIER, self.read(self.dest))
        self.assert_folder_holds([os.path.basename(self.sibling),
                                  os.path.basename(self.dest)])
        self.assert_sibling_kept()

    def test_control_not_in_the_shadow_copy_creates_nothing(self):
        result = self.strategy.access_file(LIVE, self.dest)
        self.assertFalse(result.success)
        self.assertFalse(os.path.exists(self.dest))
        self.assert_folder_holds([os.path.basename(self.sibling)])

    def test_control_a_whole_copy_still_lands(self):
        self.put_shadow_file()
        result = self.strategy.access_file(LIVE, self.dest)
        self.assertTrue(result.success, getattr(result, "error", result))
        self.assertEqual(_body(), self.read(self.dest))
        self.assert_folder_holds([os.path.basename(self.sibling),
                                  os.path.basename(self.dest)])


if __name__ == "__main__":
    unittest.main()
