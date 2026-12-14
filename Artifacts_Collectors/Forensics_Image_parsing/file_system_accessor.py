"""
File System Accessor

Abstraction layer for file system access: Crow-Eye's partition table reader and the
libyal file system readers, or pycdlib for ISO.
Provides consistent interface regardless of image format.
"""

import logging as _logging_mod
_log = _logging_mod.getLogger("image_parsing.file_system_accessor")
import os
from typing import List, Optional
from datetime import datetime
try:
    if __package__ or "." in __name__:
        from .data_models import FileMetadata
    else:
        from data_models import FileMetadata
except (ImportError, ValueError):
    from data_models import FileMetadata

# Import PathUtils for Linux compatibility
try:
    if __package__ or "." in __name__:
        from ...utils.path_utils import PathUtils
    else:
        # Check if utils is in sys.path or use direct import
        try:
            from utils.path_utils import PathUtils
        except ImportError:
            import sys
            sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            from utils.path_utils import PathUtils
except (ImportError, ValueError):
    PathUtils = None

# Partition tables and file systems are read by Crow-Eye's own MBR parser and the LGPL
# libyal readers (pyvsgpt, pyfsntfs, pyfsfat, pyfsext), not by the AGPL dissect.target.
# Every caller keeps the surface it had: fs_info.get / exists, and an
# entry's scandir / stat / lstat / readlink / open(stream).
try:
    if __package__ or "." in __name__:
        from .partition_tables import read_partition_table
        from .file_systems import open_filesystem
        from .disk_streams import slice_of
    else:
        from partition_tables import read_partition_table
        from file_systems import open_filesystem
        from disk_streams import slice_of
except (ImportError, ValueError):
    from partition_tables import read_partition_table
    from file_systems import open_filesystem
    from disk_streams import slice_of


def partition_table_of(img_info):
    """(scheme, [TableEntry]) of a disk stream, read once per stream: every partition opened
    on it, and the warnings a damaged table gives, come from one reading."""
    cached = getattr(img_info, "_crow_partition_table", None)
    if cached is not None:
        return cached
    table = read_partition_table(img_info)
    try:
        img_info._crow_partition_table = table
    except Exception:
        pass
    return table


class FileSystemAccessor:
    """
    Abstraction layer for file system access via the libyal readers or pycdlib.
    
    Provides consistent interface for navigating and reading files
    from forensic images regardless of the underlying format.
    """
    
    def __init__(self, img_info):
        """
        Initialize file system accessor.
        
        Args:
            img_info: file-like object for the forensic container (from container.open)
                      or a pycdlib.PyCdlib object.
        """
        self.img_info = img_info
        self.fs_info = None
        self.current_partition_offset = 0
        self.is_pycdlib = hasattr(img_info, 'list_dir')
    
    def open_partition(self, partition_offset: int) -> bool:
        """
        Open file system at the specified partition offset.
        
        Args:
            partition_offset: Byte offset of the partition
            
        Returns:
            True if successful, False otherwise
        """
        if self.is_pycdlib:
            self.fs_info = self.img_info
            self.current_partition_offset = 0
            return True
            
        self.close_filesystem()
        self.last_error = None
        try:
            # The partition the table lists at this offset, with its size; a volume image (no
            # table) or an offset no entry starts at is read from there to the disk's end.
            size, label = None, "the partition at byte %d" % partition_offset
            try:
                _scheme, entries = partition_table_of(self.img_info)
                for entry in entries:
                    if entry.offset == partition_offset:
                        size, label = entry.size, "partition %d" % entry.number
                        break
            except Exception as e:
                _log.debug(f"Partition table not read at offset {partition_offset}: {e}")
            if partition_offset == 0 and size is None:
                label = "the volume"
            stream = slice_of(self.img_info, partition_offset, size, label)
            self.fs_info = open_filesystem(stream, label)
            self.current_partition_offset = partition_offset
            _log.info(f"Opened the {self.fs_info.__type__.upper()} file system of {label} "
                      f"at offset {partition_offset}")
            return True
        except Exception as e:
            self.last_error = str(e)
            _log.error(f"Could not open a file system at offset {partition_offset}: {e}")
            return False

    def close_filesystem(self):
        """Let go of the file system opened last (its reader, not the image)."""
        fs = getattr(self, "fs_info", None)
        if fs is not None and not getattr(self, "is_pycdlib", False) and hasattr(fs, "close"):
            try:
                fs.close()
            except Exception:
                pass
        self.fs_info = None
    
    def list_directory(self, path: str = "/") -> List[FileMetadata]:
        """
        List files in a directory.
        
        Args:
            path: Directory path (default: root)
            
        Returns:
            List of FileMetadata objects for files in the directory
        """
        if not self.fs_info:
            raise RuntimeError("File system not opened. Call open_partition() first.")
        
        files = []
        
        try:
            dir_entry = self.fs_info.get(path)
            if not dir_entry or not dir_entry.is_dir():
                return files
                
            for entry in dir_entry.scandir():
                # Skip . and .. entries if they exist
                name = getattr(entry, 'name', None) or ""
                if name in ['.', '..']:
                    continue
                
                try:
                    file_meta = self._extract_metadata(entry, path)
                    files.append(file_meta)
                except Exception as e:
                    _log.warning(f"Could not access file {name}: {e}")
                    continue
        
        except Exception as e:
            _log.error(f"Failed to list directory {path}: {e}")
        
        return files
    
    def read_file(self, path: str) -> bytes:
        """
        Read complete file contents.
        
        Args:
            path: File path within the image
            
        Returns:
            File contents as bytes
        """
        if not self.fs_info:
            raise RuntimeError("File system not opened. Call open_partition() first.")
        
        if self.is_pycdlib:
            import io
            try:
                iso_path = path if path.startswith('/') else '/' + path
                out_io = io.BytesIO()
                self.fs_info.get_file_from_iso_fp(out_io, iso_path=iso_path)
                return out_io.getvalue()
            except Exception as e:
                raise IOError(f"Failed to read file {path} from ISO: {e}")
        
        try:
            entry = self.fs_info.get(path)
            with entry.open() as f:
                return f.read()
        except Exception as e:
            raise IOError(f"Failed to read file {path}: {e}")
    
    def _set_forensic_timestamps(self, dest_path, atime, mtime, ctime):
        """
        Sets forensic MAC times (Modified, Accessed, Created) on the local file.
        Uses ctypes on Windows to set Creation Time which os.utime doesn't support.
        """
        try:
            # Set Access and Modified times
            os.utime(dest_path, (atime, mtime))
            
            # Set Creation time (Windows only)
            if os.name == 'nt' and ctime:
                import ctypes
                from ctypes import wintypes
                
                # Convert unix timestamp to Win32 FILETIME
                # FILETIME is 100-nanosecond intervals since Jan 1, 1601
                # (116444736000000000 is the offset in 100ns units)
                win_ctime = int(ctime * 10000000) + 116444736000000000
                
                low = win_ctime & 0xFFFFFFFF
                high = win_ctime >> 32
                ft_ctime = wintypes.FILETIME(low, high)
                
                # Open file handle
                FILE_WRITE_ATTRIBUTES = 0x0100
                OPEN_EXISTING = 3
                handle = ctypes.windll.kernel32.CreateFileW(
                    dest_path, FILE_WRITE_ATTRIBUTES, 0, None, OPEN_EXISTING, 0, None
                )
                
                if handle != -1:
                    ctypes.windll.kernel32.SetFileTime(handle, ctypes.byref(ft_ctime), None, None)
                    ctypes.windll.kernel32.CloseHandle(handle)
        except Exception as e:
            # Silently fail if we can't set timestamps (e.g. permission issues on dest)
            pass

    def read_file_streaming(self, path: str, dest_path: str, chunk_size: int = 1024*1024,
                            compact: bool = True, hasher=None) -> int:
        """
        Read file using streaming to minimize memory usage, handles NTFS streams.
        Specifically optimized for USN Journal compaction (skips leading sparse zeros).
        
        Args:
            path: Source file path within the image (can include :stream_name)
            dest_path: Destination file path on local system
            chunk_size: Size of chunks to read (default: 1MB)
            compact: skip leading all-zero blocks of $J and of streams over
                100 MB. False copies byte for byte - required for any file
                whose offsets matter (browser cache blocks, databases).
            hasher: optional hashlib object, fed every byte written - so the
                copy is hashed as it is made instead of read back afterwards.
            
        Returns:
            Total bytes read
        """
        if not self.fs_info:
            raise RuntimeError("File system not opened. Call open_partition() first.")
        
        try:
            # Handle potential stream names in path (e.g., File:$J)
            base_path = path
            stream_name = None
            if ':' in path and not path.startswith('\\\\.'):
                parts = path.split(':')
                base_path = parts[0]
                stream_name = parts[1]
                
            entry = self.fs_info.get(base_path)
            bytes_read_total = 0
            
            # Open the stream (named or default). entry.open(name) opens the named stream -
            # on a folder too. A named stream that is not there is an error: falling back to
            # the file's own data would pass its content off as the stream's.
            try:
                source_stream = entry.open(stream_name)
            except Exception as e:
                raise IOError(f"Could not open stream '{stream_name or 'DATA'}' on {base_path}: {e}")

            with source_stream as src_file, open(dest_path, 'wb') as dest_file:
                # Determine logical size for compaction limits
                # Getting size can be tricky for named streams
                logical_size = 0
                if hasattr(src_file, 'size'):
                    logical_size = src_file.size
                elif hasattr(src_file, 'attr') and hasattr(src_file.attr, 'size'):
                    logical_size = src_file.attr.size
                
                # If we still don't have a size, try entry.stat() as fallback
                try:
                    stat_info = entry.stat()
                    if logical_size == 0:
                        logical_size = stat_info.st_size
                except:
                    stat_info = None

                # SPECIAL COMPACTION LOGIC for USN Journal or large sparse streams
                # Find the first non-zero block to avoid gigabytes of leading zeros
                # USN ($J) is almost always sparse at the beginning
                if compact and (stream_name == '$J' or (logical_size > 100*1024*1024)):
                    _log.info(f"Applying compaction logic to large/sparse stream: {path} (Logical size: {logical_size})")
                    
                    # Find the first page that holds data. The probe steps 5 MB
                    # but reads one chunk at each step, so it can land past the
                    # true start: the data may begin anywhere in the 4 MB it did
                    # not read. It used to seek straight to where the probe hit,
                    # dropping up to 4 MB of the oldest USN records. Now the gap
                    # behind the hit is read too, and extraction starts at the
                    # first non-zero 4 KB page (USN records are page-aligned).
                    pos = 0
                    limit = logical_size
                    found_data = False
                    step = 5 * 1024 * 1024
                    prev = 0
                    while pos < limit:
                        src_file.seek(pos)
                        check_data = src_file.read(min(chunk_size, limit - pos))
                        if not check_data: break
                        if check_data.lstrip(b"\0"):
                            found_data = True
                            break
                        prev = pos + len(check_data)
                        pos += step

                    if not found_data:
                        _log.warning(f"No data found in entire stream {path}")
                        return 0

                    # Everything before `prev` is known zero; rescan from there.
                    start = pos
                    scan = prev
                    while scan <= pos:
                        src_file.seek(scan)
                        block = src_file.read(min(chunk_size, limit - scan))
                        if not block:
                            break
                        rest = block.lstrip(b"\0")
                        if rest:
                            first = scan + (len(block) - len(rest))
                            start = first - (first % 4096)
                            break
                        scan += len(block)
                    _log.info(f"Found data start at offset {start}. Beginning extraction...")
                    src_file.seek(start)

                # Standard streaming (contributing from potentially seeked position)
                while True:
                    data = src_file.read(chunk_size)
                    if not data:
                        break
                    dest_file.write(data)
                    if hasher is not None:
                        hasher.update(data)
                    bytes_read_total += len(data)
            
            # After extraction, preserve forensic timestamps
            if stat_info and not stream_name: # Only for main file, named streams share base entry timestamps
                self._set_forensic_timestamps(
                    dest_path, 
                    getattr(stat_info, 'st_atime', 0),
                    getattr(stat_info, 'st_mtime', 0),
                    getattr(stat_info, 'st_ctime', 0)
                )
                
            return bytes_read_total
        
        except Exception as e:
            # A copy that failed part-way is not a copy: nothing is left for a parser to read
            # as if it were the file.
            try:
                if os.path.exists(dest_path):
                    os.remove(dest_path)
            except OSError as rm_exc:
                _log.warning(f"Partial copy {dest_path} could not be removed: {rm_exc}")
            raise IOError(f"Failed to stream file {path}: {e}")

    def read_directory_recursive(self, image_dir_path: str, local_dest_root: str) -> int:
        """
        Recursively extract a directory from the image to a local path.
        
        Args:
            image_dir_path: Source directory path in image
            local_dest_root: Local destination path
            
        Returns:
            Number of files successfully extracted
        """
        if not self.fs_info:
            raise RuntimeError("File system not opened. Call open_partition() first.")
            
        files_extracted = 0
        directories_to_fix = []
        try:
            dir_entry = self.fs_info.get(image_dir_path)
            if not dir_entry or not dir_entry.is_dir():
                return 0
                
            os.makedirs(local_dest_root, exist_ok=True)
            
            for root_path, dirs, files in dir_entry.walk():
                rel_path = root_path[len(image_dir_path):].lstrip('/')
                current_dest_dir = os.path.join(local_dest_root, rel_path.replace('/', os.sep))
                os.makedirs(current_dest_dir, exist_ok=True)
                
                # Get the root entry for this directory level
                try:
                    root_entry = self.fs_info.get(root_path)
                    
                    # Track this directory to set its timestamps later (bottom-up)
                    # We need its stat info
                    try:
                        st = root_entry.stat()
                        directories_to_fix.append((current_dest_dir, st))
                    except:
                        pass

                    for filename in files:
                        try:
                            file_entry = root_entry.get(filename)
                            if not file_entry.is_file():
                                continue
                                
                            source_path = file_entry.path
                            target_path = os.path.join(current_dest_dir, filename)
                            
                            self.read_file_streaming(source_path, target_path)
                            files_extracted += 1
                        except Exception as e:
                            _log.warning(f"Failed to extract {filename} in {root_path}: {e}")
                except Exception as e:
                    _log.error(f"Could not get entry for {root_path}: {e}")
            
            # Fix directory timestamps in reverse order (deepest first)
            # This ensures that setting subfolder times doesn't mess up parent folder times
            for dest_dir, stat_info in reversed(directories_to_fix):
                self._set_forensic_timestamps(
                    dest_dir,
                    getattr(stat_info, 'st_atime', 0),
                    getattr(stat_info, 'st_mtime', 0),
                    getattr(stat_info, 'st_ctime', 0)
                )
                        
            return files_extracted
        except Exception as e:
            _log.error(f"recursive extraction of {image_dir_path} failed: {e}")
            return files_extracted
    
    def get_metadata(self, path: str) -> FileMetadata:
        """
        Get file metadata without reading contents.
        
        Args:
            path: File path within the image
            
        Returns:
            FileMetadata object
        """
        if not self.fs_info:
            raise RuntimeError("File system not opened. Call open_partition() first.")
        
        try:
            entry = self.fs_info.get(path)
            # parent path
            import posixpath
            parent_path = posixpath.dirname(path)
            return self._extract_metadata(entry, parent_path)
        except Exception as e:
            raise IOError(f"Failed to get metadata for {path}: {e}")
    
    def file_exists(self, path: str) -> bool:
        """
        Check if a file exists.
        
        Args:
            path: File path within the image
            
        Returns:
            True if file exists, False otherwise
        """
        if not self.fs_info:
            return False
        
        if self.is_pycdlib:
            try:
                iso_path = path if path.startswith('/') else '/' + path
                self.fs_info.get_record(iso_path=iso_path)
                return True
            except:
                return False
        
        try:
            return self.fs_info.exists(path)
        except:
            return False

    def find_path_case_insensitive(self, path: str) -> Optional[str]:
        """
        Finds a case-insensitive match for a path within the forensic image.
        Essential for Linux hosts where the filesystem is case-sensitive but 
        the image (Windows/NTFS) may be treated with case-insensitive logic.
        
        Args:
            path: Target path (e.g., /windows/system32/config/SYSTEM)
            
        Returns:
            The correctly-cased path if found, or None
        """
        if not self.fs_info:
            return None
            
        # Standardize to forward slashes
        path = path.replace('\\', '/')
        parts = [p for p in path.split('/') if p]
        
        current_path = "/"
        
        for part in parts:
            found_part = None
            try:
                # Get the current directory entry
                dir_entry = self.fs_info.get(current_path)
                if not dir_entry or not dir_entry.is_dir():
                    return None
                    
                # Search entries for a case-insensitive match
                target_lower = part.lower()
                for entry in dir_entry.scandir():
                    name = getattr(entry, 'name', '')
                    if name.lower() == target_lower:
                        found_part = name
                        break
                
                if not found_part:
                    return None
                
                # Update current path for next iteration
                if current_path == "/":
                    current_path = "/" + found_part
                else:
                    current_path = current_path + "/" + found_part
                    
            except Exception:
                return None
                
        return current_path
    
    def _extract_metadata(self, entry, parent_path: str) -> FileMetadata:
        """
        Extract metadata from a directory entry.
        
        Args:
            entry: a file_systems.Entry
            parent_path: Parent directory path
            
        Returns:
            FileMetadata object
        """
        name = getattr(entry, 'name', '')
        full_path = f"{parent_path}/{name}".replace('//', '/')
        
        try:
            stat_info = entry.stat()
            size = getattr(stat_info, 'st_size', 0)
            
            created_time = None
            modified_time = None
            accessed_time = None
            
            if hasattr(stat_info, 'st_ctime') and stat_info.st_ctime:
                created_time = datetime.fromtimestamp(stat_info.st_ctime)
            if hasattr(stat_info, 'st_mtime') and stat_info.st_mtime:
                modified_time = datetime.fromtimestamp(stat_info.st_mtime)
            if hasattr(stat_info, 'st_atime') and stat_info.st_atime:
                accessed_time = datetime.fromtimestamp(stat_info.st_atime)
                
        except Exception:
            size = 0
            created_time = None
            modified_time = None
            accessed_time = None
        
        is_directory = entry.is_dir()
        
        # We will set them to False as a fallback. 
        is_hidden = False
        is_system = False
        
        # if the filesystem has an attribute method or similar for Windows attributes:
        # For now, default to False
        
        return FileMetadata(
            file_path=full_path,
            size_bytes=size,
            created_time=created_time,
            modified_time=modified_time,
            accessed_time=accessed_time,
            is_directory=is_directory,
            is_hidden=is_hidden,
            is_system=is_system
        )
    
    def close(self):
        """Close the file system."""
        self.close_filesystem()
        self.img_info = None
