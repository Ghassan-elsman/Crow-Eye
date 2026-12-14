"""D152-FIX D7: the LNK / Jump List dashboard counts drives by their kind.

The server edition counts drives this way; the desktop follows:

  * An EXTERNAL volume is one whose drive type is removable (the parser's
    `Volume_Type` "Removable", or the old schema's `Drive_Type`
    "DRIVE_REMOVABLE"). A label that is not "OS" says nothing: a fixed data
    disk, a system disk labelled "Windows" or a VMware shared folder is never
    an external drive, and a removable stick with no label still is one.
    Counted over the volume list the overview shows, as before.
  * A NETWORK record is one whose drive type names a remote or network drive,
    or whose share name IS a share: a UNC name, `\\\\host\\share`. The LNK
    parser leaves a stray byte ("\\x01") in `Network_Share_Name` on fixed
    volumes; that is not a share.
  * A network subject's note is the share name when there is one, else the
    drive type's word: never the stray byte.

The desktop followed Sentinel's old rule (lnkjl_bridge.getLnkOverview: any
label but "OS" is external, any non-empty share name is network). The
desktop follows the server here (round OSS47 / D152-FIX).

Synthetic rows only. No case, no GUI.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from visualizations.lnkjl_bridge import LnkJlBridge  # noqa: E402

STRAY = "\x01"

# (Local_Path, Volume_Type, Volume_Label, Volume_Serial, Network_Share_Name)
NEW_ROWS = [
    # the system disk: nothing
    (r"C:\Users\alice\report.docx", "Fixed", "OS", "AAA111", ""),
    # a fixed data disk with the parser's stray share byte: neither
    (r"D:\data\budget.xlsx", "Fixed", "DATA", "BBB222", STRAY),
    # a fixed system disk labelled "Windows": not external
    (r"C:\Users\alice\notes.txt", "Fixed", "Windows", "CCC333", ""),
    # a labelled USB stick: external, removable
    (r"E:\photos\img.jpg", "Removable", "KINGSTON", "DDD444", ""),
    # an UNLABELLED USB stick: still external, still removable
    (r"F:\export\list.pdf", "Removable", "", "EEE555", ""),
    # a file on a share, reached by its UNC name: network
    (r"\\fileserver\finance\plan.docx", "", "", "", r"\\FILESERVER\FINANCE"),
    # a mapped drive the LNK calls a network drive: network
    (r"Z:\mapped\memo.doc", "Network", "", "FFF666", ""),
    # a VMware shared folder (remote drive type, a label that is not "OS"):
    # network, never an external volume
    (r"Y:\Shared Folders\vm.txt", "Remote", "Shared Folders", "GGG777", ""),
    # a network drive that also carries the stray byte: network by its drive
    # type, and its note is the drive type's word, not the byte
    (r"X:\team\minutes.doc", "Network", "", "HHH888", STRAY),
]

# What the D7 rule says of NEW_ROWS.
EXTERNAL_LABELS = {"KINGSTON", ""}             # the two removable volumes
REMOVABLE_TARGETS = {r"E:\photos\img.jpg", r"F:\export\list.pdf"}
NETWORK_TARGETS = {r"\\fileserver\finance\plan.docx", r"Z:\mapped\memo.doc",
                   r"Y:\Shared Folders\vm.txt", r"X:\team\minutes.doc"}
NOT_NETWORK_TARGETS = {r"D:\data\budget.xlsx"}


def _make_new(folder, rows=NEW_ROWS):
    con = sqlite3.connect(os.path.join(folder, "LnkDB.db"))
    con.execute("CREATE TABLE LNK_Files (Source_Name TEXT, Local_Path TEXT, "
                "Time_Access TEXT, Volume_Type TEXT, Volume_Label TEXT, "
                "Volume_Serial TEXT, Network_Share_Name TEXT)")
    for i, (path, vtype, label, serial, share) in enumerate(rows):
        con.execute("INSERT INTO LNK_Files VALUES (?,?,?,?,?,?,?)",
                    ("s%d.lnk" % i, path, "2026-03-0%d 10:00:00" % (1 + i % 9),
                     vtype, label, serial, share))
    con.commit()
    con.close()


def _make_old(folder):
    """The old schema's words: Drive_Type DRIVE_FIXED / DRIVE_REMOVABLE /
    DRIVE_REMOTE, the share name in Network_Share_Name."""
    con = sqlite3.connect(os.path.join(folder, "LnkDB.db"))
    con.execute("CREATE TABLE JLCE (Source_Name TEXT, Local_Path TEXT, "
                "Time_Access TEXT, Artifact TEXT, Drive_Type TEXT, "
                "Volume_Label TEXT, Drive_SN TEXT, Network_Share_Name TEXT)")
    rows = [
        ("a.lnk", r"C:\Users\bob\a.docx", "DRIVE_FIXED", "OS", "S1", ""),
        ("b.lnk", r"D:\b.xlsx", "DRIVE_FIXED", "BACKUP", "S2", STRAY),
        ("c.lnk", r"E:\c.jpg", "DRIVE_REMOVABLE", "SANDISK", "S3", ""),
        ("d.lnk", r"Z:\d.doc", "DRIVE_REMOTE", "", "S4", ""),
    ]
    for name, path, dtype, label, serial, share in rows:
        con.execute("INSERT INTO JLCE VALUES (?,?,?,?,?,?,?,?)",
                    (name, path, "2026-03-02 09:00:00", "lnk", dtype, label,
                     serial, share))
    con.commit()
    con.close()


def _d7_external(volumes):
    """Sentinel's d7_rule: the removable volumes of the overview's own list."""
    return sum(1 for v in volumes if "REMOV" in str(v["driveType"]).upper())


class NewSchemaDriveKinds(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="d152fix_lnkjl_")
        _make_new(cls.tmp)
        cls.ov = json.loads(LnkJlBridge(cls.tmp).getLnkOverview(json.dumps({})))
        cls.ins = cls.ov["insights"]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_external_volumes_are_the_removable_ones(self):
        """KINGSTON and the unlabelled stick; not DATA, "Windows" or the
        VMware shared folder, whose labels merely are not "OS"."""
        self.assertEqual(
            self.ins["externalVolumes"]["count"], len(EXTERNAL_LABELS),
            "external volumes are counted by drive type (Removable), not by "
            "a label that is not 'OS'; volumes: %s" % self.ov["volumes"])

    def test_external_matches_sentinels_rule_over_the_same_list(self):
        self.assertEqual(self.ins["externalVolumes"]["count"],
                         _d7_external(self.ov["volumes"]),
                         "desktop and Sentinel disagree on the same volumes")

    def test_a_stray_share_byte_is_not_a_network_record(self):
        labels = [s["label"] for s in self.ins["network"]["subjects"]]
        for target in NOT_NETWORK_TARGETS:
            self.assertNotIn(target, labels,
                             "a fixed disk's stray Network_Share_Name byte "
                             "made %s a network record" % target)

    def test_network_records_are_shares_and_network_drive_types(self):
        net = self.ins["network"]
        self.assertEqual(net["count"], len(NETWORK_TARGETS),
                         "network = a UNC share name or a REMOTE / NETWORK "
                         "drive type; got %s" % net["subjects"])
        self.assertEqual({s["label"] for s in net["subjects"]},
                         NETWORK_TARGETS)

    def test_a_network_note_is_a_share_or_a_drive_type_never_a_stray_byte(self):
        for s in self.ins["network"]["subjects"]:
            note = s.get("note") or ""
            self.assertTrue(
                note.startswith("\\\\") or
                any(w in note.upper() for w in ("REMOTE", "NETWORK")),
                "network subject %r has note %r: a share is \\\\host\\share, "
                "else the drive type's word" % (s["label"], note))
            self.assertNotIn(STRAY, note)

    def test_control_removable_records_unchanged(self):
        rem = self.ins["removable"]
        self.assertEqual(rem["count"], len(REMOVABLE_TARGETS))
        self.assertEqual({s["label"] for s in rem["subjects"]},
                         REMOVABLE_TARGETS)


class OldSchemaDriveKinds(unittest.TestCase):
    """The old JLCE schema names drive types DRIVE_*: the same rule."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="d152fix_lnkjl_old_")
        _make_old(cls.tmp)
        cls.ov = json.loads(LnkJlBridge(cls.tmp).getLnkOverview(json.dumps({})))
        cls.ins = cls.ov["insights"]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_only_drive_removable_is_external(self):
        self.assertEqual(self.ins["externalVolumes"]["count"], 1,
                         "BACKUP is a fixed disk; SANDISK is the one "
                         "external volume; volumes: %s" % self.ov["volumes"])

    def test_drive_remote_is_network_and_the_stray_byte_is_not(self):
        self.assertEqual({s["label"] for s in self.ins["network"]["subjects"]},
                         {r"Z:\d.doc"})
        self.assertEqual(self.ins["network"]["count"], 1)


class ControlOsOnly(unittest.TestCase):
    """Control: a case holding only the system disk has no external volume
    and no network record, under either rule."""

    def test_nothing_external_nothing_network(self):
        tmp = tempfile.mkdtemp(prefix="d152fix_lnkjl_os_")
        try:
            _make_new(tmp, [NEW_ROWS[0]])
            ins = json.loads(LnkJlBridge(tmp).getLnkOverview(
                json.dumps({})))["insights"]
            self.assertEqual(ins["externalVolumes"]["count"], 0)
            self.assertEqual(ins["network"]["count"], 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
