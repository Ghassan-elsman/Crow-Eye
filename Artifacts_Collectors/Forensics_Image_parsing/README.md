# Forensics Image Parsing Module

Welcome to the **Forensics Image Parsing** module. This core component of Crow-eye provides a robust, extensible, and modular architecture designed to parse, analyze, and extract artifacts from various forensic image formats. By abstracting the complexities of underlying file systems and image containers, this module ensures that artifact collection rules can run seamlessly across bit-for-bit raw copies, virtual machine disks, and expert witness formats.

---

## 🏗 Architecture Overview

The module follows a highly decoupled design centered around the **Strategy Design Pattern**. Containers, partition tables and file systems are read by the **libyal** libraries (LGPL-3.0: `pyewf`, `pyvhdi`, `pyvmdk`, `pyvsgpt`, `pyfsntfs`, `pyfsfat`, `pyfsext`) and by Crow-Eye's own code where a format is plain bytes (MBR, split raw, EWF section headers); `pycdlib` reads ISO. No AGPL code is used (the `dissect.target` family it replaced is AGPL-3.0).

The architecture separates format detection, container parsing, volume enumeration, and file system extraction into distinct components.

### Core Components

#### 1. Image Parser (`image_parser.py`)
Acts as the central coordinator. 
- Automatically detects the correct forensic image format through both **signature verification** and fallback **extension checking**.
- Manages the lifecycle of format-specific strategies, iterating through them in a priority order.
- Provides a unified interface to detect formats, retrieve the appropriate strategy, and enumerate partitions.
- Supports handling split or segmented forensic images (e.g., `.001`, `.E01`).

#### 2. File System Accessor (`file_system_accessor.py`)
A unified abstraction layer over the file system parsing logic (`partition_tables.py` & `file_systems.py`).
- Exposes standard, format-agnostic file operations: `open_partition`, `list_directory`, `read_file`, `read_file_streaming`, and `read_directory_recursive`.
- Intelligently handles complex filesystem features such as **NTFS Alternate Data Streams (ADS)**.
- Implements specialized compaction logic for sparse files (like the USN Journal `$J`), significantly optimizing extraction performance.
- Ensures absolute preservation of **forensic MAC times (Modified, Accessed, Created)** on extracted files.

#### 3. Image Extractor (`image_extractor.py`)
The functional bridge between the core artifact definitions and the parsed image.
- Uses `ImageParser` and `FileSystemAccessor` to navigate the parsed volume.
- Translates Windows environment variables (e.g., `%SystemRoot%`, `%UserProfile%`) to volume-relative `/` paths.
- Safely extracts targeted artifacts from the image to the local examiner's system structure, allowing live-system-like analysis over dead-disk images.

#### 4. Partition Detector (`partition_detector.py`)
Responsible for volume discovery.
- Reads the partition table (`partition_tables.py`): MBR in-house (primaries numbered by their
  slot, the extended partition's logical chain numbered on from its slot, the active flag; a
  looped EBR chain or an entry past the end of the disk is refused in a WARNING naming the
  image, and the good partitions are still listed). GPT: both copies CRC-checked in-house, the
  entries (type GUID, name, place) read from the copy that checks - the backup when the
  primary does not, said in a WARNING; neither, and no partition is listed - and numbered entry
  index + 1; `pyvsgpt` cross-checks the places. FAT 8.3 short names (LONGFI~1.TXT) are found,
  case-blind, as Windows finds them.
- Gracefully handles "Volume-Only" acquisitions (direct filesystem mounts at offset 0) when no partition table is present.

#### 5. Readers (`disk_streams.py`, `partition_tables.py`, `file_systems.py`)
- `disk_streams.py`: every container as one seekable stream naming its image - EWF through
  `pyewf` (a set with a missing or damaged segment opens on the segments before it, and every
  read past them fails naming the image), VHD/VHDX through `pyvhdi`, VMDK through `pyvmdk`,
  raw and split raw in-house. A read of bytes the image declares but cannot give (a truncated
  image, a missing piece or segment) raises naming the image; it is never returned short.
  libewf returns an E01 chunk whose checksum fails zero-filled, so Crow-Eye checks every E01
  (EWF version 1) chunk itself the first time a read touches it - the Adler-32 trailer of an
  uncompressed chunk, zlib's own check of a compressed one - and a chunk that fails raises an
  error naming the image, the chunk and its media offset; `image_integrity.check_image` checks
  every chunk of an image up to 2 GiB, and reports `image_corrupted`. Ex01 (EWF version 2)
  chunks are not checked in-house: libewf's own reading applies to them.
- A partition that cannot be read whole (past a truncated image's end, over a missing piece or
  segment) carries `PartitionInfo.incomplete` (the reason), and the collector's session issues
  say `image_incomplete` / `missing_segments`; corrupt chunks met while collecting give
  `image_corrupted`. A copy that fails part-way is removed, never left for a parser.
- `file_systems.py`: NTFS (`pyfsntfs`: named streams, also on folders; compressed and sparse
  files; hard links; symbolic link and junction targets), FAT (`pyfsfat`; times decoded from
  the directory entry itself, because libfsfat 20260826 reads FAT dates one month late) and
  ext (`pyfsext`), behind one surface: `get(path)`, `exists`, and an entry's `scandir`,
  `stat`/`lstat` (exact `st_*_ns` times; on NTFS `st_ctime` is the creation time), `readlink`
  and `open(stream_name)`.

#### 6. Data Models (`data_models.py`)
Defines structured dataclasses that standardize data representation across the module:
- `ImageInfo`: Comprehensive metadata about the loaded image.
- `PartitionInfo`: Specific details regarding partitions (number, offset, size, bootable flag, filesystem type).
- `FileMetadata`: Details about individual files including MAC timestamps and DOS attributes.
- `ExtractionOptions`: User-defined options handling things like hash calculation, retry attempts, and partition filtering.

#### 7. Strategy Pattern (`strategies/` subdirectory)
The module leverages the **Strategy Pattern** to cleanly separate the parsing logic for different container formats. Each strategy implements a standard interface (via `FileAccessStrategy`) determining if it can handle an image and exposing methods to load it.

---

## 💽 Supported Forensic Formats & Strategies

| Format | Strategy Class | Description / Details |
| :--- | :--- | :--- |
| **E01 / Ex01** | `E01AccessStrategy` | Expert Witness Format, through `pyewf`. A set with a missing or damaged segment opens on the segments before it; reads past them fail naming the image. Each E01 chunk's checksum is checked in-house as it is first read. |
| **RAW / DD** | `RawAccessStrategy` | Bit-for-bit raw copies (`.dd`, `.raw`, `.img`, `.001`). Contains automated multi-part discovery for split raw images (`.001`, `.002`, etc.). |
| **VHDX / VHD** | `VHDXAccessStrategy` | Hyper-V Virtual Hard Disks (fixed, dynamic, differencing), through `pyvhdi`. |
| **VMDK** | `VMDKAccessStrategy` | VMware Virtual Disks (descriptor + extents, monolithic sparse), through `pyvmdk`. |
| **ISO** | `ISOAccessStrategy` | Optical Disc Images (`.iso`). Validates the `CD001` signature at offset 32769 and utilizes `pycdlib` for parsing. |

---

## ⚙️ How the System Works

1. **Initialization & Detection**: The user (or the GUI `image_parsing_dialog.py`) submits an image file path to the `ImageParser`. The parser cascades the request down to its loaded strategies. The first strategy confirming support via `can_handle()` (checking magic bytes and extensions) is elected.
2. **Container Opening**: The elected strategy opens the image through `disk_streams.py` (the libyal reader for its format, or in-house for raw), resolving split segments; nothing is mounted.
3. **Partition Discovery**: `partition_detector.py` attempts to read an MBR/GPT table. If successful, it builds a list of `PartitionInfo` objects. If not, it probes for a raw volume filesystem.
4. **Filesystem Traversal**: The `FileSystemAccessor` acts as the bridge. By mapping offset addresses provided by the `PartitionInfo`, it mounts a specific volume.
5. **Artifact Extraction**: `image_extractor.py` queries the `FileSystemAccessor` for target paths, streams the binary data to the host machine safely avoiding memory exhaustion via chunked reading, and restores the forensic timestamps on the destination files.

---

## 🛠 Dependencies

- Python 3.8+
- `libewf-python==20260924` (`pyewf`), `libvhdi-python==20260901` (`pyvhdi`), `libvmdk-python==20260714` (`pyvmdk`): containers.
- `libvsgpt-python==20260911` (`pyvsgpt`): GPT partition tables.
- `libfsntfs-python==20260827` (`pyfsntfs`), `libfsfat-python==20260826` (`pyfsfat`), `libfsext-python==20260821` (`pyfsext`): file systems.
- All LGPL-3.0 (dynamically loaded bindings: ship their licence text, keep them replaceable). No AGPL package.
- `pycdlib`: Used exclusively by the `ISOAccessStrategy` for parsing optical media.
