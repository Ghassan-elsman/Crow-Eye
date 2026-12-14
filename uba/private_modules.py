"""The one strip function for the desktop EXE and the public repository.

One source tree makes two products. Crow-Eye Sentinel runs the full User
Behavior engine; the desktop EXE and the public repository get a copy of the
Crow-Eye folder without the Sentinel-only files. ``uba/PRIVATE_MODULES.txt``
names those files, and the EXE build (build_exe.py) and the public sync
(sync_public.py) both strip through ``strip_tree`` here, so the two copies
always leave out the same files.

The manifest:
  - one entry per line, a POSIX path relative to the Crow-Eye folder;
  - blank lines and lines starting with '#' are not entries;
  - an entry ending in '/' names a folder and everything under it;
  - an entry holding '*', '?' or '[' is an fnmatch pattern;
  - matching ignores case (Windows paths do).

What a strip copies:
  - only the files git tracks in the source (``git ls-files``): a case, a
    database, a local setting or a note that git does not track never leaves;
  - never a build output (any ``dist/`` folder), the portable Node.js
    (``nodejs/``), ``node_modules`` or a cache, tracked or not;
  - never the manifest's files, nor the manifest itself.

How it copies:
  - it never descends into a junction or a symbolic link, in the source or in
    the target;
  - it writes and removes only inside the target;
  - it accepts a target only when it is new, empty or shaped like a Crow-Eye
    folder (``check_target``), and refuses any other before writing anything.

    python uba/private_modules.py --list

prints the manifest's entries, one per line (the paths a public-history
rewrite takes out).
"""

import fnmatch
import os
import shutil
import stat
import subprocess
import sys

MANIFEST = "PRIVATE_MODULES.txt"
# the manifest's own path relative to the Crow-Eye folder
MANIFEST_REL = "uba/" + MANIFEST
# never copied, at any depth: caches, and build output too
CACHE_DIRS = ("node_modules", "__pycache__", ".pytest_cache")
SKIP_DIRS = CACHE_DIRS + ("dist",)
# never copied, at the top of the Crow-Eye folder: the portable Node.js
SKIP_TOP = ("nodejs",)
_REPARSE_POINT = 0x400          # FILE_ATTRIBUTE_REPARSE_POINT: junctions, symbolic links


def manifest_path(crow_eye_dir):
    return os.path.join(str(crow_eye_dir), "uba", MANIFEST)


def load_manifest(crow_eye_dir):
    """The manifest's entries, in their order; [] when there is no manifest
    (a copy that was stripped already)."""
    path = manifest_path(crow_eye_dir)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [ln.strip() for ln in fh if ln.strip() and not ln.strip().startswith("#")]


def _norm(rel_path):
    rel = str(rel_path).replace("\\", "/").strip()
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.lstrip("/").lower()


def is_private(rel_path, entries):
    """True when `rel_path` (relative to the Crow-Eye folder, '/' or '\\'
    separators, any case) is named by one of the manifest's `entries`."""
    rel = _norm(rel_path)
    if not rel:
        return False
    for entry in entries or ():
        e = _norm(entry)
        if not e:
            continue
        if any(ch in e for ch in "*?["):
            if fnmatch.fnmatchcase(rel, e):
                return True
        elif e.endswith("/"):
            if rel.startswith(e) or rel + "/" == e:
                return True
        elif rel == e:
            return True
    return False


# ------------------------------------------------------------------------------ links and paths
def is_link(path):
    """True for a symbolic link or a junction (any reparse point)."""
    try:
        st = os.lstat(str(path))
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _real(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def _inside(path, folder):
    """True when `path` is `folder` or under it (both real, normcased)."""
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _skipped(rel):
    parts = rel.lower().split("/")
    if parts[0] in SKIP_TOP:
        return True
    return any(p in SKIP_DIRS for p in parts[:-1])


def tracked_files(crow_eye_dir):
    """The relative POSIX paths git tracks under the Crow-Eye folder. Raises
    RuntimeError when git does not track the folder (nothing may be copied)."""
    src = os.path.abspath(str(crow_eye_dir))
    if not os.path.isdir(src):
        raise RuntimeError("not a folder: %s" % src)
    try:
        # paths relative to `src` (git's default for a pathspec of ".")
        proc = subprocess.run(["git", "-C", src, "ls-files", "-z", "--", "."],
                              capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError("git could not list the tracked files of %s: %s" % (src, e))
    if proc.returncode != 0:
        raise RuntimeError("git does not track %s: %s" % (
            src, (proc.stderr or b"").decode("utf-8", "replace").strip()))
    out = []
    for raw in proc.stdout.split(b"\0"):
        rel = raw.decode("utf-8", "replace").replace("\\", "/")
        if rel and not rel.startswith("../"):
            out.append(rel)
    if not out:
        raise RuntimeError("git tracks no file under %s" % src)
    return out


def _under_link(root, rel, cache):
    """True when a folder on `rel`'s way from `root`, or the file itself, is a
    reparse point."""
    parts = rel.split("/")
    path = root
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        key = "/".join(parts[:i + 1])
        if key not in cache:
            cache[key] = is_link(path)
        if cache[key]:
            return True
    return False


def kept_files(crow_eye_dir, entries=None):
    """The relative POSIX paths of the files a strip keeps, sorted: the files
    git tracks, less the private ones, the manifest itself, any dist/,
    node_modules or cache folder, the portable Node.js, and anything under a
    junction or link. The EXE build's bundle list (build_exe.bundle_list).
    `entries`: the private entries to strip by; the tree's own manifest when
    None (the EXE build passes the union of every manifest it can find)."""
    src = os.path.abspath(str(crow_eye_dir))
    if entries is None:
        entries = load_manifest(src)
    cache = {}
    out = []
    for rel in tracked_files(src):
        if rel.lower() == MANIFEST_REL.lower() or _skipped(rel) or is_private(rel, entries):
            continue
        if _under_link(src, rel, cache):
            continue
        if not os.path.isfile(os.path.join(src, *rel.split("/"))):
            continue                    # tracked, but gone from the working tree
        out.append(rel)
    return sorted(out)


def check_target(src_crow_eye_dir, dst_crow_eye_dir, top_names=None):
    """Raise ValueError unless `dst` may receive a strip of `src`:
      - it does not exist, or it is a real folder (not a junction or link);
      - it is not the source, not inside it, and does not hold it;
      - it holds no uba/PRIVATE_MODULES.txt (it is no full tree);
      - every top-level entry not starting with '.' is a top-level name of the
        source's tracked files.
    An empty folder is accepted."""
    src = os.path.abspath(str(src_crow_eye_dir))
    dst = os.path.abspath(str(dst_crow_eye_dir))
    rs, rd = _real(src), _real(dst)
    if _inside(rd, rs) or _inside(rs, rd):
        raise ValueError("the target %s is the source, inside it or holds it" % dst)
    if not os.path.lexists(dst):
        return
    if is_link(dst) or not os.path.isdir(dst):
        raise ValueError("the target %s is not a real folder" % dst)
    if os.path.lexists(manifest_path(dst)):
        raise ValueError("the target %s holds %s: it is a full tree" % (dst, MANIFEST_REL))
    if top_names is None:
        top_names = {rel.split("/", 1)[0].lower() for rel in tracked_files(src)}
    strange = sorted(n for n in os.listdir(dst) if not n.startswith(".") and n.lower() not in top_names)
    if strange:
        raise ValueError("the target %s is not a Crow-Eye folder: it holds %s" % (dst, strange[:10]))


def _safe_folder(dst, parts):
    """Make the folder dst/<parts...>, one level at a time, never through a
    junction, a link or a file; returns its path, or None when the way is not
    a real folder inside the target."""
    path = dst
    for part in parts:
        path = os.path.join(path, part)
        if os.path.lexists(path):
            if is_link(path) or not os.path.isdir(path):
                return None
        else:
            os.mkdir(path)
    if not _inside(_real(path), _real(dst)):
        return None
    return path


def strip_tree(src_crow_eye_dir, dst_crow_eye_dir, entries=None):
    """Copy the Crow-Eye folder `src` to `dst` without its private files and
    without the manifest itself (kept_files: the files git tracks, less the
    build output, the portable Node.js and anything under a link). The target
    is checked first (check_target). A file `dst` already holds is
    overwritten; nothing else in `dst` is touched (sync_public removes the
    private files a target already holds), and no junction or link in `dst`
    is written through. Returns the list of relative POSIX paths copied.
    `entries` as for kept_files: the source's own manifest when None."""
    src = os.path.abspath(str(src_crow_eye_dir))
    dst = os.path.abspath(str(dst_crow_eye_dir))
    tracked = tracked_files(src)
    check_target(src, dst, {rel.split("/", 1)[0].lower() for rel in tracked})
    kept = kept_files(src, entries)
    if not os.path.lexists(dst):
        os.makedirs(dst)
    copied = []
    for rel in kept:
        parts = rel.split("/")
        folder = _safe_folder(dst, parts[:-1])
        if folder is None:
            continue
        target = os.path.join(folder, parts[-1])
        if os.path.lexists(target) and (is_link(target) or not os.path.isfile(target)):
            continue
        shutil.copy2(os.path.join(src, *parts), target)
        copied.append(rel)
    return copied


def private_files(crow_eye_dir, entries=None):
    """The relative POSIX paths of the private files a tree holds (the
    manifest itself included). Never descends into a junction or link, and
    never names a link."""
    root = os.path.abspath(str(crow_eye_dir))
    entries = load_manifest(root) if entries is None else entries
    out = []
    if not os.path.isdir(root) or is_link(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [n for n in dirnames
                       if n not in CACHE_DIRS and not is_link(os.path.join(dirpath, n))]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if is_link(path):
                continue
            rel = os.path.relpath(path, root).replace("\\", "/")
            if rel.lower() == MANIFEST_REL.lower() or is_private(rel, entries):
                out.append(rel)
    return sorted(out)


def remove_inside(root, rel):
    """Remove root/<rel> when it is a file (not a link) whose real path is
    inside `root`, then the folders it leaves empty, up to `root`. True when
    removed."""
    root = os.path.abspath(str(root))
    parts = rel.split("/")
    path = os.path.join(root, *parts)
    if _under_link(root, rel, {}) or not os.path.isfile(path):
        return False
    real_root = _real(root)
    if not _inside(_real(path), real_root):
        return False
    os.remove(path)
    folder = os.path.dirname(path)
    while _real(folder) != real_root and _inside(_real(folder), real_root):
        try:
            os.rmdir(folder)            # only an empty folder
        except OSError:
            break
        folder = os.path.dirname(folder)
    return True


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["--list"]:
        print("usage: python uba/private_modules.py --list")
        return 2
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for entry in load_manifest(root):
        print(entry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
