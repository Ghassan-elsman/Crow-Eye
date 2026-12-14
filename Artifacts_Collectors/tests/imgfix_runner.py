"""Round IMGFIX (0.2.47): one image through Crow-Eye's own chain, in a child process.

    python -I -B imgfix_runner.py --engine CROW_EYE --out OUT.json
           [--needle TEXT ...] [--filter TYPE] chain IMAGE CASE PARTITIONS
    python -I -B imgfix_runner.py --engine CROW_EYE --out OUT.json
           appacq IMAGE PARTITION USER

chain: the desktop image window's own steps, in its own code -
  CollectionWorker.run()            (custody record, ImageCollectionCoordinator,
                                     ArtifactTypeDetector inside the collector)
  ImageParsingDialog._index_extracted(summary)   the scan index, its ids
  ParserInvoker.parse_artifacts_batch            configured as _configure_invoker
                                                 does, then the offline parsers and
                                                 the MFT/USN correlation
and records what the case then holds: the index, the per-type results, every
database's tables and row counts, the MFT / USN / correlation rows per volume,
the Prefetch rows, the parse status, and every custody string that names a
needle.

parse-folder CASE: ParserInvoker over a case folder the test laid out
(live_acquisition/<Type>/...), for the parser-result checks that need a file
no image holds.

reparse CASE (revision 1): ParserInvoker over every entry of the case's scan
index as it stands - the re-parse of an existing case, nothing extracted.
chain IMAGE CASE ... may be given a CASE that already holds an extraction (a
second extraction into the same case); custody_by_file then tells the runs'
records apart.

appacq: App Acquisition on an image, the calls ui/app_acquisition_dialog.py makes
(ImageSource -> RegistryView), and what crow_regf logged about the hives.
appacq-folder FOLDER USER: the same calls with the image layer (ImageParser,
FileSystemAccessor) replaced by a read-only folder served as partition 2 - the
synthetic case of a dirty hive with its logs, which no committed image holds.

Standard library plus the chain. Writes only into CASE and OUT; the image is
opened read-only by the chain. Output is ASCII JSON.
"""
import argparse
import glob
import hashlib
import json
import logging
import os
import sqlite3
import sys
import tempfile
import traceback


class Keep(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self, logging.DEBUG)
        self.records = []

    def emit(self, record):
        try:
            self.records.append([record.levelname, record.name, record.getMessage()[:2000]])
        except Exception:
            pass


def _ro(path):
    from pathlib import Path
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _tables(case):
    out = {}
    root = os.path.join(case, "Target_Artifacts")
    for db in sorted(glob.glob(os.path.join(root, "**", "*.db"), recursive=True)):
        rel = os.path.relpath(db, root).replace("\\", "/")
        try:
            con = _ro(db)
            try:
                names = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                out[rel] = {n: con.execute('SELECT COUNT(*) FROM "%s"' % n).fetchone()[0] for n in names}
            finally:
                con.close()
        except sqlite3.Error as exc:
            out[rel] = {"<error>": str(exc)}
    return out


def _query(db, sql):
    if not os.path.exists(db):
        return None
    con = _ro(db)
    try:
        return [list(r) for r in con.execute(sql)]
    except sqlite3.Error as exc:
        return {"<error>": str(exc)}
    finally:
        con.close()


def _columns(db, table):
    if not os.path.exists(db):
        return []
    con = _ro(db)
    try:
        return [r[1] for r in con.execute('PRAGMA table_info("%s")' % table)]
    finally:
        con.close()


def _volume_facts(case):
    ta = os.path.join(case, "Target_Artifacts")
    mft = os.path.join(ta, "mft_claw_analysis.db")
    usn = os.path.join(ta, "USN_journal.db")
    corr = os.path.join(ta, "mft_usn_correlated_analysis.db")
    facts = {"mft_records": _query(mft, "SELECT volume_letter, COUNT(*) FROM mft_records GROUP BY volume_letter")}
    owner_tables = [t for t in (_query(mft, "SELECT name FROM sqlite_master WHERE type='table'") or [])
                    if isinstance(t, list) and "owner" in t[0].lower()]
    facts["mft_owner_tables"] = {}
    for (t,) in owner_tables:
        if "volume_letter" in _columns(mft, t):
            facts["mft_owner_tables"][t] = _query(
                mft, 'SELECT volume_letter, COUNT(*) FROM "%s" GROUP BY volume_letter' % t)
    usn_tables = [t[0] for t in (_query(usn, "SELECT name FROM sqlite_master WHERE type='table'") or [])
                  if isinstance(t, list)]
    facts["usn"] = {}
    for t in usn_tables:
        cols = _columns(usn, t)
        if "volume_letter" in cols:
            facts["usn"][t] = _query(usn, 'SELECT volume_letter, COUNT(*) FROM "%s" GROUP BY volume_letter' % t)
    facts["correlated"] = _query(
        corr, "SELECT volume_letter, COUNT(*), SUM(CASE WHEN has_mft_record = 1 AND has_usn_event = 1 "
              "THEN 1 ELSE 0 END), SUM(CASE WHEN has_mft_record = 1 THEN 1 ELSE 0 END) "
              "FROM mft_usn_correlated GROUP BY volume_letter")
    return facts


def _prefetch(case):
    db = os.path.join(case, "Target_Artifacts", "prefetch_data.db")
    cols = _columns(db, "prefetch_data")
    keep = [c for c in cols if c not in ("parsed_at",)]
    rows = _query(db, "SELECT %s FROM prefetch_data" % ", ".join('"%s"' % c for c in keep)) if keep else None
    return {"columns": keep, "rows": rows}


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            for s in _strings(v):
                yield s
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            for s in _strings(v):
                yield s


def _custody_mentions(case, needles, per_file=None):
    """Every string in the case's custody records (closed records and the run
    journals) that names one of the needles, case-blind: {needle: [strings]}.
    With `per_file` (a dict), also {record file relative to the case:
    {needle: [strings]}} into it - so a test can tell one run's records from
    an earlier run's in the same case."""
    out = {n: [] for n in needles}
    files = glob.glob(os.path.join(case, "logs", "custody_*.json"))
    files += glob.glob(os.path.join(case, "logs", "custody_parts", "*", "*.jsonl"))
    for path in sorted(files):
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            continue
        docs = []
        if path.endswith(".jsonl"):
            for line in text.splitlines():
                try:
                    docs.append(json.loads(line))
                except ValueError:
                    pass
        else:
            try:
                docs.append(json.loads(text))
            except ValueError:
                pass
        mine = None
        if per_file is not None:
            mine = per_file.setdefault(os.path.relpath(path, case).replace("\\", "/"),
                                       {n: [] for n in needles})
        for doc in docs:
            for s in _strings(doc):
                low = s.lower()
                for n in needles:
                    if n.lower() in low and s not in out[n]:
                        out[n].append(s[:2000])
                    if mine is not None and n.lower() in low and s[:2000] not in mine[n]:
                        mine[n].append(s[:2000])
    return out


def _parse_status(case):
    try:
        from utils.parse_status import ParseStatusStore
        latest = ParseStatusStore(case).latest()
    except Exception as exc:
        return {"<error>": repr(exc)}
    return {k: {"status": str(v.status), "records": v.records, "message": v.message,
                "details": list(v.details or []), "inserted": v.inserted,
                "log_excerpt": list(v.log_excerpt or [])[:40]} for k, v in latest.items()}


class _IndexStub(object):
    """What ImageParsingDialog._index_extracted reads of the window (see the
    contract): the case, the image, the partitions the analyst ticked, the ids it
    appends to, and its log line."""

    def __init__(self, case, image, partitions):
        self.case_root = case
        self.image_paths = [image]
        self.selected_partitions = list(partitions)
        self.extracted_ids = []
        self.log_lines = []

    def _append_log(self, text, level="INFO"):
        self.log_lines.append([level, str(text)[:500]])


def run_chain(image, case, partitions, needles, type_filter=None):
    from PyQt5.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication([])  # noqa: F841
    from Artifacts_Collectors.Forensics_Image_parsing.image_parsing_dialog import (
        CollectionWorker, ImageParsingDialog)
    from Artifacts_Collectors.Offline_Importer.artifact_scan_index import ArtifactScanIndex
    from Artifacts_Collectors.Offline_Importer.parser_invoker import ParserInvoker

    res = {"partitions": partitions}
    worker = CollectionWorker(case, [image], list(partitions), artifact_type_filter=type_filter,
                              calculate_hashes=True, include_browser_cache=True)
    got = {}
    worker.collection_complete.connect(lambda s: got.__setitem__("summary", s))
    worker.collection_failed.connect(lambda e, tb: got.__setitem__("failed", tb))
    worker.run()                                   # the thread's body, on this thread
    if "summary" not in got:
        res["collection_error"] = got.get("failed", "no summary")[-3000:]
        return res
    summary = got["summary"]
    res["collection"] = sorted([[i.artifact_type, str(i.source_path),
                                 os.path.relpath(i.destination_path, case).replace("\\", "/")
                                 if i.destination_path else None,
                                 i.collection_status, i.file_size, i.file_hash or None,
                                 i.error_message] for i in summary.artifacts], key=str)

    stub = _IndexStub(case, image, partitions)
    ImageParsingDialog._index_extracted(stub, summary)
    index = ArtifactScanIndex(case)
    everything = index.get_all_artifacts()
    ids = set(stub.extracted_ids)
    res["extracted_ids"] = len(stub.extracted_ids)
    res["extracted_ids_distinct"] = len(ids)
    res["index"] = sorted([[a.artifact_type, a.original_path,
                            os.path.relpath(a.current_path, case).replace("\\", "/")
                            if a.current_path and os.path.isabs(a.current_path) else a.current_path]
                           for a in everything if a.artifact_id in ids], key=str)
    to_parse = [a for a in everything if a.artifact_id in ids]

    invoker = ParserInvoker(case)
    invoker.mode = "image"
    invoker.include_browser_cache = True
    invoker.session_issues = list(worker.session_issues or [])
    invoker.collection_failures = {}
    invoker.run_source = {}
    invoker.extraction_scope = None
    results = invoker.parse_artifacts_batch(
        to_parse, error_log_path=os.path.join(case, "parsing_errors.log"))
    res.update(_after_parse(case, results, needles))
    return res


def _after_parse(case, results, needles):
    res = {}
    try:
        from utils.parse_status import canonical_artifact
    except Exception:
        canonical_artifact = lambda t: None  # noqa: E731
    agg = {}
    for r in results:
        a = agg.setdefault(r.artifact_type, {"n": 0, "ok": 0, "fail": 0, "skipped": 0, "records": 0,
                                             "errors": [], "warnings": [],
                                             "canonical": canonical_artifact(r.artifact_type)})
        a["n"] += 1
        if getattr(r, "skipped", False):
            a["skipped"] += 1
        elif r.success:
            a["ok"] += 1
        else:
            a["fail"] += 1
        a["records"] += int(r.records_parsed or 0)
        for e in r.errors or []:
            if e and str(e)[:500] not in a["errors"]:
                a["errors"].append(str(e)[:500])
        for w in r.warnings or []:
            if w and str(w)[:1000] not in a["warnings"]:
                a["warnings"].append(str(w)[:1000])
    res["results"] = agg
    res["tables"] = _tables(case)
    res["volumes"] = _volume_facts(case)
    res["prefetch"] = _prefetch(case)
    res["parse_status"] = _parse_status(case)
    per_file = {}
    res["custody"] = _custody_mentions(case, needles, per_file)
    res["custody_by_file"] = per_file
    return res


def run_parse_folder(case, needles):
    """ParserInvoker over a case folder made by the test: every file under
    live_acquisition/<Type>/ is a scan-index entry of that type (the Offline
    Importer's layout), parsed as the image window parses (mode image)."""
    from Artifacts_Collectors.Offline_Importer.artifact_scan_index import ScannedArtifact
    from Artifacts_Collectors.Offline_Importer.parser_invoker import ParserInvoker
    arts = []
    la = os.path.join(case, "live_acquisition")
    for kind in sorted(os.listdir(la)):
        for top, _dirs, names in os.walk(os.path.join(la, kind)):
            for n in sorted(names):
                path = os.path.join(top, n)
                arts.append(ScannedArtifact(
                    artifact_id=hashlib.md5(path.encode("utf-8")).hexdigest()[:16], artifact_type=kind,
                    original_path=path, current_path=path, file_size=os.path.getsize(path),
                    file_hash="", scan_timestamp="2026-01-01T00:00:00", collected=True, parsed=False))
    invoker = ParserInvoker(case)
    invoker.mode = "image"
    invoker.include_browser_cache = True
    results = invoker.parse_artifacts_batch(arts, error_log_path=os.path.join(case, "parsing_errors.log"))
    out = {"artifacts": len(arts)}
    out.update(_after_parse(case, results, needles))
    return out


def run_reparse(case, needles):
    """A re-parse of a case as it stands (revision 1, F3): every entry of its
    scan index, through ParserInvoker configured as the image window does
    (mode image) - the Parse Artifacts dialog's parse of everything the case
    holds. Nothing is extracted; the case's databases are added to."""
    from PyQt5.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication([])  # noqa: F841
    from Artifacts_Collectors.Offline_Importer.artifact_scan_index import ArtifactScanIndex
    from Artifacts_Collectors.Offline_Importer.parser_invoker import ParserInvoker
    everything = ArtifactScanIndex(case).get_all_artifacts()
    out = {"index": sorted([[a.artifact_type, a.original_path,
                             os.path.relpath(a.current_path, case).replace("\\", "/")
                             if a.current_path and os.path.isabs(a.current_path) else a.current_path]
                            for a in everything], key=str)}
    invoker = ParserInvoker(case)
    invoker.mode = "image"
    invoker.include_browser_cache = True
    invoker.session_issues = []
    invoker.collection_failures = {}
    invoker.run_source = {}
    invoker.extraction_scope = None
    results = invoker.parse_artifacts_batch(everything,
                                            error_log_path=os.path.join(case, "parsing_errors.log"))
    out.update(_after_parse(case, results, needles))
    return out


class _FolderNode(object):
    """A file or folder of `_FolderImage`, shaped as the file system layer's entries."""

    def __init__(self, path, name):
        self.path, self.name = path, name

    def is_dir(self):
        return os.path.isdir(self.path)

    def is_symlink(self):
        return False

    def stat(self):
        return os.stat(self.path)

    lstat = stat

    def scandir(self):
        return [_FolderNode(os.path.join(self.path, n), n) for n in sorted(os.listdir(self.path))]


class _FolderFs(object):
    def __init__(self, root):
        self.root = root

    def resolve(self, path):
        """The local path of an image path, matched case-blind as NTFS does."""
        cur = self.root
        for part in [p for p in path.replace("\\", "/").split("/") if p]:
            names = os.listdir(cur) if os.path.isdir(cur) else []
            hit = next((n for n in names if n.lower() == part.lower()), None)
            if hit is None:
                raise FileNotFoundError(path)
            cur = os.path.join(cur, hit)
        return cur

    def get(self, path):
        local = self.resolve(path)
        return _FolderNode(local, os.path.basename(local))


class _FolderAccessor(object):
    """FileSystemAccessor's surface over a folder: the 'partition' of the synthetic
    App Acquisition case (see the contract). Reads only."""

    def __init__(self, img_info):
        self.fs_info = _FolderFs(img_info.root)

    def open_partition(self, offset):
        return True

    def read_file_streaming(self, path, dest, compact=True, hasher=None, **_kw):
        local = self.fs_info.resolve(path)
        if os.path.isdir(local):
            raise IsADirectoryError(path)
        written = 0
        with open(local, "rb") as src, open(dest, "wb") as dst:
            for block in iter(lambda: src.read(1 << 20), b""):
                dst.write(block)
                if hasher is not None:
                    hasher.update(block)
                written += len(block)
        return written

    def close(self):
        pass


def _folder_image(root):
    """Patch the image layer so ImageSource(<anything>, 2) reads `root` as partition 2."""
    from Artifacts_Collectors.Forensics_Image_parsing import image_parser, file_system_accessor

    class Info(object):
        pass

    class Part(object):
        partition_number, start_offset, size_bytes = 2, 0, 0

    class Strategy(object):
        def _open_image(self, _p):
            return True

        def get_img_info(self):
            info = Info()
            info.root = root
            return info

        def list_partitions(self):
            return [Part()]

    class Parser(object):
        def get_strategy(self, file_source=None):
            return Strategy()

    image_parser.ImageParser = Parser
    file_system_accessor.FileSystemAccessor = _FolderAccessor


TZ_KEY = "ControlSet001\\Control\\TimeZoneInformation"
SERVICES_KEY = "ControlSet001\\Services"


def run_appacq(image, partition, user):
    from Artifacts_Collectors.app_acquisition.sources import ImageSource
    from Artifacts_Collectors.app_acquisition.registry import RegistryView, SOFTWARE
    from Artifacts_Collectors.registry_transaction_log import find_logs_for
    tmp = tempfile.gettempdir()
    before = set(glob.glob(os.path.join(tmp, "crow_app_hives_*")))
    before |= set(glob.glob(os.path.join(tmp, "crow_regf_replay_*")))
    res = {}
    source = ImageSource(image, int(partition))
    res["tmp_inside_tempdir"] = os.path.dirname(os.path.abspath(source._tmp)) == os.path.abspath(tmp)
    view = RegistryView(source)
    hives = {}
    for hive in (SOFTWARE, "USER:%s" % user):
        reg = view._image_hive(hive)
        h = getattr(reg, "hive", None) if reg is not None else None
        path = getattr(h, "path", None)
        hives[hive] = {"opened": reg is not None,
                       "copy": os.path.basename(path) if path else None,
                       "copy_in_source_tmp": bool(path) and os.path.dirname(os.path.abspath(path)) ==
                       os.path.abspath(source._tmp),
                       "logs_beside": sorted(os.path.basename(p) for p in find_logs_for(path)) if path else None,
                       "dirty": getattr(h, "dirty", None), "replayed": getattr(h, "replayed", None),
                       "recovery_reason": getattr(getattr(h, "recovery", None), "reason", None),
                       "root_subkeys": sorted(view.subkeys(hive, ""))[:200],
                       "unavailable": view.unavailable.get(hive)}
    hives[SOFTWARE]["probe_tz_key_name"] = view.values(SOFTWARE, TZ_KEY).get("TimeZoneKeyName")
    hives[SOFTWARE]["probe_services"] = sorted(view.subkeys(SOFTWARE, SERVICES_KEY))
    res["hives"] = hives
    res["files_while_open"] = sorted(os.listdir(source._tmp)) if os.path.isdir(source._tmp) else None
    view.close()
    source.close()
    res["tmp_left"] = os.path.exists(source._tmp)
    after = set(glob.glob(os.path.join(tmp, "crow_app_hives_*")))
    after |= set(glob.glob(os.path.join(tmp, "crow_regf_replay_*")))
    res["new_temp_dirs_left"] = sorted(os.path.basename(p) for p in after - before)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--needle", action="append", default=[])
    ap.add_argument("--filter", default=None)
    ap.add_argument("what")
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    os.environ["SS_NO_RENDER"] = "1"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.dont_write_bytecode = True
    sys.path.insert(0, a.engine)
    os.chdir(os.path.dirname(os.path.abspath(a.out)))
    keep = Keep()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger().addHandler(keep)
    logging.getLogger().setLevel(logging.INFO)
    out = {"what": a.what}
    try:
        if a.what == "chain":
            image, case, parts = a.args
            os.makedirs(case, exist_ok=True)
            out.update(run_chain(image, case, [int(p) for p in parts.split(",")], a.needle, a.filter))
        elif a.what == "appacq":
            image, partition, user = a.args
            out.update(run_appacq(image, partition, user))
        elif a.what == "parse-folder":
            (case,) = a.args
            out.update(run_parse_folder(case, a.needle))
        elif a.what == "reparse":
            (case,) = a.args
            out.update(run_reparse(case, a.needle))
        elif a.what == "appacq-folder":
            folder, user = a.args
            _folder_image(folder)
            out.update(run_appacq(os.path.join(folder, "folder.img"), 2, user))
        else:
            raise SystemExit("unknown: %s" % a.what)
    except Exception:
        out["crash"] = traceback.format_exc()[-4000:]
    out["log"] = [r for r in keep.records if r[0] in ("WARNING", "ERROR", "CRITICAL")][-600:]
    out["log_n"] = len(keep.records)
    with open(a.out, "w", encoding="ascii") as fh:
        json.dump(out, fh, indent=1, default=str, ensure_ascii=True)


if __name__ == "__main__":
    main()
