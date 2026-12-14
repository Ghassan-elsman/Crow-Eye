"""Round IMGFIX item 2 (0.2.47): App Acquisition on an image replays the hives.

ImageSource.hive_file copied a hive (SOFTWARE, a user's NTUSER.DAT) out of the
image into its temporary folder, without the .LOG1 / .LOG2 beside it on the
image, so crow_regf warned 'dirty and was NOT replayed' and RegistryView read
the hive without its pending changes (the real image's SOFTWARE is dirty).

Pinned, through ImageSource -> RegistryView (the calls the App Acquisition
window makes):
  * the hive's transaction logs that exist on the image are copied beside the
    hive's copy, in the source's own temporary folder, under the copy's name
    with .LOG1 / .LOG2 (crow_regf finds them; the evidence is never written);
  * a dirty hive with its logs is read replayed: the pending changes are seen,
    and crow_regf logs no 'NOT replayed' warning;
  * on close, nothing is left: no crow_app_hives_* or crow_regf_replay_* folder.

The synthetic case serves a folder as the image's partition (imgfix_runner.py
appacq-folder; no committed image holds a dirty hive with its logs): the regf2
machine's dirty SYSTEM, Windows-written, as SOFTWARE with its own logs.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_imgfix_app_acquisition.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402

SOFTWARE = "SOFTWARE"


def _not_replayed(got):
    return [r for r in got.get("log", []) if "not replayed" in r[2].lower()]


def _logs_expected(hive):
    copy = (hive.get("copy") or "").lower()
    return [copy + ".log1", copy + ".log2"]


class _Checks(object):
    user = None

    def setUp(self):
        fx.finished(self, self.got)

    def hive(self, name):
        h = (self.got.get("hives") or {}).get(name) or {}
        self.assertTrue(h.get("opened"), "%s not opened: %r" % (name, h))
        return h

    def test_the_logs_are_copied_beside_each_hive(self):
        for name in (SOFTWARE, "USER:%s" % self.user):
            h = self.hive(name)
            self.assertTrue(h.get("copy_in_source_tmp"), "%s: the copy is not in the source's folder" % name)
            self.assertEqual(_logs_expected(h), [n.lower() for n in h.get("logs_beside") or []],
                             "%s: logs beside the copy" % name)

    def test_the_dirty_hive_is_replayed(self):
        h = self.hive(SOFTWARE)
        self.assertTrue(h.get("dirty"), "a control: the image's SOFTWARE is dirty")
        self.assertTrue(h.get("replayed"), "not replayed: %s" % h.get("recovery_reason"))
        self.assertEqual([], _not_replayed(self.got), fx.say(map(repr, _not_replayed(self.got))))

    def test_nothing_is_left_after_close(self):
        self.assertFalse(self.got.get("tmp_left"), "the source's temporary folder is left")
        self.assertEqual([], self.got.get("new_temp_dirs_left"))


class SyntheticDirtyHive(_Checks, unittest.TestCase):
    user = fx.APPACQ_USER

    @classmethod
    def setUpClass(cls):
        root, _images = fx.session()
        folder = fx.appacq_folder(root)
        cls.got = fx.run("appacq-folder", [folder, fx.APPACQ_USER])

    def test_the_pending_changes_are_seen(self):
        h = self.hive(SOFTWARE)
        self.assertEqual(fx.SESSION2_TZ, h.get("probe_tz_key_name"))
        self.assertIn(fx.SESSION2_ONLY_SERVICE, h.get("probe_services") or [])


class RealImageDirtyHive(_Checks, unittest.TestCase):
    user = fx.REAL_USER

    @classmethod
    def setUpClass(cls):
        image = fx.real_image_or_skip()
        cls.got = fx.run("appacq", [image, "2", fx.REAL_USER])


if __name__ == "__main__":
    unittest.main()
