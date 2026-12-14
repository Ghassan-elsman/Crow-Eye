"""
Partition Detection Utility

This module provides utilities for detecting and enumerating partitions
in forensic images: Crow-Eye's own MBR parser, pyvsgpt for GPT, and the libyal file system
readers (partition_tables, file_systems) - no AGPL code.
"""

import logging
from typing import List, Optional

logger = logging.getLogger("image_parsing.partition_detector")

try:
    if __package__ or "." in __name__:
        from .data_models import PartitionInfo
        from .partition_tables import read_partition_table
        from .file_systems import open_filesystem
        from .disk_streams import slice_of
    else:
        from data_models import PartitionInfo
        from partition_tables import read_partition_table
        from file_systems import open_filesystem
        from disk_streams import slice_of
except (ImportError, ValueError):
    from data_models import PartitionInfo
    from partition_tables import read_partition_table
    from file_systems import open_filesystem
    from disk_streams import slice_of

try:
    if __package__ or "." in __name__:
        from .image_preflight import classify_boot_sector
    else:
        from image_preflight import classify_boot_sector
except (ImportError, ValueError):
    from image_preflight import classify_boot_sector

_WINDOWS_MARKERS = ("Windows/System32/config", "WINDOWS/system32/config")


def incomplete_reason(file_handle, offset, size):
    """(reason, issue code) when the partition at [offset, offset+size) cannot be read whole
    from this image, else (None, None): it runs past the end of the image (truncated), or it
    lies over bytes the image declares but does not hold (disk_streams ``unreadable``)."""
    name = getattr(file_handle, "name", None) or "the image"
    try:
        total = getattr(file_handle, "size", None)
        if not isinstance(total, int):
            file_handle.seek(0, 2)
            total = file_handle.tell()
    except Exception:
        total = None
    end = offset + size
    for start, stop, code, why in getattr(file_handle, "unreadable", None) or []:
        if start < end and (stop > offset or stop == start >= offset):
            return ("%s: bytes %d-%d of this partition cannot be read: %s"
                    % (name, max(start, offset) - offset, min(stop, end) - offset - 1, why), code)
    if total is not None and end > total:
        return ("%s: the image ends at byte %d, %d bytes into this partition of %d bytes: the "
                "image is truncated; the last %d bytes of the partition are not in it"
                % (name, total, max(0, total - offset), size, end - max(total, offset)),
                "image_incomplete")
    return None, None


def _boot_kind(handle) -> str:
    """The volume type the partition's first sector declares."""
    try:
        handle.seek(0)
        data = handle.read(512)
        handle.seek(0)
        return classify_boot_sector(data)
    except Exception as exc:
        logger.debug("boot sector read failed: %s", exc)
        return "unknown"


def _has_windows(fs) -> Optional[bool]:
    """True when the file system holds Windows' registry folder."""
    if fs is None:
        return None
    for marker in _WINDOWS_MARKERS:
        try:
            if fs.exists(marker):
                return True
        except Exception:
            try:
                fs.get(marker)
                return True
            except Exception:
                continue
    return False


def detect_partitions(file_handle) -> List[PartitionInfo]:
    """
    Detect partitions in a forensic image container.

    The partition table is read by partition_tables (MBR in-house, GPT through pyvsgpt); a
    damaged table is refused entry by entry in a WARNING naming the image, and the good
    partitions are still listed.

    Args:
        file_handle: the disk stream an access strategy opened (disk_streams)

    Returns:
        List of PartitionInfo objects describing each partition.
    """
    partitions = []

    try:
        cached = getattr(file_handle, "_crow_partition_table", None)
        scheme, entries = cached if cached is not None else read_partition_table(file_handle)
        try:
            file_handle._crow_partition_table = (scheme, entries)
        except Exception:
            pass
        if scheme:
            logger.info("%s partition table: %d partition(s)", scheme, len(entries))
        for entry in entries:
            logger.info("Found partition %s at offset %s", entry.number, entry.offset)
            label = "partition %d" % entry.number
            volume = slice_of(file_handle, entry.offset, entry.size, label)
            boot = _boot_kind(volume)
            fs_type, fs = _detect_fs(volume, label)
            # The GPT entry's own name; an MBR entry has none, so its type says what it is.
            description = entry.name or entry.type_name
            reason, code = incomplete_reason(file_handle, entry.offset, entry.size)
            if reason:
                logger.warning("Partition %d is incomplete: %s", entry.number, reason)
            partitions.append(PartitionInfo(
                partition_number=entry.number,
                start_offset=entry.offset,
                size_bytes=entry.size,
                file_system_type=fs_type,
                description=description,
                is_bootable=bool(entry.active),
                boot_kind=boot,
                has_windows=_has_windows(fs),
                incomplete=reason,
                incomplete_code=code,
            ))
            if fs is not None:
                fs.close()

        if partitions:
            logger.info("Returning %d partitions from the partition table", len(partitions))
            return partitions
        if scheme:
            logger.info("The %s partition table lists no partition", scheme)

    except Exception as e:
        logger.warning("The partition table of %s could not be read: %s",
                       getattr(file_handle, "name", "the image"), e)

    # Handle single partition / raw filesystem case. A volume image (no
    # partition table, the file system starts at offset 0) is genuine; an image
    # whose table simply could not be read is not - only a file system opening
    # here makes the fallback "verified".
    logger.info("Attempting single partition fallback")
    try:
        file_handle.seek(0, 2)
        img_size = file_handle.tell()
        file_handle.seek(0)

        boot = _boot_kind(file_handle)
        fs_type, fs = _detect_fs(slice_of(file_handle, 0, img_size, "the volume"), "the volume")
        reason, code = incomplete_reason(file_handle, 0, img_size)
        if reason:
            logger.warning("The image offered as one partition is incomplete: %s", reason)

        part_info = PartitionInfo(
            partition_number=0,
            start_offset=0,
            size_bytes=img_size,
            file_system_type=fs_type,
            description="C Partition (Fallback)",
            is_bootable=False,
            boot_kind=boot,
            has_windows=_has_windows(fs),
            verified=fs is not None,
            incomplete=reason,
            incomplete_code=code,
        )
        partitions.append(part_info)
    except Exception as e:
        logger.warning("Could not detect a file system, offering the raw image as one partition: %s", e)
        # Final desperate fallback for "0 partition" issue
        try:
            file_handle.seek(0, 2)
            total_size = file_handle.tell()
        except:
            total_size = 0

        partitions.append(PartitionInfo(
            partition_number=0,
            start_offset=0,
            size_bytes=total_size,
            file_system_type="UNKNOWN",
            description="C Partition (Forced Fallback)",
            is_bootable=False,
            verified=False,
        ))

    return partitions

def _detect_fs(volume_handle, label=None):
    """(file system type, the opened file system or None)."""
    try:
        fs = open_filesystem(volume_handle, label)
        if fs:
            return getattr(fs, '__type__', 'Unknown').upper(), fs
    except Exception as exc:
        logger.debug("No file system opened: %s", exc)
    return "Unknown", None


def _detect_fs_type(volume_handle) -> str:
    """
    Detect file system type for a volume.

    Args:
        volume_handle: A file-like object (a partition's stream)

    Returns:
        String describing the file system type.
    """
    return _detect_fs(volume_handle)[0]

def get_partition_by_number(partitions: List[PartitionInfo], partition_number: int) -> PartitionInfo:
    for partition in partitions:
        if partition.partition_number == partition_number:
            return partition
    raise ValueError(f"Partition {partition_number} not found")

def filter_partitions_by_fs_type(partitions: List[PartitionInfo], fs_type: str) -> List[PartitionInfo]:
    return [p for p in partitions if p.file_system_type.upper() == fs_type.upper()]

def get_bootable_partitions(partitions: List[PartitionInfo]) -> List[PartitionInfo]:
    return [p for p in partitions if p.is_bootable]
