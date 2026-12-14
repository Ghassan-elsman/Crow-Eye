"""Round RAM48-R1: the Authenticode signer parser,
live and offline, and its table authenticode_signatures.

The round's test: "Parse a fixture set: a system file signed by Microsoft
Windows, a third-party signed file, a catalog-signed file, an unsigned file
and a file whose signature is broken. Each row records the signer as Windows
reports it, or none, or invalid." Design: section 2.4 and
the R1 row of section 5; decision D1 (the collector lives in the engine).

The contract (RAM48-R1-TEST-CONTRACT.md beside this file):

  Artifacts_Collectors/Authenticode_Claw.py                 (live)
      TABLE = "authenticode_signatures"; DB_NAME = "authenticode.db"
      verify_file(path) -> dict, every column of the table, verified_by
          "wintrust": WinVerifyTrust on the file, then the catalogs
      collect(paths, db_path) -> Tally.as_result() dict; writes the rows
          through utils.dedupe_insert (a re-parse adds only new rows)
  Artifacts_Collectors/offline_parsers/offline_Authenticode_Claw.py
      verify_file(path, catroot=None) -> dict, the same columns, from the
          file's bytes alone, verified_by "offline_pkcs7"; `catroot` is a
          CatRoot folder whose *.cat files are the only catalogs it knows
      collect(paths, db_path, catroot=None) -> the same shape as live

Every fixture is a REAL file (ram48_r1_fixture.py): copied from System32,
from Python's or Git's install, or written here as a tiny PE; Windows itself
is the oracle. A source this machine lacks skips, saying which.

Run from Crow-Eye/ with the source venv (pytest and cryptography):
    python -m pytest Artifacts_Collectors/tests/test_ram48_r1_authenticode.py
"""
import ctypes
import datetime
import os
import re
import shutil
import sqlite3
import uuid

import pytest

from Artifacts_Collectors.tests import ram48_r1_fixture as F

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Authenticode and its oracle need Windows")

STATUS_WORDS = re.compile(r"^(valid|unsigned|untrusted_root|revocation_not_checked|catalog_unverified_offline"
                          r"|invalid:[A-Z][A-Z0-9_]+)$")
KINDS = ("embedded", "catalog", "none", "unknown")


# ---------------------------------------------------------------- harness
@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    try:
        return F.build(str(tmp_path_factory.mktemp("ram48r1")))
    except F.Missing as e:
        pytest.skip(str(e))


def need(fx, *kinds):
    for k in kinds:
        if k not in fx["files"]:
            pytest.skip("fixture %r is not on this machine: %s" % (k, fx["missing"].get(k, "?")))


def _live():
    from Artifacts_Collectors import Authenticode_Claw
    return Authenticode_Claw


def _off():
    from Artifacts_Collectors.offline_parsers import offline_Authenticode_Claw
    return offline_Authenticode_Claw


_CACHE = {}


def live_row(fx, kind):
    key = ("live", fx["files"][kind])
    if key not in _CACHE:
        _CACHE[key] = _live().verify_file(fx["files"][kind])
    return _CACHE[key]


def off_row(fx, kind, catroot=None):
    key = ("off", fx["files"][kind], catroot)
    if key not in _CACHE:
        m = _off()
        with no_windows_trust():
            _CACHE[key] = m.verify_file(fx["files"][kind], catroot=catroot)
    return _CACHE[key]


class no_windows_trust:
    """While an offline call runs, loading wintrust or crypt32 through
    ctypes fails the test: offline reads bytes, never asks Windows."""

    def __enter__(self):
        self.windll, self.WinDLL = ctypes.windll, ctypes.WinDLL
        real_windll, real_WinDLL = self.windll, self.WinDLL

        def guard(name):
            if any(b in str(name).lower() for b in ("wintrust", "crypt32")):
                raise AssertionError("offline asked Windows: %s" % name)

        class Loader:
            def __getattr__(self, name):
                guard(name)
                return getattr(real_windll, name)

        def windll_ctor(name, *a, **k):
            guard(name)
            return real_WinDLL(name, *a, **k)

        ctypes.windll, ctypes.WinDLL = Loader(), windll_ctor
        return self

    def __exit__(self, *exc):
        ctypes.windll, ctypes.WinDLL = self.windll, self.WinDLL
        return False


def _norm(p):
    return os.path.normcase(os.path.abspath(str(p or "")))


def _blank(v):
    return v is None or v == "" or v == 0


def _naive(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def _within(ts, cert, slack=datetime.timedelta(days=1)):
    """Whether a naive-UTC signing time lies in the signer certificate's
    validity, as Windows reports it (a timestamp outside it is no valid
    timestamp)."""
    t = _naive(ts)
    return _naive(cert["not_before"]) - slack <= t <= _naive(cert["not_after"]) + slack


def _check_signer(row, cert):
    """The signer columns are the certificate's simple names as Windows
    gives them (CertGetNameString SIMPLE_DISPLAY: what Explorer shows as
    "Name of signer"), its SHA-1 thumbprint and the chain's root."""
    assert row["signer_subject"] == cert["subject"], row
    assert row["signer_issuer"] == cert["issuer"], row
    assert str(row["signer_thumbprint"] or "").upper() == cert["thumbprint"].upper(), row
    assert row["root_subject"] == cert["root"], row
    assert int(row["has_windows_component_eku"] or 0) == (1 if F.WINDOWS_COMPONENT_EKU in (cert["eku"] or []) else 0), row


# ======================================================================
# 0. Harness control: the five files are what the plan names (passes now)
# ======================================================================
def test_0_control_the_fixture_set_is_what_windows_says_it_is(fx):
    """Passes before any code: proves the fixtures, not the product."""
    o = fx["oracle"]
    if "windows" in fx["files"]:
        assert o["windows"]["embedded"]["subject"] == F.WINDOWS_SIGNER and o["windows"]["status"] == "Valid"
    if "catalog" in fx["files"]:
        assert o["catalog"]["embedded"] is None and o["catalog"]["type"] == "Catalog"
        assert o["catalog"]["signer"]["subject"] == F.WINDOWS_SIGNER
        assert fx["catalog_path"].lower().endswith(".cat")
        for c in fx["catalogs"]:
            said = F.catalog_signer(fx, c)
            assert said["status"] == "Valid" and said["signer"]["subject"] == F.WINDOWS_SIGNER, (c, said)
    if "thirdparty" in fx["files"]:
        assert not o["thirdparty"]["embedded"]["subject"].lower().startswith("microsoft")
    if "unsigned" in fx["files"]:
        assert o["unsigned"]["status"] == "NotSigned" and F.pe_security_dir(fx["files"]["unsigned"]) == (0, 0)
    if "broken" in fx["files"]:
        assert o["broken"]["status"] == "HashMismatch"
    assert fx["files"], fx["missing"]


# ======================================================================
# 1. Live: the signer as Windows reports it
# ======================================================================
def test_1_live_windows_file_is_embedded_valid_microsoft_windows(fx):
    need(fx, "windows")
    r = live_row(fx, "windows")
    emb = fx["oracle"]["windows"]["embedded"]
    assert r["signature_kind"] == "embedded", r
    assert r["status"] == "valid", r
    _check_signer(r, emb)
    assert r["signer_subject"] == "Microsoft Windows"
    assert r["has_windows_component_eku"] in (1, True), r
    assert _blank(r["catalog_path"]), r
    assert r["verified_by"] == "wintrust", r


def test_1_live_embedded_comes_before_the_catalog(fx):
    """The design checks the file first, then the catalogs: a System32 file
    that is ALSO in a catalog records its own embedded signer (thumbprint),
    not the catalog's. Windows' catalog-first answer (Get-AuthenticodeSignature)
    names another certificate for this very file."""
    need(fx, "windows")
    o = fx["oracle"]["windows"]
    if not o.get("signer") or o["signer"]["thumbprint"] == o["embedded"]["thumbprint"]:
        pytest.skip("the catalog and the embedded signature name the same certificate here")
    r = live_row(fx, "windows")
    assert str(r["signer_thumbprint"]).upper() == o["embedded"]["thumbprint"].upper(), r
    assert r["signature_kind"] == "embedded", r


def test_1_live_catalog_file_is_catalog_valid_with_its_catalog(fx):
    """A serviced file is in several catalogs (one per cumulative update).
    The row names one of the catalogs Windows finds for the file's hash, and
    its signer columns are THAT catalog's signer, as Windows reports it."""
    need(fx, "catalog")
    r = live_row(fx, "catalog")
    assert r["signature_kind"] == "catalog", r
    assert r["status"] == "valid", r
    assert _norm(r["catalog_path"]) in [_norm(c) for c in fx["catalogs"]], (r["catalog_path"], fx["catalogs"])
    said = F.catalog_signer(fx, r["catalog_path"])
    cert = said["signer"]
    assert cert["subject"] == F.WINDOWS_SIGNER
    _check_signer(r, cert)
    assert r["verified_by"] == "wintrust", r
    if said["timestamped"]:
        assert r["signing_time"] and _within(r["signing_time"], cert), r


def test_1_live_third_party_file_names_its_own_publisher(fx):
    need(fx, "thirdparty")
    r = live_row(fx, "thirdparty")
    emb = fx["oracle"]["thirdparty"]["embedded"]
    assert r["signature_kind"] == "embedded", r
    assert r["status"] == "valid", r
    _check_signer(r, emb)
    assert r["signer_subject"].lower() not in ("microsoft windows", "microsoft windows publisher")
    assert int(r["has_windows_component_eku"] or 0) == 0, r
    assert _blank(r["catalog_path"]), r
    if fx["oracle"]["thirdparty"]["timestamped"]:
        assert r["signing_time"] and _within(r["signing_time"], emb), r


def test_1_live_unsigned_file_is_none_and_unsigned(fx):
    need(fx, "unsigned")
    r = live_row(fx, "unsigned")
    assert r["signature_kind"] == "none", r
    assert r["status"] == "unsigned", r
    for c in ("signer_subject", "signer_issuer", "signer_thumbprint", "root_subject", "signing_time",
              "catalog_path", "has_windows_component_eku"):
        assert _blank(r[c]), (c, r)
    assert r["verified_by"] == "wintrust", r


def test_1_live_broken_signature_is_invalid_never_none_never_trusted(fx):
    """One byte flipped in the first section of a Windows-signed copy:
    WinVerifyTrust says TRUST_E_BAD_DIGEST. It is a signature that fails,
    not a file without one."""
    need(fx, "broken")
    r = live_row(fx, "broken")
    assert r["signature_kind"] == "embedded", r
    assert r["status"] == F.TRUST_E_BAD_DIGEST, r
    assert r["status"] not in ("valid", "unsigned"), r


def test_1_live_every_status_and_kind_is_in_the_vocabulary(fx):
    for k in fx["files"]:
        r = live_row(fx, k)
        assert STATUS_WORDS.match(str(r["status"])), (k, r["status"])
        assert r["signature_kind"] in ("embedded", "catalog", "none"), (k, r["signature_kind"])
        assert r["status"] != "catalog_unverified_offline", (k, r)


# ======================================================================
# 2. Live: identity, the file's hash and naive-UTC times
# ======================================================================
def test_2_live_rows_carry_the_file_identity_and_hash(fx):
    for k, p in fx["files"].items():
        r = live_row(fx, k)
        want = F.stat_identity(p)
        assert _norm(r["file_path"]) == _norm(p), (k, r["file_path"])
        assert int(r["file_size"]) == want["file_size"], (k, r)
        assert r["file_modified"] == want["file_modified"], (k, r["file_modified"], want["file_modified"])
        assert str(r["volume_serial"]).replace("-", "").upper() == want["volume_serial"], (k, r["volume_serial"])
        assert int(r["file_reference"]) == want["file_reference"], (k, r["file_reference"])
        assert r["file_sha256"] == F.sha256_of(p), (k, r["file_sha256"])


def test_2_live_times_are_naive_utc(fx):
    before = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    for k in fx["files"]:
        _CACHE.pop(("live", fx["files"][k]), None)
        r = live_row(fx, k)
        for c in ("file_modified", "parsed_at") + (("signing_time",) if r["signing_time"] else ()):
            assert re.match(F.NAIVE_UTC, str(r[c])), (k, c, r[c])
        pa = _naive(r["parsed_at"])
        after = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        assert before - datetime.timedelta(seconds=2) <= pa <= after + datetime.timedelta(seconds=2), \
            (k, r["parsed_at"], "parsed_at is not UTC now")
    for k in ("windows",):
        if k in fx["files"]:
            r = live_row(fx, k)
            if r["signing_time"]:
                assert _within(r["signing_time"], fx["oracle"][k]["embedded"]), r


def test_2_live_row_has_every_column(fx):
    for k in fx["files"]:
        r = live_row(fx, k)
        assert set(F.COLUMNS) <= set(r), (k, sorted(set(F.COLUMNS) - set(r)))


# ======================================================================
# 3. Offline: from bytes, no WinVerifyTrust
# ======================================================================
_BANNED = ("wintrust", "winverifytrust", "crypt32", "cryptcatadmin", "cryptqueryobject", "cryptmsggetparam")


def test_3_offline_module_never_asks_windows():
    """The offline parser runs in the server's parse child (Linux too): no
    Windows trust API, by name, anywhere in its source."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "offline_parsers",
                        "offline_Authenticode_Claw.py")
    assert os.path.isfile(path), "offline_parsers/offline_Authenticode_Claw.py is not there"
    with open(path, encoding="utf-8") as f:
        src = f.read().lower()
    assert not [b for b in _BANNED if b in src], [b for b in _BANNED if b in src]


@pytest.mark.parametrize("kind", ["windows", "thirdparty"])
def test_3_offline_embedded_agrees_with_live(fx, kind):
    """The same file read from bytes gives the same evidence as WinVerifyTrust.
    Offline knows only the roots shipped as data: a third-party chain whose
    root is not shipped may say untrusted_root (and no root), never valid on
    a guess. Microsoft's roots are shipped, so the Windows file is valid."""
    need(fx, kind)
    _CACHE.pop(("off", fx["files"][kind], None), None)
    o, lv = off_row(fx, kind), live_row(fx, kind)
    assert o["verified_by"] == "offline_pkcs7", o
    if kind == "windows":
        for c in F.AGREE:
            assert o[c] == lv[c] or (c == "signer_thumbprint" and str(o[c]).upper() == str(lv[c]).upper()), \
                (c, o[c], lv[c])
        assert o["status"] == "valid", o
    else:
        for c in F.AGREE:
            if c in ("status", "root_subject"):
                continue
            assert o[c] == lv[c] or (c == "signer_thumbprint" and str(o[c]).upper() == str(lv[c]).upper()), \
                (c, o[c], lv[c])
        assert o["status"] in ("valid", "untrusted_root"), o
        if o["status"] == "valid":
            assert o["root_subject"] == lv["root_subject"], o
        else:
            assert o["root_subject"] in (None, "", lv["root_subject"]), o


def test_3_offline_broken_is_invalid_like_live(fx):
    """The Authenticode PE hash (without the checksum and the certificate
    table) no longer matches the signed digest: TRUST_E_BAD_DIGEST, the code
    WinVerifyTrust gives."""
    need(fx, "broken")
    o, lv = off_row(fx, "broken"), live_row(fx, "broken")
    assert o["signature_kind"] == "embedded", o
    assert o["status"] == F.TRUST_E_BAD_DIGEST == lv["status"], (o["status"], lv["status"])
    assert o["file_sha256"] == lv["file_sha256"] and int(o["file_size"]) == int(lv["file_size"])


@pytest.mark.parametrize("kind", ["catalog", "unsigned"])
def test_3_offline_without_catalogs_says_it_cannot_tell(fx, kind):
    """With no embedded signature and no catalog database, offline CANNOT
    tell a catalog-signed file from an unsigned one. It says so:
    status catalog_unverified_offline, kind unknown, no signer; never
    'unsigned', never 'none', never a guessed signer."""
    need(fx, kind)
    o = off_row(fx, kind, None)
    assert o["status"] == "catalog_unverified_offline", o
    assert o["signature_kind"] == "unknown", o
    for c in ("signer_subject", "signer_thumbprint", "catalog_path", "has_windows_component_eku"):
        assert _blank(o[c]), (c, o)
    assert o["verified_by"] == "offline_pkcs7", o
    assert o["file_sha256"] == F.sha256_of(fx["files"][kind]), o


@pytest.fixture(scope="module")
def catroot(fx, tmp_path_factory):
    """A CatRoot folder holding every catalog Windows finds for the catalog
    file (copied, same names), and one other real catalog that does not hold
    it, named to sort first."""
    if "catalog" not in fx["files"]:
        pytest.skip("fixture 'catalog' is not on this machine: %s" % fx["missing"].get("catalog"))
    root = tmp_path_factory.mktemp("catroot")
    d = root / "CatRoot" / F.CATROOT_GUID
    d.mkdir(parents=True)
    for src in fx["catalogs"]:
        shutil.copy2(src, str(d / os.path.basename(src)))
    decoy = F.decoy_catalog(fx["catalogs"])
    if decoy:
        shutil.copy2(decoy, str(d / ("0000-" + os.path.basename(decoy))))
    return str(root / "CatRoot")


def test_3_offline_catalog_with_its_catroot_agrees_with_live(fx, catroot):
    """Given the image's CatRoot, offline finds the file's catalog by its
    Authenticode hash and reads that catalog's signer, as Windows reports it.
    Where it names the same catalog as live, every evidence column agrees."""
    o, lv = off_row(fx, "catalog", catroot), live_row(fx, "catalog")
    assert o["signature_kind"] == "catalog", o
    assert o["status"] == "valid", o
    assert o["verified_by"] == "offline_pkcs7", o
    names = [os.path.basename(c).lower() for c in fx["catalogs"]]
    assert os.path.basename(str(o["catalog_path"])).lower() in names, (o["catalog_path"], names)
    said = F.catalog_signer(fx, os.path.basename(str(o["catalog_path"])))
    _check_signer(o, said["signer"])
    if said["timestamped"]:
        assert o["signing_time"] and _within(o["signing_time"], said["signer"]), o
    assert o["file_sha256"] == lv["file_sha256"] and int(o["file_size"]) == int(lv["file_size"])
    if os.path.basename(str(o["catalog_path"])).lower() == os.path.basename(str(lv["catalog_path"])).lower():
        for c in ("signer_subject", "signer_issuer", "root_subject", "has_windows_component_eku", "signing_time"):
            assert o[c] == lv[c], (c, o[c], lv[c])
        assert str(o["signer_thumbprint"]).upper() == str(lv["signer_thumbprint"]).upper(), o


def test_3_offline_unsigned_with_catroot_is_none_and_unsigned(fx, catroot):
    """With the catalogs in hand and no match, offline CAN say unsigned."""
    need(fx, "unsigned")
    o = off_row(fx, "unsigned", catroot)
    assert o["signature_kind"] == "none", o
    assert o["status"] == "unsigned", o
    assert _blank(o["signer_subject"]) and _blank(o["catalog_path"]), o


def test_3_offline_times_are_naive_utc_and_rows_complete(fx):
    for k in ("windows", "thirdparty", "unsigned"):
        if k not in fx["files"]:
            continue
        o = off_row(fx, k)
        assert set(F.COLUMNS) <= set(o), (k, sorted(set(F.COLUMNS) - set(o)))
        for c in ("parsed_at",) + (("signing_time",) if o["signing_time"] else ()):
            assert re.match(F.NAIVE_UTC, str(o[c])), (k, c, o[c])
        assert o["signature_kind"] in KINDS and STATUS_WORDS.match(str(o["status"])), (k, o)


# ======================================================================
# 4. Schema and re-parse
# ======================================================================
def _columns(db):
    with sqlite3.connect(db) as c:
        return [r[1] for r in c.execute("PRAGMA table_info(authenticode_signatures)")]


def _rows(db):
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute("SELECT * FROM authenticode_signatures")]


def test_4_names(fx):
    m = _live()
    assert m.TABLE == "authenticode_signatures"
    assert m.DB_NAME == "authenticode.db"


def test_4_collect_writes_the_design_columns(fx, tmp_path):
    """The table is named for the artifact. Its columns are the design's
    (2.4.1) plus the file's SHA-256, parsed_at last; no verdict column
    ("signed by Microsoft Windows" is derived by UBA, never stored)."""
    db = str(tmp_path / "authenticode.db")
    paths = list(fx["files"].values())
    res = _live().collect(paths, db)
    cols = _columns(db)
    assert cols, "no authenticode_signatures table"
    extra = [c for c in cols if c not in F.COLUMNS and c != "id"]
    assert not extra, extra
    assert not [c for c in F.COLUMNS if c not in cols], [c for c in F.COLUMNS if c not in cols]
    assert cols[-1] == "parsed_at", cols
    assert res["records"] == len(paths) and res["inserted"] == len(paths), res
    with sqlite3.connect(db) as c:
        kinds = set(r[0] for r in c.execute("SELECT DISTINCT typeof(file_size) FROM authenticode_signatures"))
        eku = set(r[0] for r in c.execute("SELECT DISTINCT has_windows_component_eku FROM authenticode_signatures"))
    assert kinds == {"integer"}, kinds
    assert eku <= {0, 1}, eku
    rows = {_norm(r["file_path"]): r for r in _rows(db)}
    if "windows" in fx["files"]:
        r = rows[_norm(fx["files"]["windows"])]
        assert (r["signature_kind"], r["status"], r["signer_subject"]) == ("embedded", "valid", "Microsoft Windows")


def test_4_reparse_adds_only_new_rows(fx, tmp_path):
    """Identity (file_path, file_size, file_modified, volume_serial,
    file_reference): an unchanged file is never stored twice, a changed one
    gets a new row and the old row stays."""
    db = str(tmp_path / "authenticode.db")
    work = tmp_path / "w"
    work.mkdir()
    paths = []
    for k, p in fx["files"].items():
        dst = work / (k + "_" + os.path.basename(p))
        shutil.copy2(p, str(dst))
        paths.append(str(dst))
    m = _live()
    first = m.collect(paths, db)
    n = len(_rows(db))
    assert n == len(paths) == first["inserted"], (n, first)
    second = m.collect(paths, db)
    assert second["inserted"] == 0 and second["duplicates"] == len(paths), second
    assert len(_rows(db)) == n
    # one file changes: new bytes and a new mtime
    changed = [p for p in paths if "unsigned" in os.path.basename(p)]
    if not changed:
        pytest.skip("no unsigned fixture to change")
    with open(changed[0], "wb") as f:
        f.write(F.tiny_pe(b"RAM48-R1 changed " + uuid.uuid4().hex.encode("ascii")))
    os.utime(changed[0], (1700000000, 1700000000))
    third = m.collect(paths, db)
    assert third["inserted"] == 1, third
    rows = [r for r in _rows(db) if _norm(r["file_path"]) == _norm(changed[0])]
    assert len(rows) == 2, rows
    assert len(_rows(db)) == n + 1


def test_4_identity_index(fx, tmp_path):
    """The identity is indexed (utils.dedupe_insert.ensure_identity_index),
    so a re-parse does not scan the table."""
    db = str(tmp_path / "authenticode.db")
    _live().collect([fx["files"][k] for k in list(fx["files"])[:1]], db)
    with sqlite3.connect(db) as c:
        idx = [r[1] for r in c.execute("PRAGMA index_list(authenticode_signatures)")]
        sets = [set(r[2] for r in c.execute("PRAGMA index_info(%s)" % ('"%s"' % i))) for i in idx]
    assert set(F.IDENTITY) in sets, sets


def test_4_offline_collect_same_table_and_reparse(fx, tmp_path):
    db = str(tmp_path / "authenticode.db")
    paths = [fx["files"][k] for k in ("windows", "thirdparty", "unsigned") if k in fx["files"]]
    m = _off()
    with no_windows_trust():
        first = m.collect(paths, db)
    assert first["inserted"] == len(paths), first
    with no_windows_trust():
        second = m.collect(paths, db)
    assert second["inserted"] == 0 and second["duplicates"] == len(paths), second
    cols = _columns(db)
    assert sorted(c for c in cols if c != "id") == sorted(F.COLUMNS) and cols[-1] == "parsed_at", cols
    assert set(r["verified_by"] for r in _rows(db)) == {"offline_pkcs7"}
