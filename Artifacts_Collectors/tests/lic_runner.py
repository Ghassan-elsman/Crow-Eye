"""Round LIC part 3: the child process that drives Crow-Eye's image chain.

    python lic_runner.py [--block-agpl] --root ROOT --out OUT.json [--golden G]
                         [--engine CROW_EYE_TREE] WHAT...
    python lic_runner.py --probe MODULE...    (which modules a run cannot import)

ROOT holds the materialised images and ROOT/manifest.json ({"images":
{key: [paths]}, "damaged": {case: [key, [paths], partition]}}), written by
the test (lic_fixture.materialise / damaged). WHAT is any of:

    images          observe_image for every image
    image:<key>     one image
    sources         ImageSource and the agent's shadow-copy session
    robust:<case>   one damaged image
    partial:<case>  a read failing part-way, through every copying path (M2)
    short_names     FAT 8.3 short-name lookups (L4)
    recheck         a corrupt E01 mended in place and read again, in one process (R-M2)
    recheck_same_key  the same with copy2 and the good files' times kept (R-M2b)
    split_unequal   unequal split pieces from .003 on, opened as raw by hand (LOW b)
    custody_record  the image window's custody record of an E01 (LOW a)
    split_first     a split raw missing its first piece, opened as raw by hand
--verify-limit N sets the chain's VERIFY_ALL_LIMIT; --no-chunk-map makes
disk_streams/image_integrity.ewf_chunk_map give None, as for an Ex01 (revision 3).

--engine names the Crow-Eye tree whose chain is imported (default: the tree
these tests live in; the open run gives the e19fbfe engine's copy).
With --block-agpl the AGPL blocker is on sys.meta_path before anything else is
imported, and the result carries every refused import ("agpl_attempts") with
the first Crow-Eye frame that asked for it. A child, so a reader that crashes
the interpreter (a C library on a damaged image) cannot take the test run with
it, and so nothing the parent imported can leak into the blocked run.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def probe(names):
    """--probe NAME...: (acting TA, 12-10) which of the modules a run cannot
    import, as one line "LIC-PROBE {name: "Type: text"}" ({} when all can).
    Started as a run is (-I -B, nothing added to sys.path), so what it finds
    missing is what a run would find missing (lic_fixture.import_errors)."""
    import importlib
    import json
    missing = {}
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as exc:          # absent, or present and failing to load
            missing[name] = ("%s: %s" % (type(exc).__name__, exc))[:300]
    text = json.dumps(missing, sort_keys=True).encode("ascii", "backslashreplace").decode("ascii")
    sys.stdout.write("LIC-PROBE %s\n" % text)
    return 0


def main(argv):
    if argv[:1] == ["--probe"]:
        return probe(argv[1:])
    block = "--block-agpl" in argv
    args = [a for a in argv if a != "--block-agpl"]
    root = args[args.index("--root") + 1]
    out_path = args[args.index("--out") + 1]
    golden_path = args[args.index("--golden") + 1] if "--golden" in args else None
    engine = args[args.index("--engine") + 1] if "--engine" in args else None
    limit = int(args[args.index("--verify-limit") + 1]) if "--verify-limit" in args else None
    no_map = "--no-chunk-map" in args
    args = [a for a in args if a != "--no-chunk-map"]
    skip = {"--root", "--out", "--golden", "--engine", "--verify-limit"}
    what, i = [], 0
    while i < len(args):
        if args[i] in skip:
            i += 2
            continue
        what.append(args[i])
        i += 1

    sys.path.insert(0, HERE)
    import lic_fixture as fx          # standard library only: safe before the blocker
    sys.dont_write_bytecode = True
    if engine:
        fx.ENGINE = os.path.abspath(engine)
    blocker = fx.AgplBlocker().install() if block else None
    if fx.ENGINE not in sys.path:
        sys.path.insert(0, fx.ENGINE)

    import json
    import logging
    import tempfile
    import traceback
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr,
                        format="%(levelname)s %(name)s: %(message)s")
    records = []

    class Keep(logging.Handler):
        def emit(self, record):
            try:
                records.append([record.levelname, record.name, record.getMessage()[:400]])
            except Exception:
                pass
    logging.getLogger().addHandler(Keep(level=logging.WARNING))

    with open(os.path.join(root, "manifest.json"), encoding="utf-8") as fh:
        manifest = json.load(fh)
    golden = None
    if golden_path:
        with open(golden_path, encoding="ascii") as fh:
            golden = json.load(fh)
    work = tempfile.mkdtemp(prefix="run_", dir=root)
    result = {"blocked": block, "what": what}
    if no_map:
        # revision 3: the in-house chunk map made unavailable, as it is for an
        # EWF version 2 (Ex01) image, which the round could not build
        import importlib
        result["chunk_map_off"] = []
        for mod in ("Artifacts_Collectors.Forensics_Image_parsing.disk_streams",
                    "Artifacts_Collectors.Forensics_Image_parsing.image_integrity"):
            try:
                m = importlib.import_module(mod)
            except Exception:
                continue
            if hasattr(m, "ewf_chunk_map"):
                m.ewf_chunk_map = lambda *a, **k: None
                result["chunk_map_off"].append(mod.rsplit(".", 1)[1])
    if limit is not None:
        # revision 3: the size up to which the chain checks every chunk of an
        # E01 before the parse, lowered so an 8 MiB image stands for a large one
        import importlib
        for mod in ("Artifacts_Collectors.Forensics_Image_parsing.image_integrity",
                    "Artifacts_Collectors.Forensics_Image_parsing.disk_streams"):
            try:
                importlib.import_module(mod)
            except Exception:
                continue
        fx.VERIFY_LIMIT = limit
        result["verify_limit_set"] = sorted(set(
            n.rsplit(".", 1)[-1] for n in fx.apply_verify_limit()))
    for item in what:
        try:
            if item == "images":
                result["images"] = {}
                for key in fx.IMAGE_KEYS:
                    g = (golden or {}).get("images", {}).get(key)
                    result["images"][key] = fx.observe_image(
                        key, manifest["images"][key], work, golden_image=g)
            elif item.startswith("image:"):
                key = item.split(":", 1)[1]
                g = (golden or {}).get("images", {}).get(key)
                result.setdefault("images", {})[key] = fx.observe_image(
                    key, manifest["images"][key], work, golden_image=g)
            elif item == "sources":
                result["sources"] = fx.observe_sources(manifest["images"], work)
            elif item.startswith("robust:"):
                case = item.split(":", 1)[1]
                key, paths, number = manifest["damaged"][case]
                result.setdefault("robust", {})[case] = fx.observe_damaged(
                    case, key, paths, number, work)
            elif item.startswith("partial:"):
                case = item.split(":", 1)[1]
                key, paths, number = manifest["damaged"][case]
                file_path, folder = fx.PARTIAL[case]
                result.setdefault("partial", {})[case] = fx.observe_partial(
                    case, key, paths, number, file_path, folder, work)
            elif item == "recheck_same_key":
                key, paths, number = manifest["damaged"]["recheck-same-key"]
                result["recheck_same_key"] = fx.observe_recheck_same_key(
                    paths, manifest["images"]["synth-e01"], work)
            elif item == "split_unequal":
                _key, paths, _n = manifest["damaged"]["split-unequal"]
                result["split_unequal"] = fx.observe_split_unequal(paths, work)
            elif item == "custody_record":
                _key, paths, _n = manifest["damaged"]["e01-large"]
                result["custody_record"] = fx.observe_custody_record(paths, work)
            elif item == "split_first":
                _key, paths, _n = manifest["damaged"]["split-no-first"]
                result["split_first"] = fx.observe_split_first(paths, work)
            elif item == "recheck":
                key, paths, number = manifest["damaged"]["recheck"]
                result["recheck"] = fx.observe_recheck(paths, manifest["images"]["synth-e01"], work)
            elif item == "short_names":
                result["short_names"] = fx.observe_short_names(manifest["images"], work)
            else:
                raise SystemExit("unknown: %s" % item)
        except Exception as exc:
            result.setdefault("errors", {})[item] = {
                "type": type(exc).__name__, "text": str(exc)[:400],
                "trace": traceback.format_exc()[-2000:]}
    if blocker is not None:
        result["agpl_attempts"] = blocker.attempts
    result["engine"] = "this tree" if fx.ENGINE == fx.CROW_EYE else "the e19fbfe engine"
    result["agpl_loaded"] = sorted(m for m in sys.modules
                                   if any(m == n or m.startswith(n + ".")
                                          for n in fx.AGPL_MODULES))
    result["log"] = records[-200:]
    fx.dump(result, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
