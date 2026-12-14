"""Round LIC part 3: capture the golden from the CURRENT (dissect-based) chain.

    python lic_capture_golden.py [--write]

Runs the observer of lic_fixture.py over every image in-process, with the
dissect stack the 0.2.46 engine (origin/main e19fbfe) ships, and then checks
what it recorded against readers that are not the chain:

  * Windows itself: windows-images.json, what Get-Partition said of each disk
    while it was attached (offsets, sizes, types, the active flag); for the
    synthetic disk, the MBR entry build_images.sh writes;
  * the raw bytes: every container format of one disk must give the raw
    disk's bytes (sha1), and the E01's stored MD5 must be the media's;
  * the approved libyal readers, used here only as witnesses: pyvsgpt (GPT),
    pyfsntfs (NTFS: names, sizes, MFT entry numbers, the four times, named
    streams and their bytes, contents), pyfsfat, pyfsext, pyewf, pyvhdi,
    pyvmdk.

What it writes (lic_images/lic_golden.json):

  images.<key>   the chain's observation, with the TRUE value wherever the
                 current chain is wrong;
  corrections    each place the current chain is wrong: its value, the true
                 one, and what says so. The blocked run (the new chain) must
                 give the true value; the open run (the current chain) is held
                 to its own value there, so it still passes and still proves
                 every other field (lic_fixture.expected);
  excluded       what the current chain invents and no witness has (a name for
                 a nameless partition, a FAT volume label listed as a file):
                 not compared, either way;
  notes          what a witness got wrong (pyfsfat reads FAT dates one month
                 late) and what is recorded but not compared (the MFT entry
                 change time: no stat field of the chain carries it).

This is the one file of the round that imports the old stack on purpose: it
records what the old stack said. The static test of the round names it.

Without --write it prints the disagreements and writes nothing; with --write
it refuses to write while a disagreement is left unexplained.
"""
import calendar
import datetime
import hashlib
import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

EPOCH_FT = 116444736000000000
TOL = fx.TIME_TOLERANCE


def ft_to_unix(ft):
    return None if ft is None else (ft - EPOCH_FT) / 1e7


def _meta(path):
    """A path inside the NTFS metadata ($MFT, $Extend/...)."""
    return any(part.startswith("$") for part in path.strip("/").split("/"))


def dissect_streams(path, entry):
    """Named $DATA streams of an NTFS entry, from dissect's MFT record. The
    metafiles' own streams are not files; only the two the chain collects."""
    rec = getattr(entry, "entry", None)
    if rec is None or type(rec).__name__ != "MftRecord":
        return None
    try:
        names = [a.name for a in rec.attributes.DATA if a.name]
    except Exception:
        return None
    if path in fx.META_STREAMS:
        return [n for n in names if n in fx.META_STREAMS[path]]
    if _meta(path):
        return []
    return sorted(set(names))


def dissect_changed(acc, path):
    """The MFT entry's own change time ($STANDARD_INFORMATION). Recorded, not
    compared: no stat field of the chain carries it (st_ctime is the creation
    time on NTFS, Windows' convention)."""
    try:
        si = acc.fs_info.get(path).entry.attributes.STANDARD_INFORMATION[0]
        return si.last_change_time.timestamp()
    except Exception:
        return None


class Slice(io.RawIOBase):
    def __init__(self, fh, off, size):
        super().__init__()
        self.fh, self.off, self.size, self.pos = fh, off, size, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, o, w=0):
        self.pos = o if w == 0 else (self.pos + o if w == 1 else self.size + o)
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = max(0, min(n, self.size - self.pos))
        self.fh.seek(self.off + self.pos)
        b = self.fh.read(n)
        self.pos += len(b)
        return b

    def get_size(self):
        return self.size


def _drain(obj, size):
    """(bytes, sha1, first 16 bytes hex) of a libyal object read from 0."""
    h = hashlib.sha1()
    head = b""
    n = 0
    obj.seek(0)
    while n < size:
        b = obj.read(min(1 << 20, size - n))
        if not b:
            break
        if not head:
            head = b[:16]
        h.update(b)
        n += len(b)
    return {"bytes": n, "sha1": h.hexdigest(), "head": head.hex()}


def witness_ntfs(raw_path, offset, size):
    import pyfsntfs
    fh = open(raw_path, "rb")
    vol = pyfsntfs.volume()
    vol.open_file_object(Slice(fh, offset, size))
    out, listing = {}, {}
    stack = [("/", vol.get_root_directory())]
    while stack:
        path, entry = stack.pop()
        names = []
        for i in range(entry.number_of_sub_file_entries):
            sub = entry.get_sub_file_entry(i)
            names.append(sub.name)
            p = path.rstrip("/") + "/" + sub.name
            is_dir = sub.has_directory_entries_index()
            rec = {"dir": is_dir, "ino": sub.file_reference & 0xFFFFFFFFFFFF,
                   "born": ft_to_unix(sub.get_creation_time_as_integer()),
                   "mtime": ft_to_unix(sub.get_modification_time_as_integer()),
                   "atime": ft_to_unix(sub.get_access_time_as_integer()),
                   "changed": ft_to_unix(sub.get_entry_modification_time_as_integer()),
                   "link": sub.symbolic_link_target, "streams": {}}
            for ads in sub.alternate_data_streams:
                rec["streams"][ads.name] = _drain(ads, ads.size)
            if not is_dir and sub.has_default_data_stream():
                rec["size"] = sub.size
                rec["content"] = _drain(sub, sub.size)
            out[p] = rec
            if is_dir and not rec["link"]:
                stack.append((p, sub))
        listing[path] = sorted(names)
    return out, listing


def witness_fat(raw_path, offset, size):
    import pyfsfat
    fh = open(raw_path, "rb")
    vol = pyfsfat.volume()
    vol.open_file_object(Slice(fh, offset, size))
    out, listing = {}, {}
    stack = [("/", vol.get_root_directory())]
    while stack:
        path, entry = stack.pop()
        names = []
        for i in range(entry.number_of_sub_file_entries):
            sub = entry.get_sub_file_entry(i)
            p = path.rstrip("/") + "/" + sub.name
            names.append(sub.name)
            is_dir = bool(sub.file_attribute_flags & 0x10)
            rec = {"dir": is_dir, "mtime": sub.get_modification_time()}
            if not is_dir:
                rec["size"] = sub.size
                rec["content"] = _drain(sub, sub.size)
            out[p] = rec
            if is_dir:
                stack.append((p, sub))
        listing[path] = sorted(names)
    return out, listing


def witness_ext(raw_path, offset, size):
    import pyfsext
    fh = open(raw_path, "rb")
    vol = pyfsext.volume()
    vol.open_file_object(Slice(fh, offset, size))
    out, listing = {}, {}
    stack = [("/", vol.get_root_directory())]
    while stack:
        path, entry = stack.pop()
        names = []
        for i in range(entry.number_of_sub_file_entries):
            sub = entry.get_sub_file_entry(i)
            p = path.rstrip("/") + "/" + sub.name
            names.append(sub.name)
            is_dir = (sub.file_mode & 0o170000) == 0o040000

            def t(v):
                return None if v is None else v / 1e9
            rec = {"dir": is_dir, "ino": sub.inode_number,
                   "mtime": t(sub.get_modification_time_as_integer()),
                   "atime": t(sub.get_access_time_as_integer()),
                   "ctime": t(sub.get_inode_change_time_as_integer())}
            if not is_dir:
                rec["size"] = sub.size
                rec["content"] = _drain(sub, sub.size)
            out[p] = rec
            if is_dir:
                stack.append((p, sub))
        listing[path] = sorted(names)
    return out, listing


class _Wrap:
    def __init__(self, obj):
        self.obj = obj

    def seek(self, o):
        self.obj.seek(o)

    def read(self, n):
        return self.obj.read(n)


def media_witness(key, paths):
    """The disk as a libyal container reader gives it, and extras."""
    import pyewf
    import pyvhdi
    import pyvmdk
    if key == "synth-e01":
        h = pyewf.handle()
        h.open(pyewf.glob(paths[0]))
        got = _drain(_Wrap(h), h.get_media_size())
        return got, {"md5": h.get_hash_value("MD5"), "headers": h.get_header_values()}
    if key.endswith("-vhd") or key.endswith("-vhdx"):
        f = pyvhdi.file()
        f.open(paths[0])
        return _drain(_Wrap(f), f.get_media_size()), None
    if key == "synth-vmdk":
        h = pyvmdk.handle()
        h.open(paths[0])
        h.open_extent_data_files()
        return _drain(_Wrap(h), h.get_media_size()), None
    h = hashlib.sha1()
    n = 0
    for p in paths:
        with open(p, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 20), b""):
                h.update(b)
                n += len(b)
    return {"bytes": n, "sha1": h.hexdigest()}, None


def _close(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= TOL


def _month_late(chain, witness):
    """pyfsfat (libfsfat 20260826) decodes a FAT date one month late: the
    witness is the chain's value plus the length of the chain's month."""
    if chain is None or witness is None:
        return False
    d = datetime.datetime.fromtimestamp(chain, datetime.timezone.utc)
    days = calendar.monthrange(d.year, d.month)[1]
    return abs(witness - chain - days * 86400) < 1


def compare_fs(golden, key, number, fs, vol, wents, wlist, problems):
    ents = vol["entries"]
    tag = "%s p%s %s" % (key, number, fs)
    base = ["images", key, "volumes", str(number)]
    if fs == "FAT":
        # the volume label is a directory entry, not a file
        for path in sorted(ents):
            if path not in wents and path.count("/") == 1 and ents[path].get("size") == 0 \
                    and not ents[path].get("dir") and path.lower() not in {
                        w.lower() for w in wents}:
                golden["excluded"].append({
                    "kind": "entry", "image": key, "volume": number, "path": path,
                    "why": "the FAT volume label, which the current chain lists as an empty file"})
                del ents[path]
                vol["listing"]["/"] = [n for n in vol["listing"]["/"] if "/" + n != path]
                vol["root_listing"] = [n for n in vol.get("root_listing", []) if n != path]
        # a short name in the NT lower-case form: Windows shows (and wrote) it
        # in lower case; the current chain shows the upper-case 8.3 name
        wlower = {w.lower(): w for w in wents}
        for path in sorted(ents, key=len):
            if path not in wents and path.lower() in wlower and path.count("/") >= 1:
                new = wlower[path.lower()]
                if path.rsplit("/", 1)[0] != new.rsplit("/", 1)[0]:
                    continue
                golden["corrections"].append({
                    "op": "rename", "at": base, "old": path, "new": new,
                    "image": key, "evidence": "the name as Windows wrote it (the NT lower-case "
                    "flag of the 8.3 entry); pyfsfat reads it the same"})
                fx._rename(vol, path, new)
                ents = vol["entries"]
    for path, names in vol["listing"].items():
        if isinstance(names, dict):
            problems.append("%s listing %s: %s" % (tag, path, names))
            continue
        if path in wlist and sorted(names) != wlist[path]:
            problems.append("%s listing %s: chain %s, witness %s" % (tag, path, names, wlist[path]))
    for path, rec in ents.items():
        w = wents.get(path)
        if w is None:
            problems.append("%s %s: not in witness" % (tag, path))
            continue
        if "lookup_error" in rec:
            problems.append("%s %s: lookup error %s" % (tag, path, rec["lookup_error"]))
            continue
        if bool(rec.get("dir")) != bool(w["dir"]) and not rec.get("link"):
            problems.append("%s %s: dir %s vs %s" % (tag, path, rec.get("dir"), w["dir"]))
        content = rec.get("content") or {}
        if "size" in w and not rec.get("dir") and not rec.get("link"):
            if "stat_error" not in rec and rec.get("size") != w["size"]:
                problems.append("%s %s: size %s vs %s" % (tag, path, rec.get("size"), w["size"]))
            if "sha1" in content:
                if (content["bytes"], content["sha1"], content["head"]) != (
                        w["content"]["bytes"], w["content"]["sha1"], w["content"]["head"]):
                    problems.append("%s %s: content differs" % (tag, path))
            elif not _meta(path):
                problems.append("%s %s: the chain could not read it: %s" % (tag, path, content))
        if fs == "NTFS":
            if "stat_error" not in rec:
                if rec.get("ino") != w["ino"]:
                    problems.append("%s %s: ino %s vs %s" % (tag, path, rec.get("ino"), w["ino"]))
                for f in ("born", "mtime", "atime"):
                    if not _close(fx._time(rec, f), w[f]):
                        problems.append("%s %s: %s %s vs %s" % (tag, path, f, fx._time(rec, f), w[f]))
                if not _close(fx._time(rec, "ctime"), w["born"]):
                    problems.append("%s %s: ctime %s vs created %s"
                                    % (tag, path, fx._time(rec, "ctime"), w["born"]))
            if rec.get("mft_changed") is not None and not _close(rec["mft_changed"], w["changed"]) \
                    and abs(rec["mft_changed"] - w["changed"]) > 1e-5:
                problems.append("%s %s: mft changed %s vs %s" % (tag, path, rec["mft_changed"], w["changed"]))
            want = {n: s for n, s in w["streams"].items()}
            if path in fx.META_STREAMS:
                want = {n: s for n, s in want.items() if n in fx.META_STREAMS[path]}
            elif _meta(path):
                want = {}
            got = rec.get("streams") or {}
            if sorted(got) != sorted(want):
                problems.append("%s %s: stream names %s vs %s" % (tag, path, sorted(got), sorted(want)))
            for sname, ws in want.items():
                gs = got.get(sname) or {}
                if (gs.get("bytes"), gs.get("sha1")) == (ws["bytes"], ws["sha1"]):
                    continue
                if "error" in gs:
                    golden["corrections"].append({
                        "at": base + ["entries", path, "streams", sname],
                        "image": key, "current_chain": gs, "true": ws,
                        "evidence": "pyfsntfs reads the named stream; the builder wrote it "
                        "(build_lic_images.py)"})
                    got[sname] = ws
                else:
                    problems.append("%s %s:%s: %s vs %s" % (tag, path, sname, gs, ws))
            if rec.get("link") is not None and (w["link"] or "").replace("\\", "/") \
                    != rec["link"].replace("\\", "/"):
                problems.append("%s %s: link %r vs %r" % (tag, path, rec["link"], w["link"]))
        if fs == "EXT":
            if rec.get("ino") != w["ino"]:
                problems.append("%s %s: ino %s vs %s" % (tag, path, rec.get("ino"), w["ino"]))
            for f in ("mtime", "atime", "ctime"):
                if not _close(fx._time(rec, f), w[f]):
                    problems.append("%s %s: %s %s vs %s" % (tag, path, f, fx._time(rec, f), w[f]))
        if fs == "FAT":
            wm = w["mtime"]
            wm = wm.replace(tzinfo=datetime.timezone.utc).timestamp() if wm else None
            cm = fx._time(rec, "mtime")
            if not _close(cm, wm):
                if _month_late(cm, wm):
                    golden["notes"].append({
                        "image": key, "volume": number, "path": path,
                        "note": "pyfsfat 20260826 reads this FAT date one month late "
                        "(%s, chain %s); the chain's value is the time the builder set" % (wm, cm)})
                else:
                    problems.append("%s %s: mtime %s vs %s" % (tag, path, cm, wm))


def main(write):
    root = tempfile.mkdtemp(prefix="lic_capture_")
    try:
        images = fx.materialise(root)
        cases = fx.damaged(root, images)
        work = os.path.join(root, "work")
        os.makedirs(work)
        golden = {"images": {}, "corrections": [], "excluded": [], "notes": []}
        problems = []
        manifest = fx.manifest()
        import importlib.metadata as md
        golden["captured_with"] = {"python": sys.version.split()[0]}
        for dist in ("dissect.target", "dissect.ntfs", "dissect.volume", "dissect.evidence",
                     "dissect.hypervisor", "dissect.fat", "dissect.extfs", "libfsntfs-python",
                     "libfsfat-python", "libfsext-python", "libvsgpt-python", "libewf-python",
                     "libvhdi-python", "libvmdk-python"):
            try:
                golden["captured_with"][dist] = md.version(dist)
            except Exception:
                golden["captured_with"][dist] = None

        # the chain to record: the e19fbfe engine's (a private copy of its
        # snapshot), never whatever this tree holds now
        sys.dont_write_bytecode = True
        tree, why = fx.find_old_engine()
        if tree is None:
            print("[FAIL] the golden is the e19fbfe chain's: %s" % why)
            return 1
        fx.ENGINE = os.path.join(root, "old-engine", "Crow-Eye")
        shutil.copytree(tree, fx.ENGINE, ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "crow_eye_venv", "node_modules"))
        ImageParser, FileSystemAccessor = fx._chain()
        for key in fx.IMAGE_KEYS:
            print("[..] observing %s" % key)
            obs = fx.observe_image(key, images[key], work, streams_of=dissect_streams)
            parser = ImageParser()
            src = fx.chain_source(key, images[key])
            strat = parser.get_strategy(file_source=src)
            strat._open_image(src)
            for number, vol in obs.get("volumes", {}).items():
                part = next(p for p in obs["partitions"] if str(p["number"]) == number)
                if part["file_system"] != "NTFS" or not vol.get("opened"):
                    continue
                acc = FileSystemAccessor(strat.get_img_info())
                acc.open_partition(part["offset"])
                for path, rec in vol["entries"].items():
                    if "lookup_error" not in rec:
                        rec["mft_changed"] = dissect_changed(acc, path)
            strat._close_image()
            golden["images"][key] = obs

            got, extra = media_witness(key, images[key])
            m = obs.get("media") or {}
            if (m.get("bytes"), m.get("sha1")) != (got["bytes"], got["sha1"]):
                problems.append("%s media: chain %s, witness %s" % (key, m, got))
            if extra:
                stored = (obs["integrity"].get("stored_hashes") or {}).get("md5")
                if stored != extra["md5"]:
                    problems.append("e01 stored md5: chain %s, pyewf %s" % (stored, extra["md5"]))
                golden["notes"].append({"image": key, "note": "acquisition metadata in the EWF "
                                        "header (pyewf); the chain exposes none of it today, so "
                                        "it is recorded and not compared",
                                        "header_values": extra["headers"]})

        raw_sha = golden["images"]["synth-raw"]["media"]["sha1"]
        for key in ("synth-split", "synth-vhdx", "synth-vmdk", "synth-e01"):
            if golden["images"][key]["media"]["sha1"] != raw_sha:
                problems.append("%s media is not disk.raw" % key)

        disk_of = {"win-gpt-raw": "win-gpt.vhd", "win-gpt-vhd": "win-gpt.vhd",
                   "win-mbr-raw": "win-mbr.vhd", "win-mbr-vhd": "win-mbr.vhd",
                   "win-dyn-vhdx": "win-dyn.vhdx"}
        for key, obs in golden["images"].items():
            if key in disk_of:
                rows = [r for r in manifest[disk_of[key]]["partitions"] if not r["extended"]]
                truth = [{"offset": r["offset"], "size": r["size"], "bootable": r["active"]}
                         for r in rows]
                evidence = "Windows Get-Partition while the disk was attached (windows-images.json)"
            else:
                truth = [{"offset": 2048 * 512, "size": 14336 * 512, "bootable": True}]
                evidence = "the MBR entry build_images.sh writes (boot flag 0x80, LBA 2048, 14336 sectors)"
            parts = obs["partitions"]
            if len(parts) != len(truth):
                problems.append("%s: %d partitions, truth %d" % (key, len(parts), len(truth)))
                continue
            for i, (p, t) in enumerate(zip(parts, truth)):
                if p["offset"] != t["offset"]:
                    problems.append("%s partition %s offset %s, truth %s"
                                    % (key, p["number"], p["offset"], t["offset"]))
                for field in ("size", "bootable"):
                    if p[field] != t[field]:
                        golden["corrections"].append({
                            "at": ["images", key, "partitions", i, field], "image": key,
                            "current_chain": p[field], "true": t[field], "evidence": evidence})
                        p[field] = t[field]
                desc = p["description"]
                if desc.startswith("part_") or desc in ("", "Unknown"):
                    golden["excluded"].append({
                        "kind": "partition_description", "image": key, "partition": p["number"],
                        "current_chain": desc,
                        "why": "a name the current chain makes up; the partition table holds none"})
                    p["description"] = None
            coll = obs.get("collection") or {}
            for i, (pair, t) in enumerate(zip(coll.get("partition_info") or [], truth)):
                if pair[1] != t["size"]:
                    golden["corrections"].append({
                        "at": ["images", key, "collection", "partition_info", i, 1], "image": key,
                        "current_chain": pair[1], "true": t["size"], "evidence": evidence})
                    pair[1] = t["size"]

        for key in ("synth-raw", "win-gpt-raw", "win-mbr-raw"):
            obs = golden["images"][key]
            raw = images[key][0]
            for p in obs["partitions"]:
                vol = obs["volumes"].get(str(p["number"])) or {}
                if not vol.get("opened"):
                    problems.append("%s %s not opened" % (key, p["number"]))
                    continue
                fs = p["file_system"]
                w = {"NTFS": witness_ntfs, "FAT": witness_fat, "EXT": witness_ext}[fs]
                wents, wlist = w(raw, p["offset"], p["size"])
                compare_fs(golden, key, p["number"], fs, vol, wents, wlist, problems)
        # the other formats of the same disks carry the raw twin's corrections
        twin = {"synth-split": "synth-raw", "synth-vhd": "synth-raw", "synth-vhdx": "synth-raw",
                "synth-vmdk": "synth-raw", "synth-e01": "synth-raw",
                "win-gpt-vhd": "win-gpt-raw", "win-mbr-vhd": "win-mbr-raw"}
        for key, raw_key in twin.items():
            for c in [c for c in golden["corrections"] if c["image"] == raw_key
                      and c["at"][2] == "volumes"]:
                c2 = dict(c, image=key, at=["images", key] + c["at"][2:])
                if c.get("op") == "rename":
                    fx._rename(fx._walk_to(golden, c2["at"]), c["old"], c["new"])
                else:
                    fx._walk_to(golden, c2["at"][:-1])[c2["at"][-1]] = c["true"]
                golden["corrections"].append(c2)
            for e in [e for e in golden["excluded"] if e["image"] == raw_key and e["kind"] == "entry"]:
                e2 = dict(e, image=key)
                vol = golden["images"][key]["volumes"][str(e["volume"])]
                vol["entries"].pop(e["path"], None)
                vol["listing"]["/"] = [n for n in vol["listing"]["/"] if "/" + n != e["path"]]
                vol["root_listing"] = [n for n in vol.get("root_listing", []) if n != e["path"]]
                golden["excluded"].append(e2)
            # and must then agree with it, entry for entry
            for n, vol in golden["images"][key]["volumes"].items():
                rv = golden["images"][raw_key]["volumes"].get(n)
                d = fx.compare_volume("%s~%s p%s" % (key, raw_key, n), rv, vol,
                                      next(p["file_system"] for p in golden["images"][raw_key]["partitions"]
                                           if str(p["number"]) == n))
                problems += d
        # win-dyn-vhdx has no raw twin: its media is held by pyvhdi's above;
        # its NTFS by pyfsntfs over that media
        dyn = golden["images"]["win-dyn-vhdx"]
        import pyvhdi
        f = pyvhdi.file()
        f.open(images["win-dyn-vhdx"][0])
        flat = os.path.join(work, "dyn.raw")
        with open(flat, "wb") as out:
            f.seek(0)
            left = f.get_media_size()
            while left:
                b = f.read(min(1 << 20, left))
                out.write(b)
                left -= len(b)
        for p in dyn["partitions"]:
            wents, wlist = witness_ntfs(flat, p["offset"], p["size"])
            compare_fs(golden, "win-dyn-vhdx", p["number"], "NTFS", dyn["volumes"][str(p["number"])],
                       wents, wlist, problems)

        print("[..] sources and the shadow-copy session")
        golden["sources"] = fx.observe_sources(images, work)
        true_folder = golden["images"]["win-gpt-raw"]["volumes"]["2"]["entries"][
            "/Users/tester/Desktop"]["streams"]["folderstream"]
        for which in ("image_source", "shadow_session"):
            streams = golden["sources"].get(which, {}).get("streams", {})
            for path, got in list(streams.items()):
                if "error" in got:
                    entry, sname = path.rsplit(":", 1)
                    true = golden["images"]["win-gpt-raw"]["volumes"]["2"]["entries"][entry][
                        "streams"][sname]
                    golden["corrections"].append({
                        "at": ["sources", which, "streams", path], "image": fx.SHADOW_IMAGE,
                        "current_chain": got, "true": true,
                        "evidence": "the same stream as images.win-gpt-raw (pyfsntfs)"})
                    streams[path] = true
        assert true_folder.get("sha1")
        # a link in the browser's listing: its target, as the entry itself gives it
        gents = golden["images"]["win-gpt-raw"]["volumes"]["2"]["entries"]
        for which in ("image_source", "shadow_session"):
            for rel, rows in golden["sources"].get(which, {}).get("entries", {}).items():
                for i, row in enumerate(rows):
                    path = "/" + rel.replace("\\", "/") + "/" + row["name"]
                    true = (gents.get(path) or {}).get("link")
                    if row.get("link") is not None and row["link"] != true:
                        golden["corrections"].append({
                            "at": ["sources", which, "entries", rel, i, "link"],
                            "image": fx.SHADOW_IMAGE, "current_chain": row["link"], "true": true,
                            "evidence": "the link's own target (images.win-gpt-raw, pyfsntfs)"})
                        row["link"] = true
        # both sources read one partition: they must agree with each other
        a, b = golden["sources"].get("image_source", {}), golden["sources"].get("shadow_session", {})
        for f in ("listdir", "entries", "isdir", "isfile", "size", "user_profiles", "walk_files",
                  "search", "hive_file", "streams"):
            if a.get(f) != b.get(f):
                problems.append("sources: image_source and shadow_session differ in %s" % f)

        golden["robust"] = {}
        for case, (key, paths, number) in sorted(cases.items()):
            print("[..] robust %s" % case)
            golden["robust"][case] = fx.observe_damaged(case, key, paths, number, work)

        print("")
        print("corrections: %d" % len(golden["corrections"]))
        for c in golden["corrections"]:
            if c.get("op") == "rename":
                print("  %s rename %s -> %s" % (c["image"], c["old"], c["new"]))
            else:
                print("  %s %s: %s -> %s" % (c["image"], c["at"][2:], str(c["current_chain"])[:60],
                                            str(c["true"])[:60]))
        print("excluded: %d" % len(golden["excluded"]))
        for c in golden["excluded"]:
            print("  %s %s %s" % (c["image"], c["kind"], c.get("path") or c.get("partition")))
        print("notes: %d" % len(golden["notes"]))
        print("disagreements left: %d" % len(problems))
        for p in problems:
            print("  " + p.encode("ascii", "backslashreplace").decode())
        if write:
            if problems:
                print("[FAIL] not written: explain the disagreements first")
                return 1
            fx.dump(golden, fx.GOLDEN)
            print("[OK] %s" % fx.GOLDEN)
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main("--write" in sys.argv))
