"""Authenticode signer collector (live): who signed a file, as Windows says.

One row per file in
authenticode_signatures (Target_Artifacts/authenticode.db):

  * WinVerifyTrust (WINTRUST_ACTION_GENERIC_VERIFY_V2) on the file first.
    Only when the file has no embedded signature are the catalogs asked:
    CryptCATAdminCalcHashFromFileHandle2 + CryptCATAdminEnumCatalogFromHash
    (SHA-256 catalogs, then SHA-1), then WinVerifyTrust on that member of
    the catalog. So a System32 file that is also in a catalog records its
    own embedded signer.
  * The signer, its issuer and the root come from the trust provider's own
    chain (WTHelperProvDataFromStateData, WTHelperGetProvSignerFromChain),
    named as Windows names them (CertGetNameString, simple display name:
    Explorer's "Name of signer"). The thumbprint is the SHA-1 of the signer
    certificate. The signing time is the counter-signer's.
  * Revocation is not checked at all (WTD_REVOKE_NONE and
    WTD_REVOCATION_CHECK_NONE), and WTD_CACHE_ONLY_URL_RETRIEVAL keeps chain
    building off the network: the collector never fetches a CRL, OCSP
    answer or issuer certificate. A good signature is `valid`, not
    `revocation_not_checked`; the row carries no verdict ("signed by
    Microsoft Windows" is derived by UBA from signer_subject and status).

The table, its identity, the writer and the status names are shared with the
offline parser (offline_parsers/offline_Authenticode_Claw.py), which reads
the same evidence from the file's bytes. Standard library only (ctypes).
"""
import ctypes
import hashlib
import logging
import os
import sys

logger = logging.getLogger(__name__)

_here = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_here), os.path.join(_here, "offline_parsers")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from Artifacts_Collectors.offline_parsers import offline_Authenticode_Claw as _shared
except ImportError:                     # imported by its bare name
    import offline_Authenticode_Claw as _shared

TABLE = _shared.TABLE
DB_NAME = _shared.DB_NAME
COLUMNS = _shared.COLUMNS
IDENTITY = _shared.IDENTITY
VERIFIED_BY = "wintrust"

TRUST_E_NOSIGNATURE = 0x800B0100
TRUST_E_SUBJECT_FORM_UNKNOWN = 0x800B0003
TRUST_E_PROVIDER_UNKNOWN = 0x800B0001
CERT_E_UNTRUSTEDROOT = 0x800B0109
REVOCATION_UNCHECKED = (0x80092012, 0x80092013)   # CRYPT_E_NO_REVOCATION_CHECK, _REVOCATION_OFFLINE

# ------------------------------------------------------------------ Win32
_HANDLE = ctypes.c_void_p
_DWORD = ctypes.c_uint32


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(d1, d2, d3, d4):
    g = _GUID(d1, d2, d3)
    g.Data4[:] = d4
    return g


# {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
WINTRUST_ACTION_GENERIC_VERIFY_V2 = (0x00AAC56B, 0xCD44, 0x11D0, (0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))


class _FileInfo(ctypes.Structure):
    _fields_ = [("cbStruct", _DWORD), ("pcwszFilePath", ctypes.c_wchar_p), ("hFile", _HANDLE),
                ("pgKnownSubject", ctypes.c_void_p)]


class _CatalogInfoWT(ctypes.Structure):
    _fields_ = [("cbStruct", _DWORD), ("dwCatalogVersion", _DWORD), ("pcwszCatalogFilePath", ctypes.c_wchar_p),
                ("pcwszMemberTag", ctypes.c_wchar_p), ("pcwszMemberFilePath", ctypes.c_wchar_p),
                ("hMemberFile", _HANDLE), ("pbCalculatedFileHash", ctypes.c_void_p),
                ("cbCalculatedFileHash", _DWORD), ("pcCatalogContext", ctypes.c_void_p),
                ("hCatAdmin", _HANDLE)]


class _TrustData(ctypes.Structure):
    _fields_ = [("cbStruct", _DWORD), ("pPolicyCallbackData", ctypes.c_void_p),
                ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", _DWORD), ("fdwRevocationChecks", _DWORD),
                ("dwUnionChoice", _DWORD), ("pInfo", ctypes.c_void_p), ("dwStateAction", _DWORD),
                ("hWVTStateData", _HANDLE), ("pwszURLReference", ctypes.c_wchar_p), ("dwProvFlags", _DWORD),
                ("dwUIContext", _DWORD), ("pSignatureSettings", ctypes.c_void_p)]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", _DWORD), ("dwHighDateTime", _DWORD)]


class _ProvSigner(ctypes.Structure):
    pass


_ProvSigner._fields_ = [("cbStruct", _DWORD), ("sftVerifyAsOf", _FILETIME), ("csCertChain", _DWORD),
                        ("pasCertChain", ctypes.c_void_p), ("dwSignerType", _DWORD),
                        ("psSigner", ctypes.c_void_p), ("dwError", _DWORD), ("csCounterSigners", _DWORD),
                        ("pasCounterSigners", ctypes.POINTER(_ProvSigner)), ("pChainContext", ctypes.c_void_p)]


class _ProvCert(ctypes.Structure):
    _fields_ = [("cbStruct", _DWORD), ("pCert", ctypes.c_void_p)]


class _CertContext(ctypes.Structure):
    _fields_ = [("dwCertEncodingType", _DWORD), ("pbCertEncoded", ctypes.POINTER(ctypes.c_ubyte)),
                ("cbCertEncoded", _DWORD), ("pCertInfo", ctypes.c_void_p), ("hCertStore", _HANDLE)]


class _EnhKeyUsage(ctypes.Structure):
    _fields_ = [("cUsageIdentifier", _DWORD), ("rgpszUsageIdentifier", ctypes.POINTER(ctypes.c_char_p))]


class _CatalogInfo(ctypes.Structure):
    _fields_ = [("cbStruct", _DWORD), ("wszCatalogFile", ctypes.c_wchar * 260)]


WTD_UI_NONE = 2
WTD_REVOKE_NONE = 0
WTD_CHOICE_FILE = 1
WTD_CHOICE_CATALOG = 2
WTD_STATEACTION_VERIFY = 1
WTD_STATEACTION_CLOSE = 2
WTD_REVOCATION_CHECK_NONE = 0x10
WTD_CACHE_ONLY_URL_RETRIEVAL = 0x1000
CERT_NAME_SIMPLE_DISPLAY_TYPE = 4
CERT_NAME_ISSUER_FLAG = 1
CERT_FIND_EXT_ONLY_ENHKEY_USAGE_FLAG = 2

_API = {}


def _api():
    """wintrust and crypt32, loaded once, with their signatures."""
    if _API:
        return _API
    wt = ctypes.WinDLL("wintrust", use_last_error=True)
    c32 = ctypes.WinDLL("crypt32", use_last_error=True)
    wt.WinVerifyTrust.argtypes = [_HANDLE, ctypes.POINTER(_GUID), ctypes.POINTER(_TrustData)]
    wt.WinVerifyTrust.restype = ctypes.c_long
    wt.WTHelperProvDataFromStateData.argtypes = [_HANDLE]
    wt.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
    wt.WTHelperGetProvSignerFromChain.argtypes = [ctypes.c_void_p, _DWORD, ctypes.c_int, _DWORD]
    wt.WTHelperGetProvSignerFromChain.restype = ctypes.POINTER(_ProvSigner)
    wt.WTHelperGetProvCertFromChain.argtypes = [ctypes.POINTER(_ProvSigner), _DWORD]
    wt.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(_ProvCert)
    wt.CryptCATAdminAcquireContext2.argtypes = [ctypes.POINTER(_HANDLE), ctypes.c_void_p, ctypes.c_wchar_p,
                                                ctypes.c_void_p, _DWORD]
    wt.CryptCATAdminAcquireContext2.restype = ctypes.c_int
    wt.CryptCATAdminCalcHashFromFileHandle2.argtypes = [_HANDLE, _HANDLE, ctypes.POINTER(_DWORD),
                                                        ctypes.c_void_p, _DWORD]
    wt.CryptCATAdminCalcHashFromFileHandle2.restype = ctypes.c_int
    wt.CryptCATAdminEnumCatalogFromHash.argtypes = [_HANDLE, ctypes.c_void_p, _DWORD, _DWORD,
                                                    ctypes.POINTER(_HANDLE)]
    wt.CryptCATAdminEnumCatalogFromHash.restype = _HANDLE
    wt.CryptCATCatalogInfoFromContext.argtypes = [_HANDLE, ctypes.POINTER(_CatalogInfo), _DWORD]
    wt.CryptCATCatalogInfoFromContext.restype = ctypes.c_int
    wt.CryptCATAdminReleaseCatalogContext.argtypes = [_HANDLE, _HANDLE, _DWORD]
    wt.CryptCATAdminReleaseCatalogContext.restype = ctypes.c_int
    wt.CryptCATAdminReleaseContext.argtypes = [_HANDLE, _DWORD]
    wt.CryptCATAdminReleaseContext.restype = ctypes.c_int
    c32.CertGetNameStringW.argtypes = [ctypes.c_void_p, _DWORD, _DWORD, ctypes.c_void_p, ctypes.c_wchar_p, _DWORD]
    c32.CertGetNameStringW.restype = _DWORD
    c32.CertGetEnhancedKeyUsage.argtypes = [ctypes.c_void_p, _DWORD, ctypes.c_void_p, ctypes.POINTER(_DWORD)]
    c32.CertGetEnhancedKeyUsage.restype = ctypes.c_int
    _API.update(wt=wt, c32=c32)
    return _API


# ------------------------------------------------------------------ certificates
def _name(pcert, issuer=False):
    c32 = _api()["c32"]
    flags = CERT_NAME_ISSUER_FLAG if issuer else 0
    n = c32.CertGetNameStringW(pcert, CERT_NAME_SIMPLE_DISPLAY_TYPE, flags, None, None, 0)
    if n <= 1:
        return ""
    buf = ctypes.create_unicode_buffer(n)
    c32.CertGetNameStringW(pcert, CERT_NAME_SIMPLE_DISPLAY_TYPE, flags, None, buf, n)
    return buf.value


def _thumbprint(pcert):
    ctx = ctypes.cast(pcert, ctypes.POINTER(_CertContext)).contents
    return hashlib.sha1(ctypes.string_at(ctx.pbCertEncoded, ctx.cbCertEncoded)).hexdigest().upper()


def _eku(pcert):
    c32 = _api()["c32"]
    size = _DWORD(0)
    if not c32.CertGetEnhancedKeyUsage(pcert, CERT_FIND_EXT_ONLY_ENHKEY_USAGE_FLAG, None, ctypes.byref(size)) \
            or not size.value:
        return []
    buf = ctypes.create_string_buffer(size.value)
    if not c32.CertGetEnhancedKeyUsage(pcert, CERT_FIND_EXT_ONLY_ENHKEY_USAGE_FLAG, buf, ctypes.byref(size)):
        return []
    u = ctypes.cast(buf, ctypes.POINTER(_EnhKeyUsage)).contents
    return [u.rgpszUsageIdentifier[i].decode("ascii", "replace") for i in range(u.cUsageIdentifier)]


def _filetime_text(ft):
    v = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    if not v:
        return ""
    import datetime
    return _shared.utc_text(datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=v // 10))


def _signer_evidence(state):
    """The signer columns from the trust provider's state after a verify:
    signer, issuer, thumbprint, root, EKU and the counter-signer's time."""
    wt = _api()["wt"]
    ev = {"signer_subject": "", "signer_issuer": "", "signer_thumbprint": "", "root_subject": "",
          "has_windows_component_eku": 0, "signing_time": ""}
    if not state:
        return ev
    prov = wt.WTHelperProvDataFromStateData(state)
    if not prov:
        return ev
    sgnr = wt.WTHelperGetProvSignerFromChain(prov, 0, False, 0)
    if not sgnr:
        return ev
    s = sgnr.contents
    if s.csCertChain:
        leaf = wt.WTHelperGetProvCertFromChain(sgnr, 0)
        if leaf and leaf.contents.pCert:
            pc = leaf.contents.pCert
            ev["signer_subject"] = _name(pc)
            ev["signer_issuer"] = _name(pc, issuer=True)
            ev["signer_thumbprint"] = _thumbprint(pc)
            ev["has_windows_component_eku"] = 1 if _shared.WINDOWS_COMPONENT_EKU in _eku(pc) else 0
        top = wt.WTHelperGetProvCertFromChain(sgnr, s.csCertChain - 1)
        if top and top.contents.pCert:
            ev["root_subject"] = _name(top.contents.pCert)
    if s.csCounterSigners and s.pasCounterSigners:
        ev["signing_time"] = _filetime_text(s.pasCounterSigners[0].sftVerifyAsOf)
    return ev


# ------------------------------------------------------------------ verify
def _trust(choice, info):
    """WinVerifyTrust with no UI and no revocation fetch: (code, evidence)."""
    wt = _api()["wt"]
    data = _TrustData()
    data.cbStruct = ctypes.sizeof(_TrustData)
    data.dwUIChoice = WTD_UI_NONE
    data.fdwRevocationChecks = WTD_REVOKE_NONE
    data.dwUnionChoice = choice
    data.pInfo = ctypes.cast(ctypes.pointer(info), ctypes.c_void_p)
    data.dwStateAction = WTD_STATEACTION_VERIFY
    data.dwProvFlags = WTD_REVOCATION_CHECK_NONE | WTD_CACHE_ONLY_URL_RETRIEVAL
    action = _guid(*WINTRUST_ACTION_GENERIC_VERIFY_V2)
    code = wt.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data)) & 0xFFFFFFFF
    try:
        ev = _signer_evidence(data.hWVTStateData)
    finally:
        data.dwStateAction = WTD_STATEACTION_CLOSE
        wt.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(data))
    return code, ev


def _status(code):
    if code == 0:
        return "valid"
    if code == CERT_E_UNTRUSTEDROOT:
        return "untrusted_root"
    if code in REVOCATION_UNCHECKED:
        return "revocation_not_checked"
    return _shared.code_name(code)


def _catalog_hits(path):
    """[(algorithm, hash bytes, catalog path)] Windows finds for the file:
    SHA-256 catalogs first, then SHA-1, in Windows' order."""
    import msvcrt
    wt = _api()["wt"]
    hits = []
    for alg in ("SHA256", None):
        admin = _HANDLE()
        if not wt.CryptCATAdminAcquireContext2(ctypes.byref(admin), None, alg, None, 0):
            continue
        try:
            with open(path, "rb") as f:
                h = _HANDLE(msvcrt.get_osfhandle(f.fileno()))
                size = _DWORD(0)
                wt.CryptCATAdminCalcHashFromFileHandle2(admin, h, ctypes.byref(size), None, 0)
                if not size.value:
                    continue
                buf = (ctypes.c_ubyte * size.value)()
                if not wt.CryptCATAdminCalcHashFromFileHandle2(admin, h, ctypes.byref(size), buf, 0):
                    continue
            digest = bytes(buf)
            prev = _HANDLE()
            while True:
                info = wt.CryptCATAdminEnumCatalogFromHash(admin, buf, size, 0, ctypes.byref(prev))
                if not info:
                    break               # the enumeration released the last one itself
                prev = _HANDLE(info)
                ci = _CatalogInfo()
                ci.cbStruct = ctypes.sizeof(_CatalogInfo)
                if wt.CryptCATCatalogInfoFromContext(info, ctypes.byref(ci), 0):
                    if all(c != ci.wszCatalogFile for _a, _d, c in hits):
                        hits.append((alg, digest, ci.wszCatalogFile))
        finally:
            wt.CryptCATAdminReleaseContext(admin, 0)
    return hits


def _verify_catalog_member(path, alg, digest, catalog):
    """WinVerifyTrust on the file as a member of `catalog`."""
    wt = _api()["wt"]
    admin = _HANDLE()
    if not wt.CryptCATAdminAcquireContext2(ctypes.byref(admin), None, alg, None, 0):
        return ctypes.get_last_error() or 0x80096001, None
    try:
        hbuf = (ctypes.c_ubyte * len(digest)).from_buffer_copy(digest)
        info = _CatalogInfoWT()
        info.cbStruct = ctypes.sizeof(_CatalogInfoWT)
        info.pcwszCatalogFilePath = catalog
        info.pcwszMemberTag = digest.hex().upper()
        info.pcwszMemberFilePath = os.path.abspath(path)
        info.pbCalculatedFileHash = ctypes.cast(hbuf, ctypes.c_void_p)
        info.cbCalculatedFileHash = len(digest)
        info.hCatAdmin = admin
        return _trust(WTD_CHOICE_CATALOG, info)
    finally:
        wt.CryptCATAdminReleaseContext(admin, 0)


def verify_file(path):
    """Every column of authenticode_signatures for one file, as Windows
    reports it (verified_by 'wintrust')."""
    row = _shared.identity_of(path)
    row.update(_shared.blank_evidence(VERIFIED_BY))
    with _shared._Mapped(path) as mm:
        row["file_sha256"] = _shared.sha256_of(mm)
        lay = _shared.pe_layout(mm)
        has_table = bool(lay and lay["cert_size"])
    info = _FileInfo()
    info.cbStruct = ctypes.sizeof(_FileInfo)
    info.pcwszFilePath = os.path.abspath(path)
    code, ev = _trust(WTD_CHOICE_FILE, info)
    no_embedded = (not has_table and code in (TRUST_E_NOSIGNATURE, TRUST_E_SUBJECT_FORM_UNKNOWN,
                                              TRUST_E_PROVIDER_UNKNOWN))
    if not no_embedded:
        row.update(ev)
        row.update(signature_kind="embedded", status=_status(code))
    else:
        row.update(_by_catalog(path))
    row["parsed_at"] = _shared.utc_now()
    return row


def _by_catalog(path):
    hits = _catalog_hits(path)
    if not hits:
        return {"signature_kind": "none", "status": "unsigned"}
    first = None
    for alg, digest, catalog in hits:
        code, ev = _verify_catalog_member(path, alg, digest, catalog)
        out = dict(ev or {})
        out.update(signature_kind="catalog", status=_status(code), catalog_path=catalog)
        if code == 0:
            return out
        first = first or out
    return first


def collect(paths, db_path):
    """Verify the files with Windows and write the new rows to
    authenticode_signatures in `db_path` (utils.dedupe_insert: a re-parse
    adds only new rows). Returns Tally.as_result()."""
    return _shared.collect_with(verify_file, paths, db_path, "Authenticode")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Authenticode signer (live) -> authenticode_signatures")
    ap.add_argument("db_path")
    ap.add_argument("paths", nargs="+")
    a = ap.parse_args()
    res = collect(a.paths, a.db_path)
    print("[OK] %d records, %d new, %d already there" % (res["records"], res["inserted"], res["duplicates"]))
