"""Offline Authenticode signer: who signed a file, read from its bytes alone.

The live collector
(Artifacts_Collectors/Authenticode_Claw.py) asks Windows; this one runs where
Windows cannot be asked - a forensic image, a collected folder, the server's
parse child on Linux - so it never calls a Windows trust API:

  * a small PE reader: the optional header, the data directories and the
    certificate table;
  * the Authenticode PE hash: the whole file without the checksum, the
    certificate-table directory entry and the certificate table;
  * a minimal DER reader for PKCS#7 SignedData, SignerInfo, the catalog's
    certificate trust list and the timestamps;
  * `cryptography` (already shipped) for X.509 and the signature checks.

Its limits, recorded in the row rather than guessed:

  * trust ends at the roots shipped below as data (Microsoft's production
    roots). A chain that ends anywhere else is `untrusted_root`, with no
    root named - never `valid` on a guess;
  * with no embedded signature and no CatRoot folder, it cannot tell a
    catalog-signed file from an unsigned one: `signature_kind = unknown`,
    `status = catalog_unverified_offline`, and no signer;
  * revocation is never checked.

The chain is built and judged as a chain builder must: every issuer is a CA
(basicConstraints cA, its pathLen, keyCertSign), every certificate is inside
its validity at the signing time, and the signer carries the code-signing
EKU. The signing time is a timestamp's only when that timestamp verifies:
its own signature, its digest over this signature, and its TSA's chain to a
shipped root with the time-stamping EKU. Otherwise the signature is judged
at the parse time. MD5 never makes a signature valid. A file is hashed in
chunks, never read whole.

The table, its identity and the writer are shared with the live collector,
which imports them from here (this module is the platform-neutral one).
"""
import base64
import datetime
import hashlib
import logging
import mmap
import os
import sqlite3
import struct
import sys

logger = logging.getLogger(__name__)

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(os.path.dirname(_here))
if _root not in sys.path:
    sys.path.insert(0, _root)

from utils.dedupe_insert import Tally, ensure_identity_index, insert_new, row_exists  # noqa: E402

# ------------------------------------------------------------------ the table
TABLE = "authenticode_signatures"
DB_NAME = "authenticode.db"
VERIFIED_BY = "offline_pkcs7"

# The file as it was verified: a changed file gets a new row, an unchanged
# one is never verified twice
IDENTITY = ("file_path", "file_size", "file_modified", "volume_serial", "file_reference")
EVIDENCE = ("signature_kind", "status", "signer_subject", "signer_issuer", "signer_thumbprint", "root_subject",
            "has_windows_component_eku", "signing_time", "catalog_path", "verified_by")
COLUMNS = IDENTITY + ("file_sha256",) + EVIDENCE + ("parsed_at",)

# file_reference is TEXT: a 64-bit NTFS reference (sequence number in the
# high 16 bits) can pass a signed 64-bit integer, which SQLite would turn
# into a lossy REAL
_TYPES = {"file_size": "INTEGER", "has_windows_component_eku": "INTEGER"}
SCHEMA = "CREATE TABLE IF NOT EXISTS %s (%s)" % (
    TABLE, ", ".join("%s %s" % (c, _TYPES.get(c, "TEXT")) for c in COLUMNS))

WINDOWS_COMPONENT_EKU = "1.3.6.1.4.1.311.10.3.6"

# The HRESULTs a signature check gives, by the name the status records
# (invalid:<name>). Shared with the live collector.
CODE_NAMES = {
    0x800B0100: "TRUST_E_NOSIGNATURE",
    0x80096010: "TRUST_E_BAD_DIGEST",
    0x800B0109: "CERT_E_UNTRUSTEDROOT",
    0x800B0101: "CERT_E_EXPIRED",
    0x800B0102: "CERT_E_VALIDITYPERIODNESTING",
    0x800B0103: "CERT_E_ROLE",
    0x800B0104: "CERT_E_PATHLENCONST",
    0x800B0105: "CERT_E_CRITICAL",
    0x800B0106: "CERT_E_PURPOSE",
    0x800B0107: "CERT_E_ISSUERCHAINING",
    0x800B0108: "CERT_E_MALFORMED",
    0x800B010A: "CERT_E_CHAINING",
    0x800B010B: "TRUST_E_FAIL",
    0x800B010C: "CERT_E_REVOKED",
    0x800B010D: "CERT_E_UNTRUSTEDTESTROOT",
    0x800B010E: "CERT_E_REVOCATION_FAILURE",
    0x800B010F: "CERT_E_CN_NO_MATCH",
    0x800B0110: "CERT_E_WRONG_USAGE",
    0x800B0111: "TRUST_E_EXPLICIT_DISTRUST",
    0x800B0001: "TRUST_E_PROVIDER_UNKNOWN",
    0x800B0002: "TRUST_E_ACTION_UNKNOWN",
    0x800B0003: "TRUST_E_SUBJECT_FORM_UNKNOWN",
    0x800B0004: "TRUST_E_SUBJECT_NOT_TRUSTED",
    0x80096001: "TRUST_E_SYSTEM_ERROR",
    0x80096002: "TRUST_E_NO_SIGNER_CERT",
    0x80096003: "TRUST_E_COUNTER_SIGNER",
    0x80096004: "TRUST_E_CERT_SIGNATURE",
    0x80096005: "TRUST_E_TIME_STAMP",
    0x80096019: "TRUST_E_BASIC_CONSTRAINTS",
    0x8009601E: "TRUST_E_FINANCIAL_CRITERIA",
    0x80092003: "CRYPT_E_FILE_ERROR",
    0x80092026: "CRYPT_E_SECURITY_SETTINGS",
    0x80092010: "CRYPT_E_REVOKED",
    0x80092012: "CRYPT_E_NO_REVOCATION_CHECK",
    0x80092013: "CRYPT_E_REVOCATION_OFFLINE",
    0x80091007: "CRYPT_E_HASH_VALUE",
    0x8009310B: "CRYPT_E_ASN1_BADTAG",
    0x80090006: "NTE_BAD_SIGNATURE",
    0x80090008: "NTE_BAD_ALGID",
    0x800B0005: "TRUST_E_NO_SIGNATURE_ALT",
}


def code_name(code):
    """The status word for a failing HRESULT: invalid:<its name>."""
    code &= 0xFFFFFFFF
    return "invalid:" + CODE_NAMES.get(code, "HRESULT_%08X" % code)


# ------------------------------------------------------------------ identity
def utc_text(dt):
    """Naive UTC 'YYYY-MM-DD HH:MM:SS' (truncated to the second), '' for none."""
    if dt is None:
        return ""
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def utc_now():
    return utc_text(datetime.datetime.now(datetime.timezone.utc))


def identity_of(path):
    """The identity columns and the size of one file, from os.stat: the
    path as verified, the size, the mtime (naive UTC, to the second), the
    32-bit volume serial ('%08X', what `vol` and Prefetch give: the low 32
    bits of st_dev on Windows) and the 64-bit file reference (st_ino)."""
    st = os.stat(path)
    mtime = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=st.st_mtime_ns // 1_000_000_000)
    return {"file_path": os.path.abspath(path), "file_size": int(st.st_size),
            "file_modified": mtime.strftime("%Y-%m-%d %H:%M:%S"),
            "volume_serial": "%08X" % (st.st_dev & 0xFFFFFFFF),
            "file_reference": str(int(st.st_ino))}


def blank_evidence(verified_by):
    return {"signature_kind": "", "status": "", "signer_subject": "", "signer_issuer": "",
            "signer_thumbprint": "", "root_subject": "", "has_windows_component_eku": 0,
            "signing_time": "", "catalog_path": "", "verified_by": verified_by}


class _Mapped:
    """A read-only view of a file's bytes (mmap; bytes for an empty file)."""

    def __init__(self, path):
        self.f = open(path, "rb")
        try:
            self.mm = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:          # an empty file cannot be mapped
            self.mm = b""

    def __enter__(self):
        return self.mm

    def __exit__(self, *exc):
        if isinstance(self.mm, mmap.mmap):
            self.mm.close()
        self.f.close()
        return False


_CHUNK = 1 << 22


def _feed(hs, mm, start, end):
    """Hash mm[start:end] into every hash in `hs`, one chunk at a time: a
    huge file is never copied whole out of its mapping."""
    end = min(end, len(mm))
    while start < end:
        piece = mm[start:min(start + _CHUNK, end)]
        for h in hs:
            h.update(piece)
        start += len(piece)


def sha256_of(mm):
    h = hashlib.sha256()
    _feed((h,), mm, 0, len(mm))
    return h.hexdigest()


# ------------------------------------------------------------------ the writer
def open_db(db_path):
    folder = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(SCHEMA)
    ensure_identity_index(conn, TABLE, IDENTITY)
    return conn


def collect_with(verify, paths, db_path, label="Authenticode"):
    """Verify each path not yet in the table at its current identity and
    write the new rows (utils.dedupe_insert: a re-parse adds only new rows).
    Returns Tally.as_result() with success, errors and the db path."""
    tally = Tally()
    errors = []
    conn = open_db(db_path)
    try:
        rows = []
        for p in paths or ():
            try:
                ident = identity_of(p)
            except OSError as e:
                errors.append("%s: %s" % (p, e))
                continue
            if row_exists(conn, TABLE, ident):
                tally.skipped(TABLE)
                continue
            try:
                row = verify(p)
            except Exception as e:      # one unreadable file never stops the run
                logger.warning("[%s] %s: %s", label, p, e)
                errors.append("%s: %s" % (p, e))
                continue
            rows.append(tuple(row[c] for c in COLUMNS))
        insert_new(conn, TABLE, COLUMNS, rows, key_cols=IDENTITY, tally=tally)
        conn.commit()
    finally:
        conn.close()
    if not tally.tables:
        tally.add(TABLE, 0, 0)
    return tally.as_result(success=True, errors=errors, db_path=db_path)


# ------------------------------------------------------------------ DER
class DerError(ValueError):
    pass


def der_tlv(buf, pos, end=None):
    """(tag, content_start, content_end) of the TLV at `pos`."""
    end = len(buf) if end is None else end
    if pos + 2 > end:
        raise DerError("truncated TLV")
    tag = buf[pos]
    if tag & 0x1F == 0x1F:
        raise DerError("high tag numbers are not used here")
    ln = buf[pos + 1]
    pos += 2
    if ln & 0x80:
        n = ln & 0x7F
        if n == 0:                      # indefinite length (BER)
            raise DerError("indefinite length")
        if n > 4 or pos + n > end:
            raise DerError("bad length")
        ln = int.from_bytes(bytes(buf[pos:pos + n]), "big")
        pos += n
    if pos + ln > end:
        raise DerError("content past its parent")
    return tag, pos, pos + ln


def der_children(buf, start, end):
    """[(tag, header_start, content_start, content_end)] inside [start, end)."""
    out = []
    pos = start
    while pos < end:
        tag, cs, ce = der_tlv(buf, pos, end)
        out.append((tag, pos, cs, ce))
        pos = ce
    return out


def der_oid(raw):
    raw = bytes(raw)
    if not raw:
        return ""
    first = raw[0]
    parts = [str(min(first // 40, 2)), str(first - 40 * min(first // 40, 2))]
    v = 0
    for b in raw[1:]:
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(str(v))
            v = 0
    return ".".join(parts)


def der_time(tag, raw):
    """A UTCTime (0x17) or GeneralizedTime (0x18) as a naive UTC datetime."""
    s = bytes(raw).decode("ascii", "replace").strip().rstrip("Z")
    if tag == 0x17:
        yy = int(s[0:2])
        year = 2000 + yy if yy < 50 else 1900 + yy
        rest = s[2:]
    else:
        year = int(s[0:4])
        rest = s[4:]
    rest = rest.split(".")[0]
    mo, d, h, mi = int(rest[0:2]), int(rest[2:4]), int(rest[4:6]), int(rest[6:8])
    sec = int(rest[8:10]) if len(rest) >= 10 else 0
    return datetime.datetime(year, mo, d, h, mi, sec)


# OIDs
OID_SIGNED_DATA = "1.2.840.113549.1.7.2"
OID_SPC_INDIRECT_DATA = "1.3.6.1.4.1.311.2.1.4"
OID_CTL = "1.3.6.1.4.1.311.10.1"
OID_MESSAGE_DIGEST = "1.2.840.113549.1.9.4"
OID_SIGNING_TIME = "1.2.840.113549.1.9.5"
OID_COUNTER_SIGNATURE = "1.2.840.113549.1.9.6"
OID_RFC3161_COUNTER_SIGN = "1.3.6.1.4.1.311.3.3.1"
OID_TST_INFO = "1.2.840.113549.1.9.16.1.4"
DIGESTS = {"1.3.14.3.2.26": "sha1", "2.16.840.1.101.3.4.2.1": "sha256", "2.16.840.1.101.3.4.2.2": "sha384",
           "2.16.840.1.101.3.4.2.3": "sha512", "1.2.840.113549.2.5": "md5",
           # a signature algorithm named where a digest is expected
           "1.2.840.113549.1.1.5": "sha1", "1.2.840.113549.1.1.11": "sha256",
           "1.2.840.113549.1.1.12": "sha384", "1.2.840.113549.1.1.13": "sha512"}


def _attributes(buf, start, end):
    """{oid: [(tag, header_start, content_start, content_end) of each
    value]} of a SET OF Attribute's content."""
    out = {}
    for tag, _h, cs, ce in der_children(buf, start, end):
        if tag != 0x30:
            continue
        kids = der_children(buf, cs, ce)
        if len(kids) < 2 or kids[0][0] != 0x06:
            continue
        oid = der_oid(buf[kids[0][2]:kids[0][3]])
        out.setdefault(oid, []).extend(der_children(buf, kids[1][2], kids[1][3]))
    return out


def parse_signed_data(buf, start=0, end=None):
    """A PKCS#7 ContentInfo holding SignedData, as a dict:
    content_type, content (the eContent TLV: (tag, header_start, cs, ce)),
    certs [DER bytes], signers [dict]. `buf` is kept for the offsets."""
    end = len(buf) if end is None else end
    tag, cs, ce = der_tlv(buf, start, end)
    if tag != 0x30:
        raise DerError("ContentInfo is not a SEQUENCE")
    kids = der_children(buf, cs, ce)
    if len(kids) < 2 or der_oid(buf[kids[0][2]:kids[0][3]]) != OID_SIGNED_DATA or kids[1][0] != 0xA0:
        raise DerError("not SignedData")
    tag, sds, sde = der_tlv(buf, kids[1][2], kids[1][3])
    sd = der_children(buf, sds, sde)
    # version, digestAlgorithms, encapContentInfo, [0] certs?, [1] crls?, signerInfos
    eci = der_children(buf, sd[2][2], sd[2][3])
    content_type = der_oid(buf[eci[0][2]:eci[0][3]])
    content = None
    if len(eci) > 1 and eci[1][0] == 0xA0:
        inner = der_children(buf, eci[1][2], eci[1][3])
        content = inner[0] if inner else None
    certs = []
    signers_at = None
    for t, h, s, e in sd[3:]:
        if t == 0xA0:
            certs = [bytes(buf[hh:ee]) for tt, hh, ss, ee in der_children(buf, s, e) if tt == 0x30]
        elif t == 0x31:
            signers_at = (s, e)
    signers = []
    if signers_at:
        for t, h, s, e in der_children(buf, *signers_at):
            if t == 0x30:
                signers.append(_signer_info(buf, s, e))
    return {"buf": buf, "content_type": content_type, "content": content, "certs": certs, "signers": signers}


def _signer_info(buf, start, end):
    kids = der_children(buf, start, end)
    # version, sid, digestAlgorithm, [0] signedAttrs?, signatureAlgorithm,
    # signature, [1] unsignedAttrs?
    sid = kids[1]
    issuer_der, serial, ski = b"", None, b""
    if sid[0] == 0x30:
        parts = der_children(buf, sid[2], sid[3])
        issuer_der = bytes(buf[parts[0][1]:parts[0][3]])
        serial = int.from_bytes(bytes(buf[parts[1][2]:parts[1][3]]), "big", signed=True)
    elif sid[0] == 0x80:
        ski = bytes(buf[sid[2]:sid[3]])
    dig = der_children(buf, kids[2][2], kids[2][3])
    digest_alg = DIGESTS.get(der_oid(buf[dig[0][2]:dig[0][3]]), "")
    i = 3
    signed_attrs, signed_raw = {}, None
    if kids[i][0] == 0xA0:
        signed_raw = b"\x31" + bytes(buf[kids[i][1] + 1:kids[i][3]])
        signed_attrs = _attributes(buf, kids[i][2], kids[i][3])
        i += 1
    alg = der_children(buf, kids[i][2], kids[i][3])
    sig_alg = der_oid(buf[alg[0][2]:alg[0][3]])
    i += 1
    signature = bytes(buf[kids[i][2]:kids[i][3]])
    i += 1
    unsigned_attrs = {}
    if i < len(kids) and kids[i][0] == 0xA1:
        unsigned_attrs = _attributes(buf, kids[i][2], kids[i][3])
    return {"issuer_der": issuer_der, "serial": serial, "ski": ski, "digest_alg": digest_alg,
            "signed_raw": signed_raw, "signed_attrs": signed_attrs, "sig_alg": sig_alg,
            "signature": signature, "unsigned_attrs": unsigned_attrs}


def _counter_signatures(buf, signer):
    """Every counter-signature of `signer`, as candidates to verify:
    [(kind, time, imprint_algo, imprint, ts_signer, ts_sd)]. kind is
    'rfc3161' (a timestamp token: its TSTInfo's genTime and messageImprint;
    ts_sd is the token's SignedData) or 'pkcs9' (a counter-signer's
    signingTime and messageDigest; ts_sd is None). Nothing here is trusted
    yet: _timestamp verifies each."""
    out = []
    for _tag, h, _s, e in signer["unsigned_attrs"].get(OID_RFC3161_COUNTER_SIGN, ()):
        try:
            ts = parse_signed_data(buf, h, e)
            if ts["content_type"] != OID_TST_INFO or not ts["content"] or not ts["signers"]:
                continue
            t, _h, cs, ce = ts["content"]
            if t == 0x04:               # the TSTInfo is inside an OCTET STRING
                _t, cs, ce = der_tlv(buf, cs, ce)
            kids = der_children(buf, cs, ce)
            # version, policy, messageImprint, serialNumber, genTime, ...
            mi = der_children(buf, kids[2][2], kids[2][3])
            ialg = der_children(buf, mi[0][2], mi[0][3])
            algo = DIGESTS.get(der_oid(buf[ialg[0][2]:ialg[0][3]]), "")
            imprint = bytes(buf[mi[1][2]:mi[1][3]])
            gen = next((der_time(tt, buf[ss:ee]) for tt, _hh, ss, ee in kids[3:] if tt == 0x18), None)
            if gen is not None:
                out.append(("rfc3161", gen, algo, imprint, ts["signers"][0], ts))
        except (DerError, IndexError, ValueError):
            continue
    for _tag, _h, s, e in signer["unsigned_attrs"].get(OID_COUNTER_SIGNATURE, ()):
        try:
            cs_info = _signer_info(buf, s, e)
            when = next((der_time(t, buf[ss:ee]) for t, _hh, ss, ee
                         in cs_info["signed_attrs"].get(OID_SIGNING_TIME, ())), None)
            md = cs_info["signed_attrs"].get(OID_MESSAGE_DIGEST) or ()
            if when is not None and md:
                out.append(("pkcs9", when, cs_info["digest_alg"], bytes(buf[md[0][2]:md[0][3]]), cs_info, None))
        except (DerError, IndexError, ValueError):
            continue
    return out


# ------------------------------------------------------------------ PE
def pe_layout(mm):
    """The PE fields the Authenticode hash needs, or None when the bytes are
    not a PE: checksum offset, certificate-table directory entry offset, and
    the certificate table (file offset, size; 0, 0 when none)."""
    if len(mm) < 0x40 or mm[0:2] != b"MZ":
        return None
    pe = struct.unpack_from("<I", mm, 0x3C)[0]
    if pe + 24 + 2 > len(mm) or mm[pe:pe + 4] != b"PE\0\0":
        return None
    opt = pe + 24
    magic = struct.unpack_from("<H", mm, opt)[0]
    if magic == 0x10B:
        nrva_at, dd = opt + 92, opt + 96
    elif magic == 0x20B:
        nrva_at, dd = opt + 108, opt + 112
    else:
        return None
    if dd + 5 * 8 > len(mm):
        return None
    nrva = struct.unpack_from("<I", mm, nrva_at)[0]
    sec_entry = dd + 4 * 8
    cert_off, cert_size = struct.unpack_from("<II", mm, sec_entry) if nrva > 4 else (0, 0)
    if cert_size and (cert_off + cert_size > len(mm) or cert_off < sec_entry + 8):
        cert_off, cert_size = len(mm), 0      # a table past the file: no table
    return {"checksum": opt + 64, "sec_entry": sec_entry, "cert_off": cert_off, "cert_size": cert_size}


def pe_hashes(mm, lay, algos):
    """{algo: the Authenticode PE hash}, every algorithm in one streamed
    pass: every byte but the checksum, the certificate-table directory
    entry and the certificate table."""
    hs = [hashlib.new(a) for a in algos]
    _feed(hs, mm, 0, lay["checksum"])
    _feed(hs, mm, lay["checksum"] + 4, lay["sec_entry"])
    if lay["cert_size"]:
        _feed(hs, mm, lay["sec_entry"] + 8, lay["cert_off"])
        _feed(hs, mm, lay["cert_off"] + lay["cert_size"], len(mm))
    else:
        _feed(hs, mm, lay["sec_entry"] + 8, len(mm))
    return {a: h.digest() for a, h in zip(algos, hs)}


def pe_hash(mm, lay, algo):
    """The Authenticode PE hash in one algorithm (streamed)."""
    return pe_hashes(mm, lay, (algo,))[algo]


def flat_hashes(mm, algos):
    hs = [hashlib.new(a) for a in algos]
    _feed(hs, mm, 0, len(mm))
    return {a: h.digest() for a, h in zip(algos, hs)}


def flat_hash(mm, algo):
    return flat_hashes(mm, (algo,))[algo]


def embedded_pkcs7(mm, lay):
    """The first PKCS#7 SignedData in the certificate table (WIN_CERTIFICATE
    of type 2), b'' when none."""
    pos, end = lay["cert_off"], lay["cert_off"] + lay["cert_size"]
    while pos + 8 <= end:
        length, _rev, ctype = struct.unpack_from("<IHH", mm, pos)
        if length < 8 or pos + length > end:
            break
        if ctype == 0x0002:
            return bytes(mm[pos + 8:pos + length])
        pos += (length + 7) & ~7
    return b""


def _spc_digest(buf, start, end):
    """(algo, digest) of a SpcIndirectDataContent SEQUENCE's content."""
    kids = der_children(buf, start, end)
    di = der_children(buf, kids[1][2], kids[1][3])
    alg = der_children(buf, di[0][2], di[0][3])
    return DIGESTS.get(der_oid(buf[alg[0][2]:alg[0][3]]), ""), bytes(buf[di[1][2]:di[1][3]])


# ------------------------------------------------------------------ X.509
def _crypto():
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    except ImportError as e:    # pragma: no cover - shipped with the engine
        raise RuntimeError("the offline Authenticode parser needs the 'cryptography' package: %s" % e)
    return x509, hashes, ec, padding, rsa


# Microsoft's production roots, the only trust offline has (DER, base64).
# The development and test roots are deliberately absent.
_ROOTS_B64 = (
    # Microsoft Root Certificate Authority (SHA-1 CDD4EEAE6000AC7F40C3802C171E30148030C072)
    ("MIIFmTCCA4GgAwIBAgIQea0WoUqgpa1Mc1j0BxMuZTANBgkqhkiG9w0BAQUFADBfMRMwEQYKCZImiZPyLGQBGRYDY29tMRkwFwYK"
     "CZImiZPyLGQBGRYJbWljcm9zb2Z0MS0wKwYDVQQDEyRNaWNyb3NvZnQgUm9vdCBDZXJ0aWZpY2F0ZSBBdXRob3JpdHkwHhcNMDEw"
     "NTA5MjMxOTIyWhcNMjEwNTA5MjMyODEzWjBfMRMwEQYKCZImiZPyLGQBGRYDY29tMRkwFwYKCZImiZPyLGQBGRYJbWljcm9zb2Z0"
     "MS0wKwYDVQQDEyRNaWNyb3NvZnQgUm9vdCBDZXJ0aWZpY2F0ZSBBdXRob3JpdHkwggIiMA0GCSqGSIb3DQEBAQUAA4ICDwAwggIK"
     "AoICAQDzXfqAZ9Rap6kMLJAg0DUIPHWEzbcHiZyJ2t7Ow2D6kWhanpRxKRh2fMLgyCV2lA5Y+gQ0Nubfr/eAuulYCyuT5Z0F43ci"
     "kfc0ZDwikR1e4QmQvBT+/HVYGeF5tweSo66IWQjYnwfKA1j8aCltMtfSqMtL/OELSDJP5uu4rU/kXG8TlJnbldV126gat5SRtHdb"
     "9UgMj2p5fRRwBH1tr5D12nDYR7e/my9s5wW34RFgrHmRFHzF1qbk4X7Vw37lktI8ALU2gt554W3ztW74nzPJy1J9c5g224uha6KV"
     "l5uj3sJNJv8GlmclBsjnrOTuEjOVMZnINQhONMp5U9W1vmMyWUA2wKVOBE0921sHM+RYv+8/U2TYQlk1V/0PRXwkBE2e1jh0EZci"
     "kM5oRHSSb9VLb7CG48c2QqDQ/MHAWvmjYbkwR3GWChawkcBCle8Qfyhq4yofseTNAz93cQTHIPxJDx1FiKTXy36IrY4t7EXbxFEE"
     "ySr87IaemhGXW97OU4jm4rf9rJXCKEDb7wSQ34EzOdmyRaUjhwalVYkxuwYtYA5BGH0fLrWXyxHrFdUkpZTvFRSJ/Utz+jJb/NEz"
     "APlZYnAHMuouq0Ate8rdIWcbMJmPFqojqEHRsG4RmzbE3kB0nOFYZcFgHnpbOMiPuwQmfNQWQOW2a2yqhv0Av87BNQIDAQABo1Ew"
     "TzALBgNVHQ8EBAMCAcYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQUDqyCYEBWJ5flJRP8KuEKU5VZ5KQwEAYJKwYBBAGCNxUB"
     "BAMCAQAwDQYJKoZIhvcNAQEFBQADggIBAMURTQM6YN1dUhF3j7K7NsiyBb+0t6jYIJ1cEwO2HCL6BhM1tshj1JpHbyZX0lXxBLEm"
     "X9apUGigvNK4bszD6azfGc14rFl0rGY0NsQbPmw4TDMOMBINoyb+UVMA/69aToQNDx/kbQUuToVLjWwzb1TSZKu/UK99ejmgN+1j"
     "Aw/8EwbOFjbUVDuVG1FiOuVNF9QFOZKaJ6hbqr3su77jIIlgcWxWs6UT0G0OI36VA+1oPfLYY7hrTbboMLXhypRL96KqXZkwsj2n"
     "wlFsKCABJCcrSwC3nRFrcL6yEIK8DJto0I07JIeqmShynTNfWZC99d6TnjpiWjQ54ohVHbkGsMGJay3XacMZEjaE0Mmg2v8vaXiy"
     "5Xra69cMwPe9Yxe4ORM4ojZbe/KFVmodZGLBOOKqv1FmopT1EpxmIhBr8rcwki3yKfA9OxRDaKLxnCk3y844ICVtfGfzfiQSJAMI"
     "gUfspZ6X9RjXz7vV73aW7/3O21adlaBC+ZdY4dcxItNfWeY+biIA6kOEtiXb2fMIVmjAZGsdfOy2k6JiV24u2OdYj8QxSSbd3ik1"
     "h/UwcXBbFDxpvYkSfesuo/7Yf56CWlIKK8FDK9kwiJ/IEPuJjeahhXUzfmye23MTZGJppS99ypZtn/gETTCSPW4hFCHJPeDD/Ypr"
     "nUr90aGdmUN3P7Da"),
    # Microsoft Root Authority (SHA-1 A43489159A520F0D93D032CCAF37E7FE20A8B419)
    ("MIIEEjCCAvqgAwIBAgIPAMEAizw8iBHRPvZj7N9AMA0GCSqGSIb3DQEBBAUAMHAxKzApBgNVBAsTIkNvcHlyaWdodCAoYykgMTk5"
     "NyBNaWNyb3NvZnQgQ29ycC4xHjAcBgNVBAsTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjEhMB8GA1UEAxMYTWljcm9zb2Z0IFJvb3Qg"
     "QXV0aG9yaXR5MB4XDTk3MDExMDA3MDAwMFoXDTIwMTIzMTA3MDAwMFowcDErMCkGA1UECxMiQ29weXJpZ2h0IChjKSAxOTk3IE1p"
     "Y3Jvc29mdCBDb3JwLjEeMBwGA1UECxMVTWljcm9zb2Z0IENvcnBvcmF0aW9uMSEwHwYDVQQDExhNaWNyb3NvZnQgUm9vdCBBdXRo"
     "b3JpdHkwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQCpAr3BcOY78k4bKJ+XeF4w6qKpjSVf+P6VTKO3/p2iID58UaKb"
     "oo9gMmvRQmR57qx2yVTa8uuchhyPn4Rms8VremIj1h083g8BkuiWxL8tZpqaaCaZ0Dosvwy1WCbBRucKPjiWLKkoOajsSYNC44QP"
     "u5psVWGsgnyhYC13TOmZtGQ7mlAcMQgkFJ+p55ErGOY9mGMUYFgFZZ8dN1KH96fvlALGG9O/VUWziYC/OuxUlE6u/ad6bXROrxjM"
     "lgkoIQBXkGBpN7tLEgc8Vv9b+6RmCgim0oFWV++2O14WgXcE2va+roCV/rDNf9anGnJcPMq88AijIjCzBoXJsyB3E4XfAgMBAAGj"
     "gagwgaUwgaIGA1UdAQSBmjCBl4AQW9Bw72lyniNRfhSyTY7/y6FyMHAxKzApBgNVBAsTIkNvcHlyaWdodCAoYykgMTk5NyBNaWNy"
     "b3NvZnQgQ29ycC4xHjAcBgNVBAsTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjEhMB8GA1UEAxMYTWljcm9zb2Z0IFJvb3QgQXV0aG9y"
     "aXR5gg8AwQCLPDyIEdE+9mPs30AwDQYJKoZIhvcNAQEEBQADggEBAJXoC8CN85cYNe24ASTYdxHzXGAyn54Lyz4FkYiPyTrmIfLw"
     "V5MstaBHyGLv/NfMOztaqTZUaf4kbT/JzKreBXzdMY09nxBwarv+Ek8YacD80EPjEVogT+pie6+qGcgrNyUtvmWhEoolD2Oj91Qc"
     "+SHJ1hXzUqxuQzIH/YIX+OVnbA1R9r3xUse958Qw/CAxCYgdlSkaTdUdAqXxgOADtFv0sd3IV+5lScdSVLa0AygS/5DW8AiPfriX"
     "xas3LOR65Kh343agANBqP8HSNorgQRKoNWobats14dQcBOSoRQTIWjM4bk0cDWK3CqKM09VUP0bNHFWmcNsSOoeTdZ+n0qA="),
    # Microsoft Root Certificate Authority 2011 (SHA-1 8F43288AD272F3103B6FB1428485EA3014C0BCFE)
    ("MIIF7TCCA9WgAwIBAgIQP4vItfyfspZDtWnWbELhRDANBgkqhkiG9w0BAQsFADCBiDELMAkGA1UEBhMCVVMxEzARBgNVBAgTCldh"
     "c2hpbmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjEyMDAGA1UEAxMpTWljcm9z"
     "b2Z0IFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTEwHhcNMTEwMzIyMjIwNTI4WhcNMzYwMzIyMjIxMzA0WjCBiDELMAkG"
     "A1UEBhMCVVMxEzARBgNVBAgTCldhc2hpbmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3Jh"
     "dGlvbjEyMDAGA1UEAxMpTWljcm9zb2Z0IFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTEwggIiMA0GCSqGSIb3DQEBAQUA"
     "A4ICDwAwggIKAoICAQCygEGqNThNE3IyaCJNuLLx/9VSvGzH9dJKjDbu0cJcfoyKrq8TKG/Ac+M6ztAlqFo6be+ouFmrEyNozQwp"
     "h9FvgFyPRH9dkAFSWKxRxV8qh9zc2AodwQO5e7BW6KPeZGHCnvjzfLnsDbVU/ky2ZU+I8JxImQxCCwl8MVkXeQZ4KI2JOkwDJb5x"
     "alwL54RgpJki49KvhKSn+9GY7Qyp3pSJ4Q6g3MDOmT3qCFK7VnnkH4S6Hri0xElcTzFLh93dBWcmmYDgcRGjuKVB4qRTufcyKYMM"
     "E782XgSzS0NHL2vikR7TmE/dQgfI6B0S/Jmpaz6SfsjWaTr8ZL22CZ3K/QwLopt3YEsDlKQwaRLWQi3BQUzK3Kr9j1uDRprZ/LHR"
     "47PJf0h6zSTwQY9cdNCssBAgBkm3xy0hyFfj0IbzA2j70M5xwYmZSmQBbP3sMJHPQTySx+W6hh1hhMdfgzlirrSSL0fzC/hV66Af"
     "WdC7dJse0Hbm8ukG1xDo+mTeacY1logC8Ea4PyeZb8txiSk190gWAjWP1Xl8TQLPX+uKg09FcYj5qQ1OcunCnAfPSRtOBA5jUYxe"
     "2ADBVSy2xuDCZU7JNDn1nLPEfuhhbhNfFcRf2X7tHc7uROzLLoax7Dj2cO2rXBPB2Q8Nx4CyVe0096yb5MPa50c8prWPMd/FS6/r"
     "8QIDAQABo1EwTzALBgNVHQ8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQUci06AjGQQ7kUBU7h6qfHMdEjiTQwEAYJ"
     "KwYBBAGCNxUBBAMCAQAwDQYJKoZIhvcNAQELBQADggIBAH9yzw+3xRXbm8BJyiZb/p4T5tPw0tuXX/JLP02zrhmu7deXoKzvqTqj"
     "wkGw5biRnhOBJAPmCf0/V0A5ISRW0RAvS0CpNoZLtFNXmvvxfomPEf4YbFGq6O0JlbXlccmh6Yd1phV/yX43VF50k8XDZ8wNT2uo"
     "FwxtCJJ+i92Bqi1wIcM9BhS7vyRep4TXPw8hIr1LAAbblxzYXtTFC1yHblCk6MM4pPvLLMWSZpuFXst6bJN8gClYW1e1QGm6CHmm"
     "ZGIVnYeWRbVmIyADixxzoNOieTPgUFmG2y/lAiXqcyqfABTINseSO+lOAOzYVgm5M0kS0lQLAausR7aRKX1MtHWAUgHoyoL2n8ys"
     "nI8X6i8msKtyrAv+nlEex0NVZ09Rs1fWtuzuUrc66U7h14GIvE+OdbtLqPA1qibUZ2dJsnBMO5PcHd94kIZysjik0dySTclY6ysS"
     "XNQ7roxrsIPlAT/4CTL2kzU0Iq/dNw13CYArzUgA8YyZGUcFAenRv9FO0OYoQzeZpApKCNmacXPSqs0xE2N2oTdvkjgefRI8ZjLn"
     "y23h/FKJ3crWZgWalmG+oijHHKOnNlA8OqTfSm7mhzvO6/DggTedEzxSjr25HTTGHdUKaj2YKXCMiSrRq4IQSB/c9O+lxbtVGjhj"
     "hE63bK2VVOxlIhBJF7jAHscPrFRH"),
    # Microsoft Root Certificate Authority 2010 (SHA-1 3B1EFD3A66EA28B16697394703A72CA340A05BD5)
    ("MIIF7TCCA9WgAwIBAgIQKMw6Jb+6RKxEmptYa0M5qjANBgkqhkiG9w0BAQsFADCBiDELMAkGA1UEBhMCVVMxEzARBgNVBAgTCldh"
     "c2hpbmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjEyMDAGA1UEAxMpTWljcm9z"
     "b2Z0IFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTAwHhcNMTAwNjIzMjE1NzI0WhcNMzUwNjIzMjIwNDAxWjCBiDELMAkG"
     "A1UEBhMCVVMxEzARBgNVBAgTCldhc2hpbmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3Jh"
     "dGlvbjEyMDAGA1UEAxMpTWljcm9zb2Z0IFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTAwggIiMA0GCSqGSIb3DQEBAQUA"
     "A4ICDwAwggIKAoICAQC5CJ4o5OTsBk5QaLNBxXvrrraOr4G6IkQfZTRpTL5wQBfyFnvief2G7Q059BuorZKQHss9do9a2bWREC48"
     "BY2KbSRU5x/tVq2DtFCcFaUXdIhZIPwIxYR202jUbyh4zly481CQRP/jY1++oZoslhUE1gf+HoQh4EIxEcQoNpTPUKRinsnWq3EA"
     "slsM5pbUCiSW9f/G1bcb18u3IWKvEtyhXTfjGvsaRpjAm8DnYx8qCJMCfh5qjvKfGInkIoWisYRXQP/1DthvnO3iRTEBzRfpf7CB"
     "ReOqIUAmoXKqp088AQV+7oNYsV4GY5likXiCtw2TDCRqtBvbJ+xflQQ/k0ow9ZcYs6f5GaeTMx0ByNsiUlzXJclG+aL7h1lDvpti"
     "sY0thkQaRqx4YX4wCfquicRBKiJmA5E5RZzHiwyoyg0v+1LqDPdjMyOd/rAfrWfWp1ADxgRwY7UssYZaQ7f7rvluKW4hIUEmBozJ"
     "w+6wwoWTobmF2eYybEtMP9Zdo+W1nXfDnMBVt3QA47g4q4OXUOGaQiQdxsCjMNEaWshSNPdz8ccYHzOteuzLQWDzI5QgwkhFrFxR"
     "xi6AwuJ3Fb2Fh+02nZaR7gC1o3Dsn+ONgGiDdrqvXXBSIhbiZvu6s8XC9z4vd6bK3sGmxkhMwzdRI9Mn17hOcJbwoUR2r3jPmuFm"
     "EwIDAQABo1EwTzALBgNVHQ8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQU1fZWy4/oolxiaNE9lJBb186aGMQwEAYJ"
     "KwYBBAGCNxUBBAMCAQAwDQYJKoZIhvcNAQELBQADggIBAKylloy/u66m9tdxh0MxVoj9HDJxWzW31PCR8q834hTx8wImBT4WFH8U"
     "urhP+4mysufUCcxtuVs7ZGVwZrfysVrfGgLz9VG4Z215879We+SEuSsem0CcJjT5RxiYadgc17bRv49hwmfEte9gQ44QGzZJ5CDK"
     "rafBsSdlCfjN9Vsq0IQz8+8f8vWcC1iTN6B1oN5y3mx1KmYi9YwGMFafQLkwqkB3FYLXi+zA07K9g8V3DB6urxlToE15cZ8PrzDO"
     "Z/nWLMwiQXoH8pdCGM5ZeRBV3m8Q5Ljag2ZAFgloI1uXLiaaArtXjMW4umliMoCJnqH9wJJ8eyszGYQqY8UAaGL6n0eNmXpFOqfp"
     "7e5pQrXzgZtHVhB7/HA2hBhz6u/5l02eMyPdJgu6Krc/RNyDJ/+9YVkrEbfKT9vFiwwcMa4y+Pi5Qvd/3GGadrFaBOERPWZFtxhx"
     "vskkhdbz1LpBNF0SLSW5jaYTSG1LsAd9mZMJYYF0VyaKq2nj5NnHiMwk2OxSJFwevJEU4pbe6wrant1fs1vb1ILsxiBQhyVAOvvH"
     "7s3+M+Vuw4QJVQMlOcDpNV1lMaj2v6AJzSnHszYyLtyV84PBWs+LjfbqsyH4pO0eMQ62TBGrYAukEiMiF6M2ZIKRBBLgq28ey1AF"
     "YbRA/1mGcdHVM2l8qXOKONdkDPFp"),
    # Microsoft RSA Root Certificate Authority 2017 (SHA-1 73A5E64A3BFF8316FF0EDCCC618A906E4EAE4D74)
    ("MIIFqDCCA5CgAwIBAgIQHtOXCV/YtLNHcB6qvn9FszANBgkqhkiG9w0BAQwFADBlMQswCQYDVQQGEwJVUzEeMBwGA1UEChMVTWlj"
     "cm9zb2Z0IENvcnBvcmF0aW9uMTYwNAYDVQQDEy1NaWNyb3NvZnQgUlNBIFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTcw"
     "HhcNMTkxMjE4MjI1MTIyWhcNNDIwNzE4MjMwMDIzWjBlMQswCQYDVQQGEwJVUzEeMBwGA1UEChMVTWljcm9zb2Z0IENvcnBvcmF0"
     "aW9uMTYwNAYDVQQDEy1NaWNyb3NvZnQgUlNBIFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTcwggIiMA0GCSqGSIb3DQEB"
     "AQUAA4ICDwAwggIKAoICAQDKW76UM4wplZEWCpW9R2LBifOZNt9GkMml7Xhqb0eRaPgnZ1AzHaGm++DlQ6OEAlcBXZxIQIJTELy/"
     "xztokLaCLeX0ZdDMbRnMlfl7rEqUrQ7eS0MdhweSE5CAg2Q1OQT85elss7YfUJQ4ZVBcF0a5toW1HLUX6NZFndiyJrDKxHBKrmCk"
     "3bPZ7Pw71VdyvD/IybLeS2v4I2wDwAW9lcfNcztmgGTjGqwu+UcF8ga2m3P1eDNbx6H7JyqhtJqRjJHTOoI+dkC0zVJhUXAoP8XF"
     "WvLJjEm7FFtNyP9nTUwSlq31/niol4fX/V4ggNyhSyL71Imtus5Hl0dVe49FyGcohJUcaDDv70ngNXtk55iwlNpNhTs+VcQor1fz"
     "nhPbRiefHqJeRIOkpcrVE7NLP8TjwuaGYaRSMLl6IE9vDzhTyzMMEyuP1pq9KsgtsRx9S1HKR9FIJ3Jdh+vVReZIZZ2vUpC6W6IY"
     "ZVcSn2i51BVrlMRpIpj0M+Dt+VGOQVDJNE92kKz8OMHY4Xu54+OU4UZpyw4KUGsTuqwPN1q3ErWQgR5WrlcihtnJ0tHXUeOrO8ZV"
     "/R4O03QK0dqq6mm4lyiPSMQH+FJDOvTKVTUssKZqwJz58oHhEmrARdlns87/I6KJClTUFLkqqNfs+avNJVgyeY+QW5g5xAgGwax/"
     "Dj0ApQIDAQABo1QwUjAOBgNVHQ8BAf8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQUCctZf4aycI8awznjwNnpv7tN"
     "siMwEAYJKwYBBAGCNxUBBAMCAQAwDQYJKoZIhvcNAQEMBQADggIBAKyvPl3CEZaJjqPnktaXFbgToqZCLgLNFgVZJ8og6Lq46Brs"
     "TaiXVq5lQ7GPAJtSzVXNUzltYkyLDVt8LkS/gxCP81OCgMNPOsduET/m4xaRhPtthH80dK2Jp86519efhGSSvpWhrQlTM93uCupK"
     "UY5vVau6tZRGrox/2KJQJWVggEbbMwSubLWYdFQl3JPk+ONVFT24bcMKpBLBaYVu32TxU5nhSnUgnZUP5NbcA/FZGOhHibJXWpS2"
     "qdgXKxdJ5XbLwVaZOjex/2kskZGT4d9Mozd2TaGf+G0eHdP67Pv0RR0Tbc/3WeUiJ3IrhvNXuzDtJE3cfVa7o7P4NHmJweDyAmH3"
     "pvwPuxwXC65B2Xy9J6P9LjrRk5Sxcx0ki69bIImtt2dmefU6xqaWM/5TkshGsRGRxpl/j8nWZjEgQRCHLQzWwa80mMpkg/sTV9HB"
     "8Dx6jKXB/ZUhoHHBk2dxEuqPiAppGWSZI1b7rCoucL5mxAyE7+WL85MB+GqQk2dLsmijtWKP6T+MejteD+eMuMZ87zf9dOLITzNy"
     "4ZQ5bb0Sr74MTnB8G2+NszKTc0QWbej09+CVgI+WXTik9KveCjCHk9hNAHFiRSdLOkKEW39lt2c0Ui2cFmuqqNh7o0JMcccMyj6D"
     "5KbvtwEwXlGjefVwaaZBRA+GsCyRxj3qrg+E"),
    # Microsoft ECC Product Root Certificate Authority 2018 (SHA-1 06F1AA330B927B753A40E68CDF22E34BCBEF3352)
    ("MIIDIzCCAqigAwIBAgIQFJgmZtx8zY9AU2d7uZnshTAKBggqhkjOPQQDAzCBlDELMAkGA1UEBhMCVVMxEzARBgNVBAgTCldhc2hp"
     "bmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjE+MDwGA1UEAxM1TWljcm9zb2Z0"
     "IEVDQyBQcm9kdWN0IFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIwMTgwHhcNMTgwMjI3MjA0MjA4WhcNNDMwMjI3MjA1MDQ2"
     "WjCBlDELMAkGA1UEBhMCVVMxEzARBgNVBAgTCldhc2hpbmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29m"
     "dCBDb3Jwb3JhdGlvbjE+MDwGA1UEAxM1TWljcm9zb2Z0IEVDQyBQcm9kdWN0IFJvb3QgQ2VydGlmaWNhdGUgQXV0aG9yaXR5IDIw"
     "MTgwdjAQBgcqhkjOPQIBBgUrgQQAIgNiAATHERYqdh1Wjr65YmXUw8608MMw7I9t1245vMhJq6u440N41YEGXe/HfZ/O1rOQdd4M"
     "sJDeI7rI0T5n4BmpG4YxHl80Le4X/RX7fieKMqHqyY/JfhjLLzssSHp9pvQBB6yjgbwwgbkwDgYDVR0PAQH/BAQDAgGGMA8GA1Ud"
     "EwEB/wQFMAMBAf8wHQYDVR0OBBYEFEPvcIe4nb/siBncxsRrdQ11NDMIMBAGCSsGAQQBgjcVAQQDAgEAMGUGA1UdIAReMFwwBgYE"
     "VR0gADBSBgwrBgEEAYI3TIN9AQEwQjBABggrBgEFBQcCARY0aHR0cDovL3d3dy5taWNyb3NvZnQuY29tL3BraW9wcy9Eb2NzL1Jl"
     "cG9zaXRvcnkuaHRtADAKBggqhkjOPQQDAwNpADBmAjEAocBJRF0yVSfMPpBuJSKdJFubUTXHkUlJKqP5b08czd2c4bVXyZ7CIkWb"
     "BhVwHEW/AjEAxdMo63LHPrCsJwl/Yj1geeWS8UUquaUC5GC7/nornGCntZkU8rC+8LsFllZWj8Fo"),
    # Microsoft Identity Verification Root Certificate Authority 2020 (SHA-1 F40042E2E5F7E8EF8189FED15519AECE42C3BFA2)
    ("MIIFzDCCA7SgAwIBAgIQVJjS0dRbGZVIE3nIEcCHmTANBgkqhkiG9w0BAQwFADB3MQswCQYDVQQGEwJVUzEeMBwGA1UEChMVTWlj"
     "cm9zb2Z0IENvcnBvcmF0aW9uMUgwRgYDVQQDEz9NaWNyb3NvZnQgSWRlbnRpdHkgVmVyaWZpY2F0aW9uIFJvb3QgQ2VydGlmaWNh"
     "dGUgQXV0aG9yaXR5IDIwMjAwHhcNMjAwNDE2MTgzNjE2WhcNNDUwNDE2MTg0NDQwWjB3MQswCQYDVQQGEwJVUzEeMBwGA1UEChMV"
     "TWljcm9zb2Z0IENvcnBvcmF0aW9uMUgwRgYDVQQDEz9NaWNyb3NvZnQgSWRlbnRpdHkgVmVyaWZpY2F0aW9uIFJvb3QgQ2VydGlm"
     "aWNhdGUgQXV0aG9yaXR5IDIwMjAwggIiMA0GCSqGSIb3DQEBAQUAA4ICDwAwggIKAoICAQCzkSoHgwZn/Z6d4MfAt6TmQgR/D6bb"
     "X/vVWtdFoPt3C/CA86ZtWk15U9ighoRXRSDHolT7x6K/isduNfOiFcQvTuNKhZZJDf++mdgU9rwnB+5Cmyv1C5IG5P1pE2WokXLy"
     "mITrgz0O5NdxEkghyw3t9kdJt5v5yccXtoRP/7ismtdzZ0mF44a9N0DQJYbU3rXCbWJq1al4vC1vSfnlbBQU/RTH02UWN97Lbrxe"
     "KY39YpsVLNYF5rmJMjOjYsfX1lJnCMQu9FYrnguHzOyntKaq6wXNGVelOgsEJxyRZ54tYi0vHr7awCDLBBnKM/uJvpjicqByNb55"
     "4ZyDb+RtF2+Q8z0AhnU4jtDgSZq729P4MMrVV4hoTXLTv21/cdj9vQ2ukmRIt1tveSa1zZuVIYTR7w8yPXtXjPNFB0x84F4YDjV2"
     "i22eyzZ0qwX44HNdMlaUZ5clCsY1PZSX58FEi4D9wfj0dBnlMPYG+yFXPgYci2sVhidJe4KTylnodUfoPzj0x1N5oLa04lxR771f"
     "OMET5ngMlVouxUBZKMwPJMDsugl3I5k4prYc2se6ILbXN9h/N68I4ztx225zG32ZcrDkhjNZdLUWAHtQbcaGE9r9xDmCPSQAmmDa"
     "upTABVEsNKxQmROHu7MFgLJNMAJcuCaDXbRjc++uI5VPYCi+N9VbpQIDAQABo1QwUjAOBgNVHQ8BAf8EBAMCAYYwDwYDVR0TAQH/"
     "BAUwAwEB/zAdBgNVHQ4EFgQUyH7SaoUqG8oZmAQHJ89QEE9oqKIwEAYJKwYBBAGCNxUBBAMCAQAwDQYJKoZIhvcNAQEMBQADggIB"
     "AK9q3eYZ5y2UQxlOy+lQlWSlA5ECi+I2gDsVolLCFhm2alpddEMw9Jv/YHQJsSEekBZtxSSPXGaIY/RPzH3yEkxAEIsBn9qpyK7y"
     "lRvPnQXrST50oGhb5VYsZRyCflPaVtlGF3mSRcQQNghSKRfLL6byftRpJIoej7BzDcwcSquyqu2nkWMBZCKoMrh+MiizZ3MtkbTc"
     "MQEL90cKpvHXSu1WYMQsCKN7QLC8dCdSh9a+iN03ioluZ4gd9cldoP62qzqA1xqXPBc2IkEerE3Vg+Y8OL1PMOlUqdO2BMMydmG7"
     "sBjFKxizwIDVt5WwXlFNIvzsWKro2JS0pS7tkt7nGHwhV91VY/e/bc0f0qZ3KHDH4ls6WwjSW07IAJaz4YM2r4YKZVx09ursemp0"
     "oPBL7u+Uo6xQ8oft1zowg8n7fVe+5eP4QcrlZK6zo+xY7IWazO+56vNWGLlcc5qvxXcXg1nbNxoYclSlQdK2I3WjQ5rld3yWebdB"
     "jb/s3ICgn9F3dVhfNRPgJRpnC33OJfoHCuRhIdjUHOUHxjaZ9JbQxhX+Ts3Xroud2xb9BMaSvdSI5qmjqrv3ZDg7X8wM0DW+dBkD"
     "psWqTKJhNoI+HfMrvJdd20t4Oy31O+9gI+j17AsjNpWvmGa/U9N7uGlKKpZmacSUxvRfbqyYeIiABlyisu2i"),
    # Microsoft Time Stamp Root Certificate Authority 2014 (SHA-1 0119E81BE9A14CD8E22F40AC118C687ECBA3F4D8)
    ("MIIGAzCCA+ugAwIBAgIQL9Z6QyKTMpBF6VM0PuJ0ZjANBgkqhkiG9w0BAQsFADCBkzELMAkGA1UEBhMCVVMxEzARBgNVBAgTCldh"
     "c2hpbmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjE9MDsGA1UEAxM0TWljcm9z"
     "b2Z0IFRpbWUgU3RhbXAgUm9vdCBDZXJ0aWZpY2F0ZSBBdXRob3JpdHkgMjAxNDAeFw0xNDEwMjIyMjA4NTdaFw0zOTEwMjIyMjE1"
     "MTlaMIGTMQswCQYDVQQGEwJVUzETMBEGA1UECBMKV2FzaGluZ3RvbjEQMA4GA1UEBxMHUmVkbW9uZDEeMBwGA1UEChMVTWljcm9z"
     "b2Z0IENvcnBvcmF0aW9uMT0wOwYDVQQDEzRNaWNyb3NvZnQgVGltZSBTdGFtcCBSb290IENlcnRpZmljYXRlIEF1dGhvcml0eSAy"
     "MDE0MIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEArgHUXaBYyu3ozOE3RkYQW3rEUrgLWI8FPV2prVHiA4ngBhL4Anhr"
     "XgRQz7bWBAxUHnk3IDzjfmMdRXeYFB2+diLcWqo/5G9AYiRjyDzATIcoPWt4a5g5lRpBf3NR/gf8FHzzj4QJ4fjCL6FOvTl9zGNn"
     "iQyABM2wgskAiz4JhwOdwnlCxFwhkSuVGmw1R2zIvzwKTur2hXDVxV/BnkfbXMIyYVoI1nGdLIGffri+baHYZkNpCuTzcvCRSyhg"
     "qNXj3YSuKGVVn4QrSnXtJKYsdTHUhXd08oBVAmNB8nAI9MjCU5HbFAdlIAmB5orXmw/KDNcbX/3R5XSFXBD7msmmK55DlsxbcnPQ"
     "D1WZhxgbPfgpeLBv0XS85SC6Q4sUOGlkoXMPwRYpeU+bhSlosT6ZKo+y3EcGzd/Q6yLcHlccflmQJaMDgr6Myx2buY0quKEQ5/qt"
     "Fv7s5VPGrcCXfESbgfN6pvn/rvqsF6mmYL1nPHlshQtVrzHEw1mQDqHVfEg5i63juw7k5frf/dqdnltvGzIOpjfTqqosBBdl08ZO"
     "RyStglCZQSvWs+cmWrE1m+ZxVeHIb6JEHchchPz5eAF2wT53k/KilOHacDDsZAquoqEdP4NDc0DS4IlwWa+NLtTUIQphpPT3I4ZD"
     "gCiyHEMMRdr8BvglQAd1aXjjphOD15cCAwEAAaNRME8wCwYDVR0PBAQDAgGGMA8GA1UdEwEB/wQFMAMBAf8wHQYDVR0OBBYEFMvR"
     "8s5I/QGf6laqV9F+mVj4P//gMBAGCSsGAQQBgjcVAQQDAgEAMA0GCSqGSIb3DQEBCwUAA4ICAQAT2NPko9gmzv07R++AvvujloXa"
     "fZWcKQBiRr5ICsoU7B1Osh71zkavWQEQOP3iZQu/+A/mddncM8qD764gV30n+shcID4Lhiy8EnYDXNMhU6DPPvdFGSIPbiE3xmiH"
     "xJwpVaOQ6KkevrNB549H6R00xWQkW0wy7LaaDLhW4AbkQIvyEAf6jo5mIOYcS+Slo7suBulFe57J/5SKV8Fpo11lWN20wmNKpt1j"
     "MRiv7RYY2sFqPx/Sqpa2YW/Vgym0eWbBwVADHNDqLsa6z8aYbdYbxs4QsMnxQxor1/8VNIY72Uo8bT4juwI9zlTDSiXvRjx5W46z"
     "wiqCEkVSlsIJ1Ep4nt1vn/mfcEqao03vLfqqlvq0fdY2l87w2HzSL1ZUCgBg0DyOaOLNKao9LiCDy7JVRqDfuJF5KJJBDv4mOEN1"
     "03el3YdS8U2dv9yjLfIeD0kspRGwijYTObD1G5J3tIPdmJ4Fr6CjCdDfHXaYQkQBc7CyqTtS5bZvq4zy1Rcpf2/45aM0625FkkhN"
     "AlW2N6ECsTTfx7KSPQK9NxoG4aGAjpIlMc72geeu5ZIXrFnEkqzfyCwnUkIeJh14h7lOi/dHescBcNWhyQuiIgg4/MqowjtT3As2"
     "O+Gjyq33tgjDE1WvAzpptOmk0S3NZ9TDQspjX56ApOxjbHLEWOUH+pb4jQ=="),
    # Microsoft ECC TS Root Certificate Authority 2018 (SHA-1 31F9FC8BA3805986B721EA7295C65B3A44534274)
    ("MIIDFzCCAp6gAwIBAgIQFTh14WR+0bBHtO+vQRKCRTAKBggqhkjOPQQDAzCBjzELMAkGA1UEBhMCVVMxEzARBgNVBAgTCldhc2hp"
     "bmd0b24xEDAOBgNVBAcTB1JlZG1vbmQxHjAcBgNVBAoTFU1pY3Jvc29mdCBDb3Jwb3JhdGlvbjE5MDcGA1UEAxMwTWljcm9zb2Z0"
     "IEVDQyBUUyBSb290IENlcnRpZmljYXRlIEF1dGhvcml0eSAyMDE4MB4XDTE4MDIyNzIwNTEzNFoXDTQzMDIyNzIxMDAxMlowgY8x"
     "CzAJBgNVBAYTAlVTMRMwEQYDVQQIEwpXYXNoaW5ndG9uMRAwDgYDVQQHEwdSZWRtb25kMR4wHAYDVQQKExVNaWNyb3NvZnQgQ29y"
     "cG9yYXRpb24xOTA3BgNVBAMTME1pY3Jvc29mdCBFQ0MgVFMgUm9vdCBDZXJ0aWZpY2F0ZSBBdXRob3JpdHkgMjAxODB2MBAGByqG"
     "SM49AgEGBSuBBAAiA2IABN7Nu3Ag8SUgtJTo17Q7D26H3ausz01AL4Eza1kJGNaHDSYjnLSNlZ12n6W5BkLmrTayxLOuejwI1cud"
     "Ol5FIWwL4yD1m8LdRDPjQrnq8ihCkqr+DAfKihOZO2IA7drzNaOBvDCBuTAOBgNVHQ8BAf8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB"
     "/zAdBgNVHQ4EFgQU6EfIQpqwna5vCyg7mBWP47HogLIwEAYJKwYBBAGCNxUBBAMCAQAwZQYDVR0gBF4wXDAGBgRVHSAAMFIGDCsG"
     "AQQBgjdMg30BATBCMEAGCCsGAQUFBwIBFjRodHRwOi8vd3d3Lm1pY3Jvc29mdC5jb20vcGtpb3BzL0RvY3MvUmVwb3NpdG9yeS5o"
     "dG0AMAoGCCqGSM49BAMDA2cAMGQCMBSGUMAmGuvqoRR3OlvfYzmlM8dQQNVrNWsPtN99VrnhpZ14GYKhQ24a11ijVQNC2wIwGJS0"
     "HjqNZPoMJxuHE0rStzoAlMby5WO/r+P63JPV50aaa4FpPgLfUQ2PKHFBiZEv"),
)

_ROOT_CACHE = {}


def shipped_roots():
    if "roots" not in _ROOT_CACHE:
        x509 = _crypto()[0]
        roots = []
        for b64 in _ROOTS_B64:
            try:
                roots.append(x509.load_der_x509_certificate(base64.b64decode(b64)))
            except ValueError as e:     # pragma: no cover
                logger.warning("[Authenticode] a shipped root does not load: %s", e)
        _ROOT_CACHE["roots"] = roots
        _ROOT_CACHE["thumbs"] = set(hashlib.sha1(r.public_bytes(_encoding_der())).hexdigest() for r in roots)
    return _ROOT_CACHE["roots"], _ROOT_CACHE["thumbs"]


def _encoding_der():
    from cryptography.hazmat.primitives.serialization import Encoding
    return Encoding.DER


# What CertGetNameString's simple display name takes, in order
_SIMPLE_NAME_OIDS = ("2.5.4.3", "2.5.4.11", "2.5.4.10", "1.2.840.113549.1.9.1")


def simple_name(name):
    """A certificate name's simple display name, as Windows shows it
    ("Name of signer"): its first common name, else organizational unit,
    else organization, else e-mail; else its first value."""
    attrs = list(name)
    for oid in _SIMPLE_NAME_OIDS:
        for a in attrs:
            if a.oid.dotted_string == oid:
                return str(a.value)
    return str(attrs[0].value) if attrs else ""


CODE_SIGNING_EKU = "1.3.6.1.5.5.7.3.3"
TIME_STAMPING_EKU = "1.3.6.1.5.5.7.3.8"
ANY_EKU = "2.5.29.37.0"
# Digests that never make a signature valid: MD5 collides
WEAK_DIGESTS = frozenset(("md5",))

# The HRESULTs a chain refusal gives
_E_EXPIRED = 0x800B0101                 # CERT_E_EXPIRED
_E_ROLE = 0x800B0103                    # CERT_E_ROLE: an issuer that may not sign certificates
_E_PATHLEN = 0x800B0104                 # CERT_E_PATHLENCONST
_E_MALFORMED = 0x800B0108               # CERT_E_MALFORMED
_E_WRONG_USAGE = 0x800B0110             # CERT_E_WRONG_USAGE
_E_BASIC_CONSTRAINTS = 0x80096019       # TRUST_E_BASIC_CONSTRAINTS
_E_BAD_ALGID = 0x80090008               # NTE_BAD_ALGID


def _eku_or_none(cert):
    """The certificate's EKU OIDs, None when it has no EKU extension,
    False when its extensions do not parse."""
    x509 = _crypto()[0]
    try:
        ext = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    except x509.ExtensionNotFound:
        return None
    except ValueError:
        return False
    return [u.dotted_string for u in ext.value]


def _eku(cert):
    return _eku_or_none(cert) or []


def _issued_by(child, parent):
    try:
        child.verify_directly_issued_by(parent)
        return True
    except Exception:
        return False


def _thumb(cert):
    return hashlib.sha1(cert.public_bytes(_encoding_der())).hexdigest()


def _naive(dt):
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _validity(cert):
    try:
        return _naive(cert.not_valid_before_utc), _naive(cert.not_valid_after_utc)
    except AttributeError:              # pragma: no cover - cryptography < 42
        return cert.not_valid_before, cert.not_valid_after


def _candidate_chains(leaf, bag, limit=16):
    """Every path from `leaf` to a shipped root through the certificates the
    signature carries, each [leaf, ..., root]; at most `limit`. A path is
    only signatures that verify: what it is allowed to be is _check_path's."""
    roots, thumbs = shipped_roots()
    out = []

    def walk(chain):
        if len(out) >= limit or len(chain) > 10:
            return
        cur = chain[-1]
        if _thumb(cur) in thumbs:
            out.append(list(chain))
            return
        for r in roots:
            if r.subject == cur.issuer and _issued_by(cur, r):
                out.append(chain + [r])
        if cur.issuer == cur.subject:
            return
        for c in bag:
            if c.subject == cur.issuer and not any(c == x for x in chain) and _issued_by(cur, c):
                walk(chain + [c])

    walk([leaf])
    return out


def _check_path(chain, at, purpose):
    """None when the chain [leaf, ..., shipped root] is one Windows would
    build at time `at` for `purpose` (an EKU), else the refusing HRESULT:

      * every certificate is inside its validity at `at` (the verified
        signing time, else the parse time);
      * every issuer below the root is a CA (basicConstraints cA=TRUE), may
        sign certificates (keyCertSign, when it has a key usage), and no
        issuer has more CAs under it than its pathLen allows; the shipped
        root is the trust anchor and is taken as it is;
      * no certificate below the root is signed with MD5;
      * the signer names `purpose` in its EKU, and an issuer with an EKU
        names it too (or anyExtendedKeyUsage)."""
    x509 = _crypto()[0]
    for c in chain:
        nb, na = _validity(c)
        if not nb <= at <= na:
            return _E_EXPIRED
    last = len(chain) - 1
    for i in range(1, len(chain)):
        c = chain[i]
        try:
            bc = c.extensions.get_extension_for_class(x509.BasicConstraints).value
        except x509.ExtensionNotFound:
            bc = None
        except ValueError:
            return _E_MALFORMED
        if bc is None:
            if i != last:
                return _E_BASIC_CONSTRAINTS
        else:
            if not bc.ca:
                return _E_BASIC_CONSTRAINTS
            if bc.path_length is not None and i - 1 > bc.path_length:
                return _E_PATHLEN
        if i != last:
            try:
                ku = c.extensions.get_extension_for_class(x509.KeyUsage).value
                if not ku.key_cert_sign:
                    return _E_ROLE
            except x509.ExtensionNotFound:
                pass
            except ValueError:
                return _E_MALFORMED
    for c in chain[:-1]:
        try:
            algo = c.signature_hash_algorithm
        except Exception:
            algo = None
        if algo is not None and str(getattr(algo, "name", "")).lower() in WEAK_DIGESTS:
            return _E_BAD_ALGID
    leaf_eku = _eku_or_none(chain[0])
    if leaf_eku is False:
        return _E_MALFORMED
    if not leaf_eku or purpose not in leaf_eku:
        return _E_WRONG_USAGE
    for c in chain[1:-1]:
        eku = _eku_or_none(c)
        if eku is False:
            return _E_MALFORMED
        if eku is not None and purpose not in eku and ANY_EKU not in eku:
            return _E_WRONG_USAGE
    return None


def verify_chain(leaf, bag, at, purpose):
    """(chain, refusal): the first chain to a shipped root that _check_path
    accepts at `at` for `purpose`, with refusal None. Else the first trusted
    chain with its refusal (invalid:<code>), or [leaf] with
    'untrusted_root' when no chain reaches a shipped root."""
    chains = _candidate_chains(leaf, bag)
    if not chains:
        return [leaf], "untrusted_root"
    first = None
    for ch in chains:
        err = _check_path(ch, at, purpose)
        if err is None:
            return ch, None
        if first is None:
            first = (ch, err)
    return first[0], code_name(first[1])


def _verify_signature(cert, signer, data):
    """Whether the signer's signature over `data` verifies with `cert`. A
    weak digest (MD5) never verifies."""
    x509, hashes, ec, padding, rsa = _crypto()
    algo = {"sha1": hashes.SHA1, "sha256": hashes.SHA256, "sha384": hashes.SHA384,
            "sha512": hashes.SHA512}.get(signer["digest_alg"])
    if algo is None or data is None:
        return False
    key = cert.public_key()
    try:
        if isinstance(key, rsa.RSAPublicKey):
            key.verify(signer["signature"], data, padding.PKCS1v15(), algo())
        elif isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(signer["signature"], data, ec.ECDSA(algo()))
        else:
            return False
        return True
    except Exception:
        return False


def _content_digest_ok(sd, signer):
    """The signed messageDigest attribute equals the digest of the signed
    content (PKCS#7: its content octets; accepted as the whole TLV too)."""
    buf = sd["buf"]
    if not sd["content"] or not signer["signed_attrs"] or signer["digest_alg"] in WEAK_DIGESTS:
        return False
    vals = signer["signed_attrs"].get(OID_MESSAGE_DIGEST) or ()
    if not vals:
        return False
    want = bytes(buf[vals[0][2]:vals[0][3]])
    _t, h, cs, ce = sd["content"]
    try:
        for chunk in (buf[cs:ce], buf[h:ce]):
            if hashlib.new(signer["digest_alg"], bytes(chunk)).digest() == want:
                return True
    except ValueError:
        return False
    return False


def _load_bag(ders):
    x509 = _crypto()[0]
    bag = []
    for der in ders:
        try:
            bag.append(x509.load_der_x509_certificate(der))
        except ValueError:
            continue
    return bag


def _signer_cert(bag, signer):
    """The certificate in `bag` a SignerInfo names (issuer and serial, or
    subject key identifier), None when none."""
    x509 = _crypto()[0]
    leaf = None
    for c in bag:
        if signer["serial"] is not None and c.serial_number == signer["serial"]:
            try:
                same = c.issuer.public_bytes() == signer["issuer_der"]
            except Exception:
                same = False
            if same or leaf is None:
                leaf = c
                if same:
                    break
    if leaf is None and signer["ski"]:
        for c in bag:
            try:
                if c.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest == signer["ski"]:
                    leaf = c
                    break
            except Exception:
                continue
    return leaf


def _timestamp(sd, signer, bag):
    """(verified, bound): the times of `signer`'s counter-signatures.

    bound is the first whose own signature verifies and whose digest covers
    this signature (it belongs to this signature, whoever made it): the
    signing_time column. verified is the first that also comes from a TSA
    that chains to a shipped root with the time-stamping EKU, inside its
    validity at that time: the only time the signature may be judged at.
    None for each when there is none."""
    buf = sd["buf"]
    verified = bound = None
    for kind, when, algo, imprint, ts_signer, ts_sd in _counter_signatures(buf, signer):
        if not algo or algo in WEAK_DIGESTS or ts_signer["digest_alg"] in WEAK_DIGESTS:
            continue
        try:
            if hashlib.new(algo, signer["signature"]).digest() != imprint:
                continue
        except ValueError:
            continue
        tbag = (_load_bag(ts_sd["certs"]) if ts_sd else []) + list(bag)
        tsa = _signer_cert(tbag, ts_signer)
        if tsa is None or not _verify_signature(tsa, ts_signer, ts_signer["signed_raw"]):
            continue
        if ts_sd is not None and not _content_digest_ok(ts_sd, ts_signer):
            continue
        if bound is None:
            bound = when
        _chain, refusal = verify_chain(tsa, tbag, when, TIME_STAMPING_EKU)
        if refusal is None:
            verified = when
            bound = when
            break
    return verified, bound


def signature_evidence(sd, now=None):
    """The evidence columns of one SignedData's first signer: signer,
    issuer, thumbprint, root, EKU, signing time; and its own status
    (valid, untrusted_root or invalid:<code>), before any digest of the
    signed file is compared. The chain is judged at the verified timestamp,
    else at `now` (the parse time, naive UTC)."""
    ev = {"signer_subject": "", "signer_issuer": "", "signer_thumbprint": "", "root_subject": "",
          "has_windows_component_eku": 0, "signing_time": ""}
    if not sd["signers"]:
        return ev, code_name(0x80096002)
    signer = sd["signers"][0]
    bag = _load_bag(sd["certs"])
    leaf = _signer_cert(bag, signer)
    if leaf is None:
        return ev, code_name(0x80096002)        # TRUST_E_NO_SIGNER_CERT
    ev["signer_subject"] = simple_name(leaf.subject)
    ev["signer_issuer"] = simple_name(leaf.issuer)
    ev["signer_thumbprint"] = _thumb(leaf).upper()
    ev["has_windows_component_eku"] = 1 if WINDOWS_COMPONENT_EKU in _eku(leaf) else 0
    if not signer["digest_alg"] or signer["digest_alg"] in WEAK_DIGESTS:
        return ev, code_name(_E_BAD_ALGID)      # NTE_BAD_ALGID: none, or MD5
    if not _content_digest_ok(sd, signer):
        return ev, code_name(0x80096010)        # TRUST_E_BAD_DIGEST
    if not _verify_signature(leaf, signer, signer["signed_raw"]):
        return ev, code_name(0x80090006)        # NTE_BAD_SIGNATURE
    verified, bound = _timestamp(sd, signer, bag)
    ev["signing_time"] = utc_text(bound)
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
    chain, refusal = verify_chain(leaf, bag, verified or now, CODE_SIGNING_EKU)
    if refusal == "untrusted_root":
        return ev, refusal
    ev["root_subject"] = simple_name(chain[-1].subject)
    return ev, refusal or "valid"


# ------------------------------------------------------------------ catalogs
_CATALOG_CACHE = {}


def _catalog_members(buf, sd):
    """Every member digest a catalog's certificate trust list holds."""
    out = set()
    if sd["content_type"] != OID_CTL or not sd["content"]:
        return out
    _t, _h, cs, ce = sd["content"]
    for tag, _hh, s, e in der_children(buf, cs, ce):
        if tag != 0x30:
            continue
        subjects = der_children(buf, s, e)
        if not subjects or subjects[0][0] != 0x30:
            continue
        first = der_children(buf, subjects[0][2], subjects[0][3])
        if not first or first[0][0] != 0x04:
            continue
        for st, _sh, ss, se in subjects:
            if st != 0x30:
                continue
            parts = der_children(buf, ss, se)
            if not parts:
                continue
            ident = bytes(buf[parts[0][2]:parts[0][3]])
            try:                        # the member tag: the hash in hex, UTF-16LE
                txt = ident.decode("utf-16-le").rstrip("\0")
                if txt and len(txt) % 2 == 0:
                    out.add(bytes.fromhex(txt))
            except (UnicodeDecodeError, ValueError):
                pass
            if len(parts) > 1 and parts[1][0] == 0x31:
                attrs = _attributes(buf, parts[1][2], parts[1][3])
                for _vt, _vh, vs, ve in attrs.get(OID_SPC_INDIRECT_DATA, ()):
                    try:
                        out.add(_spc_digest(buf, vs, ve)[1])
                    except (DerError, IndexError):
                        continue
        break
    return out


def catalogs_in(catroot):
    """Every *.cat under `catroot` (all subfolders), sorted. The folder is
    walked once per process: a CatRoot in an image or a collected folder
    does not change while it is parsed, and a lookup per file must not
    re-walk thousands of catalogs."""
    key = os.path.abspath(catroot)
    listing = _CATALOG_CACHE.setdefault("listing", {})
    if key not in listing:
        found = []
        for dirpath, _dirs, names in os.walk(catroot):
            for n in names:
                if n.lower().endswith(".cat"):
                    found.append(os.path.join(dirpath, n))
        listing[key] = tuple(sorted(found, key=lambda p: p.lower()))
    return list(listing[key])


def catalog_index(catroot):
    """{member digest: [catalog paths]} for a CatRoot folder, read once per
    process (as its listing)."""
    key = os.path.abspath(catroot)
    indexes = _CATALOG_CACHE.setdefault("index", {})
    if key in indexes:
        return indexes[key]
    index = {}
    for c in catalogs_in(catroot):
        try:
            with open(c, "rb") as f:
                buf = f.read()
            sd = parse_signed_data(buf)
            for d in _catalog_members(buf, sd):
                index.setdefault(d, []).append(c)
        except (OSError, DerError, IndexError, ValueError) as e:
            logger.debug("[Authenticode] catalog %s not read: %s", c, e)
    indexes[key] = index
    return index


def catalog_evidence(cat):
    cache = _CATALOG_CACHE.setdefault("evidence", {})
    if cat not in cache:
        with open(cat, "rb") as f:
            buf = f.read()
        cache[cat] = signature_evidence(parse_signed_data(buf))
    return cache[cat]


# ------------------------------------------------------------------ verify
def verify_file(path, catroot=None):
    """Every column of authenticode_signatures for one file, from its
    bytes. `catroot` is a CatRoot folder; its *.cat files (every subfolder)
    are the only catalogs this knows."""
    row = identity_of(path)
    row.update(blank_evidence(VERIFIED_BY))
    with _Mapped(path) as mm:
        row["file_sha256"] = sha256_of(mm)
        lay = pe_layout(mm)
        blob = embedded_pkcs7(mm, lay) if lay and lay["cert_size"] else b""
        if lay and lay["cert_size"]:
            row["signature_kind"] = "embedded"
            row.update(_embedded(mm, lay, blob))
        else:
            row.update(_by_catalog(mm, lay, catroot))
    row["parsed_at"] = utc_now()
    return row


def _embedded(mm, lay, blob):
    try:
        sd = parse_signed_data(blob)
    except (DerError, IndexError, ValueError):
        return {"status": code_name(0x8009310B)}            # CRYPT_E_ASN1_BADTAG
    if sd["content_type"] != OID_SPC_INDIRECT_DATA or not sd["content"]:
        return {"status": code_name(0x800B0003)}            # TRUST_E_SUBJECT_FORM_UNKNOWN
    ev, status = signature_evidence(sd)
    out = dict(ev)
    _t, _h, cs, ce = sd["content"]
    try:
        algo, want = _spc_digest(blob, cs, ce)
    except (DerError, IndexError):
        out["status"] = code_name(0x8009310B)
        return out
    if not algo or algo in WEAK_DIGESTS:
        out["status"] = code_name(_E_BAD_ALGID)             # NTE_BAD_ALGID: none, or MD5
        return out
    if pe_hash(mm, lay, algo) != want:
        out["status"] = code_name(0x80096010)               # TRUST_E_BAD_DIGEST
        return out
    out["status"] = status
    return out


def _by_catalog(mm, lay, catroot):
    if not catroot or not os.path.isdir(catroot) or not catalogs_in(catroot):
        return {"signature_kind": "unknown", "status": "catalog_unverified_offline"}
    index = catalog_index(catroot)
    held = []
    algos = ("sha256", "sha1")
    digests = pe_hashes(mm, lay, algos) if lay else flat_hashes(mm, algos)
    for algo in algos:
        for c in index.get(digests[algo], ()):
            if c not in held:
                held.append(c)
    if not held:
        return {"signature_kind": "none", "status": "unsigned"}
    best = None
    for c in sorted(held, key=lambda p: p.lower()):
        try:
            ev, status = catalog_evidence(c)
        except (OSError, DerError, IndexError, ValueError):
            continue
        if best is None or (status == "valid" and best[2] != "valid"):
            best = (c, ev, status)
        if status == "valid":
            break
    if best is None:
        return {"signature_kind": "catalog", "status": code_name(0x8009310B), "catalog_path": held[0]}
    out = dict(best[1])
    out.update({"signature_kind": "catalog", "status": best[2], "catalog_path": best[0]})
    return out


def collect(paths, db_path, catroot=None):
    """Verify the files from their bytes and write the new rows to
    authenticode_signatures in `db_path`; Tally.as_result()."""
    return collect_with(lambda p: verify_file(p, catroot=catroot), paths, db_path, "Offline Authenticode")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Offline Authenticode signer -> authenticode_signatures")
    ap.add_argument("db_path")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--catroot")
    a = ap.parse_args()
    res = collect(a.paths, a.db_path, a.catroot)
    print("[OK] %d records, %d new, %d already there" % (res["records"], res["inserted"], res["duplicates"]))
