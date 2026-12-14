"""Round RAM48-R1, revision 2: what the offline
Authenticode parser must refuse, pinned after the review.

The review found that offline_Authenticode_Claw trusts a chain when each
certificate is signed by the next one, and checks nothing else. A
"Microsoft Windows" certificate issued by an end-entity (CA:FALSE) came back
trusted. The Microsoft Identity Verification Root 2020, which ships as data,
issues code-signing certificates to anyone through Trusted Signing, so any
customer could mint a "Microsoft Windows" signer. These tests pin:

  1. The chain: an issuer that is not a CA, a path-length violation, an
     intermediate expired at signing time, and a signer without the
     code-signing EKU are never `valid`.
  2. Expiry: a signature with no timestamp whose signer has expired is
     `invalid:CERT_E_EXPIRED` (WinVerifyTrust's own word). A timestamp whose
     own signature, message digest or TSA chain does not verify extends
     nothing.
  3. MD5 is never `valid`, neither as the file's digest nor as the signer's.
  4. A huge file is never read whole into memory.

Every signature here is built at test time with `cryptography`: a real
PKCS#7 SignedData with SpcIndirectDataContent, in the certificate table of a
real PE (ram48_r1_fixture.tiny_pe), read by the public verify_file(path).
A test root stands in for Microsoft's: `shipped_roots()` is the one source of
trust anchors, and the tests replace it (contract, "Revision 2"). Two
controls prove the builder: a good chain is `valid`, and a good timestamp
still carries a chain that has expired since.

Run from Crow-Eye/ with the source venv (pytest and cryptography):
    python -m pytest Artifacts_Collectors/tests/test_ram48_r1_review2.py
"""
import datetime
import hashlib
import json
import os
import struct
import subprocess
import sys

import pytest

from Artifacts_Collectors.tests import ram48_r1_fixture as F

x509 = pytest.importorskip("cryptography.x509")
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

CROW_EYE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DT = datetime.datetime

CODE_SIGNING = "1.3.6.1.5.5.7.3.3"
SERVER_AUTH = "1.3.6.1.5.5.7.3.1"
TIME_STAMPING = "1.3.6.1.5.5.7.3.8"
WINDOWS_COMPONENT = "1.3.6.1.4.1.311.10.3.6"
SPC_INDIRECT_DATA = "1.3.6.1.4.1.311.2.1.4"
SPC_PE_IMAGE_DATA = "1.3.6.1.4.1.311.2.1.15"
SIGNED_DATA = "1.2.840.113549.1.7.2"
ID_DATA = "1.2.840.113549.1.7.1"
CONTENT_TYPE = "1.2.840.113549.1.9.3"
MESSAGE_DIGEST = "1.2.840.113549.1.9.4"
SIGNING_TIME = "1.2.840.113549.1.9.5"
COUNTER_SIGNATURE = "1.2.840.113549.1.9.6"
DIGEST_OIDS = {"sha256": "2.16.840.1.101.3.4.2.1", "sha1": "1.3.14.3.2.26", "md5": "1.2.840.113549.2.5"}
HASHES = {"sha256": hashes.SHA256, "sha1": hashes.SHA1, "md5": hashes.MD5}


def _off():
    from Artifacts_Collectors.offline_parsers import offline_Authenticode_Claw
    return offline_Authenticode_Claw


# ---------------------------------------------------------------- DER
def _len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag, body):
    return bytes([tag]) + _len(len(body)) + body


def seq(*parts):
    return tlv(0x30, b"".join(parts))


def set_of(*parts):
    return tlv(0x31, b"".join(sorted(parts)))      # DER: a SET OF is sorted


def oid(dotted):
    p = [int(x) for x in dotted.split(".")]
    body = bytes([40 * p[0] + p[1]])
    for v in p[2:]:
        enc = [v & 0x7F]
        v >>= 7
        while v:
            enc.append(0x80 | (v & 0x7F))
            v >>= 7
        body += bytes(reversed(enc))
    return tlv(0x06, body)


def integer(n):
    return tlv(0x02, n.to_bytes(n.bit_length() // 8 + 1, "big", signed=True))


def alg(dotted, null=True):
    return seq(oid(dotted), b"\x05\x00") if null else seq(oid(dotted))


def utctime(dt):
    return tlv(0x17, dt.strftime("%y%m%d%H%M%SZ").encode("ascii"))


# ---------------------------------------------------------------- a test PKI
def key():
    return ec.generate_private_key(ec.SECP256R1())


def name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_cert(cn, k, issuer=None, ca=False, pathlen=None, eku=None, nb=DT(2020, 1, 1), na=DT(2045, 1, 1)):
    """A certificate for key `k`, issued by `issuer` = (cert, key), or
    self-signed when None. A CA gets keyCertSign; an end entity gets
    digitalSignature and the EKUs given."""
    ikey = issuer[1] if issuer else k
    b = (x509.CertificateBuilder().subject_name(name(cn))
         .issuer_name(issuer[0].subject if issuer else name(cn))
         .public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(nb).not_valid_after(na)
         .add_extension(x509.BasicConstraints(ca=ca, path_length=pathlen if ca else None), critical=True)
         .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=ca,
                                      crl_sign=ca, encipher_only=False, decipher_only=False), critical=True)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(k.public_key()), critical=False))
    if issuer:
        b = b.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ikey.public_key()), critical=False)
    if eku:
        b = b.add_extension(x509.ExtendedKeyUsage([x509.ObjectIdentifier(o) for o in eku]),
                            critical=TIME_STAMPING in eku)
    return b.sign(ikey, hashes.SHA256())


def der(cert):
    return cert.public_bytes(Encoding.DER)


class Pki:
    """A test root (2015-2050), a CA intermediate under it, a TSA under the
    root, and a "Microsoft Windows" signer under the intermediate with the
    code-signing and Windows-component EKUs. Each test bends one piece."""

    def __init__(self):
        self.root_key = key()
        self.root = make_cert("RAM48 Test Root", self.root_key, ca=True, nb=DT(2015, 1, 1), na=DT(2050, 1, 1))
        self.tsa_key = key()
        self.tsa = make_cert("RAM48 Test Time-Stamp", self.tsa_key, (self.root, self.root_key),
                             eku=[TIME_STAMPING], nb=DT(2015, 1, 1), na=DT(2049, 1, 1))

    def ca(self, cn, issuer, **kw):
        k = key()
        return make_cert(cn, k, issuer, ca=True, **kw), k

    def leaf(self, issuer, cn="Microsoft Windows", eku=(CODE_SIGNING, WINDOWS_COMPONENT), k=None, **kw):
        k = k or key()
        return make_cert(cn, k, issuer, eku=list(eku), **kw), k

    def trust(self, monkeypatch, m):
        """The test root is the only shipped root while the test runs."""
        roots = [self.root]
        thumbs = {hashlib.sha1(der(self.root)).hexdigest()}
        monkeypatch.setattr(m, "shipped_roots", lambda: (roots, thumbs))


# ---------------------------------------------------------------- signing a PE
def _sign(k, data, digest):
    if isinstance(k, rsa.RSAPrivateKey):
        return k.sign(data, padding.PKCS1v15(), HASHES[digest]())
    return k.sign(data, ec.ECDSA(HASHES[digest]()))


def _sig_alg(k):
    if isinstance(k, rsa.RSAPrivateKey):
        return alg("1.2.840.113549.1.1.1")
    return alg("1.2.840.10045.4.3.2", null=False)


def pe_layout(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    opt = pe + 24
    dd = opt + (96 if struct.unpack_from("<H", data, opt)[0] == 0x10B else 112)
    return opt + 64, dd + 4 * 8          # checksum, certificate-table entry


def authenticode_hash(data, digest):
    """The PE hash of `data` with no certificate table yet: every byte but
    the checksum and the certificate-table directory entry."""
    chk, sec = pe_layout(data)
    return hashlib.new(digest, bytes(data[:chk]) + bytes(data[chk + 4:sec]) + bytes(data[sec + 8:])).digest()


def counter_signature(tsa, tsa_key, signed_value, when, corrupt=False):
    """A PKCS#9 counter-signature (1.2.840.113549.1.9.6) by `tsa` over
    `signed_value`, the primary signer's signature octets."""
    attrs = set_of(seq(oid(CONTENT_TYPE), set_of(oid(ID_DATA))),
                   seq(oid(SIGNING_TIME), set_of(utctime(when))),
                   seq(oid(MESSAGE_DIGEST), set_of(tlv(0x04, hashlib.sha256(signed_value).digest()))))
    sig = bytearray(_sign(tsa_key, attrs, "sha256"))
    if corrupt:
        sig[-1] ^= 0x01
    return seq(integer(1), seq(tsa.issuer.public_bytes(), integer(tsa.serial_number)),
               alg(DIGEST_OIDS["sha256"]), b"\xA0" + attrs[1:], _sig_alg(tsa_key), tlv(0x04, bytes(sig)))


def signed_pe(path, leaf, leaf_key, bag, digest="sha256", image_digest="sha256", timestamp=None, tag=b""):
    """Write a PE at `path` whose embedded signature is a real Authenticode
    SignedData by `leaf`, carrying the certificates in `bag`.

    timestamp: None, or a dict with tsa, tsa_key, when, and optionally
    corrupt=True (its signature does not verify) or over=b"..." (it
    counter-signs other bytes than this signature)."""
    data = bytearray(F.tiny_pe(b"ram48-r1-review2 " + tag + os.urandom(8)))
    # SpcIndirectDataContent; its messageDigest covers the SEQUENCE's content octets
    spc_body = (seq(oid(SPC_PE_IMAGE_DATA), seq(tlv(0x03, b"\x00"), tlv(0xA0, tlv(0xA2, tlv(0x80, b"")))))
                + seq(alg(DIGEST_OIDS[image_digest]), tlv(0x04, authenticode_hash(data, image_digest))))
    spc = tlv(0x30, spc_body)
    attrs = set_of(seq(oid(CONTENT_TYPE), set_of(oid(SPC_INDIRECT_DATA))),
                   seq(oid(MESSAGE_DIGEST), set_of(tlv(0x04, hashlib.new(digest, spc_body).digest()))))
    signature = _sign(leaf_key, attrs, digest)
    unsigned = b""
    certs = list(bag)
    if timestamp:
        cs = counter_signature(timestamp["tsa"], timestamp["tsa_key"], timestamp.get("over", signature),
                               timestamp["when"], corrupt=timestamp.get("corrupt", False))
        unsigned = tlv(0xA1, seq(oid(COUNTER_SIGNATURE), set_of(cs)))
        certs.append(timestamp["tsa"])
    signer_info = seq(integer(1), seq(leaf.issuer.public_bytes(), integer(leaf.serial_number)),
                      alg(DIGEST_OIDS[digest]), b"\xA0" + attrs[1:], _sig_alg(leaf_key), tlv(0x04, signature),
                      unsigned)
    signed_data = seq(integer(1), set_of(alg(DIGEST_OIDS[digest])),
                      seq(oid(SPC_INDIRECT_DATA), tlv(0xA0, spc)),
                      tlv(0xA0, b"".join(der(c) for c in [leaf] + certs)), set_of(signer_info))
    blob = seq(oid(SIGNED_DATA), tlv(0xA0, signed_data))
    win_cert = struct.pack("<IHH", 8 + len(blob), 0x0200, 0x0002) + blob
    win_cert += bytes(-len(win_cert) % 8)
    _chk, sec = pe_layout(data)
    struct.pack_into("<II", data, sec, len(data), len(win_cert))
    with open(path, "wb") as f:
        f.write(bytes(data) + win_cert)
    return path


def verify(m, path):
    row = m.verify_file(path)
    assert row["signature_kind"] == "embedded", row
    return row


def not_valid(row):
    """Never valid; untrusted or invalid, in the contract's words."""
    s = row["status"]
    return s != "valid" and (s == "untrusted_root" or s.startswith("invalid:"))


@pytest.fixture
def pki():
    return Pki()


# ---------------------------------------------------------------- controls
def test_0_control_a_good_synthetic_chain_is_valid(tmp_path, pki, monkeypatch):
    """Passes before the fix and after: root, CA intermediate, a signer
    with the code-signing EKU, no timestamp, inside its validity now. This
    proves the builder makes a signature offline accepts, so each refusal
    below is the chain's, not the builder's."""
    m = _off()
    pki.trust(monkeypatch, m)
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key))
    leaf, lk = pki.leaf(inter)
    row = verify(m, signed_pe(str(tmp_path / "good.exe"), leaf, lk, [inter[0]]))
    assert row["status"] == "valid", row
    assert row["signer_subject"] == "Microsoft Windows"
    assert row["root_subject"] == "RAM48 Test Root"
    assert row["has_windows_component_eku"] == 1


def test_0_control_a_good_timestamp_carries_a_chain_expired_since(tmp_path, pki, monkeypatch):
    """Passes before the fix and after: the signer (2021 to mid-2024) and
    its intermediate (2020 to 2024) have both expired by now, and a
    timestamp from a TSA under the root says 2023-06-01. The chain is judged
    at the timestamp, as Windows judges the real System32 files."""
    m = _off()
    pki.trust(monkeypatch, m)
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key), nb=DT(2020, 1, 1), na=DT(2024, 1, 1))
    leaf, lk = pki.leaf(inter, nb=DT(2021, 1, 1), na=DT(2024, 6, 1))
    row = verify(m, signed_pe(str(tmp_path / "ts.exe"), leaf, lk, [inter[0]],
                              timestamp={"tsa": pki.tsa, "tsa_key": pki.tsa_key, "when": DT(2023, 6, 1)}))
    assert row["status"] == "valid", row
    assert row["signing_time"] == "2023-06-01 00:00:00"


# ---------------------------------------------------------------- 1. the chain
def _ca_false_issuer(pki):
    """The review's proof: a customer's end-entity certificate (CA:FALSE,
    code signing) issues a "Microsoft Windows" signer."""
    customer = pki.leaf((pki.root, pki.root_key), cn="Some Customer", eku=[CODE_SIGNING])
    return pki.leaf(customer), [customer[0]], None


def _path_length_exceeded(pki):
    """The first intermediate says pathLen 0; a second CA sits under it."""
    first = pki.ca("RAM48 Test PCA pathlen 0", (pki.root, pki.root_key), pathlen=0)
    second = pki.ca("RAM48 Test Sub CA", first)
    return pki.leaf(second), [first[0], second[0]], None


def _intermediate_expired_at_signing(pki):
    """The intermediate expired 2022-01-01; the signer is valid until 2045;
    a good timestamp says 2023-06-01."""
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key), nb=DT(2020, 1, 1), na=DT(2022, 1, 1))
    ts = {"tsa": pki.tsa, "tsa_key": pki.tsa_key, "when": DT(2023, 6, 1)}
    return pki.leaf(inter, nb=DT(2020, 6, 1)), [inter[0]], ts


def _signer_without_code_signing(pki):
    """The signer's EKU names server authentication (and the Windows
    component OID), not code signing."""
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key))
    return pki.leaf(inter, eku=[SERVER_AUTH, WINDOWS_COMPONENT]), [inter[0]], None


CHAINS = {"ca_false_issuer": _ca_false_issuer, "path_length_exceeded": _path_length_exceeded,
          "intermediate_expired_at_signing": _intermediate_expired_at_signing,
          "signer_without_code_signing_eku": _signer_without_code_signing}


@pytest.mark.parametrize("case", sorted(CHAINS))
def test_1_a_chain_that_breaks_x509_rules_is_never_valid(tmp_path, pki, monkeypatch, case):
    """Each chain ends at the trusted test root and every signature in it
    verifies. Each breaks one rule a chain builder must check: basic
    constraints cA, the path length, the intermediate's validity at the
    signing time, the signer's code-signing EKU. Offline says untrusted_root
    or invalid:<code>, never valid. (Before the fix: valid, the High.)"""
    m = _off()
    pki.trust(monkeypatch, m)
    (leaf, lk), bag, ts = CHAINS[case](pki)
    row = verify(m, signed_pe(str(tmp_path / ("%s.exe" % case)), leaf, lk, bag, timestamp=ts))
    assert not_valid(row), (case, row["status"])


# ---------------------------------------------------------------- 2. expiry
def test_2_an_expired_signer_with_no_timestamp_is_cert_e_expired(tmp_path, pki, monkeypatch):
    """No timestamp: the signature is judged now. The signer expired
    2024-01-01, so the status is invalid:CERT_E_EXPIRED, what WinVerifyTrust
    gives and what offline already writes for a timestamp outside the
    signer's validity. (Before the fix: valid.)"""
    m = _off()
    pki.trust(monkeypatch, m)
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key))
    leaf, lk = pki.leaf(inter, nb=DT(2021, 1, 1), na=DT(2024, 1, 1))
    row = verify(m, signed_pe(str(tmp_path / "expired.exe"), leaf, lk, [inter[0]]))
    assert row["status"] == "invalid:CERT_E_EXPIRED", (row["status"], row)


def _ts_bad_signature(pki):
    return {"tsa": pki.tsa, "tsa_key": pki.tsa_key, "when": DT(2023, 6, 1), "corrupt": True}


def _ts_over_other_bytes(pki):
    """A real timestamp lifted from another signature: its messageDigest
    is not this signature's."""
    return {"tsa": pki.tsa, "tsa_key": pki.tsa_key, "when": DT(2023, 6, 1), "over": b"another signature"}


def _ts_untrusted_tsa(pki):
    """Signed by a self-made TSA that no shipped root issues: anyone can
    mint a time."""
    k = key()
    return {"tsa": make_cert("Self-made Time-Stamp", k, ca=False, eku=[TIME_STAMPING]), "tsa_key": k,
            "when": DT(2023, 6, 1)}


TIMESTAMPS = {"its_signature_does_not_verify": _ts_bad_signature, "it_signs_other_bytes": _ts_over_other_bytes,
              "its_tsa_is_not_trusted": _ts_untrusted_tsa}


@pytest.mark.parametrize("case", sorted(TIMESTAMPS))
def test_2_a_timestamp_that_does_not_verify_extends_nothing(tmp_path, pki, monkeypatch, case):
    """The signer expired 2024-01-01; the timestamp claims 2023-06-01 but
    does not verify. It is no timestamp, so the signature is judged now and
    is not valid. (Before the fix: valid, from the time alone.)"""
    m = _off()
    pki.trust(monkeypatch, m)
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key))
    leaf, lk = pki.leaf(inter, nb=DT(2021, 1, 1), na=DT(2024, 1, 1))
    row = verify(m, signed_pe(str(tmp_path / ("%s.exe" % case)), leaf, lk, [inter[0]],
                              timestamp=TIMESTAMPS[case](pki)))
    assert not_valid(row), (case, row["status"])


# ---------------------------------------------------------------- 3. MD5
@pytest.mark.parametrize("where", ["file_digest", "signer_digest"])
def test_3_md5_is_never_valid(tmp_path, pki, monkeypatch, where):
    """MD5 collides: neither the file's Authenticode digest nor the
    signer's digest may be MD5 in a valid row. The chain is good.
    (Before the fix: valid.)"""
    m = _off()
    pki.trust(monkeypatch, m)
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key))
    kw = {"image_digest": "md5"}
    lk = None
    if where == "signer_digest":
        lk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        kw = {"digest": "md5"}
        try:
            _sign(lk, b"probe", "md5")
        except Exception as e:      # this OpenSSL refuses MD5 signatures
            pytest.skip("cryptography cannot make an MD5 signature here: %s" % e)
    leaf, lk = pki.leaf(inter, k=lk)
    row = verify(m, signed_pe(str(tmp_path / ("md5_%s.exe" % where)), leaf, lk, [inter[0]], **kw))
    assert not_valid(row), (where, row["status"])


# ---------------------------------------------------------------- 4. huge files
MEMORY_LIMIT = 384 << 20

_CHILD = r'''
import ctypes, json, sys
LIMIT, ROOT, PATH, CATROOT = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4] or None
k = ctypes.WinDLL("kernel32", use_last_error=True)


class Basic(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
                ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", ctypes.c_uint32), ("f", ctypes.c_size_t),
                ("g", ctypes.c_uint32), ("h", ctypes.c_uint32)]


class Ext(ctypes.Structure):
    _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcess", ctypes.c_size_t), ("PeakJob", ctypes.c_size_t)]


k.CreateJobObjectW.restype = ctypes.c_void_p
k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
k.GetCurrentProcess.restype = ctypes.c_void_p
k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
job = k.CreateJobObjectW(None, None)
info = Ext()
info.Basic.LimitFlags = 0x100           # JOB_OBJECT_LIMIT_PROCESS_MEMORY
info.ProcessMemoryLimit = LIMIT
if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
    print("NOJOB %d" % ctypes.get_last_error())
    sys.exit(3)
try:                                    # the guard bites: twice the limit cannot be had
    probe = bytearray(2 * LIMIT)
    del probe
    print("NOGUARD")
    sys.exit(4)
except MemoryError:
    pass
sys.path.insert(0, ROOT)
from Artifacts_Collectors.offline_parsers import offline_Authenticode_Claw as m
row = m.verify_file(PATH, catroot=CATROOT)
print("ROW " + json.dumps(row))
'''


def _sparse(path, size, head, tail=bytes(8)):
    """A sparse file of `size` bytes: `head` at 0, `tail` at the end, a
    hole between. Skips when the volume cannot make it sparse; nothing is
    written to the hole (no truncate: the C runtime extends a file by
    writing zeros)."""
    import ctypes
    import msvcrt
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                  ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    k.GetCompressedFileSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    k.GetCompressedFileSizeW.restype = ctypes.c_uint32
    with open(path, "wb") as f:
        got = ctypes.c_uint32(0)
        if not k.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), 0x000900C4, None, 0, None, 0,
                                 ctypes.byref(got), None):      # FSCTL_SET_SPARSE
            f.close()
            os.remove(path)
            pytest.skip("this volume cannot make a sparse file (error %d)" % ctypes.get_last_error())
        f.write(head)
        f.seek(size - len(tail))
        f.write(tail)
    high = ctypes.c_uint32(0)
    on_disk = k.GetCompressedFileSizeW(path, ctypes.byref(high)) | (high.value << 32)
    if on_disk > 64 << 20:
        os.remove(path)
        pytest.skip("the sparse file took %d bytes on disk" % on_disk)


def _child(tmp_path, path, catroot=""):
    script = tmp_path / "ram48_r1_huge_child.py"
    script.write_text(_CHILD, encoding="utf-8")
    try:
        p = subprocess.run([sys.executable, "-I", str(script), str(MEMORY_LIMIT), CROW_EYE, path, catroot],
                           capture_output=True, text=True, timeout=180)
    finally:
        os.remove(path)
    out = p.stdout.strip()
    if out.startswith("NOJOB") or out.startswith("NOGUARD"):
        pytest.skip("no process memory limit on this machine: %s" % out)
    rows = [ln[4:] for ln in out.splitlines() if ln.startswith("ROW ")]
    assert p.returncode == 0 and rows, (
        "offline verify_file did not finish within %d MB: it reads the file into memory\n%s"
        % (MEMORY_LIMIT >> 20, (p.stderr or out)[-1500:]))
    return json.loads(rows[-1])


@pytest.mark.skipif(os.name != "nt", reason="the memory guard is a Windows job object")
def test_4_a_3_gb_signed_file_is_verified_in_bounded_memory(tmp_path):
    """A 3 GB sparse PE whose certificate table sits at its end, verified
    by a child process limited to 384 MB of committed memory. The file's
    SHA-256 and its Authenticode hash must stream. The signature's digest is
    deliberately wrong, so the whole file is hashed: invalid:TRUST_E_BAD_DIGEST.
    (Before the fix: MemoryError, from slicing the mapped file.)"""
    pki = Pki()
    inter = pki.ca("RAM48 Test PCA", (pki.root, pki.root_key))
    leaf, lk = pki.leaf(inter)
    small = str(tmp_path / "small.exe")
    signed_pe(small, leaf, lk, [inter[0]])
    with open(small, "rb") as f:
        data = bytearray(f.read())
    os.remove(small)
    chk, sec = pe_layout(data)
    cert_off, cert_size = struct.unpack_from("<II", data, sec)
    head, table = data[:cert_off], bytes(data[cert_off:cert_off + cert_size])
    size = 3 << 30
    struct.pack_into("<II", head, sec, size - len(table), len(table))
    path = str(tmp_path / "huge_signed.exe")
    _sparse(path, size, bytes(head), table)
    row = _child(tmp_path, path)
    assert row["file_size"] == size
    assert row["signature_kind"] == "embedded"
    assert row["status"] == "invalid:TRUST_E_BAD_DIGEST", row
    assert len(row["file_sha256"]) == 64


@pytest.mark.skipif(os.name != "nt", reason="the memory guard is a Windows job object")
def test_4_a_1_gb_file_looked_up_in_catalogs_is_hashed_in_bounded_memory(tmp_path):
    """A 1 GB sparse PE with no certificate table, looked up in a CatRoot
    folder (one catalog that cannot hold it), by the same 384 MB child: the
    catalog lookup's Authenticode hashes stream too. No catalog holds it:
    none / unsigned. (Before the fix: MemoryError.)"""
    catroot = tmp_path / "CatRoot" / F.CATROOT_GUID
    catroot.mkdir(parents=True)
    (catroot / "ram48-not-a-catalog.cat").write_bytes(b"\x30\x03\x02\x01\x00")
    path = str(tmp_path / "huge_plain.exe")
    _sparse(path, 1 << 30, F.tiny_pe(b"ram48-r1-review2 huge " + os.urandom(8)))
    row = _child(tmp_path, path, str(catroot))
    assert row["file_size"] == 1 << 30
    assert (row["signature_kind"], row["status"]) == ("none", "unsigned"), row
