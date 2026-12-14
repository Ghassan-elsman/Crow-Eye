"""Round RAM48-R1: the five real files and what
Windows itself says of each, found and checked at test time.

Nothing here is fabricated signature bytes. The files are:

  windows     a small System32 file carrying its OWN (embedded) Authenticode
              signature whose signer Windows names "Microsoft Windows"
  catalog     a small System32 file with no embedded signature, signed only
              through a catalog under System32\\CatRoot, signer "Microsoft
              Windows"
  thirdparty  a file on this machine carrying an embedded signature by a
              publisher that is not Microsoft (Python's or Git's own binary)
  unsigned    a tiny valid PE written here, with no certificate table and a
              unique body (so no catalog can hold its hash)
  broken      a copy of `windows` with one byte flipped inside its first
              section, which the signature covers

Each is COPIED into a temporary folder; the sources are never touched.

The oracle is Windows, asked by means the product does not use:
  - X509Certificate.CreateFromSignedFile (the embedded signer only),
  - Get-AuthenticodeSignature (status, signature type, the signer Windows
    trusts, catalog first) and X509Chain (the root), in Windows PowerShell,
  - the CryptCATAdmin API through ctypes for the catalog's path,
  - os.stat for the size, mtime, volume serial and file index.

A missing source skips with its reason; it never fails.
"""
import ctypes
import datetime
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import uuid

SYSTEM32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
CATROOT_GUID = "{F750E6C3-38EE-11D1-85E5-00C04FC295EE}"
CATROOT = os.path.join(SYSTEM32, "CatRoot", CATROOT_GUID)
POWERSHELL = os.path.join(SYSTEM32, "WindowsPowerShell", "v1.0", "powershell.exe")

# Small System32 files that carry an embedded "Microsoft Windows" signature
# on Windows 10/11 (each is checked by the oracle before it is used)
EMBEDDED_CANDIDATES = ("sfc.dll", "rnr20.dll", "bootstr.dll", "hal.dll", "pcwum.dll", "setupetw.dll",
                       "uxlibres.dll", "spwizres.dll")
# Small System32 files signed through a catalog only
CATALOG_CANDIDATES = ("hostname.exe", "sort.exe", "where.exe", "choice.exe", "clip.exe", "whoami.exe")
# A catalog larger than this is not copied into a test CatRoot (speed)
MAX_CATALOG_BYTES = 8 * 1024 * 1024

WINDOWS_SIGNER = "Microsoft Windows"
WINDOWS_COMPONENT_EKU = "1.3.6.1.4.1.311.10.3.6"
TRUST_E_BAD_DIGEST = "invalid:TRUST_E_BAD_DIGEST"

# The columns of authenticode_signatures (the design, 2.4.1),
# plus file_sha256 (the lead's brief: "the hash of the file")
IDENTITY = ("file_path", "file_size", "file_modified", "volume_serial", "file_reference")
EVIDENCE = ("signature_kind", "status", "signer_subject", "signer_issuer", "signer_thumbprint", "root_subject",
            "has_windows_component_eku", "signing_time", "catalog_path", "verified_by")
COLUMNS = IDENTITY + ("file_sha256",) + EVIDENCE + ("parsed_at",)
# What live and offline must agree on for an embedded signature
AGREE = ("signature_kind", "status", "signer_subject", "signer_issuer", "signer_thumbprint", "root_subject",
         "has_windows_component_eku", "signing_time", "file_sha256", "file_size")
NAIVE_UTC = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"


class Missing(Exception):
    """A fixture source this machine does not have: the test skips."""


# ---------------------------------------------------------------- PE helpers
def pe_security_dir(path):
    """(offset, size) of the PE certificate table, (0, 0) when none, None
    when the file is not a PE."""
    with open(path, "rb") as f:
        b = f.read(4096)
    if b[:2] != b"MZ" or len(b) < 0x40:
        return None
    pe = struct.unpack_from("<I", b, 0x3C)[0]
    if b[pe:pe + 4] != b"PE\0\0":
        return None
    opt = pe + 24
    magic = struct.unpack_from("<H", b, opt)[0]
    dd = opt + (96 if magic == 0x10B else 112)
    return struct.unpack_from("<II", b, dd + 8 * 4)


def first_section_offset(path):
    """The file offset of the first section's raw data."""
    with open(path, "rb") as f:
        b = f.read(4096)
    pe = struct.unpack_from("<I", b, 0x3C)[0]
    nsec = struct.unpack_from("<H", b, pe + 6)[0]
    opt_size = struct.unpack_from("<H", b, pe + 20)[0]
    sec = pe + 24 + opt_size
    offsets = []
    for i in range(nsec):
        raw_size, raw_ptr = struct.unpack_from("<II", b, sec + 40 * i + 16)
        if raw_size and raw_ptr:
            offsets.append(raw_ptr)
    return min(offsets)


def tiny_pe(tag):
    """A minimal valid x64 PE (one .text section that returns), with no
    certificate table; `tag` (bytes) goes into the body so its hash is new."""
    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)
    coff = struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, 240, 0x0022)
    opt = struct.pack("<HBBIIIIIQIIHHHHHHIIIIHHQQQQII",
                      0x20B, 14, 0, 0x200, 0, 0, 0x1000, 0x1000, 0x140000000, 0x1000, 0x200,
                      6, 0, 0, 0, 6, 0, 0, 0x2000, 0x200, 0, 3, 0x8160,
                      0x100000, 0x1000, 0x100000, 0x1000, 0, 16) + bytes(128)
    sect = struct.pack("<8sIIIIIIHHI", b".text", 0x10, 0x1000, 0x200, 0x200, 0, 0, 0, 0, 0x60000020)
    head = bytes(dos) + b"PE\0\0" + coff + opt + sect
    head += bytes(0x200 - len(head))
    body = (b"\xC3" + tag)[:0x200]
    body += bytes(0x200 - len(body))
    return head + body


# ---------------------------------------------------------------- the oracle
_PS = r"""
$ErrorActionPreference = 'Stop'
function Describe($c) {
  if ($c -eq $null) { return $null }
  $c2 = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $c
  $eku = @()
  foreach ($e in $c2.Extensions) { if ($e.Oid.Value -eq '2.5.29.37') { foreach ($u in $e.EnhancedKeyUsages) { $eku += $u.Value } } }
  $ch = New-Object System.Security.Cryptography.X509Certificates.X509Chain
  $ch.ChainPolicy.RevocationMode = 'NoCheck'
  [void]$ch.Build($c2)
  $root = ''
  if ($ch.ChainElements.Count -gt 0) { $root = $ch.ChainElements[$ch.ChainElements.Count - 1].Certificate.GetNameInfo('SimpleName', $false) }
  return [ordered]@{
    subject = $c2.GetNameInfo('SimpleName', $false);
    issuer = $c2.GetNameInfo('SimpleName', $true);
    thumbprint = $c2.Thumbprint;
    eku = @($eku);
    root = $root;
    not_before = $c2.NotBefore.ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss');
    not_after = $c2.NotAfter.ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss')
  }
}
$out = @()
foreach ($p in $args) {
  $emb = $null
  try { $emb = Describe ([System.Security.Cryptography.X509Certificates.X509Certificate]::CreateFromSignedFile($p)) } catch { $emb = $null }
  $s = Get-AuthenticodeSignature -LiteralPath $p
  $out += [pscustomobject][ordered]@{
    path = $p; embedded = $emb; status = [string]$s.Status; type = [string]$s.SignatureType;
    signer = (Describe $s.SignerCertificate); timestamped = ($s.TimeStamperCertificate -ne $null)
  }
}
ConvertTo-Json -InputObject @($out) -Depth 6 -Compress
"""


def ask_windows(paths, workdir):
    """{path: what Windows says of it} for every path, in one PowerShell."""
    if not os.path.isfile(POWERSHELL):
        raise Missing("Windows PowerShell is not at %s" % POWERSHELL)
    script = os.path.join(workdir, "ram48_r1_oracle.ps1")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_PS)
    proc = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", script] + list(paths),
                          capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise Missing("the PowerShell oracle failed: %s" % proc.stderr.decode("utf-8", "replace")[:400])
    data = json.loads(proc.stdout.decode("utf-8-sig", "replace").strip() or "[]")
    if isinstance(data, dict):
        data = [data]
    return {d["path"]: d for d in data}


class _CatalogInfo(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("wszCatalogFile", ctypes.c_wchar * 260)]


def catalog_of(path):
    """The first catalog file Windows finds for `path` by its hash
    (CryptCATAdmin), '' when none."""
    found = catalogs_of(path)
    return found[0] if found else ""


def catalogs_of(path):
    """Every catalog file Windows finds for `path` by its hash (SHA-256
    catalogs first, then SHA-1), in Windows' order, [] when none."""
    import msvcrt
    w = ctypes.WinDLL("wintrust", use_last_error=True)
    HANDLE = ctypes.c_void_p
    w.CryptCATAdminAcquireContext2.argtypes = [ctypes.POINTER(HANDLE), ctypes.c_void_p, ctypes.c_wchar_p,
                                               ctypes.c_void_p, ctypes.c_uint32]
    w.CryptCATAdminAcquireContext2.restype = ctypes.c_int
    w.CryptCATAdminCalcHashFromFileHandle2.argtypes = [HANDLE, HANDLE, ctypes.POINTER(ctypes.c_uint32),
                                                       ctypes.c_void_p, ctypes.c_uint32]
    w.CryptCATAdminCalcHashFromFileHandle2.restype = ctypes.c_int
    w.CryptCATAdminEnumCatalogFromHash.argtypes = [HANDLE, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                                   ctypes.POINTER(HANDLE)]
    w.CryptCATAdminEnumCatalogFromHash.restype = HANDLE
    w.CryptCATCatalogInfoFromContext.argtypes = [HANDLE, ctypes.POINTER(_CatalogInfo), ctypes.c_uint32]
    w.CryptCATCatalogInfoFromContext.restype = ctypes.c_int
    w.CryptCATAdminReleaseCatalogContext.argtypes = [HANDLE, HANDLE, ctypes.c_uint32]
    w.CryptCATAdminReleaseContext.argtypes = [HANDLE, ctypes.c_uint32]
    found = []
    for alg in ("SHA256", None):
        admin = HANDLE()
        if not w.CryptCATAdminAcquireContext2(ctypes.byref(admin), None, alg, None, 0):
            continue
        try:
            with open(path, "rb") as f:
                h = HANDLE(msvcrt.get_osfhandle(f.fileno()))
                size = ctypes.c_uint32(0)
                w.CryptCATAdminCalcHashFromFileHandle2(admin, h, ctypes.byref(size), None, 0)
                if not size.value:
                    continue
                buf = (ctypes.c_ubyte * size.value)()
                if not w.CryptCATAdminCalcHashFromFileHandle2(admin, h, ctypes.byref(size), buf, 0):
                    continue
            prev = HANDLE()
            while True:
                info = w.CryptCATAdminEnumCatalogFromHash(admin, buf, size, 0, ctypes.byref(prev))
                if not info:
                    break
                prev = HANDLE(info)
                ci = _CatalogInfo()
                ci.cbStruct = ctypes.sizeof(_CatalogInfo)
                if w.CryptCATCatalogInfoFromContext(info, ctypes.byref(ci), 0) and ci.wszCatalogFile not in found:
                    found.append(ci.wszCatalogFile)
            # the enumeration frees each previous context itself; the last
            # one is left to the process (a test oracle, one handle)
        finally:
            w.CryptCATAdminReleaseContext(admin, 0)
    return found


def volume_serial(path):
    """The 32-bit serial of the volume holding `path`, as Windows' `vol` and
    Prefetch's volume records give it ("%08X")."""
    w = ctypes.WinDLL("kernel32", use_last_error=True)
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    serial = ctypes.c_uint32(0)
    if not w.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial), None, None, None, 0):
        raise Missing("GetVolumeInformationW failed for %s" % root)
    return "%08X" % serial.value


# ---------------------------------------------------------------- the set
def _third_party_sources():
    out = []
    base = getattr(sys, "base_prefix", "") or ""
    for name in ("python.exe", "python3.dll", "pythonw.exe"):
        out.append(os.path.join(base, name))
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    out += [os.path.join(pf, "Git", "cmd", "git.exe"), os.path.join(pf, "Git", "bin", "git.exe"),
            os.path.join(pf, "nodejs", "node.exe")]
    w = shutil.which("git")
    if w:
        out.append(w)
    return [p for p in out if p and os.path.isfile(p)]


def stat_identity(path):
    """What os.stat says of the file: the identity the row must carry."""
    st = os.stat(path)
    # whole seconds from the integer nanoseconds (a float can land a hair
    # under the second), truncated as format_forensic_timestamp does
    mtime = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=st.st_mtime_ns // 1_000_000_000)
    return {"file_size": st.st_size, "file_modified": mtime.strftime("%Y-%m-%d %H:%M:%S"),
            "volume_serial": volume_serial(path), "file_reference": st.st_ino}


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(workdir):
    """The fixture set in `workdir`: {"files": {kind: path}, "sources":
    {kind: source path}, "oracle": {kind: what Windows says},
    "catalog_path": the catalog Windows names for `catalog`,
    "missing": {kind: reason}}. A kind whose source this machine lacks is
    in "missing" and not in "files"."""
    if os.name != "nt":
        raise Missing("Authenticode needs Windows")
    os.makedirs(workdir, exist_ok=True)
    missing, sources = {}, {}

    emb = [os.path.join(SYSTEM32, n) for n in EMBEDDED_CANDIDATES]
    cat = [os.path.join(SYSTEM32, n) for n in CATALOG_CANDIDATES]
    emb = [p for p in emb if os.path.isfile(p) and (pe_security_dir(p) or (0, 0))[1]]
    cat = [p for p in cat if os.path.isfile(p) and pe_security_dir(p) == (0, 0)]
    third = [p for p in _third_party_sources() if (pe_security_dir(p) or (0, 0))[1]]
    said = ask_windows(emb + cat + third, workdir)

    def pick(kind, cands, ok, why):
        for p in cands:
            d = said.get(p)
            if d and ok(d):
                sources[kind] = p
                return
        missing[kind] = why

    pick("windows", emb, lambda d: d.get("embedded") and d["embedded"]["subject"] == WINDOWS_SIGNER
         and d["status"] == "Valid",
         "no small System32 file with an embedded 'Microsoft Windows' signature (%s)" % ", ".join(EMBEDDED_CANDIDATES))
    # a serviced file is in several catalogs (one per cumulative update):
    # each is small enough to copy into a test CatRoot
    pick("catalog", cat, lambda d: not d.get("embedded") and d["status"] == "Valid" and d["type"] == "Catalog"
         and d.get("signer") and d["signer"]["subject"] == WINDOWS_SIGNER and catalogs_of(d["path"])
         and sum(os.path.getsize(c) for c in catalogs_of(d["path"])) <= MAX_CATALOG_BYTES,
         "no small System32 file signed through catalogs of at most %d bytes in all (%s)"
         % (MAX_CATALOG_BYTES, ", ".join(CATALOG_CANDIDATES)))
    pick("thirdparty", third, lambda d: d.get("embedded") and d["status"] == "Valid"
         and not d["embedded"]["subject"].lower().startswith("microsoft"),
         "no embedded-signed non-Microsoft binary (Python's, Git's or Node's) on this machine")

    files = {}
    for kind, src in sources.items():
        dst = os.path.join(workdir, kind, os.path.basename(src))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        files[kind] = dst

    up = os.path.join(workdir, "unsigned", "ram48tiny.exe")
    os.makedirs(os.path.dirname(up), exist_ok=True)
    with open(up, "wb") as f:
        f.write(tiny_pe(b"RAM48-R1 " + uuid.uuid4().hex.encode("ascii")))
    files["unsigned"] = up

    if "windows" in files:
        bp = os.path.join(workdir, "broken", os.path.basename(files["windows"]))
        os.makedirs(os.path.dirname(bp), exist_ok=True)
        shutil.copy2(files["windows"], bp)
        at = first_section_offset(bp) + 0x10
        with open(bp, "r+b") as f:
            f.seek(at)
            b = f.read(1)
            f.seek(at)
            f.write(bytes([b[0] ^ 0xFF]))
        files["broken"] = bp
    else:
        missing["broken"] = "needs the embedded Windows-signed file: " + missing.get("windows", "")

    # the "named like Windows, in a temp folder, signed by someone else" file
    if "thirdparty" in files:
        imp = os.path.join(workdir, "Temp", "svchost.exe")
        os.makedirs(os.path.dirname(imp), exist_ok=True)
        shutil.copy2(files["thirdparty"], imp)
        files["impostor"] = imp
    else:
        missing["impostor"] = "needs the third-party signed file: " + missing.get("thirdparty", "")

    oracle = ask_windows(list(files.values()), workdir)
    oracle = {k: oracle.get(p) for k, p in files.items()}
    if "broken" in files and (oracle.get("broken") or {}).get("status") != "HashMismatch":
        missing["broken"] = "Windows did not call the flipped copy HashMismatch: %r" % (oracle.get("broken") or {}).get("status")
        files.pop("broken")
    if "unsigned" in files and (oracle.get("unsigned") or {}).get("status") != "NotSigned":
        missing["unsigned"] = "Windows did not call the tiny PE NotSigned: %r" % (oracle.get("unsigned") or {}).get("status")
        files.pop("unsigned")
    catalogs = catalogs_of(files["catalog"]) if "catalog" in files else []
    if "catalog" in files and not catalogs:
        missing["catalog"] = "CryptCATAdmin found no catalog for %s" % sources.get("catalog")
        files.pop("catalog")
    # what Windows says of each catalog's own signature: {normcase(path): ...}
    cat_said = ask_windows(catalogs, workdir) if catalogs else {}
    catalog_oracle = {os.path.normcase(p): cat_said.get(p) for p in catalogs}
    return {"files": files, "sources": sources, "oracle": oracle,
            "catalog_path": catalogs[0] if catalogs else "", "catalogs": catalogs,
            "catalog_oracle": catalog_oracle, "missing": missing}


def catalog_signer(fx, catalog_path):
    """What Windows says of the signature of one of the catalog file's
    catalogs, by its path or its file name; None when it is not one."""
    co = fx["catalog_oracle"]
    d = co.get(os.path.normcase(str(catalog_path or "")))
    if d is None:
        names = [k for k in co if os.path.basename(k) == os.path.normcase(os.path.basename(str(catalog_path or "")))]
        d = co[names[0]] if len(names) == 1 else None
    return d


def decoy_catalog(exclude):
    """A small real catalog under CatRoot that is none of `exclude` (the
    catalogs holding the file), '' when none: a wrong catalog for the
    offline lookup to pass over."""
    if not os.path.isdir(CATROOT):
        return ""
    ex = set(os.path.normcase(os.path.basename(p)) for p in exclude)
    best = ""
    for n in sorted(os.listdir(CATROOT)):
        p = os.path.join(CATROOT, n)
        if not n.lower().endswith(".cat") or os.path.normcase(n) in ex:
            continue
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        if 4096 < size < 64 * 1024:
            best = p
            break
    return best
