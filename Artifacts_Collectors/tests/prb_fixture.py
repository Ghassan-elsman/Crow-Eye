"""Round PR-B: the stores the locked tests parse, synthesised byte for byte in
a temporary folder and shaped as the rows a server once rejected:

    indexeddb(prof)          an IndexedDB LevelDB whose raw records collapse
                             under `_printable`: a data record (index 1) and
                             its exists-entry (index 2), number keys 2.0 and
                             3.0, UTF-16BE string keys "k\\x01" and "k\\x02";
                             three versions of one key across two WriteBatches
                             (a put, a later put, a delete); and the same
                             record again in an .ldb, as a compaction leaves it
    extension_storage(prof)  an extension's LevelDB with two raw keys that
                             print alike, in one batch with a delete
    reporting_nel(prof)      `Network\\Reporting and NEL` as the LevelDB the
                             parser reads, two raw keys that print alike
    network_state(prof)      `Network Persistent State`: one server under two
                             network anonymization keys and a cross-site flag,
                             a broken alternative service likewise, an older
                             `isolation` list, and an entry with no partition
    blockfile_cache(prof)    a blockfile cache whose keys carry Chromium's
                             `1/0/` prefix before `_dk_` (the url came out
                             empty), one resource under two top-frame sites
                             and another resource, all fetched in one second
    simple_cache(prof)       a Simple Cache entry with the same key form
    cache_storage(prof)      `Service Worker\\CacheStorage\\<hash>\\index.txt`
                             as the CacheStorageIndex protobuf it is, in the
                             Edge and Gmail shapes (the parser read it as UTF-8
                             text into `scope`, NULs and all)

Nothing here is anyone's evidence: every origin, key, value and name is made
up (example.com / .example hosts); only the byte layouts are Chromium's.

Everything is parsed through the parser's own chain - discover_offline_profiles
then parse_browser_data - never a reader of our own.
"""

import json
import os
import sqlite3
import struct
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import Artifacts_Collectors.Browser_Claw as BC  # noqa: E402

WEBKIT_EPOCH = 11644473600
# 2026-11-14 08:11:00 UTC: a fixed synthetic fetch time.
T_FETCH = 1794643860
USER = "owner"

# ---------------------------------------------------------------------------
# The contract's identities (PRB-TEST-CONTRACT.md, "The identities").
# The display columns `key` and `url` stay in them so an older agent's rows,
# which carry no key_hex / seq / cache_key, are told apart exactly as today.
# ---------------------------------------------------------------------------
IDENTITY = {
    "browser_indexeddb": ["source_path", "origin", "database_name", "object_store",
                          "index_id", "key", "key_hex", "seq"],
    "browser_extension_storage": ["source_path", "extension_id", "key", "key_hex", "seq"],
    "browser_cache": ["source_path", "url", "cache_key", "response_time"],
    "browser_network_state": ["source_path", "source", "host_or_key", "partition_key",
                              "key_hex", "seq"],
}

NEW_COLUMNS = {
    "browser_indexeddb": {"index_id": "INTEGER", "key_hex": "TEXT", "seq": "INTEGER"},
    "browser_extension_storage": {"key_hex": "TEXT"},
    "browser_cache": {"cache_key": "TEXT"},
    "browser_network_state": {"partition_key": "TEXT", "key_hex": "TEXT", "seq": "INTEGER"},
    "browser_service_worker": {"cache_name": "TEXT"},
}

# The schemas as round UB2 (bc23feb) left them: an older case's tables.
OLD_SCHEMAS = {
    "browser_indexeddb": (
        "browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, origin TEXT, database_name TEXT, "
        "object_store TEXT, key TEXT, value TEXT, blob_path TEXT, is_deleted INTEGER"),
    "browser_extension_storage": (
        "browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, extension_id TEXT, store_kind TEXT, "
        "key TEXT, value TEXT, is_deleted INTEGER, seq INTEGER"),
    "browser_cache": (
        "browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, url TEXT, request_time TEXT, "
        "response_time TEXT, http_status INTEGER, content_type TEXT, "
        "content_length INTEGER, content_encoding TEXT, server_headers TEXT, "
        "extracted_body_path TEXT, cache_format TEXT"),
    "browser_network_state": (
        "browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, source TEXT, host_or_key TEXT, "
        "detail TEXT, expiry TEXT"),
    "browser_service_worker": (
        "browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, scope TEXT, resource_url TEXT, "
        "response_time TEXT, content_length INTEGER, extracted_body_path TEXT, "
        "request_method TEXT, http_status INTEGER, content_type TEXT, "
        "content_encoding TEXT, server_headers TEXT"),
}


def _mkdirs(path):
    os.makedirs(path, exist_ok=True)
    return path


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


# ---------------------------------------------------------------------------
# LevelDB: a .log of WriteBatches and an uncompressed .ldb table
# ---------------------------------------------------------------------------
LOG_BLOCK = 32768


def write_log(path, batches):
    """`batches`: [(base_seq, [("put", key, value) | ("del", key)])]. Each
    batch is one WriteBatch record (fragmented across 32 KiB blocks as
    LevelDB does). Returns [(key, value, is_deleted, seq)] in write order,
    each entry's seq its batch's base + its position (LevelDB's own rule)."""
    out = bytearray()
    written = []
    for base, entries in batches:
        body = bytearray(struct.pack("<QI", base, len(entries)))
        for i, e in enumerate(entries):
            if e[0] == "put":
                _op, k, v = e
                body += b"\x01" + varint(len(k)) + k + varint(len(v)) + v
                written.append((bytes(k), bytes(v), 0, base + i))
            else:
                _op, k = e
                body += b"\x00" + varint(len(k)) + k
                written.append((bytes(k), b"", 1, base + i))
        data = bytes(body)
        first = True
        while True:
            left = LOG_BLOCK - len(out) % LOG_BLOCK
            if left < 7:
                out += b"\x00" * left
                left = LOG_BLOCK
            avail = left - 7
            frag, data = data[:avail], data[avail:]
            last = not data
            rtype = 1 if (first and last) else 2 if first else 4 if last else 3
            out += b"\x00\x00\x00\x00" + struct.pack("<HB", len(frag), rtype) + frag
            first = False
            if last:
                break
    with open(path, "wb") as fh:
        fh.write(bytes(out))
    return written


def _block(entries):
    """One LevelDB block, every entry a restart point (no shared prefix)."""
    body = bytearray()
    restarts = []
    for k, v in entries:
        restarts.append(len(body))
        body += varint(0) + varint(len(k)) + varint(len(v)) + k + v
    for r in restarts or [0]:
        body += struct.pack("<I", r)
    body += struct.pack("<I", len(restarts) or 1)
    return bytes(body)


def write_table(path, records):
    """`records`: [(user_key, seq, is_deleted, value)] written as one
    uncompressed .ldb (internal key = user key + seq<<8|type). Returns them
    as (key, value, is_deleted, seq) the way iter_leveldb yields them."""
    ordered = sorted(records, key=lambda r: (r[0], -r[1]))
    entries = [(k + struct.pack("<Q", (seq << 8) | (0 if dele else 1)), v if not dele else b"")
               for k, seq, dele, v in ordered]
    out = bytearray()
    data_block = _block(entries)
    data_off = len(out)
    out += data_block + b"\x00" + b"\x00" * 4
    meta = _block([])
    meta_off = len(out)
    out += meta + b"\x00" + b"\x00" * 4
    handle = varint(data_off) + varint(len(data_block))
    index = _block([(entries[-1][0] if entries else b"", handle)])
    index_off = len(out)
    out += index + b"\x00" + b"\x00" * 4
    footer = varint(meta_off) + varint(len(meta)) + varint(index_off) + varint(len(index))
    footer += b"\x00" * (40 - len(footer))
    out += footer + struct.pack("<Q", BC._LEVELDB_MAGIC)
    with open(path, "wb") as fh:
        fh.write(bytes(out))
    return [(bytes(k), bytes(v) if not d else b"", 1 if d else 0, s) for k, s, d, v in ordered]


# ---------------------------------------------------------------------------
# IndexedDB keys (content/browser/indexed_db/indexed_db_leveldb_coding.cc)
# ---------------------------------------------------------------------------

def _le(n, minimum=1):
    width = max(minimum, (n.bit_length() + 7) // 8)
    return n.to_bytes(width, "little")


def key_prefix(db, store, index):
    d, s, i = _le(db), _le(store), _le(index)
    first = ((len(d) - 1) << 5) | ((len(s) - 1) << 2) | (len(i) - 1)
    return bytes([first]) + d + s + i


def idb_number(x):
    return b"\x03" + struct.pack("<d", x)


def idb_string(text):
    return b"\x01" + varint(len(text)) + text.encode("utf-16-be")


DATA, EXISTS = 1, 2
IDB_ORIGIN = "https_app.example_0"


def indexeddb(prof):
    """The IndexedDB store above. Returns {"dir", "origin", "records"}:
    every raw record the parser should report, as
    {"key": bytes, "seq", "is_deleted", "value": bytes, "index_id", "db", "store"}
    - one per distinct (raw key, seq, kind); the .ldb's copy of a .log record
    is the SAME record (an identical repeat), not another."""
    ldb = _mkdirs(os.path.join(prof, "IndexedDB", IDB_ORIGIN + ".indexeddb.leveldb"))
    names = key_prefix(1, 0, 0)
    # Object-store names (ObjectStoreMetaData type 0), UTF-16BE.
    meta = [
        ("put", names + b"\x32\x01\x00", "messages".encode("utf-16-be")),
        ("put", names + b"\x32\x02\x00", "drafts".encode("utf-16-be")),
    ]
    n2, n3 = idb_number(2.0), idb_number(3.0)
    s1, s2 = idb_string("k\x01"), idb_string("k\x02")
    batch_a = [
        ("put", key_prefix(1, 1, DATA) + n2, b"\x08\xff\x0f\"\x05alpha"),
        ("put", key_prefix(1, 1, EXISTS) + n2, varint(1)),
        ("put", key_prefix(1, 1, DATA) + n3, b"\x08\xff\x0f\"\x05bravo"),
        ("put", key_prefix(1, 1, EXISTS) + n3, varint(1)),
        ("put", key_prefix(1, 2, DATA) + s1, b"\x08\xff\x0f\"\x04note"),
        ("put", key_prefix(1, 2, DATA) + s2, b"\x08\xff\x0f\"\x04note"),
    ]
    batch_b = [
        ("put", key_prefix(1, 1, DATA) + n2, b"\x08\xff\x0f\"\x07alpha-2"),
        ("del", key_prefix(1, 1, DATA) + n3),
    ]
    log = write_log(os.path.join(ldb, "000005.log"),
                    [(10, meta), (100, batch_a), (200, batch_b)])
    # A compaction copied the first data record into a table without the log
    # being gone yet: the same record, same seq, read twice.
    table = write_table(os.path.join(ldb, "000007.ldb"), [
        (key_prefix(1, 1, DATA) + n2, 100, False, b"\x08\xff\x0f\"\x05alpha")])
    seen = {}
    for k, v, d, s in log + table:
        decoded = BC._idb_decode_prefix(k)
        seen[(k, s, d)] = {"key": k, "seq": s, "is_deleted": d, "value": v,
                           "db": decoded[0], "store": decoded[1], "index_id": decoded[2]}
    return {"dir": ldb, "origin": IDB_ORIGIN, "records": list(seen.values()),
            "rows_read": len(log) + len(table)}


EXT_ID = "abcdefghijklmnopabcdefghijklmnop"


def extension_storage(prof):
    ldb = _mkdirs(os.path.join(prof, "Local Extension Settings", EXT_ID))
    written = write_log(os.path.join(ldb, "000003.log"), [
        (7, [("put", b"\x01cfg", b"\"one\""),
             ("put", b"\x02cfg", b"\"two\""),
             ("del", b"\x01cfg")]),
    ])
    return {"dir": ldb, "records": written}


def reporting_nel(prof):
    ldb = _mkdirs(os.path.join(prof, "Network", "Reporting and NEL"))
    written = write_log(os.path.join(ldb, "000003.log"), [
        (50, [("put", b"\x01report.example", b"{\"group\":\"a\"}"),
              ("put", b"\x02report.example", b"{\"group\":\"b\"}")]),
    ])
    return {"dir": ldb, "records": written}


# ---------------------------------------------------------------------------
# Network Persistent State
# ---------------------------------------------------------------------------

def site_pickle(site):
    """A SchemefulSite as Network Persistent State stores it inside an
    `anonymization` list: base64 of a Pickle (payload size, string length,
    the string padded to 4)."""
    import base64
    raw = site.encode("ascii")
    padded = raw + b"\x00" * ((4 - len(raw) % 4) % 4)
    payload = struct.pack("<I", len(raw)) + padded
    return base64.b64encode(struct.pack("<I", len(payload)) + payload).decode("ascii")


SITE_A, SITE_B, SITE_C = "https://site-a.example", "https://site-b.example", "https://site-c.example"
CDN = "https://cdn.example:443"


def network_state(prof):
    net = _mkdirs(os.path.join(prof, "Network"))
    alt = [{"advertised_alpns": ["h3"], "expiration": "13400000000000000",
            "port": 443, "protocol_str": "quic"}]
    servers = [
        {"anonymization": [site_pickle(SITE_A), False, 0], "server": CDN,
         "supports_spdy": True, "alternative_service": alt},
        {"anonymization": [site_pickle(SITE_B), False, 0], "server": CDN,
         "supports_spdy": True, "alternative_service": alt},
        {"anonymization": [site_pickle(SITE_A), True, 0], "server": CDN,
         "supports_spdy": True, "alternative_service": alt},
        {"isolation": [SITE_C, SITE_C], "server": "https://old.example:443",
         "supports_spdy": True},
        {"anonymization": [], "server": "https://nopartition.example:443",
         "supports_spdy": True},
    ]
    broken = [
        {"anonymization": [site_pickle(SITE_A), False, 0], "broken_count": 1,
         "host": "cdn.example", "port": 443, "protocol_str": "quic",
         "broken_until": "1794650000"},
        {"anonymization": [site_pickle(SITE_B), False, 0], "broken_count": 1,
         "host": "cdn.example", "port": 443, "protocol_str": "quic",
         "broken_until": "1794650000"},
    ]
    doc = {"net": {"http_server_properties": {
        "broken_alternative_services": broken, "servers": servers,
        "supports_quic": {"address": "192.0.2.10", "used_quic": True}, "version": 5}}}
    path = os.path.join(net, "Network Persistent State")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    return path


# ---------------------------------------------------------------------------
# HTTP cache: blockfile and Simple Cache
# ---------------------------------------------------------------------------
# (raw key, the resource url the row must carry, response second offset)
CACHE_KEYS = [
    ("1/0/_dk_%s %s https://cdn.example/lib.js" % (SITE_A, SITE_A), "https://cdn.example/lib.js"),
    ("1/0/_dk_%s %s https://cdn.example/lib.js" % (SITE_B, SITE_B), "https://cdn.example/lib.js"),
    ("1/0/_dk_%s %s https://cdn.example/app.css" % (SITE_A, SITE_A), "https://cdn.example/app.css"),
    ("1/0/_dk_s_%s https://frame.example https://frame.example/embed.html" % SITE_A,
     "https://frame.example/embed.html"),
    ("1/0/_dk_cn_%s %s https://site-d.example/" % ("https://site-d.example", "https://site-d.example"),
     "https://site-d.example/"),
    ("_dk_%s %s https://img.example/a.png" % (SITE_C, SITE_C), "https://img.example/a.png"),
    ("https://plain.example/x.js", "https://plain.example/x.js"),
]


def _webkit_us(unix):
    return int((unix + WEBKIT_EPOCH) * 1000000)


def _stream0(unix, status="200 OK", ctype="text/javascript"):
    head = ("HTTP/1.1 %s\x00content-type: %s\x00content-length: 10\x00\x00" % (status, ctype)).encode()
    pre = bytearray(40)
    struct.pack_into("<IIIqq", pre, 0, 0, 0, 3, _webkit_us(unix) - 50000, _webkit_us(unix))
    struct.pack_into("<I", pre, 36, len(head))
    return bytes(pre) + head


def _addr(file_type, selector, block, blocks=1):
    return 0x80000000 | (file_type << 28) | ((blocks - 1) << 24) | (selector << 16) | block


def blockfile_cache(prof, keys=CACHE_KEYS, when=T_FETCH):
    """A blockfile cache: `index`, data_1 (256-byte EntryStore blocks) and
    data_2 (1 KiB blocks holding each entry's stream 0). Every entry is
    fetched in the same second (`when`)."""
    cache = _mkdirs(os.path.join(prof, "Cache", "Cache_Data"))
    table_len = 16
    index = bytearray(0x100 + table_len * 4)
    struct.pack_into("<I", index, 0, BC._BLOCKFILE_INDEX_MAGIC)
    struct.pack_into("<I", index, 0x1C, table_len)
    data1 = bytearray(8192 + 256 * len(keys))
    data2 = bytearray(8192 + 1024 * len(keys))
    for blob in (data1, data2):
        struct.pack_into("<I", blob, 0, BC._BLOCKFILE_DATA_MAGIC)
    table_off = len(index) - table_len * 4
    for i, (key, _url) in enumerate(keys):
        raw = key.encode("utf-8")
        assert len(raw) <= 256 - 0x60, "inline key only"
        entry = bytearray(256)
        struct.pack_into("<I", entry, 0x20, len(raw))
        struct.pack_into("<I", entry, 0x24, 0)
        struct.pack_into("<I", entry, 0x38, _addr(3, 2, i))
        entry[0x60:0x60 + len(raw)] = raw
        data1[8192 + 256 * i:8192 + 256 * (i + 1)] = entry
        s0 = _stream0(when)
        data2[8192 + 1024 * i:8192 + 1024 * i + len(s0)] = s0
        struct.pack_into("<I", index, table_off + 4 * i, _addr(2, 1, i))
    for name, blob in (("index", index), ("data_1", data1), ("data_2", data2),
                       ("data_3", bytearray(struct.pack("<I", BC._BLOCKFILE_DATA_MAGIC)) + bytearray(8188))):
        with open(os.path.join(cache, name), "wb") as fh:
            fh.write(bytes(blob))
    return cache


def simple_cache(prof, keys=CACHE_KEYS[:3]):
    cache = _mkdirs(os.path.join(prof, "Cache", "Cache_Data"))
    for i, (key, _url) in enumerate(keys):
        raw = key.encode("utf-8")
        head = struct.pack("<QIII", BC._SIMPLE_CACHE_MAGIC64, 5, len(raw), 0x1234 + i)
        with open(os.path.join(cache, "%016x_0" % (0xA000 + i)), "wb") as fh:
            fh.write(head + raw + b"body-bytes" * 4)
    return cache


# ---------------------------------------------------------------------------
# CacheStorage index.txt (content/browser/cache_storage/cache_storage.proto)
# ---------------------------------------------------------------------------

def _pb_len(field, payload):
    return varint((field << 3) | 2) + varint(len(payload)) + payload


def _pb_int(field, value):
    return varint(field << 3) + varint(value)


def cache_storage_index(origin, caches):
    """`caches`: [(name, cache_dir, size)]. The shape Edge and Chromium write
    today: repeated Cache {1 name, 2 cache_dir, 3 size, 5 padding,
    6 padding_version, 7 the name again as UTF-16LE}, then 2 origin,
    3 storage key, 4 and 5 two varints."""
    out = bytearray()
    for name, cache_dir, size in caches:
        cache = (_pb_len(1, name.encode()) + _pb_len(2, cache_dir.encode()) +
                 _pb_int(3, size) + _pb_int(5, 0) + _pb_int(6, 3) +
                 _pb_len(7, name.encode("utf-16-le")))
        out += _pb_len(1, cache)
    out += _pb_len(2, origin.encode()) + _pb_len(3, origin.encode())
    out += _pb_int(4, 34) + _pb_int(5, 1)
    return bytes(out)


EDGE_SHAPE = ("https://ntp.example.com/", [
    ("shell-base-V1", "0d6226b4-edd0-4614-8ab5-99a732497103", 64256),
    ("shell-base-fallback-V1", "1fa8bb01-69f9-43aa-a38a-19d0d086c1f4", 64000),
    ("shell-pre-V1", "2eec48fe-f01b-4b44-8bf3-d355181cf779", 22339840),
    ("shell-prerender-response-V2", "30945f68-6476-40c7-801a-43ffea03a231", 948480),
    ("shell-river-V1", "463d3e35-9a6b-4f10-abc1-f6994b4af0db", 295680),
])
GMAIL_SHAPE = ("https://mail.example.com/", [
    ("app-static-resources-v2026.11.10", "5a1b2c3d-0000-4000-8000-000000000001", 1843200),
    ("app-fonts", "5a1b2c3d-0000-4000-8000-000000000002", 401408),
    ("offline-shell-cache-u0", "5a1b2c3d-0000-4000-8000-000000000003", 102400),
])


def cache_storage(prof, shapes=(EDGE_SHAPE, GMAIL_SHAPE)):
    """Returns {entry file path: (origin, cache name, request url)}."""
    root = _mkdirs(os.path.join(prof, "Service Worker", "CacheStorage"))
    expected = {}
    for n, (origin, caches) in enumerate(shapes):
        scope_dir = _mkdirs(os.path.join(root, "%040x" % (0xC0FFEE + n)))
        with open(os.path.join(scope_dir, "index.txt"), "wb") as fh:
            fh.write(cache_storage_index(origin, caches))
        for c, (name, cache_dir, _size) in enumerate(caches):
            folder = _mkdirs(os.path.join(scope_dir, cache_dir))
            url = "%sassets/%s/%d.js" % (origin, name, c)
            raw = url.encode()
            head = struct.pack("<QIII", BC._SIMPLE_CACHE_MAGIC64, 5, len(raw), 0x99)
            entry = os.path.join(folder, "%016x_0" % (0xB000 + 16 * n + c))
            with open(entry, "wb") as fh:
                fh.write(head + raw + b"response-body" * 3)
            expected[entry] = (origin, name, url)
    return expected


# ---------------------------------------------------------------------------
# Profile tree, parse, read back
# ---------------------------------------------------------------------------

def profile(base, name="Default", browser=("BraveSoftware", "Brave-Browser")):
    users = _mkdirs(os.path.join(base, "Users"))
    user_data = os.path.join(users, USER, "AppData", "Local", *browser, "User Data")
    prof = _mkdirs(os.path.join(user_data, name))
    with open(os.path.join(user_data, "Local State"), "w", encoding="utf-8") as fh:
        json.dump({"profile": {"info_cache": {name: {"name": "Person 1"}}}}, fh)
    with open(os.path.join(prof, "Preferences"), "w", encoding="utf-8") as fh:
        json.dump({"profile": {"name": "Person 1"}}, fh)
    return users, prof


def parse(users_dir, out_dir, **kwargs):
    """discover_offline_profiles then parse_browser_data, as Crow-Eye's
    offline route and Sentinel's preserved route both call them."""
    sources = BC.discover_offline_profiles([users_dir])
    return BC.parse_browser_data(out_dir, offline_mode=True, source_roots=sources, **kwargs)


def db_path(out_dir):
    return os.path.join(out_dir, BC.OUTPUT_DB_NAME)


def rows(out_dir, table, where="", args=()):
    con = sqlite3.connect(db_path(out_dir))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM %s %s" % (table, where), args)]
    finally:
        con.close()


def count(out_dir, table):
    con = sqlite3.connect(db_path(out_dir))
    try:
        return con.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
    finally:
        con.close()


def columns(out_dir, table):
    con = sqlite3.connect(db_path(out_dir))
    try:
        return [r[1] for r in con.execute("PRAGMA table_info(%s)" % table)]
    finally:
        con.close()


NOT_CONTENT = ("parsed_at", "sid")


def conflicting_identities(table_rows, identity):
    """The identities two DIFFERENT rows claim (Sentinel's
    duplicate_identity_in_run): rows equal on every column but parsed_at and
    sid are one row repeated (identical_row_in_run), never a conflict."""
    groups = {}
    for r in table_rows:
        key = tuple(r.get(c) for c in identity)
        content = tuple(sorted((k, v) for k, v in r.items() if k not in NOT_CONTENT))
        groups.setdefault(key, set()).add(content)
    return {k: v for k, v in groups.items() if len(v) > 1}


def identities(table_rows, identity):
    return {tuple(r.get(c) for c in identity) for r in table_rows}


def old_case(out_dir):
    """An older case's browser_analysis.db: the five tables as round UB2
    left them, each holding one row, the others as create_schema makes them."""
    os.makedirs(out_dir, exist_ok=True)
    con = sqlite3.connect(db_path(out_dir))
    try:
        for table, cols in OLD_SCHEMAS.items():
            con.execute("CREATE TABLE %s (%s)" % (table, cols))
            names = [c.split()[0] for c in cols.split(", ")]
            con.execute("INSERT INTO %s (%s) VALUES (%s)" % (
                table, ",".join(names), ",".join("?" * len(names))),
                ["old-%s" % n if n not in ("is_deleted", "seq", "http_status", "content_length")
                 else 0 for n in names])
        con.commit()
    finally:
        con.close()
