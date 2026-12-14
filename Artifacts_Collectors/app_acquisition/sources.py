"""Where an acquisition reads from: the live machine or a forensic image.

Both sources take paths relative to the volume root in Windows form
(``Users\\bob\\AppData\\Roaming\\Foo``), so the catalog, the footprint and the
collector are written once and work on either.

LiveSource copies through Crow-Claw's FileAccessor (standard copy, then a
shadow copy, then a raw cluster read), so a database a running program holds
open still comes. ImageSource reads through the image collector's
FileSystemAccessor, which keeps the file's own timestamps on the copy.
"""
from __future__ import annotations

import ctypes
import logging
import os
import tempfile
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

# The file system's own bookkeeping at the volume root - not anyone's files.
# Only these: $Recycle.Bin and $WinREAgent are folders like any other, and the
# Recycle Bin is evidence.
NTFS_METAFILES = {"$MFT", "$MFTMirr", "$LogFile", "$Volume", "$AttrDef", "$Bitmap", "$Boot",
                  "$BadClus", "$Secure", "$UpCase", "$Extend", "$Quota", "$ObjId", "$Reparse"}

# Profiles that hold no one's data of their own.
_SKIP_PROFILES = {"public", "default", "default user", "all users", "defaultapppool"}


def _rel(path: str) -> str:
    """``Users/bob`` / ``\\Users\\bob\\`` -> ``Users\\bob``."""
    return path.replace("/", "\\").strip("\\")


class Source:
    """What the catalog, footprint and collector need from a source."""

    kind = "source"

    @property
    def tag(self) -> str:
        """Folder name under the acquisition: ``live`` or the image's volume."""
        raise NotImplementedError

    def describe(self) -> str:
        raise NotImplementedError

    def isdir(self, rel: str) -> bool:
        raise NotImplementedError

    def isfile(self, rel: str) -> bool:
        raise NotImplementedError

    def listdir(self, rel: str) -> List[Tuple[str, bool]]:
        """[(name, is_dir)] of one folder; [] when it cannot be read."""
        raise NotImplementedError

    def size(self, rel: str) -> int:
        raise NotImplementedError

    can_copy = True

    def entries(self, rel: str) -> List[dict]:
        """One folder, for a file browser: [{name, is_dir, size, modified,
        created, deleted}] - times as UTC ISO text, or None."""
        return [{"name": n, "is_dir": d, "size": None if d else self.size(rel + "\\" + n if rel else n),
                 "modified": None, "created": None, "deleted": False} for n, d in self.listdir(rel)]

    def walk_files(self, rel: str) -> Iterator[Tuple[str, int]]:
        """Every file below ``rel`` (or ``rel`` itself) as (rel_path, size).
        Links and junctions are not followed."""
        if self.isfile(rel):
            yield rel, self.size(rel)
            return
        stack = [rel]
        while stack:
            cur = stack.pop()
            for name, is_dir in self.listdir(cur):
                child = cur + "\\" + name if cur else name
                if is_dir:
                    stack.append(child)
                else:
                    yield child, self.size(child)

    def user_profiles(self) -> List[Tuple[str, str]]:
        """[(user name, profile folder rel)] for every real profile."""
        out = []
        for name, is_dir in self.listdir("Users"):
            if is_dir and name.lower() not in _SKIP_PROFILES:
                out.append((name, "Users\\" + name))
        return out

    def copy_file(self, rel: str, dest: str):
        """Copy one file to ``dest``. Returns (ok, method, detail) where detail
        carries what custody needs (times, read_from, shadow copy)."""
        raise NotImplementedError

    def hive_file(self, rel: str) -> Optional[str]:
        """A local copy of a registry hive file, for crow_regf (image)."""
        return None

    def search(self, pattern, rel="", cancelled=lambda: False, progress=None, limit=5000):
        """Every entry below ``rel`` whose name matches ``pattern`` (name_matcher): a list of
        (folder rel, entry), at most ``limit``, plus the number of folders read and how many could
        not be. Links are never followed, so a junction cannot send the walk round a loop. Raises
        SearchCancelled when ``cancelled()`` turns true. ``progress(folders, found, current)`` is
        called as it goes."""
        match = name_matcher(pattern)
        found, folders, unreadable = [], 0, 0
        stack = [_rel(rel)]
        while stack:
            if cancelled():
                raise SearchCancelled()
            cur = stack.pop()
            try:
                rows = self.entries(cur)
            except Exception:
                rows = []
            if not rows and self.refusal(cur):
                unreadable += 1
            folders += 1
            for e in rows:
                if e.get("virtual"):
                    continue
                if match(e["name"]):
                    found.append((cur, e))
                    if len(found) >= limit:
                        return found, folders, unreadable, True
                if e["is_dir"] and "link" not in e and not e.get("deleted"):
                    stack.append((cur + "\\" + e["name"]) if cur else e["name"])
            if progress is not None and folders % 50 == 0:
                progress(folders, len(found), cur)
        return found, folders, unreadable, False

    def refusal(self, rel: str) -> Optional[str]:
        """Why the last listing of ``rel`` came back empty when the folder could
        not be read at all (access denied, gone), or None: an empty list is
        otherwise an empty folder."""
        return None

    def close(self):
        pass


class SearchCancelled(Exception):
    pass


def name_matcher(pattern: str):
    """A case-insensitive test for a file name: ``*`` and ``?`` are wildcards over the whole
    name; without either, the text is found anywhere in the name."""
    import fnmatch
    pat = (pattern or "").strip().lower()
    if not pat:
        return lambda _n: False
    if "*" in pat or "?" in pat:
        return lambda n: fnmatch.fnmatchcase(n.lower(), pat)
    return lambda n: pat in n.lower()


def like_pattern(pattern: str) -> str:
    """The same test as name_matcher, as a SQL LIKE pattern (ESCAPE '\\')."""
    pat = (pattern or "").strip()
    out = "".join("\\" + c if c in "%_\\" else ("%" if c == "*" else "_" if c == "?" else c) for c in pat)
    return out if ("*" in pat or "?" in pat) else "%" + out + "%"


def link_target_rel(target: str) -> Optional[str]:
    """A link's target as a volume-relative path, when it names a drive
    (``C:\\ProgramData``, ``\\??\\C:\\ProgramData``, ``\\\\?\\C:\\...``): the
    File Browser follows a link by opening that path. None for a relative or
    volume-GUID target it cannot place."""
    t = (target or "").replace("/", "\\")
    for prefix in ("\\\\?\\", "\\??\\", "\\\\.\\", "\\\\"):
        if t.startswith(prefix):
            t = t[len(prefix):]
            break
    if len(t) >= 2 and t[1] == ":" and t[0].isalpha():
        return _rel(t[2:])
    return None


class LiveSource(Source):
    """The running machine's system volume."""

    kind = "live"

    def __init__(self, volume: str = None):
        self.volume = (volume or os.environ.get("SystemDrive", "C:")).rstrip("\\/") + "\\"
        self._accessor = None
        try:
            self.is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            self.is_admin = False

    @property
    def tag(self) -> str:
        return "live"

    def describe(self) -> str:
        return "this machine (%s)" % self.volume.rstrip("\\")

    def abspath(self, rel: str) -> str:
        return os.path.join(self.volume, _rel(rel))

    def isdir(self, rel):
        return os.path.isdir(self.abspath(rel))

    def isfile(self, rel):
        return os.path.isfile(self.abspath(rel))

    def size(self, rel):
        try:
            return os.path.getsize(self.abspath(rel))
        except OSError:
            return 0

    def listdir(self, rel):
        path = self.abspath(rel)
        out = []
        try:
            with os.scandir(path) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if is_dir and _entry_is_junction(entry):
                            continue
                        out.append((entry.name, is_dir))
                    except OSError:
                        continue
        except OSError:
            return []
        return out

    def entries(self, rel):
        """The browser's listing. Unlike listdir() (what a footprint or a copy walks, links never
        followed), every entry Windows lists is here: a junction or a symbolic link (C:\\Users\\All
        Users -> C:\\ProgramData, Default User, Documents and Settings) is listed as a link with its
        target, and an entry whose times cannot be read is listed without them rather than left
        out. A folder Windows refuses to list is recorded for refusal()."""
        path = self.abspath(rel)
        refused = self.__dict__.setdefault("_refused", {})
        refused.pop(_rel(rel).lower(), None)
        out = []
        try:
            with os.scandir(path) as it:
                for entry in it:
                    link = kind = None
                    try:
                        if entry.is_symlink():
                            kind = "symbolic link"
                        elif entry.is_dir(follow_symlinks=False) and _entry_is_junction(entry):
                            kind = "junction"
                    except OSError:
                        pass
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        st = None
                    attrs = getattr(st, "st_file_attributes", 0) or 0
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False) or bool(kind and attrs & 0x10)
                    except OSError:
                        is_dir = bool(attrs & 0x10)
                    e = {"name": entry.name, "is_dir": is_dir,
                         "size": None if (is_dir or st is None or kind) else st.st_size,
                         "modified": _iso(st.st_mtime) if st is not None else None,
                         "created": _iso(getattr(st, "st_birthtime", None) or st.st_ctime) if st is not None
                         else None,
                         "deleted": False}
                    if kind:
                        try:
                            link = os.readlink(entry.path)
                            if link.startswith("\\\\?\\"):
                                link = link[4:]          # \\?\C:\ProgramData -> C:\ProgramData
                        except (OSError, ValueError):
                            link = ""
                        e.update(link=link, link_kind=kind)
                    out.append(e)
        except OSError as exc:
            refused[_rel(rel).lower()] = getattr(exc, "strerror", None) or str(exc)
            return []
        return out

    def refusal(self, rel):
        return self.__dict__.get("_refused", {}).get(_rel(rel).lower())

    def search(self, pattern, rel="", cancelled=lambda: False, progress=None, limit=5000):
        """The volume walked with os.scandir from ``rel`` down: a name test per entry and no
        stat unless it matches, junctions and symbolic links listed but never entered, a folder
        Windows refuses counted as unreadable."""
        import time as _t
        match = name_matcher(pattern)
        root = self.volume
        found, folders, unreadable = [], 0, 0
        stack = [self.abspath(rel)]
        last = _t.time()
        while stack:
            if cancelled():
                raise SearchCancelled()
            cur = stack.pop()
            folder_rel = _rel(cur[len(root):]) if cur.lower().startswith(root.lower()) else _rel(cur)
            try:
                it = os.scandir(cur)
            except OSError:
                unreadable += 1
                continue
            folders += 1
            with it:
                for entry in it:
                    try:
                        link = entry.is_symlink() or (entry.is_dir(follow_symlinks=False)
                                                      and _entry_is_junction(entry))
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if match(entry.name):
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            st = None
                        e = {"name": entry.name, "is_dir": is_dir,
                             "size": None if (is_dir or st is None) else st.st_size,
                             "modified": _iso(st.st_mtime) if st is not None else None,
                             "created": None, "deleted": False}
                        if link:
                            e.update(link="", link_kind="link")
                        found.append((folder_rel, e))
                        if len(found) >= limit:
                            return found, folders, unreadable, True
                    if is_dir and not link:
                        stack.append(entry.path)
            if progress is not None and _t.time() - last > 0.25:
                last = _t.time()
                progress(folders, len(found), folder_rel)
        return found, folders, unreadable, False

    @staticmethod
    def drives() -> List[str]:
        """Fixed drives of this machine, and removable ones with media in them, for the browser's
        picker. os.listdrives() also lists network drives and empty card readers, and asking
        one of those for its size or label (each chip does) can hold the window for seconds."""
        try:
            letters = [d.rstrip("\\") for d in os.listdrives()]
        except Exception:
            import string
            letters = ["%s:" % c for c in string.ascii_uppercase if os.path.exists("%s:\\" % c)]
        if os.name != "nt":
            return letters
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            # No "There is no disk in the drive" box while an empty reader is asked.
            old = k32.SetErrorMode(0x0001 | 0x8000)
            try:
                out = []
                for d in letters:
                    kind = k32.GetDriveTypeW(ctypes.c_wchar_p(d + "\\"))
                    if kind == 3:                                   # DRIVE_FIXED
                        out.append(d)
                    elif kind == 2 and k32.GetVolumeInformationW(   # DRIVE_REMOVABLE, media in
                            ctypes.c_wchar_p(d + "\\"), None, 0, None, None, None, None, 0):
                        out.append(d)
                return out or letters
            finally:
                k32.SetErrorMode(old)
        except Exception:
            return letters

    def user_profiles(self):
        out, seen = [], set()
        try:
            from Artifacts_Collectors.user_identity import _profile_list_live
            for _sid, path in _profile_list_live().items():
                if not path or not os.path.isdir(path):
                    continue
                name = os.path.basename(path.rstrip("\\/"))
                if name.lower() in _SKIP_PROFILES:
                    continue
                if os.path.splitdrive(path)[0].upper() + "\\" != self.volume.upper():
                    continue
                rel = _rel(os.path.splitdrive(path)[1])
                if rel.lower() not in seen:
                    seen.add(rel.lower())
                    out.append((name, rel))
        except Exception as exc:
            logger.debug("ProfileList unavailable: %s", exc)
        for name, rel in super().user_profiles():
            if rel.lower() not in seen:
                seen.add(rel.lower())
                out.append((name, rel))
        return out

    def _file_accessor(self):
        if self._accessor is None:
            from Artifacts_Collectors.crow_claw.core.file_accessor import FileAccessor
            acc = FileAccessor(is_admin=self.is_admin)
            try:
                # The same setting every parser honours: no new shadow copy on
                # the target unless the examiner allowed it.
                from Artifacts_Collectors.SRUM_Claw import _parser_allows_snapshot_creation
                if not _parser_allows_snapshot_creation():
                    for strategy in getattr(acc, "strategies", []):
                        if type(strategy).__name__ == "VSSAccessStrategy":
                            strategy.allow_snapshot_creation = False
            except Exception:
                pass
            self._accessor = acc
        return self._accessor

    def copy_file(self, rel, dest):
        src = self.abspath(rel)
        detail = {"source": src}
        try:
            from utils import custody
            detail["times"] = custody.file_times(src)
        except Exception:
            pass
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            res = self._file_accessor().access_file_with_retry(src, dest, "Application", max_retries=1)
        except Exception as exc:
            return False, None, dict(detail, error=str(exc))
        method = (getattr(res, "strategy_used", "") or "standard").lower()
        detail.update(read_from=getattr(res, "read_path", None),
                      shadow_copy_id=getattr(res, "vss_shadow_copy_id", None),
                      shadow_copy_created_utc=getattr(res, "vss_shadow_copy_created", None))
        if getattr(res, "success", False) and os.path.exists(dest):
            return True, method, detail
        return False, method, dict(detail, error=getattr(res, "error", None) or "copy failed")


def _iso(ts) -> Optional[str]:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat() if ts else None
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _is_junction(path: str) -> bool:
    try:
        return bool(getattr(os.path, "isjunction", lambda _p: False)(path))
    except OSError:
        return True


def _entry_is_junction(entry) -> bool:
    """A directory entry that is a junction. Python 3.12's DirEntry answers from the reparse tag the
    directory scan already returned; os.path.isjunction made one lstat per entry, 26,805 of them
    (2 s) to work out one program's footprint."""
    check = getattr(entry, "is_junction", None)
    if check is not None:
        try:
            return bool(check())
        except OSError:
            return True
    return _is_junction(entry.path)


class ImageSource(Source):
    """One NTFS partition inside a forensic image (E01, VHD(X), VMDK, raw...)."""

    kind = "image"

    def __init__(self, image_path, partition_number: int):
        from Artifacts_Collectors.Forensics_Image_parsing.image_parser import ImageParser
        from Artifacts_Collectors.Forensics_Image_parsing.file_system_accessor import FileSystemAccessor
        self.image_path = image_path[0] if isinstance(image_path, list) else image_path
        self.partition_number = partition_number
        parser = ImageParser()
        strategy = parser.get_strategy(file_source=image_path)
        if not strategy:
            raise ValueError("Unsupported forensic image format: %s" % self.image_path)
        if hasattr(strategy, "_open_image") and not strategy._open_image(image_path):
            raise ValueError("Could not open the image: %s" % self.image_path)
        img_info = strategy.get_img_info() if hasattr(strategy, "get_img_info") else None
        if not img_info:
            raise ValueError("No image information for: %s" % self.image_path)
        partitions = strategy.list_partitions() if hasattr(strategy, "list_partitions") else []
        offset = next((p.start_offset for p in partitions if p.partition_number == partition_number), 0)
        self._strategy = strategy
        self.accessor = FileSystemAccessor(img_info)
        if not self.accessor.open_partition(offset):
            raise ValueError("Partition %s of %s has no readable file system"
                             % (partition_number, os.path.basename(self.image_path)))
        self._tmp = tempfile.mkdtemp(prefix="crow_app_hives_")

    @staticmethod
    def partitions(image_path):
        """[(partition_number, label)] of an image, for the picker."""
        from Artifacts_Collectors.Forensics_Image_parsing.image_parser import ImageParser
        out = []
        for p in ImageParser().list_partitions(image_path) or []:
            label = str(p)
            if getattr(p, "has_windows", None):
                label += "  - Windows"
            out.append((p.partition_number, label))
        # The Windows partition first: that is where the applications are.
        return sorted(out, key=lambda item: "- Windows" not in item[1])

    @property
    def tag(self) -> str:
        stem = os.path.splitext(os.path.basename(self.image_path))[0] or "image"
        return "%s_p%s" % (stem, self.partition_number)

    def describe(self) -> str:
        return "%s, partition %s" % (os.path.basename(self.image_path), self.partition_number)

    @staticmethod
    def _img(rel: str) -> str:
        return "/" + _rel(rel).replace("\\", "/")

    def _node(self, rel):
        try:
            return self.accessor.fs_info.get(self._img(rel))
        except Exception:
            return None

    def isdir(self, rel):
        node = self._node(rel)
        try:
            return bool(node is not None and node.is_dir())
        except Exception:
            return False

    def isfile(self, rel):
        node = self._node(rel)
        try:
            return bool(node is not None and not node.is_dir())
        except Exception:
            return False

    def size(self, rel):
        node = self._node(rel)
        try:
            return int(node.stat().st_size) if node is not None else 0
        except Exception:
            return 0

    def listdir(self, rel):
        node = self._node(rel)
        if node is None:
            return []
        out = []
        try:
            for entry in node.scandir():
                name = getattr(entry, "name", "")
                if name in (".", "..", "") or name in NTFS_METAFILES:
                    continue
                try:
                    if entry.is_symlink():
                        continue
                except Exception:
                    pass
                try:
                    out.append((name, bool(entry.is_dir())))
                except Exception:
                    continue
        except Exception:
            return []
        return out

    def entries(self, rel):
        """The browser's listing: links (junctions, symbolic links) listed with their target, and an
        entry whose stat fails listed without times - stat() follows a link, and an absolute target
        such as C:\\ProgramData cannot be resolved inside an image, which used to drop the entry."""
        node = self._node(rel)
        refused = self.__dict__.setdefault("_refused", {})
        refused.pop(_rel(rel).lower(), None)
        if node is None:
            refused[_rel(rel).lower()] = "not found in the image"
            return []
        out = []
        try:
            for entry in node.scandir():
                name = getattr(entry, "name", "")
                if name in (".", "..", "") or name in NTFS_METAFILES:
                    continue
                try:
                    is_link = bool(entry.is_symlink())
                except Exception:
                    is_link = False
                try:
                    is_dir = bool(entry.is_dir())
                except Exception:
                    is_dir = False
                try:
                    st = entry.lstat() if is_link else entry.stat()
                except Exception:
                    st = None
                e = {"name": name, "is_dir": is_dir,
                     "size": None if (is_dir or is_link or st is None) else getattr(st, "st_size", None),
                     "modified": _iso(getattr(st, "st_mtime", None)),
                     "created": _iso(getattr(st, "st_birthtime", None)), "deleted": False}
                if is_link:
                    try:
                        target = str(entry.readlink())
                    except Exception:
                        target = ""
                    e.update(link=target, link_kind="link")
                out.append(e)
        except Exception as exc:
            if not out:
                refused[_rel(rel).lower()] = str(exc) or type(exc).__name__
            return out
        return out

    def refusal(self, rel):
        return self.__dict__.get("_refused", {}).get(_rel(rel).lower())

    def _times(self, rel):
        node = self._node(rel)
        try:
            st = node.stat()
        except Exception:
            return None

        def iso(v):
            try:
                return datetime.fromtimestamp(float(v), tz=timezone.utc).isoformat()
            except Exception:
                return None
        return {"modified": iso(getattr(st, "st_mtime", None)),
                "accessed": iso(getattr(st, "st_atime", None)),
                "changed": iso(getattr(st, "st_ctime", None)),
                "born": iso(getattr(st, "st_birthtime", None)),
                "size": getattr(st, "st_size", None)}

    def copy_file(self, rel, dest):
        detail = {"source": "image:%s/%s" % (self.tag, _rel(rel).replace("\\", "/")),
                  "times": self._times(rel)}
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            # Byte for byte: compact (zero-skipping) would shift offsets.
            self.accessor.read_file_streaming(self._img(rel), dest, compact=False)
        except Exception as exc:
            return False, "image", dict(detail, error=str(exc))
        if os.path.exists(dest):
            return True, "image", detail
        return False, "image", dict(detail, error="nothing was written")

    def hive_file(self, rel):
        """The hive copied out of the image into this source's temporary folder,
        with the .LOG1 / .LOG2 the image holds beside it copied beside the copy
        (`<copy>.LOG1` / `<copy>.LOG2`), so crow_regf replays a dirty hive's
        pending changes. Without them it read the hive as it was on disk and
        warned "dirty and was NOT replayed" (the real image's SOFTWARE). A log
        the image does not hold is not copied. The image is only read."""
        dest = os.path.join(self._tmp, _rel(rel).replace("\\", "_"))
        if os.path.exists(dest):
            return dest
        try:
            self.accessor.read_file_streaming(self._img(rel), dest, compact=False)
        except Exception as exc:
            logger.debug("Hive %s not read from the image: %s", rel, exc)
            return None
        if not os.path.exists(dest):
            return None
        self._copy_hive_logs(rel, dest)
        return dest

    def _copy_hive_logs(self, rel, dest):
        parent, _sep, name = _rel(rel).rpartition("\\")
        wanted = {(name + ext).lower(): ext for ext in (".LOG1", ".LOG2")}
        try:
            listing = self.listdir(parent)
        except Exception as exc:
            logger.debug("Folder of hive %s not listed: %s", rel, exc)
            return
        for entry, is_dir in listing:
            ext = wanted.get(entry.lower())
            if not ext or is_dir:
                continue
            log_rel = (parent + "\\" + entry) if parent else entry
            try:
                self.accessor.read_file_streaming(self._img(log_rel), dest + ext, compact=False)
            except Exception as exc:
                logger.info("Transaction log %s not read from the image: %s", log_rel, exc)
                try:
                    if os.path.exists(dest + ext):
                        os.remove(dest + ext)
                except OSError:
                    pass

    def close(self):
        try:
            self.accessor.close()
        except Exception:
            pass
        # crow_regf maps the hive copies: remove_tree releases any no one
        # holds any more before removing the folder, and says so in a WARNING
        # naming it when a RegistryView still holds one - never silent.
        try:
            from Artifacts_Collectors.crow_regf import remove_tree
        except ImportError:                                 # pragma: no cover
            import shutil
            shutil.rmtree(self._tmp, ignore_errors=True)
            return
        remove_tree(self._tmp)


class ShadowSource(LiveSource):
    """One shadow copy of this machine's volume, browsed through its own device
    (\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopyN\\): the volume exactly as it
    was when the copy was made. Read-only by nature, and nothing in it is locked,
    so a plain copy is the copy; its registry hives are read where they lie."""

    kind = "shadow"

    def __new__(cls, copy: dict):
        # A copy Windows lists in the volume's catalog but exposes as no device
        # is rebuilt from its store over the raw volume instead.
        if cls is ShadowSource and not copy.get("device"):
            return HiddenShadowSource(copy)
        return super().__new__(cls)

    def __init__(self, copy: dict):
        LiveSource.__init__(self, (copy.get("volume") or "C") + ":")
        self.copy = copy
        self.volume = copy["device"].rstrip("\\") + "\\"

    @property
    def tag(self) -> str:
        return "shadow%s_%s" % (self.copy.get("number") or "", self.copy.get("volume") or "")

    def describe(self) -> str:
        when = (self.copy.get("created") or "").replace("T", " ").rstrip("Z")
        return "shadow copy #%s of %s: (%s UTC)" % (self.copy.get("number"), self.copy.get("volume"), when)

    def user_profiles(self):
        return Source.user_profiles(self)

    def copy_file(self, rel, dest):
        import shutil
        src = self.abspath(rel)
        detail = {"source": src, "shadow_copy_id": self.copy.get("shadow_id"),
                  "shadow_copy_created_utc": self.copy.get("created"), "read_from": src}
        try:
            from utils import custody
            detail["times"] = custody.file_times(src)
        except Exception:
            pass
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            shutil.copy2(src, dest)
        except OSError as exc:
            return False, "shadow_copy", dict(detail, error=str(exc))
        return True, "shadow_copy", detail

    def hive_file(self, rel):
        path = self.abspath(rel)
        return path if os.path.isfile(path) else None

    @staticmethod
    def copies(volume: str = None) -> List[dict]:
        """This machine's shadow copies (Artifacts_Collectors.shadow_copies.live_copies)."""
        from Artifacts_Collectors.shadow_copies import live_copies
        return live_copies(volume)


def _open_store_fs(store):
    """A FileSystemAccessor over a shadow copy rebuilt by Crow-Eye's own VSS reader. The NTFS on
    it opens through the same file system layer as every image partition's: pyfsntfs over the
    snapshot stream (file_systems.open_filesystem), not the AGPL dissect.target."""
    from Artifacts_Collectors.Forensics_Image_parsing.file_system_accessor import FileSystemAccessor
    from Artifacts_Collectors.Forensics_Image_parsing.file_systems import open_filesystem
    from Artifacts_Collectors.shadow_copies import snapshot_stream
    accessor = FileSystemAccessor(None)
    accessor.fs_info = open_filesystem(snapshot_stream(store),
                                       "shadow copy %s" % (getattr(store, "copy_id", None) or "?"))
    return accessor


class ImageShadowSource(ImageSource):
    """One shadow copy inside a partition of a forensic image: the partition's
    VSS catalog read and the copy rebuilt from its store chain by Crow-Eye's own
    VSS reader (vss_reader), and its NTFS opened like any other partition's."""

    kind = "image_shadow"

    def __init__(self, image_path, partition_number: int, store_index: int):
        from Artifacts_Collectors.shadow_copies import open_image_volume, find_store
        self.image_path = image_path[0] if isinstance(image_path, list) else image_path
        self.partition_number = partition_number
        self.store_index = store_index
        self._strategy, vol = open_image_volume(self.image_path, partition_number)
        self.store = find_store(vol, index=store_index)
        self.accessor = _open_store_fs(self.store)
        self._tmp = tempfile.mkdtemp(prefix="crow_app_hives_")

    @property
    def tag(self) -> str:
        return "%s_vss%d" % (ImageSource.tag.fget(self), self.store_index + 1)

    def describe(self) -> str:
        return "%s, shadow copy %d" % (ImageSource.describe(self), self.store_index + 1)

    def copy_file(self, rel, dest):
        ok, _method, detail = ImageSource.copy_file(self, rel, dest)
        detail["shadow_copy_id"] = self.store.copy_id
        created = getattr(self, "copy", None) and self.copy.get("created")
        detail["shadow_copy_created_utc"] = created or getattr(self.store, "created", None)
        return ok, "image_shadow_copy", detail


class HiddenShadowSource(ImageShadowSource):
    """A live shadow copy Windows keeps in the volume's catalog but exposes as no
    device: rebuilt from its store chain over this machine's raw volume
    (administrator). Checked against exposed copies' own devices: identical but
    for the few blocks the running system writes during the read."""

    kind = "hidden_shadow"

    def __init__(self, copy: dict):
        from Artifacts_Collectors.shadow_copies import raw_volume, find_store
        self.copy = copy
        self.image_path = "\\\\.\\%s:" % (copy.get("volume") or "C")
        self.partition_number = 0
        self.store_index = -1
        self._raw = raw_volume(copy.get("volume") or "C")
        self.store = find_store(self._raw, shadow_id=copy.get("shadow_id"))
        self.accessor = _open_store_fs(self.store)
        self._tmp = tempfile.mkdtemp(prefix="crow_app_hives_")

    @property
    def tag(self) -> str:
        return "hidden_shadow_%s_%s" % ((self.copy.get("created") or "").replace(":", "")[:15],
                                        self.copy.get("volume") or "")

    def describe(self) -> str:
        when = (self.copy.get("created") or "").replace("T", " ").rstrip("Z")
        return "hidden shadow copy of %s: (%s UTC, in the catalog, not exposed by Windows)" % (
            self.copy.get("volume"), when)

    def close(self):
        ImageSource.close(self)
        try:
            self._raw.close()
        except Exception:
            pass


def _unreadable(path: str, exc) -> str:
    """Why a parsed database that exists could not be read, said plainly."""
    why = str(exc) or type(exc).__name__
    hint = ""
    try:
        attrs = getattr(os.stat(path), "st_file_attributes", 0) or 0
        # RECALL_ON_DATA_ACCESS / RECALL_ON_OPEN / OFFLINE: a cloud placeholder (OneDrive
        # "online-only"), whose bytes are fetched on first read - and cannot be while OneDrive
        # is not running.
        if attrs & (0x400000 | 0x40000 | 0x1000):
            hint = (" The file is an online-only cloud copy (OneDrive): start OneDrive, or right-click "
                    "the case folder and choose 'Always keep on this device'.")
    except OSError:
        pass
    if not hint and "locked" in why.lower():
        hint = " Another program (a parse still running?) holds it: try again when it finishes."
    return "The MFT is parsed into %s, but the file could not be read: %s.%s" % (path, why, hint)


class SavedSource(Source):
    """A machine's file system as the case saved it when its MFT was parsed.

    No access to the machine is needed: the listing is the parsed $MFT
    (Target_Artifacts/mft_claw_analysis.db) - every name with its parent, size,
    times and whether the record is still in use, so deleted entries the MFT
    still holds are listed too (marked). It holds names and times, not file
    contents: nothing can be copied from it.
    """

    kind = "saved"
    can_copy = False
    _ROOT = 5                      # the volume's root folder record
    _MAX_ROWS = 20000

    # The folder at the root that holds what the MFT can no longer place: an entry whose parent
    # reference (record + sequence) points at a record that is gone, or reused by something else.
    ORPHANS = "[Orphaned entries]"
    _ORPHANS = -1

    def __init__(self, artifacts_dir: str, volume_letter: Optional[str] = None):
        import sqlite3
        vols, problem = self.availability(artifacts_dir)
        if not vols:
            raise ValueError(problem or "This case has no parsed MFT: parse the MFT to save the file listing.")
        path = os.path.join(artifacts_dir, "mft_claw_analysis.db")
        self._path = path
        self._conn = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f"), uri=True,
                                     check_same_thread=False, timeout=10)
        self.volume = (volume_letter or vols[0]).rstrip(":\\")
        self._records: Dict[str, int] = {"": self._ROOT, self.ORPHANS.lower(): self._ORPHANS}
        rec_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(mft_records)")}
        fn_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(mft_file_names)")}
        # Older cases' schemas lack some columns: NULL stands in, and the check it feeds is skipped.
        self._attrs = "r.file_attributes" if "file_attributes" in rec_cols else "NULL"
        self._pseq = "fn.parent_sequence" if "parent_sequence" in fn_cols else "NULL"
        self._fnflags = "fn.flags" if "flags" in fn_cols else "NULL"
        # The name rows carry their record's sequence (MFT_Claw, 2026-11-12): only the names of
        # the record's current occupant are its names; the rest are earlier occupants' (history).
        self._fnseq = "mft_sequence_number" in fn_cols

    @staticmethod
    def availability(artifacts_dir: Optional[str]):
        """(volumes, problem): the volume letters the case's parsed MFT holds, and when it holds
        none, exactly why - which file was looked for, where, and what stopped it being read. The
        window says this instead of "no parsed MFT" for every cause: the file absent, present but
        unreadable (a OneDrive online-only copy, locked, damaged), or still being written."""
        import sqlite3
        name = "mft_claw_analysis.db"
        if not artifacts_dir:
            return [], "No case is open: open a case to browse its saved listing."
        path = os.path.join(artifacts_dir, name)
        if not os.path.isfile(path):
            return [], ("This case has no parsed MFT: %s is not in %s. Parse the MFT and the file "
                        "listing is saved with the case." % (name, artifacts_dir))
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f"), uri=True, timeout=10)
        except sqlite3.Error as exc:
            return [], _unreadable(path, exc)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = {"mft_records", "mft_file_names"} - tables
            if missing:
                return [], ("The MFT is parsed into %s, but its listing tables are not written yet (%s): "
                            "the parse may still be running. The window checks again when you come back "
                            "to it." % (path, ", ".join(sorted(missing))))
            # Every NTFS volume holds records 0-15 (the system files), and the primary key
            # leads with record_number: 4 ms. DISTINCT over the whole table had no index
            # to use - 2.4 s on 3.3M rows, before the File Browser could show.
            vols = [r[0] for r in conn.execute(
                "SELECT DISTINCT volume_letter FROM mft_records WHERE record_number BETWEEN 0 AND 15 "
                "AND volume_letter IS NOT NULL ORDER BY 1")]
            vols = vols or [r[0] for r in conn.execute("SELECT DISTINCT volume_letter FROM mft_records "
                                                       "WHERE volume_letter IS NOT NULL ORDER BY 1")]
            if not vols:
                return [], ("The MFT is parsed into %s, but it holds no records yet: the parse may still "
                            "be running. The window checks again when you come back to it." % path)
            return vols, None
        except sqlite3.Error as exc:
            return [], _unreadable(path, exc)
        finally:
            conn.close()

    @staticmethod
    def volumes(artifacts_dir: str) -> List[str]:
        return SavedSource.availability(artifacts_dir)[0]

    @property
    def tag(self) -> str:
        return "saved_%s" % self.volume

    def describe(self) -> str:
        return "the saved listing of %s: (this case's parsed MFT)" % self.volume

    _COLS = ("fn.record_number, fn.file_name, fn.namespace, r.is_directory, r.in_use, "
             "COALESCE(NULLIF(r.file_size, 0), fn.real_size), r.modified_time, r.created_time, "
             "r.mft_sequence_number, %s, %s, fn.parent_record, r.file_name")

    def _placed(self, p="p"):
        """SQL: the name's parent reference matches the folder record it points at - the same
        sequence (or one less, for a deleted folder: NTFS bumps the sequence when it frees a
        record), or no sequence to compare."""
        return ("({pseq} IS NULL OR {pseq} = 0 OR {p}.mft_sequence_number IS NULL OR "
                "{p}.mft_sequence_number = {pseq} OR "
                "({p}.in_use = 0 AND {p}.mft_sequence_number = {pseq} + 1))").format(p=p, pseq=self._pseq)

    def _current(self):
        """SQL: the name belongs to the record's current occupant - its sequence (one less for a
        deleted record: NTFS bumps the sequence when it frees one), or a case parsed before the
        names carried one (no sequence on any of the record's names)."""
        if not self._fnseq:
            return "1"
        return ("(fn.mft_sequence_number IS r.mft_sequence_number OR "
                "(r.in_use = 0 AND fn.mft_sequence_number = r.mft_sequence_number - 1) OR "
                "(fn.mft_sequence_number IS NULL AND NOT EXISTS (SELECT 1 FROM mft_file_names f2 "
                "WHERE f2.record_number = fn.record_number AND f2.volume_letter = fn.volume_letter "
                "AND f2.mft_sequence_number IS NOT NULL)))")

    def _link_target(self, rec):
        """A junction's or symbolic link's target, from the parsed reparse point (MFT_Claw keeps it
        in mft_data_attributes as a 'Reparse:<kind>' row), or '' when the parse did not keep it."""
        try:
            row = self._conn.execute(
                "SELECT attribute_name FROM mft_data_attributes WHERE record_number = ? AND "
                "volume_letter = ? AND data_type LIKE 'Reparse:%' ORDER BY rowid DESC LIMIT 1",
                (rec, self.volume)).fetchone()
        except Exception:
            return ""
        target = (row[0] if row else "") or ""
        return target[4:] if target.startswith("\\??\\") else target

    def _children(self, record: int) -> List[dict]:
        cols = self._COLS % (self._attrs, self._fnflags)
        joins = ("FROM mft_file_names fn "
                 "LEFT JOIN mft_records r ON r.record_number = fn.record_number "
                 "AND r.volume_letter = fn.volume_letter "
                 "LEFT JOIN mft_records p ON p.record_number = fn.parent_record "
                 "AND p.volume_letter = fn.volume_letter ")
        if record == self._ORPHANS:
            # A name whose parent record is gone, is no folder, or now belongs to something else
            # (a different sequence): it is listed under no folder, so it is gathered here.
            rows = self._conn.execute(
                "SELECT " + cols + " " + joins +
                "WHERE fn.volume_letter = ? AND fn.record_number != fn.parent_record AND fn.record_number > 15 "
                "AND ((p.record_number IS NULL AND fn.parent_record != 5) OR COALESCE(p.is_directory, 1) = 0 "
                "OR NOT " + self._placed() + " OR NOT " + self._current() + ") "
                "LIMIT ?", (self.volume, self._MAX_ROWS * 3)).fetchall()
            orphan = True
        else:
            rows = self._conn.execute(
                "SELECT " + cols + " " + joins +
                "WHERE fn.parent_record = ? AND fn.volume_letter = ? AND fn.record_number != ? "
                "AND " + self._placed() + " AND " + self._current() + " LIMIT ?",
                (record, self.volume, record, self._MAX_ROWS * 3)).fetchall()
            orphan = False
        best: Dict[int, tuple] = {}
        for row in rows:
            # One name per record: the long (Win32 / POSIX) one over the 8.3 DOS alias - but a
            # record whose only name here is the DOS one is still listed, under that name.
            cur = best.get(row[0])
            if cur is None or (cur[2] == 2 and row[2] != 2) or (cur[2] == 0 and row[2] in (1, 3)):
                best[row[0]] = row
        out = []
        for rec, name, _ns, is_dir, in_use, size, modified, created, seq, attrs, fnflags, parent, now in best.values():
            if not name or (name in NTFS_METAFILES and rec < 27):
                continue
            if orphan and fnflags is not None:
                # The name's own directory flag: the record may since hold something else.
                is_dir = bool(fnflags & 0x10000000)
            e = {"record": rec, "name": name, "is_dir": bool(is_dir),
                 "size": None if is_dir else size, "modified": modified, "created": created,
                 "deleted": in_use == 0, "sequence": seq}
            if attrs is not None and attrs & 0x400 and is_dir and not self._conn.execute(
                    "SELECT 1 FROM mft_file_names WHERE parent_record = ? AND volume_letter = ? LIMIT 1",
                    (rec, self.volume)).fetchone():
                # A junction or symbolic link (All Users, Default User, Documents and Settings):
                # a reparse point that holds no entries of its own; its target is the parsed
                # reparse point's. (A OneDrive folder is a reparse point too, with its files
                # below it: that one is a folder.)
                e.update(link=self._link_target(rec), link_kind="link")
            if orphan:
                e["orphaned_from"] = parent
                if now and now.lower() != name.lower() and in_use:
                    e["now"] = now            # the record holds something else now
            out.append(e)
        out = sorted(out, key=lambda e: (not e["is_dir"], e["name"].lower()))[:self._MAX_ROWS]
        if record == self._ROOT:
            out.insert(0, {"record": self._ORPHANS, "name": self.ORPHANS, "is_dir": True, "size": None,
                           "modified": None, "created": None, "deleted": False, "virtual": True})
        return out

    def search(self, pattern, rel="", cancelled=lambda: False, progress=None, limit=5000):
        """The parsed MFT's names matched in SQL, on a connection of the search's own (so it can
        be interrupted, and the window's listing is never held up by it): current names only, no
        8.3 aliases, each placed by its parent references; ``rel`` narrows to that folder."""
        import sqlite3
        conn = sqlite3.connect("file:%s?mode=ro" % self._path.replace("?", "%3f"), uri=True, timeout=10)
        steps = [0]

        def tick():
            steps[0] += 1
            if progress is not None and steps[0] % 200 == 0:
                progress(steps[0] * 1000, 0, "")
            return 1 if cancelled() else 0
        conn.set_progress_handler(tick, 1000)
        try:
            cols = self._COLS % (self._attrs, self._fnflags)
            # The last column: the name is placed (its parent reference still matches the folder),
            # the same test the listing makes - otherwise it belongs under the orphans.
            rows = conn.execute(
                "SELECT " + cols + ", CASE WHEN " + self._placed() + " THEN 1 ELSE 0 END "
                "FROM mft_file_names fn "
                "LEFT JOIN mft_records r ON r.record_number = fn.record_number "
                "AND r.volume_letter = fn.volume_letter "
                "LEFT JOIN mft_records p ON p.record_number = fn.parent_record "
                "AND p.volume_letter = fn.volume_letter "
                "WHERE fn.volume_letter = ? AND fn.namespace IS NOT 2 AND fn.record_number > 15 "
                "AND fn.file_name LIKE ? ESCAPE '\\' AND " + self._current() + " LIMIT ?",
                (self.volume, like_pattern(pattern), limit * 2)).fetchall()
        except sqlite3.OperationalError as exc:
            if cancelled() or "interrupt" in str(exc).lower():
                raise SearchCancelled()
            raise
        finally:
            conn.close()
        paths: Dict[int, Optional[str]] = {self._ROOT: ""}

        def path_of(rec, depth=0):
            if rec in paths:
                return paths[rec]
            if depth > 64:
                return None
            # The folder's own current, placed name: the listing's rules, so a search hit is shown
            # in the folder a click on it opens.
            row = self._conn.execute(
                "SELECT fn.file_name, fn.parent_record FROM mft_file_names fn LEFT JOIN mft_records r "
                "ON r.record_number = fn.record_number AND r.volume_letter = fn.volume_letter "
                "LEFT JOIN mft_records p ON p.record_number = fn.parent_record "
                "AND p.volume_letter = fn.volume_letter "
                "WHERE fn.record_number = ? AND fn.volume_letter = ? AND fn.namespace IS NOT 2 AND "
                + self._current() + " AND " + self._placed() + " ORDER BY fn.namespace = 0 LIMIT 1",
                (rec, self.volume)).fetchone()
            if row is None or row[1] == rec:
                paths[rec] = None
                return None
            parent = path_of(row[1], depth + 1)
            paths[rec] = None if parent is None else (parent + "\\" + row[0] if parent else row[0])
            return paths[rec]

        under = _rel(rel).lower()
        found, seen = [], set()
        for rec, name, _ns, is_dir, in_use, size, modified, created, seq, attrs, fnflags, parent, now, placed \
                in rows:
            if cancelled():
                raise SearchCancelled()
            if (rec, parent) in seen or name in NTFS_METAFILES:
                continue
            seen.add((rec, parent))
            folder = path_of(parent) if placed else None
            if folder is None:
                folder = self.ORPHANS
            if under and not (folder.lower() == under or folder.lower().startswith(under + "\\")):
                continue
            found.append((folder, {"record": rec, "name": name, "is_dir": bool(is_dir),
                                   "size": None if is_dir else size, "modified": modified,
                                   "created": created, "deleted": in_use == 0, "sequence": seq}))
            if len(found) >= limit:
                return found, len(paths), 0, True
        return found, len(paths), 0, False

    def _record_of(self, rel: str) -> Optional[int]:
        rel = _rel(rel)
        key = rel.lower()
        if key in self._records:
            return self._records[key]
        parent, _, leaf = rel.rpartition("\\")
        parent_rec = self._record_of(parent)
        if parent_rec is None:
            return None
        for e in self._children(parent_rec):
            if e["name"].lower() == leaf.lower():
                self._records[key] = e["record"]
                return e["record"]
        return None

    def entries(self, rel):
        rec = self._record_of(rel)
        return [] if rec is None else self._children(rec)

    def listdir(self, rel):
        # What a walk (folder sizes, a copy) reads: no links, never the orphans folder.
        return [(e["name"], e["is_dir"]) for e in self.entries(rel)
                if not e.get("virtual") and "link" not in e]

    def _entry(self, rel):
        parent, _, leaf = _rel(rel).rpartition("\\")
        return next((e for e in self.entries(parent) if e["name"].lower() == leaf.lower()), None)

    def isdir(self, rel):
        e = self._entry(rel) if _rel(rel) else {"is_dir": True}
        return bool(e and e["is_dir"])

    def isfile(self, rel):
        e = self._entry(rel)
        return bool(e and not e["is_dir"])

    def size(self, rel):
        e = self._entry(rel)
        return int(e["size"] or 0) if e else 0

    def user_profiles(self):
        return []

    def copy_file(self, rel, dest):
        return False, "saved", {"source": rel, "error": "a saved listing holds no file contents"}

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass
