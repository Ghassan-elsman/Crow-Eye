"""Round CS: OneDrive's own account records reach ApplicationArtifacts, names
only, from the live and the offline parser alike.

A backup or upload service on the machine, or one used through a website, is
shown with its accounts. A real machine showed OneDrive.exe,
OneDrive.Sync.Service.exe and FileCoAuth.exe running, and no parser read which
account OneDrive was signed in with: HKCU\\Software\\Microsoft\\OneDrive\\Accounts was opened by
nothing.

The contract (CS-TEST-CONTRACT.md beside this file):

  registry_extra_keys.KEYS["onedrive_accounts"]
      Software\\Microsoft\\OneDrive\\Accounts (under each user's hive root)
  registry_extra_keys.ONEDRIVE_ACCOUNT_VALUES
      the allow-list: UserEmail, UserName, DisplayName, ConfiguredTenantId,
      cid, UserFolder, Business - nothing named like a token, a password or
      a cookie, and nothing else
  registry_extra_keys.onedrive_accounts(values, subkeys, base)
      one row per allow-listed value of each account key under `base`:
      {"application": "OneDrive", "artifact": "account",
       "name": "<account key>\\<value name>", "value": text,
       "key_path": base + "\\<account key>"}
      value names matched case-blind and stored in the allow-list's
      spelling; a DWORD as its number ("1"); an empty subkey name skipped
      (never the parent's values); a key that is not there, or a reader
      that fails, is [] and never raises
  Regclaw (live, HKCU) and offline_RegClaw (every user's NTUSER.DAT) write
      those rows into ApplicationArtifacts with the hive's user_name, and a
      second parse adds none.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_cs_onedrive_accounts.py
Each test fails on origin/main (6c3f393), which has no onedrive_accounts,
except the two harness controls, which pass by design (the fixture hives
parse, and the PuTTY row the parser already writes is there).
"""
import inspect
import os
import re
import shutil
import sqlite3
import tempfile
import unittest

from Artifacts_Collectors.tests import cs_fixture as F

HERE = os.path.dirname(os.path.abspath(__file__))
COLLECTORS = os.path.dirname(HERE)
ROOT = os.path.dirname(COLLECTORS)
BS = F.BS


def _rek():
    from Artifacts_Collectors import registry_extra_keys
    return registry_extra_keys


def _collect(readers, base=F.ACCOUNTS):
    rek = _rek()
    assert hasattr(rek, "onedrive_accounts"), \
        "registry_extra_keys.onedrive_accounts is not built"
    return rek.onedrive_accounts(readers.values, readers.subkeys, base)


def _triples(rows):
    return sorted((r["name"], r["value"], r["key_path"]) for r in rows)


# -- the allow-list and the key ---------------------------------------------------

class TestTheKeyAndTheAllowList(unittest.TestCase):

    def test_the_key_is_named_once(self):
        rek = _rek()
        self.assertEqual(F.ACCOUNTS, rek.KEYS.get("onedrive_accounts"))

    def test_the_allow_list_names_identity_only(self):
        rek = _rek()
        allowed = getattr(rek, "ONEDRIVE_ACCOUNT_VALUES", None)
        self.assertIsNotNone(allowed, "registry_extra_keys.ONEDRIVE_ACCOUNT_VALUES")
        self.assertEqual(sorted(F.ALLOWED), sorted(allowed))
        for name in allowed:
            self.assertNotRegex(name, r"(?i)token|secret|password|cookie|"
                                      r"credential|key$|auth")
        for name in F.NOT_READ:
            self.assertNotIn(name, allowed)


# -- the collector over the values a reader hands back --------------------------

class TestTheCollector(unittest.TestCase):

    def test_personal_and_business_accounts_names_only(self):
        rows = _collect(F.Readers(F.ops_tree()))
        for r in rows:
            self.assertEqual("OneDrive", r["application"])
            self.assertEqual("account", r["artifact"])
            self.assertIsInstance(r["value"], str)
        self.assertEqual(F.expected_rows(), _triples(rows))

    def test_each_tenant_its_own_rows(self):
        rows = _collect(F.Readers(F.ops_tree(with_business2=True)))
        self.assertEqual(F.expected_rows(with_business2=True), _triples(rows))

    def test_a_value_the_list_does_not_name_is_never_read(self):
        rows = _collect(F.Readers(F.ops_tree()))
        text = repr(rows)
        self.assertNotIn(F.PLANTED_SECRET_VALUE, text)
        for name in F.NOT_READ:
            self.assertNotIn(BS + name, text.replace(BS * 2, BS))
        self.assertNotIn("sharepoint.com/personal", text)

    def test_both_reader_shapes_and_any_case(self):
        """The live reader gives (data, type) pairs, the offline one bare
        values; offline value-name matching is case-sensitive, winreg's is
        not (the VMApplet trap)."""
        want = F.expected_rows()
        self.assertEqual(want, _triples(_collect(F.Readers(F.ops_tree(),
                                                           pairs=True))))
        self.assertEqual(want, _triples(_collect(F.Readers(F.ops_tree(),
                                                           lower=True))))
        self.assertEqual(want, _triples(_collect(F.Readers(
            F.ops_tree(), pairs=True, lower=True))))

    def test_no_account_and_no_key_are_empty(self):
        self.assertEqual([], _collect(F.Readers({})))
        signed_out = {BS.join(["Software", "Microsoft", "OneDrive"]):
                      {"Version": F.sz("25.194.1005.0001")}}
        self.assertEqual([], _collect(F.Readers(signed_out)))

    def test_a_failing_reader_is_empty_never_an_error(self):
        self.assertEqual([], _collect(F.Readers(F.ops_tree(),
                                                raise_on="Accounts")))
        # one account key failing leaves the other's rows
        rows = _collect(F.Readers(F.ops_tree(), raise_on="Business1"))
        self.assertEqual([t for t in F.expected_rows()
                          if t[2].endswith(BS + "Personal")], _triples(rows))

    def test_an_empty_subkey_name_never_reads_the_parent(self):
        """The NetworkProfiles trap: a path built with an empty name opens
        the parent, and its values pass for an account's."""
        tree = F.ops_tree()
        tree[F.ACCOUNTS] = {"UserEmail": F.sz("parent@example.com")}

        class Blank(F.Readers):
            def subkeys(self, path):
                return [""] + F.Readers.subkeys(self, path)
        rows = _collect(Blank(tree))
        self.assertNotIn("parent@example.com", repr(rows))
        self.assertEqual(F.expected_rows(), _triples(rows))

    def test_only_the_accounts_key_is_read(self):
        readers = F.Readers(F.ops_tree(extra={
            BS.join(["Software", "Microsoft", "OneDrive", "Accounts2", "X"]):
                {"UserEmail": F.sz("elsewhere@example.com")}}))
        rows = _collect(readers)
        self.assertNotIn("elsewhere@example.com", repr(rows))
        for kind, path in readers.asked:
            self.assertTrue(path == F.ACCOUNTS or path.startswith(
                F.ACCOUNTS + BS), path)


# -- the offline parser over real hives -----------------------------------------

@unittest.skipUnless(os.name == "nt", "the fixture hives are written by the Windows registry")
class TestTheOfflineParser(unittest.TestCase):
    """A case folder of hives Windows wrote (cs_fixture.write_case), parsed
    by the real offline parser (offline_RegClaw.reg_Claw)."""

    def setUp(self):
        self.case = tempfile.mkdtemp(prefix="crow_cs_")
        self.addCleanup(shutil.rmtree, self.case, True)
        self.hive_dir = os.path.join(self.case, "Target_Artifacts",
                                     "Registry_Hives")
        F.write_case(self.hive_dir)
        self.db = os.path.join(self.case, "Target_Artifacts",
                               "registry_data.db")

    def parse(self):
        import contextlib
        import io
        from Artifacts_Collectors.offline_parsers import offline_RegClaw
        with contextlib.redirect_stdout(io.StringIO()):
            result = offline_RegClaw.reg_Claw(case_root=self.case,
                                              offline_mode=True)
        self.assertTrue(result and result.get("success"), result)

    def rows(self, application=None):
        con = sqlite3.connect(self.db)
        try:
            sql = ("SELECT user_name, application, artifact, name, value, "
                   "key_path FROM ApplicationArtifacts")
            got = con.execute(sql).fetchall()
        finally:
            con.close()
        return [r for r in got if application is None or r[1] == application]

    def test_the_harness_parses_and_attributes_by_owner(self):
        """Control, passes on origin/main: the fixture hives parse, and the
        PuTTY session the parser already reads is each user's own row."""
        self.parse()
        putty = sorted((r[0], r[3]) for r in self.rows("PuTTY"))
        self.assertEqual([(F.OPS_USER, "backup-server"),
                          (F.RECEPTION_USER, "backup-server")], putty)

    def test_opsdesk_accounts_reach_application_artifacts(self):
        self.parse()
        got = self.rows("OneDrive")
        self.assertTrue(got, "no OneDrive account row from the offline parser")
        for user, app, artifact, name, value, key_path in got:
            self.assertEqual(F.OPS_USER, user, "only opsdesk's hive has an "
                             "account; reception's OneDrive is signed out")
            self.assertEqual("account", artifact)
            self.assertTrue(key_path.endswith(F.ACCOUNTS + BS +
                                              name.split(BS)[0]), key_path)
        self.assertEqual([(n, v) for n, v, _k in F.expected_rows()],
                         sorted((r[3], r[4]) for r in got))

    def test_no_value_outside_the_list_reaches_the_case(self):
        self.parse()
        con = sqlite3.connect(self.db)
        try:
            for (table,) in con.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"):
                for row in con.execute('SELECT * FROM "%s"' % table):
                    text = repr(row)
                    self.assertNotIn(F.PLANTED_SECRET_VALUE, text, table)
        finally:
            con.close()
        names = [r[3] for r in self.rows("OneDrive")]
        for name in F.NOT_READ:
            self.assertFalse([n for n in names if n.endswith(BS + name)],
                             name)

    def test_a_second_parse_adds_nothing(self):
        self.parse()
        first = sorted(self.rows())
        self.parse()
        self.assertEqual(first, sorted(self.rows()))
        self.assertTrue([r for r in first if r[1] == "OneDrive"])

    def test_each_tenant_its_own_rows(self):
        shutil.rmtree(self.hive_dir)
        F.write_case(self.hive_dir, with_business2=True)
        self.parse()
        self.assertEqual([(n, v) for n, v, _k in
                          F.expected_rows(with_business2=True)],
                         sorted((r[3], r[4]) for r in self.rows("OneDrive")))


# -- the live parser uses the same collector ------------------------------------

class TestTheLiveParserUsesTheSameCollector(unittest.TestCase):
    """The live parser is not run here (it reads this machine's own
    HKCU, and a test never writes into a real OneDrive key): its source must
    hand its winreg readers to the one collector the offline parser uses,
    for the user's own hive, into ApplicationArtifacts."""

    def source(self, *parts):
        with open(os.path.join(COLLECTORS, *parts), encoding="utf-8") as f:
            return f.read()

    def test_both_parsers_call_the_collector_into_application_artifacts(self):
        for parts in (("Regclaw.py",),
                      ("offline_parsers", "offline_RegClaw.py")):
            src = self.source(*parts)
            calls = [m.start() for m in re.finditer(
                r"registry_extra_keys\.onedrive_accounts\(", src)]
            self.assertTrue(calls, "%s does not call onedrive_accounts"
                            % parts[-1])
            for at in calls:
                window = src[max(0, at - 1500):at + 1500]
                self.assertIn("ApplicationArtifacts", window, parts[-1])
            # the key comes from the one place it is named
            self.assertRegex(src, r'KEYS\[\s*["\']onedrive_accounts["\']\s*\]',
                             parts[-1])

    def test_the_collector_takes_readers_never_a_hive(self):
        rek = _rek()
        params = list(inspect.signature(rek.onedrive_accounts).parameters)
        self.assertEqual(["values", "subkeys", "base"], params[:3])


# -- what Eye knows about the rows -----------------------------------------------

class TestEyeKnowsTheRows(unittest.TestCase):
    """The table is not new, so no GUI list changes; the meaning of its new
    rows is Eye's to know (docs/changing-a-parser.md, The Eye)."""

    def test_the_schema_reference_says_application_artifacts_holds_onedrive_accounts(self):
        path = os.path.join(ROOT, "configs", "knowledge_base",
                            "Global_schema_database_Reference.md")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        head = "### Table: `ApplicationArtifacts`"
        at = text.find(head)
        self.assertGreaterEqual(at, 0, head)
        end = text.find("### Table:", at + len(head))
        section = text[at:end if end > 0 else len(text)]
        self.assertRegex(section, r"OneDrive")
        self.assertRegex(section, r"(?i)account")


if __name__ == "__main__":
    unittest.main()
