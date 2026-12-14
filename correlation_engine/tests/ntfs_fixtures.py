"""Synthetic NTFS structures for the integrity tests: FILE records with their
update-sequence protection applied, a flat $MFT file, and a $LogFile with two
restart pages and some log record pages.

Built byte by byte from the documented layouts (libfsntfs, the Linux ntfs
driver), so a test can plant exactly one change - a timestomp, a torn
stride, a BAAD record, a flipped in-use flag - and nothing else.
"""
import struct

FT_2020 = 132223104000000000          # 2020-01-01 00:00:00 UTC
SECOND = 10_000_000


def _resident(attr_type, content, name=""):
    """One resident attribute: 0x18-byte header (+ name), then the value."""
    name_b = name.encode("utf-16le")
    name_off = 0x18
    value_off = name_off + len(name_b)
    value_off += (-value_off) % 8
    length = value_off + len(content)
    length += (-length) % 8
    a = bytearray(length)
    struct.pack_into("<IIBBHHH", a, 0, attr_type, length, 0, len(name) if name else 0,
                     name_off if name else 0, 0, 0)
    struct.pack_into("<IHBB", a, 0x10, len(content), value_off, 0, 0)
    a[name_off:name_off + len(name_b)] = name_b
    a[value_off:value_off + len(content)] = content
    return bytes(a)


def si_content(created, modified=None, mft_modified=None, accessed=None, attrs=0x20,
               security_id=0x100, usn=0):
    modified = created if modified is None else modified
    mft_modified = created if mft_modified is None else mft_modified
    accessed = created if accessed is None else accessed
    return struct.pack("<QQQQIIIIIIQQ", created, modified, mft_modified, accessed, attrs,
                       0, 0, 0, 0, security_id, 0, usn)


def fn_content(name, parent=5, parent_seq=5, created=FT_2020, modified=None,
               mft_modified=None, accessed=None, namespace=1, size=0):
    modified = created if modified is None else modified
    mft_modified = created if mft_modified is None else mft_modified
    accessed = created if accessed is None else accessed
    ref = parent | (parent_seq << 48)
    nb = name.encode("utf-16le")
    return struct.pack("<QQQQQQQIIBB", ref, created, modified, mft_modified, accessed,
                       size, size, 0x20, 0, len(name), namespace) + nb


def file_record(number, name="file.txt", seq=1, in_use=True, directory=False, lsn=1000,
                si=None, fns=None, data=b"hello", links=None, base_ref=0, record_size=1024,
                usa_value=7, extra_attrs=(), signature=b"FILE", no_attributes=False):
    """A protected FILE record (as it sits on disk, before fixups)."""
    if si is None:
        si = si_content(FT_2020)
    if fns is None:
        fns = [fn_content(name)]
    attrs = []
    if not no_attributes:
        if si is not False:
            attrs.append(_resident(0x10, si))
        for fn in fns:
            attrs.append(_resident(0x30, fn))
        if data is not None:
            attrs.append(_resident(0x80, data))
        attrs.extend(extra_attrs)
    usa_count = record_size // 512 + 1
    usa_off = 0x30
    attr_off = usa_off + 2 * usa_count
    attr_off += (-attr_off) % 8
    body = b"".join(attrs) + struct.pack("<II", 0xFFFFFFFF, 0)
    used = attr_off + len(body)
    rec = bytearray(record_size)
    flags = (1 if in_use else 0) | (2 if directory else 0)
    links = len(fns) if links is None else links
    struct.pack_into("<4sHHQHHHHIIQHHI", rec, 0, signature, usa_off, usa_count, lsn, seq,
                     links, attr_off, flags, used, record_size, base_ref, len(attrs) + 1, 0,
                     number)
    rec[attr_off:attr_off + len(body)] = body
    return protect(rec, usa_value)


def protect(rec, usa_value=7, stride=512):
    """Apply the update-sequence protection: save each stride's last two bytes
    in the array and write the sequence number there."""
    rec = bytearray(rec)
    usa_off, usa_count = struct.unpack_from("<HH", rec, 4)
    struct.pack_into("<H", rec, usa_off, usa_value)
    for k in range(1, usa_count):
        e = k * stride - 2
        rec[usa_off + 2 * k:usa_off + 2 * k + 2] = rec[e:e + 2]
        struct.pack_into("<H", rec, e, usa_value)
    return bytes(rec)


def tear(rec, stride_index=1, stride=512):
    """A torn write: one stride's last two bytes no longer hold the sequence."""
    rec = bytearray(rec)
    e = stride_index * stride - 2
    rec[e:e + 2] = b"\xAB\xCD"
    return bytes(rec)


def metadata_records(record_size=1024):
    """Records 0-23 as NTFS keeps them: 0-15 metadata files, 16-23 reserved."""
    out = []
    names = ["$MFT", "$MFTMirr", "$LogFile", "$Volume", "$AttrDef", ".", "$Bitmap",
             "$Boot", "$BadClus", "$Secure", "$UpCase", "$Extend"]
    for n in range(24):
        if n < len(names):
            out.append(file_record(n, names[n], seq=n or 1, data=b"", lsn=500 + n,
                                   record_size=record_size))
        else:
            out.append(file_record(n, "", seq=n, in_use=(n < 16), fns=[], si=False, data=None,
                                   no_attributes=True, lsn=0, record_size=record_size))
    return out


def mft_file(path, records):
    with open(path, "wb") as fh:
        for r in records:
            fh.write(r)


def standard_volume(n_files=40, record_size=1024):
    """24 metadata / reserved records, then ``n_files`` ordinary files."""
    recs = metadata_records(record_size)
    for i in range(n_files):
        rn = 24 + i
        recs.append(file_record(rn, "file_%03d.txt" % i, seq=1, lsn=2000 + rn,
                                si=si_content(FT_2020 + rn * SECOND),
                                fns=[fn_content("file_%03d.txt" % i, created=FT_2020 + rn * SECOND)],
                                record_size=record_size))
    return recs


# ---------------------------------------------------------------- $LogFile --
def restart_page(current_lsn, clean=True, page=4096, major=2, minor=0, magic=b"RSTR"):
    p = bytearray(page)
    struct.pack_into("<4sHHQIIHhh", p, 0, magic, 0x1E, page // 512 + 1, 0, page, page, 0x30,
                     minor, major)
    struct.pack_into("<QHHHHIHHqIHHI", p, 0x30, current_lsn, 1, 0xFFFF, 0,
                     0x0002 if clean else 0, 44, 0x40, 0x40, 64 * 1024 * 1024, 0, 0x30, 0x40, 1)
    return bytes(p)


def record_page(last_lsn, last_end_lsn=None, page=4096):
    p = bytearray(page)
    flags = 1 if last_end_lsn is not None else 0
    struct.pack_into("<4sHHQIHHH", p, 0, b"RCRD", 0x28, page // 512 + 1, last_lsn, flags, 1, 1, 0)
    if last_end_lsn is not None:
        struct.pack_into("<Q", p, 0x20, last_end_lsn)
    return bytes(p)


def logfile(highest=5000, pages=6, clean=True, second_restart=True):
    """Two restart pages, then log record pages whose highest LSN is ``highest``."""
    out = [restart_page(highest - 100, clean),
           restart_page(highest - 200, clean) if second_restart else b"\xff" * 4096]
    for k in range(pages):
        lsn = highest - (pages - 1 - k) * 10
        out.append(record_page(lsn - 5, lsn))
    return b"".join(out)
