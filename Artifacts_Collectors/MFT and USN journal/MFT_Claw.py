#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
MFT Claw - Enhanced NTFS MFT Parser for Crow Eye Forensic Tool

An advanced, well-architected MFT parser with modular design, comprehensive
forensic analysis capabilities, and robust error handling. Designed for
professional forensic investigations with focus on anomaly detection,
timeline analysis, and evidence correlation.

Author: Ghassan Elsman (Crow Eye Development )
License: Open Source
Version: 2.0.0

Features:
- Object-oriented architecture with clear separation of concerns
- Comprehensive MFT attribute parsing (SI, FN, DATA, OBJECT_ID, etc.)
- Advanced forensic analysis (timestomping, ADS detection, file signature analysis)
- Robust error handling and logging
- Configurable output formats (SQLite, JSON)
- Resume/pause functionality for large datasets
- Multi-volume support with correlation capabilities

WARNING: This tool performs raw disk access. Test on forensic images or VMs first.
"""

import os
import sys
import json
import time
import signal
import struct
import ctypes
import sqlite3
import logging
import datetime
import binascii
import itertools
from abc import ABC, abstractmethod
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional, Dict, List, Tuple, Any, Set, Generator, Union
from collections import Counter, defaultdict
from enum import Enum, IntEnum

# Colorama for colored terminal output
try:
    import colorama
    from colorama import Fore, Back, Style
    colorama.init()
    
    # Color definitions for consistent output
    COLOR_SUCCESS = Fore.GREEN
    COLOR_WARNING = Fore.YELLOW
    COLOR_ERROR = Fore.RED
    COLOR_INFO = Fore.CYAN
    COLOR_HEADER = Fore.MAGENTA + Style.BRIGHT
    COLOR_PROGRESS = Fore.BLUE
    COLOR_RESET = Style.RESET_ALL
    
except ImportError:
    # Fallback if colorama is not available
    COLOR_SUCCESS = COLOR_WARNING = COLOR_ERROR = COLOR_INFO = COLOR_HEADER = COLOR_PROGRESS = COLOR_RESET = ""

# Import win32 modules with enhanced error handling
try:
    import win32api
    import win32con
    import win32file
    import win32security
    import winioctlcon
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False

# Import time utilities for forensic timestamp formatting
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
from utils.time_utils import (format_forensic_timestamp, get_current_forensic_timestamp,
                              filetime_to_datetime)



# Configure module-level logger
logger = logging.getLogger(__name__)

# Update-sequence fixups and the $MFT's own data runs live in utils/ntfs_runs,
# shared with the raw-disk $MFT copier so a live parse and an offline import of
# the copy read the same bytes. apply_fixups stays importable from here.
from utils.ntfs_runs import (apply_fixups, mft_layout, read_stream, RunMap, nonresident_header,
                             fixup_stride)


class MFTClawError(Exception):
    """Base exception for MFT Claw errors"""
    pass

class MFTParsingError(MFTClawError):
    """Exception raised during MFT parsing operations"""
    pass

class DatabaseError(MFTClawError):
    """Exception raised during database operations"""
    pass

class VolumeAccessError(MFTClawError):
    """Exception raised during volume access operations"""
    pass

# NTFS Constants
class NTFSConstants:
    """NTFS-related constants and signatures"""
    SIGNATURE = b'NTFS    '
    MFT_RECORD_SIGNATURE = b'FILE'
    BYTES_PER_FILETIME = 8
    
    # MFT Attribute Types
    ATTR_STANDARD_INFORMATION = 0x10
    ATTR_ATTRIBUTE_LIST = 0x20
    ATTR_FILE_NAME = 0x30
    ATTR_OBJECT_ID = 0x40
    ATTR_SECURITY_DESCRIPTOR = 0x50
    ATTR_VOLUME_NAME = 0x60
    ATTR_VOLUME_INFORMATION = 0x70
    ATTR_DATA = 0x80
    ATTR_INDEX_ROOT = 0x90
    ATTR_INDEX_ALLOCATION = 0xA0
    ATTR_BITMAP = 0xB0
    ATTR_REPARSE_POINT = 0xC0
    ATTR_EA_INFORMATION = 0xD0
    ATTR_EA = 0xE0
    ATTR_PROPERTY_SET = 0xF0
    ATTR_LOGGED_UTILITY_STREAM = 0x100
    
    # MFT Record Flags
    RECORD_IN_USE = 0x0001
    RECORD_IS_DIRECTORY = 0x0002
    
    # Reparse Point Tags
    REPARSE_TAG_MOUNT_POINT = 0xA0000003
    REPARSE_TAG_SYMLINK = 0xA000000C
    REPARSE_TAG_DEDUP = 0x80000013
    REPARSE_TAG_APPEXECLINK = 0x8000001B

class OutputFormat(Enum):
    """Supported output formats"""
    SQLITE = "sqlite"
    JSON = "json"
    BOTH = "both"

class LogLevel(Enum):
    """Logging levels"""
    DEBUG = logging.DEBUG
    INFO = logging.INFO
    WARNING = logging.WARNING
    ERROR = logging.ERROR
    CRITICAL = logging.CRITICAL

@dataclass
class MFTClawConfig:
    """Configuration class for MFT Claw parser"""
    
    # Output settings
    output_format: OutputFormat = OutputFormat.SQLITE
    output_directory: str = "."
    database_name: str = "mft_claw_analysis.db"
    
    # Parsing settings
    batch_size: int = 1000
    
    # Performance settings
    max_resident_file_size: int = 1024 * 1024  # 1MB
    database_cache_size: int = 64 * 1024  # 64MB
    enable_wal_mode: bool = True
    
    # Logging settings
    log_level: LogLevel = LogLevel.INFO
    log_file: str = "mft_claw.log"
    enable_console_logging: bool = True
    
    # Resume functionality disabled for automatic mode
    
    def __post_init__(self):
        """Validate configuration after initialization"""
        if self.batch_size <= 0:
            raise ValueError("Batch size must be positive")
        if self.max_resident_file_size < 0:
            raise ValueError("Max resident file size cannot be negative")
        
        # Ensure output directory exists
        Path(self.output_directory).mkdir(parents=True, exist_ok=True)

@dataclass
class MFTAttribute:
    """Represents a parsed MFT attribute"""
    attr_type: int
    attr_name: str
    resident: bool
    data: Dict[str, Any] = field(default_factory=dict)
    raw_data: Optional[bytes] = None
    
    def __str__(self) -> str:
        return f"MFTAttribute(type=0x{self.attr_type:02X}, name={self.attr_name}, resident={self.resident})"

@dataclass
class MFTRecord:
    """Represents a complete MFT record with all attributes"""
    record_number: int
    volume_letter: str
    in_use: bool = False
    is_directory: bool = False
    flags: int = 0
    sequence_number: int = 0
    
    # Core attributes
    standard_info: Optional[MFTAttribute] = None
    file_names: List[MFTAttribute] = field(default_factory=list)
    data_attributes: List[MFTAttribute] = field(default_factory=list)

    # Extended attributes
    object_id: Optional[MFTAttribute] = None
    security_descriptor: Optional[MFTAttribute] = None
    reparse_point: Optional[MFTAttribute] = None
    attribute_list: Optional[MFTAttribute] = None
    volume_name: Optional[MFTAttribute] = None
    volume_info: Optional[MFTAttribute] = None
    ea_info: Optional[MFTAttribute] = None
    ea: Optional[MFTAttribute] = None
    index_roots: List[MFTAttribute] = field(default_factory=list)
    logged_utility_streams: List[MFTAttribute] = field(default_factory=list)

    # Extension record tracking for fragmented entries
    extension_records: List[int] = field(default_factory=list)
    has_extension_records: bool = False
    base_record_ref: int = 0  # Non-zero => this record is an extension of base_record_ref

    # Header-derived metadata not currently surfaced through individual attributes
    hard_link_count: int = 0
    lsn: int = 0
    # The update-sequence check (fixups) passed: False on a torn write or a
    # record edited without its update sequence.
    fixup_ok: bool = True

    # Computed fields
    primary_filename: str = ""
    file_extension: str = ""
    file_size: int = 0
    file_attributes: int = 0

    # ADS (Alternate Data Streams) information
    has_ads: bool = False
    ads_count: int = 0
    

    
    def get_primary_filename(self) -> str:
        """Get the primary filename (non-DOS name if available)"""
        if not self.file_names:
            return ""
        
        # Prefer non-DOS names
        for fn_attr in self.file_names:
            if fn_attr.data.get('namespace', 0) != 2:  # Not DOS namespace
                return fn_attr.data.get('file_name', '')
        
        # Fall back to first available name
        return self.file_names[0].data.get('file_name', '')
    
    def get_creation_time(self) -> Optional[datetime.datetime]:
        """Get creation time from standard information"""
        if self.standard_info and 'created' in self.standard_info.data:
            return self.standard_info.data['created']
        return None
    
    def get_modification_time(self) -> Optional[datetime.datetime]:
        """Get modification time from standard information"""
        if self.standard_info and 'modified' in self.standard_info.data:
            return self.standard_info.data['modified']
        return None
        
    def get_accessed_time(self) -> Optional[datetime.datetime]:
        """Get access time from standard information"""
        if self.standard_info and 'accessed' in self.standard_info.data:
            return self.standard_info.data['accessed']
        return None
    
    def get_mft_modified_time(self) -> Optional[datetime.datetime]:
        """Get MFT modified time from standard information"""
        if self.standard_info and 'mft_modified' in self.standard_info.data:
            return self.standard_info.data['mft_modified']
        return None
    


class MFTAttributeParser(ABC):
    """Abstract base class for MFT attribute parsers"""
    
    @abstractmethod
    def can_parse(self, attr_type: int) -> bool:
        """Check if this parser can handle the given attribute type"""
        pass
    
    @abstractmethod
    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        """Parse the attribute data and return an MFTAttribute object"""
        pass

class StandardInformationParser(MFTAttributeParser):
    """Parser for $STANDARD_INFORMATION attributes"""
    
    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_STANDARD_INFORMATION
    
    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        if len(attr_data) < 48:
            raise MFTParsingError(f"Standard Information attribute too short: {len(attr_data)} bytes")
        
        try:
            # FILETIME order per libfsntfs / flatcap NTFS docs:
            # 0x00 Created, 0x08 Modified, 0x10 MFT Entry Modified, 0x18 Accessed.
            created = self._parse_filetime(attr_data[0:8])
            modified = self._parse_filetime(attr_data[8:16])
            mft_modified = self._parse_filetime(attr_data[16:24])
            accessed = self._parse_filetime(attr_data[24:32])

            # Parse flags and attributes
            flags = struct.unpack('<I', attr_data[32:36])[0]
            max_versions = struct.unpack('<I', attr_data[36:40])[0]
            version_number = struct.unpack('<I', attr_data[40:44])[0]
            class_id = struct.unpack('<I', attr_data[44:48])[0]
            
            data = {
                'created': created,
                'modified': modified,
                'accessed': accessed,
                'mft_modified': mft_modified,
                # The raw FILETIME ticks: the TIMESTAMP columns keep whole
                # seconds, and a timestomp is judged in 100 ns ticks.
                'created_filetime': struct.unpack_from('<Q', attr_data, 0)[0],
                'modified_filetime': struct.unpack_from('<Q', attr_data, 8)[0],
                'mft_modified_filetime': struct.unpack_from('<Q', attr_data, 16)[0],
                'accessed_filetime': struct.unpack_from('<Q', attr_data, 24)[0],
                'flags': flags,
                'max_versions': max_versions,
                'version_number': version_number,
                'class_id': class_id
            }
            
            # Parse extended fields if available (Windows 2000+)
            if len(attr_data) >= 72:
                owner_id = struct.unpack('<I', attr_data[48:52])[0]
                security_id = struct.unpack('<I', attr_data[52:56])[0]
                quota_charged = struct.unpack('<Q', attr_data[56:64])[0]
                usn = struct.unpack('<Q', attr_data[64:72])[0]
                
                data.update({
                    'owner_id': owner_id,
                    'security_id': security_id,
                    'quota_charged': quota_charged,
                    'usn': usn
                })
            
            return MFTAttribute(
                attr_type=attr_type,
                attr_name="$STANDARD_INFORMATION",
                resident=resident,
                data=data,
                raw_data=attr_data
            )
            
        except struct.error as e:
            raise MFTParsingError(f"Error parsing Standard Information: {e}")
    
    def _parse_filetime(self, filetime_bytes: bytes) -> Optional[datetime.datetime]:
        """Convert Windows FILETIME to datetime object"""
        if len(filetime_bytes) != 8:
            return None
        
        try:
            ft = struct.unpack('<Q', filetime_bytes)[0]
            if ft == 0:
                return None
            
            return filetime_to_datetime(ft)
        except (ValueError, OverflowError, OSError):
            return None

class FileNameParser(MFTAttributeParser):
    """Parser for $FILE_NAME attributes"""
    
    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_FILE_NAME
    
    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        if len(attr_data) < 66:
            raise MFTParsingError(f"File Name attribute too short: {len(attr_data)} bytes")
        
        try:
            # Parse parent directory reference
            parent_ref = struct.unpack('<Q', attr_data[0:8])[0]
            parent_record = parent_ref & 0xFFFFFFFFFFFF  # Lower 48 bits for record number
            parent_seq = (parent_ref >> 48) & 0xFFFF     # Upper 16 bits for sequence number
            
            # Ensure parent_seq is properly handled (fix for empty parent_sequence column)
            if parent_seq == 0 and parent_record > 0:
                # If sequence is 0 but record exists, use a default sequence of 1
                parent_seq = 1
                

            
            # FILETIME order per libfsntfs / flatcap NTFS docs (parent ref is at 0x00..0x07):
            # 0x08 Created, 0x10 Modified, 0x18 MFT Entry Modified, 0x20 Accessed.
            created = self._parse_filetime(attr_data[8:16])
            modified = self._parse_filetime(attr_data[16:24])
            mft_modified = self._parse_filetime(attr_data[24:32])
            accessed = self._parse_filetime(attr_data[32:40])

            # Parse file information
            allocated_size = struct.unpack('<Q', attr_data[40:48])[0]
            real_size = struct.unpack('<Q', attr_data[48:56])[0]
            flags = struct.unpack('<I', attr_data[56:60])[0]
            reparse_value = struct.unpack('<I', attr_data[60:64])[0]
            
            # Parse filename
            filename_length = struct.unpack('<B', attr_data[64:65])[0]
            namespace = struct.unpack('<B', attr_data[65:66])[0]
            
            if len(attr_data) < 66 + (filename_length * 2):
                raise MFTParsingError("File Name attribute truncated")
            
            filename_bytes = attr_data[66:66 + (filename_length * 2)]
            filename = filename_bytes.decode('utf-16le', errors='replace')
            
            data = {
                'parent_record': parent_record,
                'parent_sequence': parent_seq,
                'parent_ref': f"{parent_record}:{parent_seq}",
                'created': created,
                'modified': modified,
                'accessed': accessed,
                'mft_modified': mft_modified,
                'created_filetime': struct.unpack_from('<Q', attr_data, 8)[0],
                'modified_filetime': struct.unpack_from('<Q', attr_data, 16)[0],
                'mft_modified_filetime': struct.unpack_from('<Q', attr_data, 24)[0],
                'accessed_filetime': struct.unpack_from('<Q', attr_data, 32)[0],
                'allocated_size': allocated_size,
                'real_size': real_size,
                'flags': flags,
                'reparse_value': reparse_value,
                'filename_length': filename_length,
                'namespace': namespace,
                'file_name': filename
            }
            
            return MFTAttribute(
                attr_type=attr_type,
                attr_name="$FILE_NAME",
                resident=resident,
                data=data,
                raw_data=attr_data
            )
            
        except (struct.error, UnicodeDecodeError) as e:
            raise MFTParsingError(f"Error parsing File Name: {e}")
    
    def _parse_filetime(self, filetime_bytes: bytes) -> Optional[datetime.datetime]:
        """Convert Windows FILETIME to datetime object"""
        if len(filetime_bytes) != 8:
            return None
        
        try:
            ft = struct.unpack('<Q', filetime_bytes)[0]
            if ft == 0:
                return None
            
            return filetime_to_datetime(ft)
        except (ValueError, OverflowError, OSError):
            return None

class DataAttributeParser(MFTAttributeParser):
    """Parser for $DATA attributes"""
    
    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_DATA
    
    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {
            'resident': resident,
            'size': len(attr_data) if resident else 0,
            'content': attr_data if resident else None
        }
        
        # attr_data starts 0x10 into the attribute, so the non-resident header
        # fields sit 0x10 earlier than their documented offsets: first/last
        # VCN 0x00/0x08, allocated size 0x18, data (real) size 0x20. The size
        # is only meaningful on the segment that starts at VCN 0 - a stream
        # split across extension records repeats the header with zeros. It
        # used to be 0 for every non-resident stream (Amcache.hve, 9 MB, read
        # as an empty file), which was 122,682 of 152,131 files on one drive.
        if not resident and len(attr_data) >= 16:
            try:
                starting_vcn = struct.unpack('<Q', attr_data[0:8])[0]
                ending_vcn = struct.unpack('<Q', attr_data[8:16])[0]
                data.update({
                    'starting_vcn': starting_vcn,
                    'ending_vcn': ending_vcn
                })
                if starting_vcn == 0 and len(attr_data) >= 40:
                    data['allocated_size'] = struct.unpack('<Q', attr_data[24:32])[0]
                    data['size'] = struct.unpack('<Q', attr_data[32:40])[0]
            except struct.error:
                pass
        
        return MFTAttribute(
            attr_type=attr_type,
            attr_name="$DATA",
            resident=resident,
            data=data,
            raw_data=attr_data if resident else None
        )

class AttributeListParser(MFTAttributeParser):
    """Parser for $ATTRIBUTE_LIST attributes"""
    
    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_ATTRIBUTE_LIST
    
    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        """Parse attribute list to find extension records"""
        data = {
            'resident': resident,
            'size': len(attr_data),
            'extension_records': []
        }
        
        try:
            # Parse attribute list entries
            offset = 0
            while offset + 26 <= len(attr_data):  # Minimum attribute list entry size
                # Read attribute list entry header
                entry_length = struct.unpack('<I', attr_data[offset:offset+4])[0]
                if entry_length == 0 or offset + entry_length > len(attr_data):
                    break
                
                entry_attr_type = struct.unpack('<I', attr_data[offset+4:offset+8])[0]
                name_length = struct.unpack('<B', attr_data[offset+8:offset+9])[0]
                name_offset = struct.unpack('<B', attr_data[offset+9:offset+10])[0]
                starting_vcn = struct.unpack('<Q', attr_data[offset+10:offset+18])[0]
                base_record_ref = struct.unpack('<Q', attr_data[offset+18:offset+26])[0]
                
                # Extract MFT record number from base record reference
                extension_record_num = base_record_ref & 0xFFFFFFFFFFFF  # Lower 48 bits
                
                # Parse attribute name if present
                attr_name = ""
                if name_length > 0 and name_offset > 0:
                    name_start = offset + name_offset
                    name_end = name_start + (name_length * 2)  # Unicode name
                    if name_end <= len(attr_data):
                        try:
                            attr_name = attr_data[name_start:name_end].decode('utf-16le', errors='ignore')
                        except:
                            attr_name = ""
                
                # Store extension record information
                extension_info = {
                    'attr_type': entry_attr_type,
                    'attr_name': attr_name,
                    'starting_vcn': starting_vcn,
                    'extension_record': extension_record_num
                }
                data['extension_records'].append(extension_info)
                
                logger.debug(f"Found extension record {extension_record_num} for attribute type 0x{entry_attr_type:02X}")
                
                offset += entry_length
                
        except Exception as e:
            logger.debug(f"Error parsing attribute list: {e}")
        
        return MFTAttribute(
            attr_type=attr_type,
            attr_name="$ATTRIBUTE_LIST",
            resident=resident,
            data=data,
            raw_data=attr_data
        )

class ObjectIdParser(MFTAttributeParser):
    """Parser for $OBJECT_ID (0x40). Extracts the file's 128-bit Object ID
    and the optional Birth Volume / Birth Object / Birth Domain IDs (16 B each)."""

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_OBJECT_ID

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        try:
            if len(attr_data) >= 16:
                data['object_id'] = self._format_guid(attr_data[0:16])
            if len(attr_data) >= 32:
                data['birth_volume_id'] = self._format_guid(attr_data[16:32])
            if len(attr_data) >= 48:
                data['birth_object_id'] = self._format_guid(attr_data[32:48])
            if len(attr_data) >= 64:
                data['birth_domain_id'] = self._format_guid(attr_data[48:64])
        except Exception as e:
            logger.debug(f"Error parsing $OBJECT_ID: {e}")
        return MFTAttribute(attr_type=attr_type, attr_name="$OBJECT_ID",
                            resident=resident, data=data, raw_data=attr_data)

    @staticmethod
    def _format_guid(b: bytes) -> Optional[str]:
        if not b or len(b) != 16:
            return None
        try:
            d1 = struct.unpack('<I', b[0:4])[0]
            d2 = struct.unpack('<H', b[4:6])[0]
            d3 = struct.unpack('<H', b[6:8])[0]
            return ("{{{:08X}-{:04X}-{:04X}-{:02X}{:02X}-"
                    "{:02X}{:02X}{:02X}{:02X}{:02X}{:02X}}}").format(
                d1, d2, d3, b[8], b[9], b[10], b[11], b[12], b[13], b[14], b[15])
        except Exception:
            return None


class ReparsePointParser(MFTAttributeParser):
    """Parser for $REPARSE_POINT (0xC0). Decodes the reparse tag and, for the
    common Microsoft tags (symlink / mount point / AppExecLink), the embedded
    substitute and print names."""

    REPARSE_TAG_NAMES = {
        NTFSConstants.REPARSE_TAG_MOUNT_POINT: "MountPoint",
        NTFSConstants.REPARSE_TAG_SYMLINK: "Symlink",
        NTFSConstants.REPARSE_TAG_DEDUP: "Dedup",
        NTFSConstants.REPARSE_TAG_APPEXECLINK: "AppExecLink",
        0xA0000017: "WIM",
        0x80000017: "WOF",
        0x80000018: "OneDrive",
        0xA0000019: "WSL",
        0x80000023: "AF_UNIX",
    }

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_REPARSE_POINT

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        if len(attr_data) < 8:
            return MFTAttribute(attr_type=attr_type, attr_name="$REPARSE_POINT",
                                resident=resident, data=data, raw_data=attr_data)
        try:
            tag = struct.unpack('<I', attr_data[0:4])[0]
            data_len = struct.unpack('<H', attr_data[4:6])[0]
            data['tag'] = tag
            data['tag_hex'] = f"0x{tag:08X}"
            data['tag_name'] = self.REPARSE_TAG_NAMES.get(tag, "Unknown")
            data['reparse_data_length'] = data_len

            if tag == NTFSConstants.REPARSE_TAG_SYMLINK and len(attr_data) >= 20:
                sub_off = struct.unpack('<H', attr_data[8:10])[0]
                sub_len = struct.unpack('<H', attr_data[10:12])[0]
                pri_off = struct.unpack('<H', attr_data[12:14])[0]
                pri_len = struct.unpack('<H', attr_data[14:16])[0]
                flags = struct.unpack('<I', attr_data[16:20])[0]
                pb = attr_data[20:]
                data['flags'] = flags
                data['substitute_name'] = self._slice_utf16(pb, sub_off, sub_len)
                data['print_name'] = self._slice_utf16(pb, pri_off, pri_len)
            elif tag == NTFSConstants.REPARSE_TAG_MOUNT_POINT and len(attr_data) >= 16:
                sub_off = struct.unpack('<H', attr_data[8:10])[0]
                sub_len = struct.unpack('<H', attr_data[10:12])[0]
                pri_off = struct.unpack('<H', attr_data[12:14])[0]
                pri_len = struct.unpack('<H', attr_data[14:16])[0]
                pb = attr_data[16:]
                data['substitute_name'] = self._slice_utf16(pb, sub_off, sub_len)
                data['print_name'] = self._slice_utf16(pb, pri_off, pri_len)
            elif tag == NTFSConstants.REPARSE_TAG_APPEXECLINK and len(attr_data) > 8:
                # 4-byte version, then null-separated UTF-16LE strings
                body = attr_data[8:]
                try:
                    text = body.decode('utf-16le', errors='replace')
                    parts = [p for p in text.split('\x00') if p]
                    if parts:
                        data['package'] = parts[0] if len(parts) > 0 else None
                        data['entry'] = parts[1] if len(parts) > 1 else None
                        data['target'] = parts[2] if len(parts) > 2 else None
                        data['app_user_model_id'] = parts[3] if len(parts) > 3 else None
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"Error parsing $REPARSE_POINT: {e}")

        return MFTAttribute(attr_type=attr_type, attr_name="$REPARSE_POINT",
                            resident=resident, data=data, raw_data=attr_data)

    @staticmethod
    def _slice_utf16(buf: bytes, offset: int, length: int) -> Optional[str]:
        if offset < 0 or length <= 0 or offset + length > len(buf):
            return None
        try:
            return buf[offset:offset + length].decode('utf-16le', errors='replace')
        except Exception:
            return None


class VolumeNameParser(MFTAttributeParser):
    """Parser for $VOLUME_NAME (0x60). Only meaningful on MFT record 3 ($Volume)."""

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_VOLUME_NAME

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        try:
            data['volume_label'] = attr_data.decode('utf-16le', errors='replace').rstrip('\x00')
        except Exception as e:
            logger.debug(f"Error parsing $VOLUME_NAME: {e}")
        return MFTAttribute(attr_type=attr_type, attr_name="$VOLUME_NAME",
                            resident=resident, data=data, raw_data=attr_data)


class VolumeInformationParser(MFTAttributeParser):
    """Parser for $VOLUME_INFORMATION (0x70). Holds NTFS major/minor version
    and volume flags (bit 0 = DIRTY)."""

    VOLUME_FLAG_DIRTY = 0x0001
    VOLUME_FLAG_RESIZE_LOG = 0x0002
    VOLUME_FLAG_UPGRADE_ON_MOUNT = 0x0004
    VOLUME_FLAG_MOUNTED_ON_NT4 = 0x0008
    VOLUME_FLAG_DELETE_USN = 0x0010
    VOLUME_FLAG_REPAIR_OBJECT_IDS = 0x0020
    VOLUME_FLAG_MODIFIED_BY_CHKDSK = 0x8000

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_VOLUME_INFORMATION

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        try:
            if len(attr_data) >= 12:
                major = attr_data[8]
                minor = attr_data[9]
                flags = struct.unpack('<H', attr_data[10:12])[0]
                data['ntfs_version'] = f"{major}.{minor}"
                data['volume_flags'] = flags
                data['volume_flags_hex'] = f"0x{flags:04X}"
                data['is_dirty'] = bool(flags & self.VOLUME_FLAG_DIRTY)
                data['modified_by_chkdsk'] = bool(flags & self.VOLUME_FLAG_MODIFIED_BY_CHKDSK)
        except Exception as e:
            logger.debug(f"Error parsing $VOLUME_INFORMATION: {e}")
        return MFTAttribute(attr_type=attr_type, attr_name="$VOLUME_INFORMATION",
                            resident=resident, data=data, raw_data=attr_data)


class EaInformationParser(MFTAttributeParser):
    """Parser for $EA_INFORMATION (0xD0). Summary header for OS/2-style EAs."""

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_EA_INFORMATION

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        try:
            if len(attr_data) >= 8:
                data['packed_ea_size'] = struct.unpack('<H', attr_data[0:2])[0]
                data['ea_count'] = struct.unpack('<H', attr_data[2:4])[0]
                data['unpacked_ea_size'] = struct.unpack('<I', attr_data[4:8])[0]
        except Exception as e:
            logger.debug(f"Error parsing $EA_INFORMATION: {e}")
        return MFTAttribute(attr_type=attr_type, attr_name="$EA_INFORMATION",
                            resident=resident, data=data, raw_data=attr_data)


class EaParser(MFTAttributeParser):
    """Parser for $EA (0xE0). Walks the chain of EA entries and collects names."""

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_EA

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data), 'entries': []}
        try:
            offset = 0
            # Each EA entry: 4 B next_entry_offset, 1 B flags, 1 B name_len,
            # 2 B value_len, then name (ASCII) + value (raw).
            while offset + 8 <= len(attr_data):
                next_off = struct.unpack('<I', attr_data[offset:offset + 4])[0]
                flags = struct.unpack('<B', attr_data[offset + 4:offset + 5])[0]
                name_len = struct.unpack('<B', attr_data[offset + 5:offset + 6])[0]
                value_len = struct.unpack('<H', attr_data[offset + 6:offset + 8])[0]
                name_start = offset + 8
                name = ''
                if name_start + name_len <= len(attr_data):
                    try:
                        name = attr_data[name_start:name_start + name_len].decode(
                            'ascii', errors='replace')
                    except Exception:
                        name = ''
                if name:
                    data['entries'].append({
                        'name': name, 'flags': flags, 'value_len': value_len
                    })
                if next_off <= 0 or offset + next_off > len(attr_data):
                    break
                offset += next_off
        except Exception as e:
            logger.debug(f"Error parsing $EA: {e}")
        return MFTAttribute(attr_type=attr_type, attr_name="$EA",
                            resident=resident, data=data, raw_data=attr_data)


class IndexRootParser(MFTAttributeParser):
    """Parser for $INDEX_ROOT (0x90). Captures the indexed attribute type and
    notes the root header so directory presence is detectable downstream."""

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_INDEX_ROOT

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        try:
            if len(attr_data) >= 16:
                data['indexed_attribute_type'] = struct.unpack('<I', attr_data[0:4])[0]
                data['collation_rule'] = struct.unpack('<I', attr_data[4:8])[0]
                data['index_record_size'] = struct.unpack('<I', attr_data[8:12])[0]
                data['clusters_per_index'] = struct.unpack('<b', attr_data[12:13])[0]
        except Exception as e:
            logger.debug(f"Error parsing $INDEX_ROOT: {e}")
        return MFTAttribute(attr_type=attr_type, attr_name="$INDEX_ROOT",
                            resident=resident, data=data, raw_data=attr_data)


class LoggedUtilityStreamParser(MFTAttributeParser):
    """Parser for $LOGGED_UTILITY_STREAM (0x100). Records presence; named $EFS
    (EFS encryption) and $TXF_DATA (transactional NTFS) streams are common."""

    def can_parse(self, attr_type: int) -> bool:
        return attr_type == NTFSConstants.ATTR_LOGGED_UTILITY_STREAM

    def parse(self, attr_type: int, attr_data: bytes, resident: bool) -> MFTAttribute:
        data = {'resident': resident, 'size': len(attr_data)}
        return MFTAttribute(attr_type=attr_type, attr_name="$LOGGED_UTILITY_STREAM",
                            resident=resident, data=data, raw_data=attr_data)


class AttributeParserRegistry:
    """Registry for MFT attribute parsers"""

    def __init__(self):
        self._parsers: List[MFTAttributeParser] = []
        self._register_default_parsers()

    def _register_default_parsers(self):
        """Register default attribute parsers"""
        self.register(StandardInformationParser())
        self.register(FileNameParser())
        self.register(DataAttributeParser())
        self.register(AttributeListParser())
        self.register(ObjectIdParser())
        self.register(ReparsePointParser())
        self.register(VolumeNameParser())
        self.register(VolumeInformationParser())
        self.register(EaInformationParser())
        self.register(EaParser())
        self.register(IndexRootParser())
        self.register(LoggedUtilityStreamParser())

    def register(self, parser: MFTAttributeParser):
        """Register a new attribute parser"""
        self._parsers.append(parser)

    def get_parser(self, attr_type: int) -> Optional[MFTAttributeParser]:
        """Get a parser for the given attribute type"""
        for parser in self._parsers:
            if parser.can_parse(attr_type):
                return parser
        return None

try:
    from utils.dedupe_insert import Tally, ensure_identity_index, insert_new
except ImportError:                                    # run as a script
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from utils.dedupe_insert import Tally, ensure_identity_index, insert_new

# What the last main() run added, read by the live collector (it only gets
# main()'s exit code back) - see utils/concurrency/standalone_parsers.py.
LAST_COUNTS = None

# Columns of the three child tables, in insert order (identity = all of them).
_CHILD_COLUMNS = {
    "mft_standard_info": ["record_number", "file_name", "volume_letter", "created", "modified",
                          "accessed", "mft_modified", "flags", "max_versions", "version_number",
                          "class_id", "owner_id", "security_id", "quota_charged", "usn"],
    # mft_sequence_number: the sequence of the record that held the name when it was read. A
    # re-parse keeps the names of a record's earlier occupants (history) beside the current
    # ones; this is how a reader tells them apart (current = the record's own sequence now).
    "mft_file_names": ["record_number", "file_name", "volume_letter", "parent_record",
                       "parent_sequence", "namespace", "flags", "created", "modified", "accessed",
                       "mft_modified", "allocated_size", "real_size", "mft_sequence_number"],
    "mft_data_attributes": ["record_number", "file_name", "volume_letter", "attribute_name",
                            "resident", "size", "data_type"],
}

# Written with the identity columns above but NOT part of the identity: the
# raw FILETIME ticks of $STANDARD_INFORMATION and $FILE_NAME (the TIMESTAMP
# columns keep whole seconds, and a timestomp is judged in ticks). Kept out of
# the identity so a case parsed before they existed (NULL ticks) is not
# stored a second time on its next parse.
_FILETIME_COLUMNS = ["created_filetime", "modified_filetime", "accessed_filetime",
                     "mft_modified_filetime"]
_CHILD_EXTRA_COLUMNS = {
    "mft_standard_info": _FILETIME_COLUMNS,
    "mft_file_names": _FILETIME_COLUMNS,
    "mft_data_attributes": [],
}

# The NTFS integrity checks' findings (ntfs_integrity.py), one row per finding,
# identified by a stable finding_id - (rule, volume, record, sequence, LSN) -
# so a re-parse that finds the same thing again stores nothing new.
try:
    from ntfs_integrity import FINDING_COLUMNS as _FINDING_COLUMNS
except ImportError:                                    # loaded from another folder
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from ntfs_integrity import FINDING_COLUMNS as _FINDING_COLUMNS


class DatabaseManager:
    """Manages database operations for MFT Claw"""
    
    def __init__(self, config: MFTClawConfig):
        self.config = config
        self.db_path = os.path.join(config.output_directory, config.database_name)
        self.connection: Optional[sqlite3.Connection] = None
        # Rows written vs already in the database for this run. A re-parse of
        # the same volume adds what is new: the child tables were a plain
        # INSERT, so every run stored every attribute again.
        self.tally = Tally()
        self.child_start_rowid = {}
        self.child_empty_at_start = {}
        # (table, volume) -> the volume had no rows in the table when this run
        # first wrote to it. A case already holding another volume (the live
        # C: beside an offline $MFT) sent EVERY row of the new volume through
        # the NOT EXISTS guard - correct, but the slowest path, for rows that
        # cannot already be there.
        self._volume_empty = {}
        self._setup_database()
    
    def _setup_database(self):
        """Initialize database connection and schema"""
        try:
            # Configure datetime handling before connection
            self._configure_datetime_handling()
            # Connect with proper datetime detection
            self.connection = sqlite3.connect(
                self.db_path, 
                detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES
            )
            self._configure_database()
            self._create_schema()
            self._prepare_identity()
            logger.info(f"Database initialized: {self.db_path}")
        except sqlite3.Error as e:
            raise DatabaseError(f"Failed to initialize database: {e}")
    
    def _prepare_identity(self):
        """Index the child tables on their record and note where this run's
        rows begin (the merge's clean-up only ever touches rows after it)."""
        for table in _CHILD_COLUMNS:
            ensure_identity_index(self.connection, table, ["record_number", "volume_letter"])
            top = self.connection.execute("SELECT MAX(rowid) FROM %s" % table).fetchone()[0]
            self.child_start_rowid[table] = top or 0
            self.child_empty_at_start[table] = top is None
        ensure_identity_index(self.connection, "ntfs_secure_owners",
                              ["volume_letter", "security_id", "owner_sid"])
        # finding_id is the table's PRIMARY KEY - the identity index already.
        self.findings_empty_at_start = self.connection.execute(
            "SELECT 1 FROM ntfs_integrity_findings LIMIT 1").fetchone() is None
        self.connection.commit()

    def _hold_write_lock(self):
        """Make sure this connection holds the database's write lock.

        In sqlite3's default (deferred) mode a transaction is only open once a
        statement has written, so an open one already holds the lock; otherwise
        BEGIN IMMEDIATE takes it now, waiting for another writer to commit."""
        if not self.connection.in_transaction:
            self.connection.execute("BEGIN IMMEDIATE")

    def _plain_insert_allowed(self, table, volume):
        """True while ``volume`` may take the plain INSERT into ``table``.

        Decided under the write lock, every batch. The first time: the volume
        has no row in the table (re-checked inside the lock - two parses of the
        same disk started together both used to find it empty and both
        plain-inserted every row). After that: no other writer has added a
        row of the volume since this run's last insert; if one has, the rest of
        the run goes through insert_new."""
        key = (table, volume)
        state = self._volume_empty.get(key)
        if state is False:
            return False
        self._hold_write_lock()
        if state is None:
            if self.child_empty_at_start.get(table):
                # Empty when the run began: only rows added since can be there.
                after = self.child_start_rowid.get(table) or 0
            else:
                after = None
        else:
            after = state                 # the rowid of this run's last insert
        if after is None:
            found = self.connection.execute(
                "SELECT 1 FROM %s WHERE volume_letter IS ? LIMIT 1" % table,
                (volume,)).fetchone()
        else:
            found = self.connection.execute(
                "SELECT 1 FROM %s WHERE rowid > ? AND volume_letter IS ? LIMIT 1" % table,
                (after, volume)).fetchone()
        if found is not None:
            self._volume_empty[key] = False
            return False
        return True

    def _volume_empty_at_start(self, table, volume):
        """True when ``volume`` still takes the plain insert into ``table``
        (kept for callers of the round-20 name; see _plain_insert_allowed)."""
        return self._plain_insert_allowed(table, volume)

    def _insert_children(self, table, rows):
        """A volume with no rows in the table takes the plain insert (a first
        parse of that volume costs nothing extra); otherwise only rows not
        stored yet (insert_new). The plain path runs under the write lock."""
        if not rows:
            return
        key_cols = _CHILD_COLUMNS[table]
        extra = _CHILD_EXTRA_COLUMNS.get(table, [])
        cols = key_cols + extra
        if extra and any(len(r) == len(key_cols) for r in rows):
            # A row in the identity-only shape (callers from before the tick
            # columns): the ticks are unknown, stored as NULL.
            pad = (None,) * len(extra)
            rows = [tuple(r) + pad if len(r) == len(key_cols) else r for r in rows]
        vol_at = cols.index("volume_letter")
        by_volume = {}
        for r in rows:
            by_volume.setdefault(r[vol_at], []).append(r)
        for volume, vrows in by_volume.items():
            if self._plain_insert_allowed(table, volume):
                self.connection.executemany(
                    "INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(cols), ", ".join("?" * len(cols))),
                    vrows)
                self.tally.add(table, len(vrows), len(vrows))
                # Still under the lock: where this run's rows end, so the next
                # batch can tell another writer's rows from its own.
                self._volume_empty[(table, volume)] = self.connection.execute(
                    "SELECT MAX(rowid) FROM %s" % table).fetchone()[0] or 0
            else:
                if table == "mft_file_names":
                    self._claim_unsequenced_names(volume, cols, vrows)
                insert_new(self.connection, table, cols, vrows, key_cols, self.tally)

    def _claim_unsequenced_names(self, volume, cols, rows):
        """Name rows stored before mft_file_names carried the record's sequence hold NULL there.
        A row read again that matches one of them in every other identity column fills that NULL
        in, rather than being stored a second time beside it: the history stays, once."""
        known = self.__dict__.setdefault("_unsequenced", {})
        if volume not in known:
            known[volume] = self.connection.execute(
                "SELECT 1 FROM mft_file_names WHERE volume_letter IS ? AND mft_sequence_number IS NULL "
                "LIMIT 1", (volume,)).fetchone() is not None
        if not known[volume]:
            return
        ident = _CHILD_COLUMNS["mft_file_names"]
        others = [c for c in ident if c != "mft_sequence_number"]
        at = [cols.index(c) for c in others]
        seq_at = cols.index("mft_sequence_number")
        where = " AND ".join("%s IS ?" % c for c in others)
        self.connection.executemany(
            "UPDATE mft_file_names SET mft_sequence_number = ? WHERE rowid = ("
            "SELECT rowid FROM mft_file_names WHERE %s AND mft_sequence_number IS NULL LIMIT 1)" % where,
            [(r[seq_at],) + tuple(r[i] for i in at) for r in rows if r[seq_at] is not None])

    def note_extensions(self, main_rows, data_rows):
        """The extension records read in THIS run: {volume: {ext: (base, ext_sequence)}}. The
        merge moves names on these links only - an 'ExtensionOf' row stored by an earlier parse
        may describe a record that has since been reused as an ordinary file, and its names
        went to the old base (record 319464, a .pyc file, lost its name to record 9853)."""
        seq = {(r[0], r[2]): r[8] for r in main_rows}
        run = self.__dict__.setdefault("run_extensions", {})
        for r in data_rows:
            if r[6] == "ExtensionOf":
                run.setdefault(r[2], {})[r[0]] = (r[5], seq.get((r[0], r[2])))

    def insert_integrity_findings(self, rows):
        """The NTFS integrity findings of one volume (ntfs_integrity rows, in
        FINDING_COLUMNS order). A table that held nothing when the run began
        takes the plain insert; otherwise only findings not stored yet
        (insert_new on finding_id). Returns the rows written."""
        if not rows:
            return 0
        conn = self.connection
        self._hold_write_lock()
        if self.findings_empty_at_start and conn.execute(
                "SELECT 1 FROM ntfs_integrity_findings LIMIT 1").fetchone() is None:
            conn.executemany(
                "INSERT INTO ntfs_integrity_findings (finding_id, volume_letter, volume_id, rule, "
                "check_name, check_group, severity, record_number, sequence_number, lsn, file_name, "
                "detail, evidence, manifest_id, parse_mode, parsed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            self.tally.add("ntfs_integrity_findings", len(rows), len(rows))
            written = len(rows)
        else:
            written = insert_new(conn, "ntfs_integrity_findings", _FINDING_COLUMNS, rows,
                                 ["finding_id"], self.tally)
        conn.commit()
        return written

    def insert_secure_owners(self, volume_letter, owners, lookup=None):
        """One volume's $Secure owners ({security_id: {owner_sid, sds_offset,
        source}}, ntfs_secure.owners). A re-parse adds only an id or an owner
        not stored yet (insert_new on volume, id and owner SID). Returns the
        rows written."""
        if not owners:
            return 0
        import ntfs_secure
        stamp = get_current_forensic_timestamp()
        names = {}
        rows = []
        for sec_id in sorted(owners):
            o = owners[sec_id]
            sid = o.get("owner_sid")
            if sid not in names:
                names[sid] = ntfs_secure.account_name(sid, lookup)
            rows.append((volume_letter, int(sec_id), sid, names[sid],
                         o.get("sds_offset"), o.get("source") or "", stamp))
        self._hold_write_lock()
        # `conn`, not self.connection: a schema reader counts a
        # write as insert_new(<name>, "<table>", ...), and a dotted first
        # argument read this table as one nothing writes (dead).
        conn = self.connection
        written = insert_new(conn, "ntfs_secure_owners",
                             ["volume_letter", "security_id", "owner_sid", "owner_name",
                              "sds_offset", "source", "parsed_at"], rows,
                             ["volume_letter", "security_id", "owner_sid"], self.tally)
        conn.commit()
        return written

    # Secondary indexes the parse itself never reads (the record existence
    # check uses the primary key, the re-parse guard the identity indexes).
    # Maintained row by row they cost more than building them once at the end.
    SECONDARY_INDEXES = {
        "idx_mft_records_filename": "CREATE INDEX IF NOT EXISTS idx_mft_records_filename ON mft_records(file_name)",
        "idx_mft_records_extension": "CREATE INDEX IF NOT EXISTS idx_mft_records_extension ON mft_records(extension)",
        "idx_mft_filenames_parent": "CREATE INDEX IF NOT EXISTS idx_mft_filenames_parent ON mft_file_names(parent_record)",
    }

    def suspend_secondary_indexes(self):
        """Drop the secondary indexes for a bulk load; restore with
        restore_secondary_indexes(). Returns the names dropped."""
        dropped = []
        for name in self.SECONDARY_INDEXES:
            if self.connection.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                                       (name,)).fetchone():
                self.connection.execute("DROP INDEX %s" % name)
                dropped.append(name)
        self.connection.commit()
        # A bulk load writes millions of rows that a re-parse can always write
        # again: no fsync per commit, and the WAL checkpointed once at the end
        # (restore_secondary_indexes) rather than every 1000 pages. Commits
        # were 5.5 s of a 39 s parse of 205,051 records.
        try:
            self.connection.execute("PRAGMA synchronous = OFF")
            self.connection.execute("PRAGMA wal_autocheckpoint = 0")
            self._bulk_load = True
        except sqlite3.Error:
            pass
        return dropped

    def restore_secondary_indexes(self):
        """(Re)create every secondary index - built once over the loaded rows."""
        for sql in self.SECONDARY_INDEXES.values():
            self.connection.execute(sql)
        self.connection.commit()
        if getattr(self, "_bulk_load", False):
            self._bulk_load = False
            try:
                self.connection.execute("PRAGMA synchronous = NORMAL")
                self.connection.execute("PRAGMA wal_autocheckpoint = 1000")
                self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass

    @staticmethod
    def _configure_datetime_handling():
        """Configure proper datetime handling for Python 3.12+ compatibility"""
        # Register custom datetime adapters to avoid deprecation warnings
        adapt_datetime = adapt_datetime_value
        
        def convert_datetime(val):
            """Convert ISO format string back to datetime"""
            if val is None or val == b'':
                return None
            try:
                if isinstance(val, bytes):
                    val = val.decode('utf-8')
                return datetime.datetime.fromisoformat(val)
            except (ValueError, AttributeError):
                return None
        
        # Register the adapters
        sqlite3.register_adapter(datetime.datetime, adapt_datetime)
        sqlite3.register_converter("TIMESTAMP", convert_datetime)
    
    def _configure_database(self):
        """Configure database for optimal performance"""
        if not self.connection:
            return
        
        try:
            # Performance optimizations
            self.connection.execute("PRAGMA foreign_keys = ON")
            # A second writer (another parse of the same database) waits for
            # the write lock instead of failing its batch after 5 seconds.
            self.connection.execute("PRAGMA busy_timeout = 60000")
            if self.config.enable_wal_mode:
                self.connection.execute("PRAGMA journal_mode = WAL")
            self.connection.execute("PRAGMA synchronous = NORMAL")
            self.connection.execute(f"PRAGMA cache_size = -{self.config.database_cache_size}")
            self.connection.execute("PRAGMA temp_store = MEMORY")
            self.connection.execute("PRAGMA mmap_size = 268435456")  # 256MB
        except sqlite3.Error as e:
            logger.warning(f"Failed to configure database: {e}")
    
    def _create_schema(self):
        """Create database schema"""
        if not self.connection:
            return
        
        schema_sql = """
        -- Main MFT records table
        CREATE TABLE IF NOT EXISTS mft_records (
            record_number INTEGER,
            file_name TEXT,
            volume_letter TEXT,
            extension TEXT,
            file_size INTEGER,
            in_use INTEGER,
            is_directory INTEGER,
            flags INTEGER,
            mft_sequence_number INTEGER,
            has_ads INTEGER DEFAULT 0,
            ads_count INTEGER DEFAULT 0,
            created_time TIMESTAMP,
            modified_time TIMESTAMP,
            accessed_time TIMESTAMP,
            mft_modified_time TIMESTAMP,
            file_attributes INTEGER,
            lsn INTEGER,
            fixup_ok INTEGER,
            PRIMARY KEY (record_number, volume_letter)
        );
        
        -- Standard Information attributes
        CREATE TABLE IF NOT EXISTS mft_standard_info (
            record_number INTEGER,
            file_name TEXT,
            volume_letter TEXT,
            created TIMESTAMP,
            modified TIMESTAMP,
            accessed TIMESTAMP,
            mft_modified TIMESTAMP,
            flags INTEGER,
            max_versions INTEGER,
            version_number INTEGER,
            class_id INTEGER,
            owner_id INTEGER,
            security_id INTEGER,
            quota_charged INTEGER,
            usn INTEGER,
            created_filetime INTEGER,
            modified_filetime INTEGER,
            accessed_filetime INTEGER,
            mft_modified_filetime INTEGER,
            FOREIGN KEY(record_number, volume_letter) REFERENCES mft_records(record_number, volume_letter)
        );
        
        -- File Name attributes
        CREATE TABLE IF NOT EXISTS mft_file_names (
            record_number INTEGER,
            file_name TEXT,
            volume_letter TEXT,
            parent_record INTEGER,
            parent_sequence INTEGER,
            namespace INTEGER,
            created TIMESTAMP,
            modified TIMESTAMP,
            accessed TIMESTAMP,
            mft_modified TIMESTAMP,
            allocated_size INTEGER,
            real_size INTEGER,
            flags INTEGER,
            created_filetime INTEGER,
            modified_filetime INTEGER,
            accessed_filetime INTEGER,
            mft_modified_filetime INTEGER,
            mft_sequence_number INTEGER,
            FOREIGN KEY(record_number, volume_letter) REFERENCES mft_records(record_number, volume_letter)
        );
        
        -- Data attributes table
        CREATE TABLE IF NOT EXISTS mft_data_attributes (
            record_number INTEGER,
            file_name TEXT,
            volume_letter TEXT,
            attribute_name TEXT,
            resident INTEGER,
            size INTEGER,
            data_type TEXT DEFAULT 'Default',
            FOREIGN KEY (record_number, volume_letter) REFERENCES mft_records(record_number, volume_letter)
        );

        -- NTFS integrity findings (ntfs_integrity.py): one row per finding,
        -- finding_id = rule.check|volume|record|sequence|LSN, stable across parses
        CREATE TABLE IF NOT EXISTS ntfs_integrity_findings (
            finding_id TEXT PRIMARY KEY,
            volume_letter TEXT,
            volume_id TEXT,
            rule TEXT,
            check_name TEXT,
            check_group TEXT,
            severity TEXT,
            record_number INTEGER,
            sequence_number INTEGER,
            lsn INTEGER,
            file_name TEXT,
            detail TEXT,
            evidence TEXT,
            manifest_id TEXT,
            parse_mode TEXT,
            parsed_at TEXT
        );

        -- The owner of each security descriptor in the volume's $Secure
        -- ($SII -> $SDS, ntfs_secure.py): one row per security_id, which
        -- mft_standard_info.security_id already names on every file record.
        -- The owner is joined, never copied onto millions of rows.
        CREATE TABLE IF NOT EXISTS ntfs_secure_owners (
            volume_letter TEXT,
            security_id INTEGER,
            owner_sid TEXT,
            owner_name TEXT,
            sds_offset INTEGER,
            source TEXT,
            parsed_at TEXT,
            UNIQUE(volume_letter, security_id, owner_sid)
        );

        -- Create indexes for performance
        CREATE INDEX IF NOT EXISTS idx_mft_records_filename ON mft_records(file_name);
        CREATE INDEX IF NOT EXISTS idx_mft_records_extension ON mft_records(extension);
        CREATE INDEX IF NOT EXISTS idx_mft_filenames_parent ON mft_file_names(parent_record);
        """
        
        try:
            self.connection.executescript(schema_sql)
            self._add_new_columns()
            self.connection.commit()
        except sqlite3.Error as e:
            raise DatabaseError(f"Failed to create schema: {e}")

    def _add_new_columns(self):
        """Columns added after a case may already hold these tables: one ALTER
        per column, each only when the column is missing. Written out one
        statement at a time on purpose - a ("name", "DDL") tuple loop reads as
        a table definition to a schema reader."""
        conn = self.connection

        def has(table, column):
            return any(r[1] == column for r in conn.execute("PRAGMA table_info(%s)" % table))

        if not has("mft_records", "lsn"):
            conn.execute("ALTER TABLE mft_records ADD COLUMN lsn INTEGER")
        if not has("mft_records", "fixup_ok"):
            conn.execute("ALTER TABLE mft_records ADD COLUMN fixup_ok INTEGER")
        if not has("mft_standard_info", "created_filetime"):
            conn.execute("ALTER TABLE mft_standard_info ADD COLUMN created_filetime INTEGER")
        if not has("mft_standard_info", "modified_filetime"):
            conn.execute("ALTER TABLE mft_standard_info ADD COLUMN modified_filetime INTEGER")
        if not has("mft_standard_info", "accessed_filetime"):
            conn.execute("ALTER TABLE mft_standard_info ADD COLUMN accessed_filetime INTEGER")
        if not has("mft_standard_info", "mft_modified_filetime"):
            conn.execute("ALTER TABLE mft_standard_info ADD COLUMN mft_modified_filetime INTEGER")
        if not has("mft_file_names", "created_filetime"):
            conn.execute("ALTER TABLE mft_file_names ADD COLUMN created_filetime INTEGER")
        if not has("mft_file_names", "modified_filetime"):
            conn.execute("ALTER TABLE mft_file_names ADD COLUMN modified_filetime INTEGER")
        if not has("mft_file_names", "accessed_filetime"):
            conn.execute("ALTER TABLE mft_file_names ADD COLUMN accessed_filetime INTEGER")
        if not has("mft_file_names", "mft_modified_filetime"):
            conn.execute("ALTER TABLE mft_file_names ADD COLUMN mft_modified_filetime INTEGER")
        if not has("mft_file_names", "mft_sequence_number"):
            conn.execute("ALTER TABLE mft_file_names ADD COLUMN mft_sequence_number INTEGER")
    
    @staticmethod
    def _is_later_extent(data_attr: MFTAttribute) -> bool:
        """A non-resident $DATA instance that does not start at VCN 0: the
        second and later extents of a stream NTFS split across attribute
        instances (a fragmented file, often in an extension record). It is
        the same stream as its VCN 0 instance, and its header's sizes are 0,
        so it gives no row of its own (round PR-B): before, each one was a
        size-0 'Default' (or ADS) row beside the true one, and after
        merge_extension_records the base record held several."""
        data = data_attr.data or {}
        return (not data.get('resident', False)
                and (data.get('starting_vcn') or 0) > 0)

    @staticmethod
    def _classify_data_type(data_attr: MFTAttribute) -> str:
        """Map a $DATA attribute to the data_type column value.

        Default unnamed stream -> 'Default'.
        Named streams (ADS) -> 'ADS' by default, or a more specific tag for
        well-known stream names so analysts can filter on the type quickly.
        """
        name = (data_attr.attr_name or '').strip()
        if not name:
            return 'Default'
        lower = name.lower()
        if 'zone.identifier' in lower:
            return 'Zone.Identifier'
        if 'objectid' in lower:
            return 'ObjectID'
        if 'encryptable' in lower:
            return 'Encrypted'
        if 'thumbnails' in lower or 'thumbnail' in lower:
            return 'Thumbnail'
        return 'ADS'

    @staticmethod
    def _extra_attr_rows(record: 'MFTRecord') -> List[tuple]:
        """Build extra rows for mft_data_attributes that represent NTFS attributes
        which don't have their own table. Each row reuses the existing columns:
            (record_number, file_name, volume_letter, attribute_name, resident, size, data_type)
        with conventions:
            - data_type carries the attribute kind (ObjectID / Reparse:<sub> /
              VolumeName / VolumeInfo / EaInfo / EA / IndexRoot /
              LoggedUtilStream / Hardlinks / ExtensionOf).
            - attribute_name carries the human-readable identifier of that
              attribute (a GUID, a reparse target path, a volume label, etc.).
            - size carries an attribute-specific number (raw size, reparse tag,
              EA count, hardlink count, base record number).

        Schema is NOT modified; downstream consumers only need to be aware that
        rows with non-'Default'/'ADS' data_types are descriptive metadata, not
        actual stream content.
        """
        out: List[tuple] = []
        rn, fn, vl = record.record_number, record.primary_filename, record.volume_letter

        if record.object_id is not None:
            d = record.object_id.data or {}
            guid = d.get('object_id') or ''
            out.append((rn, fn, vl, guid, 1, d.get('size', 0), 'ObjectID'))

        if record.reparse_point is not None:
            d = record.reparse_point.data or {}
            tag_name = d.get('tag_name', 'Unknown')
            target = (d.get('substitute_name') or d.get('print_name')
                      or d.get('target') or d.get('package') or '')
            out.append((rn, fn, vl, target, 1, d.get('tag', 0),
                        f'Reparse:{tag_name}'))

        if record.volume_name is not None:
            d = record.volume_name.data or {}
            label = d.get('volume_label', '')
            out.append((rn, fn, vl, label, 1, d.get('size', 0), 'VolumeName'))

        if record.volume_info is not None:
            d = record.volume_info.data or {}
            descriptor = (f"NTFS {d.get('ntfs_version', '?.?')} "
                          f"flags={d.get('volume_flags_hex', '0x0000')}"
                          f"{' DIRTY' if d.get('is_dirty') else ''}")
            out.append((rn, fn, vl, descriptor, 1,
                        d.get('volume_flags', 0), 'VolumeInfo'))

        if record.ea_info is not None:
            d = record.ea_info.data or {}
            label = (f"count={d.get('ea_count', 0)} "
                     f"packed={d.get('packed_ea_size', 0)} "
                     f"unpacked={d.get('unpacked_ea_size', 0)}")
            out.append((rn, fn, vl, label, 1,
                        d.get('packed_ea_size', 0), 'EaInfo'))

        if record.ea is not None:
            d = record.ea.data or {}
            entries = d.get('entries', [])
            names = ','.join(e.get('name', '') for e in entries if e.get('name'))
            out.append((rn, fn, vl, names, 1, len(entries), 'EA'))

        for ir in record.index_roots:
            d = ir.data or {}
            index_name = d.get('stream_name') or d.get('index_name') or ''
            out.append((rn, fn, vl, index_name, 1, d.get('size', 0), 'IndexRoot'))

        for lu in record.logged_utility_streams:
            d = lu.data or {}
            stream_name = d.get('stream_name') or ''
            out.append((rn, fn, vl, stream_name, 1, d.get('size', 0),
                        'LoggedUtilStream'))

        # More than one real name is rare and forensically interesting; only
        # persist it then. The header's link count also counts the 8.3 DOS
        # alias of a long name (Win32 + DOS = 2), so it was ">1" for every
        # file with a short name: 2.1 M of one case's 2.2 M Hardlinks rows. A
        # Win32-only (1) or DOS-only (2) name means that pair is present -
        # even when its partner sits in an extension record - and it is one
        # link, not two. A directory cannot be hard-linked (its count is its
        # name pair), and an extension record's header count is not the
        # file's (65535 on one case): neither gets a row.
        links = 0 if (record.is_directory or record.base_record_ref) else (record.hard_link_count or 0)
        if links > 1 and any((f.data or {}).get('namespace') in (1, 2) for f in record.file_names):
            links -= 1
        if links > 1:
            out.append((rn, fn, vl, f"hardlinks={links}", 1, links, 'Hardlinks'))

        # Surface base-record reference so extension records can be traced.
        if record.base_record_ref:
            out.append((rn, fn, vl, f"base_rec={record.base_record_ref}",
                        1, record.base_record_ref, 'ExtensionOf'))

        return out

    def insert_mft_record(self, record: MFTRecord):
        """Insert an MFT record into the database"""
        if not self.connection:
            raise DatabaseError("Database not initialized")
        
        try:
            # Insert main record
            self.connection.execute("""
                INSERT OR REPLACE INTO mft_records (
                    record_number, file_name, volume_letter, extension,
                    file_size, in_use, is_directory, flags, mft_sequence_number, has_ads, ads_count,
                    created_time, modified_time, accessed_time, mft_modified_time, file_attributes,
                    lsn, fixup_ok
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.record_number, record.primary_filename, record.volume_letter,
                record.file_extension, record.file_size,
                1 if record.in_use else 0, 1 if record.is_directory else 0,
                record.flags, record.sequence_number, 1 if record.has_ads else 0, record.ads_count,
                record.get_creation_time(), record.get_modification_time(),
                record.get_accessed_time(), record.get_mft_modified_time(),
                record.file_attributes, record.lsn, 1 if record.fixup_ok else 0
            ))
            
            # Insert standard information if available
            if record.standard_info:
                self._insert_standard_info(record)
            
            # Insert file names
            for fn_attr in record.file_names:
                self._insert_file_name(record, fn_attr)
            
            # Insert data attributes
            for data_attr in record.data_attributes:
                self._insert_data_attribute(record, data_attr)

            # Insert synthesized rows for non-$DATA NTFS attributes so they land
            # in the same table without altering the schema.
            for row in self._extra_attr_rows(record):
                self.connection.execute("""
                    INSERT INTO mft_data_attributes (
                        record_number, file_name, volume_letter,
                        attribute_name, resident, size, data_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, row)

        except sqlite3.Error as e:
            raise DatabaseError(f"Failed to insert MFT record {record.record_number}: {e}")
    
    def bulk_insert_mft_records(self, records: List[MFTRecord]):
        """Bulk insert multiple MFT records for improved performance"""
        if not self.connection or not records:
            return
        self.insert_rows(*records_to_rows(records))

    def insert_rows(self, main_records_data, standard_info_data, file_names_data,
                    data_attributes_data):
        """Insert the rows ``records_to_rows`` built (here or in a parse worker)."""
        if not self.connection or not main_records_data:
            return
        try:
            # Temporarily disable foreign keys for bulk insert performance
            # This is safe because we control the data integrity
            self.connection.execute("PRAGMA foreign_keys = OFF")

            # Bulk insert main records. A record already stored is replaced
            # by the current occupant (the key holds no sequence number); it is
            # counted as already present, not as new.
            if main_records_data:
                vol = main_records_data[0][2]
                nums = [r[0] for r in main_records_data]
                known = {row[0] for row in self.connection.execute(
                    "SELECT record_number FROM mft_records WHERE volume_letter = ? AND record_number IN (%s)"
                    % ",".join("?" * len(nums)), [vol] + nums)}
                self.tally.add("mft_records", len(nums), sum(1 for n in nums if n not in known))
                self.connection.executemany("""
                    INSERT OR REPLACE INTO mft_records (
                        record_number, file_name, volume_letter, extension,
                        file_size, in_use, is_directory, flags, mft_sequence_number, has_ads, ads_count,
                        created_time, modified_time, accessed_time, mft_modified_time, file_attributes,
                        lsn, fixup_ok
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, main_records_data)
            
            self.note_extensions(main_records_data, data_attributes_data)
            # Child tables: only the rows not stored yet (identity = the whole
            # row). Plain INSERT when the table was empty at the start.
            self._insert_children("mft_standard_info", standard_info_data)
            self._insert_children("mft_file_names", file_names_data)
            # data attributes + synthesized non-$DATA attribute rows
            self._insert_children("mft_data_attributes", data_attributes_data)
            
            # Commit the transaction to ensure records are saved before anomaly flushing
            self.connection.commit()
            
            # Re-enable foreign keys after bulk insert
            self.connection.execute("PRAGMA foreign_keys = ON")
                
        except sqlite3.Error as e:
            self.connection.rollback()
            # Re-enable foreign keys even on error
            try:
                self.connection.execute("PRAGMA foreign_keys = ON")
            except:
                pass
            raise DatabaseError(f"Failed to bulk insert MFT records: {e}")
    
    def _insert_standard_info(self, record: MFTRecord):
        """Insert standard information attribute"""
        si_data = record.standard_info.data
        self.connection.execute("""
            INSERT INTO mft_standard_info (
                record_number, file_name, volume_letter, created, modified, accessed, mft_modified,
                flags, max_versions, version_number, class_id, owner_id, security_id,
                quota_charged, usn, created_filetime, modified_filetime, accessed_filetime,
                mft_modified_filetime
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            record.record_number, record.primary_filename, record.volume_letter,
            si_data.get('created'), si_data.get('modified'),
            si_data.get('accessed'), si_data.get('mft_modified'),
            si_data.get('flags', 0), si_data.get('max_versions', 0),
            si_data.get('version_number', 0), si_data.get('class_id', 0),
            si_data.get('owner_id'), si_data.get('security_id'),
            si_data.get('quota_charged'), si_data.get('usn'),
            si_data.get('created_filetime'), si_data.get('modified_filetime'),
            si_data.get('accessed_filetime'), si_data.get('mft_modified_filetime')
        ))
    
    def _insert_file_name(self, record: MFTRecord, fn_attr: MFTAttribute):
        """Insert file name attribute"""
        fn_data = fn_attr.data
        
        # Ensure parent_sequence is never NULL
        parent_record = fn_data.get('parent_record', 0)
        parent_sequence = fn_data.get('parent_sequence', 0)
        
        # If parent_sequence is None or 0 but parent_record exists, default to 1
        # This ensures we never have NULL values in parent_sequence
        if (parent_sequence is None or parent_sequence == 0) and parent_record > 0:
            parent_sequence = 1
        
        # Root directory (record 5) might have parent_record=0, ensure sequence is 0 not NULL
        if parent_sequence is None:
            parent_sequence = 0
            
        self.connection.execute("""
            INSERT INTO mft_file_names (
                record_number, file_name, volume_letter, parent_record, parent_sequence,
                namespace, created, modified, accessed, mft_modified, allocated_size,
                real_size, flags, created_filetime, modified_filetime, accessed_filetime,
                mft_modified_filetime, mft_sequence_number
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            record.record_number, fn_data.get('file_name', ''), record.volume_letter,
            parent_record, parent_sequence,
            fn_data.get('namespace', 0), fn_data.get('created'),
            fn_data.get('modified'), fn_data.get('accessed'),
            fn_data.get('mft_modified'), fn_data.get('allocated_size', 0),
            fn_data.get('real_size', 0), fn_data.get('flags', 0),
            fn_data.get('created_filetime'), fn_data.get('modified_filetime'),
            fn_data.get('accessed_filetime'), fn_data.get('mft_modified_filetime'),
            record.sequence_number
        ))
    
    def _insert_data_attribute(self, record: MFTRecord, data_attr: MFTAttribute):
        """Insert data attribute"""
        data_info = data_attr.data
        if self._is_later_extent(data_attr):
            return
        data_type = self._classify_data_type(data_attr)
        logger.debug(f"Inserting DATA attribute for record {record.record_number}: {data_attr.attr_name}, type: {data_type}, size: {data_info.get('size', 0)}")
        
        try:
            self.connection.execute("""
                INSERT INTO mft_data_attributes (
                    record_number, file_name, volume_letter, attribute_name, resident, size, data_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                record.record_number, record.primary_filename, record.volume_letter, data_attr.attr_name,
                1 if data_info.get('resident', False) else 0,
                data_info.get('size', 0),
                data_type
            ))
            logger.debug(f"Successfully inserted DATA attribute for record {record.record_number}")
        except Exception as e:
            logger.error(f"Failed to insert DATA attribute for record {record.record_number}: {e}")
    
    def commit(self):
        """Commit pending transactions"""
        if self.connection:
            self.connection.commit()
    
    def close(self):
        """Close database connection"""
        if self.connection:
            self.connection.close()
            self.connection = None

def records_to_rows(records):
    """The four tables' rows for parsed MFT records: mft_records,
    mft_standard_info, mft_file_names, mft_data_attributes (with the
    synthesized non-$DATA attribute rows). Shared by the insert and by the
    parse workers (parse_chunk_rows), so the two never build a row differently."""
    main_records_data = []
    standard_info_data = []
    file_names_data = []
    data_attributes_data = []
    for record in records:
        # Main record data
        main_records_data.append((
            record.record_number, record.primary_filename, record.volume_letter,
            record.file_extension, record.file_size,
            1 if record.in_use else 0, 1 if record.is_directory else 0,
            record.flags, record.sequence_number, 1 if record.has_ads else 0, record.ads_count,
            record.get_creation_time(), record.get_modification_time(),
            record.get_accessed_time(), record.get_mft_modified_time(),
            record.file_attributes, record.lsn, 1 if record.fixup_ok else 0
        ))
        
        # Standard information data
        if record.standard_info:
            si_data = record.standard_info.data
            standard_info_data.append((
                record.record_number, record.primary_filename, record.volume_letter,
                si_data.get('created'), si_data.get('modified'),
                si_data.get('accessed'), si_data.get('mft_modified'),
                si_data.get('flags', 0), si_data.get('max_versions', 0),
                si_data.get('version_number', 0), si_data.get('class_id', 0),
                si_data.get('owner_id', 0), si_data.get('security_id', 0),
                si_data.get('quota_charged', 0), si_data.get('usn', 0),
                si_data.get('created_filetime'), si_data.get('modified_filetime'),
                si_data.get('accessed_filetime'), si_data.get('mft_modified_filetime')
            ))
        
        # File names data
        for fn_attr in record.file_names:
            fn_data = fn_attr.data
            
            # Ensure parent_sequence is never NULL (same logic as _insert_file_name)
            parent_record = fn_data.get('parent_record', 0)
            parent_sequence = fn_data.get('parent_sequence', 0)
            
            # If parent_sequence is None or 0 but parent_record exists, default to 1
            if (parent_sequence is None or parent_sequence == 0) and parent_record > 0:
                parent_sequence = 1
            
            # Root directory (record 5) might have parent_record=0, ensure sequence is 0 not NULL
            if parent_sequence is None:
                parent_sequence = 0
            
            file_names_data.append((
                record.record_number, fn_data.get('file_name', ''), record.volume_letter,
                parent_record, parent_sequence, fn_data.get('namespace', 0), fn_data.get('flags', 0),
                fn_data.get('created'), fn_data.get('modified'),
                fn_data.get('accessed'), fn_data.get('mft_modified'),
                fn_data.get('allocated_size', 0), fn_data.get('real_size', 0),
                record.sequence_number,
                fn_data.get('created_filetime'), fn_data.get('modified_filetime'),
                fn_data.get('accessed_filetime'), fn_data.get('mft_modified_filetime')
            ))
        
        # Data attributes data - write each $DATA stream with a
        # properly-classified data_type so the bulk path matches the
        # single-row insert behaviour.
        for data_attr in record.data_attributes:
            if DatabaseManager._is_later_extent(data_attr):
                continue                  # its stream's row is the VCN 0 instance's
            data_info = data_attr.data
            data_attributes_data.append((
                record.record_number, record.primary_filename, record.volume_letter,
                data_attr.attr_name,
                1 if data_info.get('resident', False) else 0,
                data_info.get('size', 0),
                DatabaseManager._classify_data_type(data_attr)
            ))
        # Synthesized rows for non-$DATA NTFS attributes (ObjectID,
        # Reparse:*, VolumeName, VolumeInfo, EaInfo, EA, IndexRoot,
        # LoggedUtilStream, Hardlinks, ExtensionOf).  All share the same
        # 7-column shape as $DATA so we extend the same list.
        data_attributes_data.extend(DatabaseManager._extra_attr_rows(record))
    return main_records_data, standard_info_data, file_names_data, data_attributes_data


_ZERO_OFFSET = datetime.timedelta(0)


def adapt_datetime_value(dt):
    """Convert datetime to ISO format string (the sqlite3 adapter).

    UTC (or naive, read as UTC) values from year 1000 on are formatted
    directly - the same 'YYYY-MM-DD HH:MM:SS' format_forensic_timestamp
    produces, without a strftime and an astimezone per value (14 per
    MFT record: a fifth of the parse). Anything else goes through
    format_forensic_timestamp as before. Module level so a parse worker
    formats its rows with exactly the code the insert would have used."""
    if dt is None:
        return None
    if dt.year >= 1000 and (dt.tzinfo is None or dt.utcoffset() == _ZERO_OFFSET):
        return "%04d-%02d-%02d %02d:%02d:%02d" % (
            dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    return format_forensic_timestamp(dt)


# Extension records whose base reference was not a record of this volume
# (filled by merge_extension_records; read by the parser's report).
LAST_MERGE_SKIPPED = []


def merge_extension_records(conn, volume_letter: str, run_start_rowid=None, tally=None,
                            run_extensions=None) -> int:
    """Give a base record the attributes that NTFS moved into its extension
    records.

    A file with many names (WinSxS hard links) or a long attribute list keeps
    some $FILE_NAME / $DATA attributes in other FILE records, each pointing
    back with a base-record reference (stored as an 'ExtensionOf' row). Parsed
    on their own, the base record had no name and size 0, and the extension
    showed up as a nameless "file" - 4,762 of them on one drive. Only in-use
    extension records are merged: a deleted one may belong to an earlier
    occupant of the base record number. Returns the number merged.

    ``run_extensions`` ({ext: (base, ext_sequence)}, DatabaseManager.run_extensions[volume]):
    the links read in this run. When given, only those are merged, and only the extension's
    names of that sequence (or written by this run) move: an earlier parse's 'ExtensionOf' row
    is history, not a link that still holds.
    """
    global LAST_MERGE_SKIPPED
    LAST_MERGE_SKIPPED = []
    if conn is None:
        return 0
    cur = conn.cursor()
    # The merge rewrites record numbers of child rows; with foreign keys on, one
    # bad base reference failed the whole merge ("FOREIGN KEY constraint
    # failed") and 53,223 extension records stayed unmerged. Bad references are
    # now left out (below), and the check is off for the statement only.
    fk_was = cur.execute("PRAGMA foreign_keys").fetchone()[0]
    cur.execute("PRAGMA foreign_keys = OFF")
    try:
        return _merge_extension_records(cur, conn, volume_letter, run_start_rowid, tally,
                                        run_extensions)
    finally:
        cur.execute("DROP TABLE IF EXISTS temp._ext")
        cur.execute("DROP TABLE IF EXISTS temp._bases")
        cur.execute("DROP TABLE IF EXISTS temp._run_ext")
        if fk_was:
            cur.execute("PRAGMA foreign_keys = ON")


def _merge_extension_records(cur, conn, volume_letter, run_start_rowid, tally, run_extensions=None):
    global LAST_MERGE_SKIPPED
    cur.execute("DROP TABLE IF EXISTS temp._ext")
    cur.execute("DROP TABLE IF EXISTS temp._run_ext")
    fn_cols = {r[1] for r in cur.execute("PRAGMA table_info(mft_file_names)")}
    rec_seq = "mft_sequence_number" in {r[1] for r in cur.execute("PRAGMA table_info(mft_records)")}
    seq_col = "mft_sequence_number" in fn_cols and rec_seq
    run_filter = ""
    if run_extensions is not None:
        cur.execute("CREATE TEMP TABLE _run_ext (ext INTEGER PRIMARY KEY, base INTEGER, seq INTEGER)")
        cur.executemany("INSERT OR REPLACE INTO _run_ext VALUES (?, ?, ?)",
                        [(e, b, s) for e, (b, s) in run_extensions.items()])
        run_filter = ("AND EXISTS (SELECT 1 FROM _run_ext x WHERE x.ext = d.record_number "
                      "AND x.base = d.size) ")
    # Only a base that IS a record of this volume. On one live C: 24 extension
    # records carried "base" references that were file content ("js.org",
    # six spaces) - torn or reused records - and pointed nowhere.
    cur.execute("""
        CREATE TEMP TABLE _ext AS
        SELECT DISTINCT d.record_number AS ext, d.size AS base, %s AS seq
        FROM mft_data_attributes d
        JOIN mft_records r ON r.record_number = d.record_number
                          AND r.volume_letter = d.volume_letter
        WHERE d.data_type = 'ExtensionOf' AND d.volume_letter = ? AND r.in_use = 1
          AND d.size <> d.record_number
          AND EXISTS (SELECT 1 FROM mft_records b
                      WHERE b.record_number = d.size AND b.volume_letter = d.volume_letter)
    """ % ("r.mft_sequence_number" if rec_seq else "NULL") + run_filter, (volume_letter,))
    LAST_MERGE_SKIPPED = cur.execute("""
        SELECT d.record_number, d.size
        FROM mft_data_attributes d
        JOIN mft_records r ON r.record_number = d.record_number
                          AND r.volume_letter = d.volume_letter
        WHERE d.data_type = 'ExtensionOf' AND d.volume_letter = ? AND r.in_use = 1
          AND d.size <> d.record_number
          AND NOT EXISTS (SELECT 1 FROM mft_records b
                          WHERE b.record_number = d.size AND b.volume_letter = d.volume_letter)
    """, (volume_letter,)).fetchall()
    if LAST_MERGE_SKIPPED:
        logger.warning("%d extension record(s) on %s point at a base record that does not exist "
                       "(torn or reused records) - left unmerged: %s",
                       len(LAST_MERGE_SKIPPED), volume_letter,
                       ", ".join("%d->0x%x" % (e, b if isinstance(b, int) and b >= 0 else 0)
                                 for e, b in LAST_MERGE_SKIPPED[:10]))
    n = cur.execute("SELECT COUNT(*) FROM _ext").fetchone()[0]
    if not n:
        return 0
    cur.execute("CREATE INDEX temp._ext_i ON _ext(ext)")
    fn_start = (run_start_rowid or {}).get("mft_file_names") or 0
    da_start = (run_start_rowid or {}).get("mft_data_attributes") or 0
    if run_extensions is not None and seq_col:
        # This run's links: the extension's own names of its current sequence, or written by
        # this run, move - never what the record held as an ordinary file before. They take
        # the BASE's sequence: from here on they are the base record's names.
        cur.execute("""
            UPDATE mft_file_names
            SET mft_sequence_number = (SELECT b.mft_sequence_number FROM mft_records b
                                       WHERE b.record_number = (SELECT base FROM _ext
                                                                WHERE ext = mft_file_names.record_number)
                                         AND b.volume_letter = mft_file_names.volume_letter),
                record_number = (SELECT base FROM _ext WHERE ext = mft_file_names.record_number)
            WHERE volume_letter = ? AND record_number IN (SELECT ext FROM _ext)
              AND (rowid > ? OR mft_sequence_number IS (SELECT seq FROM _ext
                                                        WHERE ext = mft_file_names.record_number))
        """, (volume_letter, fn_start))
        cur.execute("""
            UPDATE mft_data_attributes
            SET record_number = (SELECT base FROM _ext WHERE ext = mft_data_attributes.record_number)
            WHERE volume_letter = ? AND data_type <> 'ExtensionOf' AND rowid > ?
              AND record_number IN (SELECT ext FROM _ext)
        """, (volume_letter, da_start))
    else:
        cur.execute("""
            UPDATE mft_file_names
            SET record_number = (SELECT base FROM _ext WHERE ext = mft_file_names.record_number)
            WHERE volume_letter = ? AND record_number IN (SELECT ext FROM _ext)
        """, (volume_letter,))
        cur.execute("""
            UPDATE mft_data_attributes
            SET record_number = (SELECT base FROM _ext WHERE ext = mft_data_attributes.record_number)
            WHERE volume_letter = ? AND data_type <> 'ExtensionOf'
              AND record_number IN (SELECT ext FROM _ext)
        """, (volume_letter,))
    # Set-based: one pass over each table joined to the (small) set of base
    # records. A lookup per base scanned every $FILE_NAME row each time - on a
    # drive with 47,860 extension records that was hours, not seconds.
    cur.execute("DROP TABLE IF EXISTS temp._bases")
    cur.execute("CREATE TEMP TABLE _bases (base INTEGER PRIMARY KEY)")
    cur.execute("INSERT OR IGNORE INTO _bases SELECT DISTINCT base FROM _ext")
    # A re-parse inserted the extension's rows again under the EXTENSION's
    # number (the earlier run's copies had already been moved to the base), so
    # the move above made them duplicates of what was stored. Removed again -
    # from THIS run's rows only, never from earlier ones.
    if run_start_rowid:
        for table, cols in _CHILD_COLUMNS.items():
            start = run_start_rowid.get(table) or 0
            if not start or table == "mft_standard_info":
                continue
            if table == "mft_file_names" and seq_col:
                # A case parsed before the sequence column holds the moved names with NULL there:
                # the earlier copy takes this run's sequence, and this run's copy goes below.
                others = " AND ".join("n.%s IS o.%s" % (c, c) for c in cols if c != "mft_sequence_number")
                cur.execute("""
                    UPDATE mft_file_names AS o
                    SET mft_sequence_number = (SELECT n.mft_sequence_number FROM mft_file_names n
                                               WHERE n.rowid > ? AND %s LIMIT 1)
                    WHERE o.rowid <= ? AND o.volume_letter = ? AND o.mft_sequence_number IS NULL
                      AND o.record_number IN (SELECT base FROM _bases)
                      AND EXISTS (SELECT 1 FROM mft_file_names n WHERE n.rowid > ? AND %s)
                """ % (others, others), (start, start, volume_letter, start))
            same = " AND ".join("o.%s IS %s.%s" % (c, table, c) for c in cols
                                if c in fn_cols or table != "mft_file_names")
            cur.execute("""
                DELETE FROM %s
                WHERE rowid > ? AND volume_letter = ? AND record_number IN (SELECT base FROM _bases)
                  AND EXISTS (SELECT 1 FROM %s o WHERE o.rowid <= ? AND o.record_number = %s.record_number
                              AND %s)""" % (table, table, table, same), (start, volume_letter, start))
            removed = cur.rowcount or 0
            if removed and tally is not None and table in tally.tables:
                t = tally.tables[table]
                t["inserted"] -= removed
                t["duplicates"] += removed
    rank = {3: 0, 1: 1, 0: 2}
    best = {}
    for base, name, ns in cur.execute("""
            SELECT f.record_number, f.file_name, f.namespace
            FROM mft_file_names f JOIN _bases b ON b.base = f.record_number
            WHERE f.volume_letter = ? AND f.file_name <> ''""", (volume_letter,)):
        try:
            r = rank.get(int(ns), 3)
        except (TypeError, ValueError):
            r = 3
        if base not in best or r < best[base][0]:
            best[base] = (r, name)
    sizes = dict(cur.execute("""
            SELECT d.record_number, MAX(d.size)
            FROM mft_data_attributes d JOIN _bases b ON b.base = d.record_number
            WHERE d.volume_letter = ? AND d.data_type = 'Default'
            GROUP BY d.record_number""", (volume_letter,)).fetchall())
    cur.executemany("""
        UPDATE mft_records SET file_name = ?, extension = ?
        WHERE record_number = ? AND volume_letter = ? AND (file_name IS NULL OR file_name = '')
    """, [(name, os.path.splitext(name)[1].lower().lstrip('.'), base, volume_letter)
          for base, (_r, name) in best.items()])
    cur.executemany("""
        UPDATE mft_records SET file_size = ?
        WHERE record_number = ? AND volume_letter = ? AND is_directory = 0
          AND COALESCE(file_size, 0) < ?
    """, [(size, base, volume_letter, size) for base, size in sizes.items() if size])
    conn.commit()
    return n


def _resume_start(state, volume_letter):
    """The first record to parse on this volume: 0, or one past the last record
    this parse already processed on THIS volume. Keyed by volume because record
    numbers are per volume; a shared counter skipped every volume after the
    first (VM F-R)."""
    done = state.get('last_processed_record_by_volume', {}).get(volume_letter, -1)
    return max(0, done + 1)


def _note_processed(state, volume_letter, record_num):
    """Record the last record processed on this volume, for _resume_start."""
    state.setdefault('last_processed_record_by_volume', {})[volume_letter] = record_num


def _custody_raw_read(volume_letter, reader, records, allocated_bytes):
    """The $MFT read off the raw volume, in the run's chain-of-custody record.

    There is no file to copy or hash - the bytes come from the volume device
    through the $MFT's own data runs - so the entry says how it was read and
    how much, rather than claiming a hash it does not have.
    """
    try:
        from utils import custody
        rec = custody.active()
        if rec is None:
            return
        letter = str(volume_letter).strip(":\\/")
        runs = len(getattr(getattr(reader, "runmap", None), "runs", None) or [])
        rec.add_source(r"\\.\%s:\$MFT" % letter, method="raw_disk", times={"size": allocated_bytes},
                       hash_source=False,
                       note="read from the raw volume through %d data run(s): %s records, %s bytes"
                            % (runs, format(records, ","), format(allocated_bytes, ",")))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# NTFS integrity: what the live volume says about itself (ntfs_integrity.py
# holds the rules; these only read). Each returns a plain dict and never
# raises - a fact that cannot be read is recorded as unavailable, with why.
# ---------------------------------------------------------------------------
FSCTL_QUERY_USN_JOURNAL = 0x000900F4
ERROR_JOURNAL_DELETE_IN_PROGRESS = 1178
ERROR_JOURNAL_NOT_ACTIVE = 1179


def live_usn_journal(handle):
    """D4's facts: FSCTL_QUERY_USN_JOURNAL on the open volume handle."""
    try:
        out = win32file.DeviceIoControl(handle, FSCTL_QUERY_USN_JOURNAL, None, 80)
        (jid, first, nxt, lowest, max_usn, max_size, delta) = struct.unpack_from('<7Q', bytes(out), 0)
        return {'available': True, 'state': 'active', 'journal_id': jid, 'first_usn': first,
                'next_usn': nxt, 'lowest_valid_usn': lowest, 'max_usn': max_usn,
                'max_size': max_size, 'allocation_delta': delta}
    except Exception as e:
        code = getattr(e, 'winerror', None) or (e.args[0] if getattr(e, 'args', None) else None)
        if code == ERROR_JOURNAL_NOT_ACTIVE:
            return {'available': True, 'state': 'not_active'}
        if code == ERROR_JOURNAL_DELETE_IN_PROGRESS:
            return {'available': True, 'state': 'delete_in_progress'}
        return {'available': False, 'error': str(e)}


def live_host_settings():
    """NtfsDisableLastAccessUpdate and the tunneling values, as context for
    the manifest (an absent value means the Windows default)."""
    out = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\FileSystem") as k:
            for name in ("NtfsDisableLastAccessUpdate", "MaximumTunnelEntries",
                         "MaximumTunnelEntryAgeInSeconds"):
                try:
                    out[name] = winreg.QueryValueEx(k, name)[0]
                except OSError:
                    out[name] = None
    except Exception as e:
        out['error'] = str(e)
    return out


def _fixed_record(volume_reader, number):
    raw = volume_reader.read_mft_record(number)
    from utils.ntfs_runs import fixup_stride
    usa_count = struct.unpack_from('<H', raw, 6)[0] if len(raw) >= 8 else 0
    fixed, _ok = apply_fixups(raw, fixup_stride(volume_reader.mft_record_size, usa_count))
    return fixed


def _metadata_stream(volume_reader, number, attr_type, name=''):
    """(read(offset, n), size, how) for one attribute of a metadata record -
    resident content or its data runs on the raw volume. ``name`` picks a
    named attribute ($Secure's $SDS stream, its $SII index)."""
    from utils.ntfs_runs import metadata_attribute
    cluster = volume_reader.sectors_per_cluster * volume_reader.bytes_per_sector
    content, runs, header = metadata_attribute(volume_reader._read_at, volume_reader.runmap,
                                               volume_reader.mft_record_size, cluster,
                                               number, attr_type, name)
    if content is not None:
        return (lambda o, n: content[o:o + n]), len(content), 'resident'
    if not runs or header is None:
        raise ValueError("record %d has no attribute 0x%X" % (number, attr_type))
    rm = RunMap(runs, cluster)
    size = header['data_size']

    def read(o, n):
        # Raw volume reads are whole sectors: round the request out, then cut.
        sec = volume_reader.bytes_per_sector
        lo = o - o % sec
        hi = o + n
        hi += (-hi) % sec
        data = read_stream(volume_reader._read_at, rm, lo, hi - lo)
        return data[o - lo:o - lo + n]
    return read, size, '%d data run(s)' % len(runs)


def live_logfile(volume_reader):
    """D3 / D5's facts: $LogFile (record 2) read through its data runs."""
    try:
        from logfile_restart import scan_logfile, summary
        read, size, how = _metadata_stream(volume_reader, 2, NTFSConstants.ATTR_DATA)
        s = summary(scan_logfile(read, size))
        s['read'] = how
        return s
    except Exception as e:
        return {'available': False, 'error': str(e)}


def live_secure_owners(volume_reader):
    """The volume's $Secure (record 9) read raw: {security_id: owner} through
    the $SII index, each checked against its $SDS entry (ntfs_secure). Returns
    (owners, note); owners is {} when it cannot be read, and the note says why."""
    try:
        import ntfs_secure
        sds_read, sds_size, how = _metadata_stream(volume_reader, ntfs_secure.SECURE_RECORD,
                                                   NTFSConstants.ATTR_DATA, ntfs_secure.SDS_NAME)
        try:
            root_read, root_size, _h = _metadata_stream(
                volume_reader, ntfs_secure.SECURE_RECORD, ntfs_secure.ATTR_INDEX_ROOT,
                ntfs_secure.SII_NAME)
            root = root_read(0, root_size)
        except Exception:
            root = None
        try:
            alloc_read, alloc_size, _h = _metadata_stream(
                volume_reader, ntfs_secure.SECURE_RECORD, ntfs_secure.ATTR_INDEX_ALLOCATION,
                ntfs_secure.SII_NAME)
        except Exception:
            alloc_read, alloc_size = None, 0
        sii = ntfs_secure.sii_entries(root, alloc_read, alloc_size)
        owners = ntfs_secure.owners(sds_read, sds_size, sii)
        return owners, "$SDS %d bytes (%s), %d $SII entries, %d owners" % (
            sds_size, how, len(sii), len(owners))
    except Exception as e:
        return {}, "not read: %s" % e


def live_mft_bitmap(volume_reader):
    """D29's input: the $MFT's own $BITMAP (record 0), one bit per record.
    Returns (bytes or None, note)."""
    try:
        read, size, how = _metadata_stream(volume_reader, 0, NTFSConstants.ATTR_BITMAP)
        return read(0, size), "read from the raw volume (%s, %d bytes)" % (how, size)
    except Exception as e:
        return None, "not read: %s" % e


def volume_object_id(fixed_rec3):
    """The $Volume record's $OBJECT_ID (record 3), as a GUID string or None."""
    try:
        from utils.ntfs_runs import attribute_stream
        content, _runs, _h = attribute_stream(fixed_rec3, NTFSConstants.ATTR_OBJECT_ID)
        if content and len(content) >= 16:
            return ObjectIdParser._format_guid(content[:16])
    except Exception:
        pass
    return None


def _open_integrity_run(volume_letter, volume_reader, record_count, case_dir, db_connection,
                        options=None):
    """The NTFS integrity checks and delta parse for one live volume, started
    (ntfs_integrity.IntegrityRun) - or None, with the reason logged and put
    in custody, when they cannot start. A parse never fails because of them.
    ``options``: a caller's own settings, key and map folder
    (ntfs_integrity.check_options), None for Settings."""
    try:
        from ntfs_integrity import IntegrityRun, run_kwargs
        from ntfs_digest_map import runlist_hash
        try:
            objid = volume_object_id(_fixed_record(volume_reader, 3))
        except Exception:
            objid = None
        identity = {'source': 'live', 'label': volume_letter,
                    'serial': '%016X' % getattr(volume_reader, 'volume_serial', 0),
                    'volume_object_id': objid,
                    'runlist_hash': runlist_hash(getattr(volume_reader.runmap, 'runs', None))}
        run = IntegrityRun(volume=volume_letter, source='live', case_dir=case_dir,
                           record_size=volume_reader.mft_record_size, record_count=record_count,
                           identity=identity, reread=volume_reader.read_mft_record,
                           source_path=r"\\.\%s:\$MFT" % volume_letter, **run_kwargs(options))
        pre = {'usn': live_usn_journal(volume_reader.handle), 'host_settings': live_host_settings()}
        if run.on['ntfs_integrity_lsn_checks'] or run.on['ntfs_integrity_logfile_continuity'] \
                or run.need_map:
            pre['logfile'] = live_logfile(volume_reader)
        run.begin(db_connection, pre)
        return run
    except Exception as e:
        logger.warning(f"NTFS integrity checks unavailable on {volume_letter}: ({e}); "
                       f"parsing every record without them")
        try:
            from utils import custody as _custody
            _custody.ledger(case_dir, "mft baseline reset", volume=volume_letter,
                            reason="integrity_unavailable", error=str(e))
            _custody.warn("NTFS integrity checks did not run on %s: %s" % (volume_letter, e))
        except Exception:
            pass
        return None


def open_file_integrity_run(volume_label, mft_path, record_size, record_count, case_dir,
                            db_connection, options=None):
    """The integrity checks and delta parse for a $MFT copied out as a file
    (offline_MFTClaw, an image's extracted $MFT). What a file copy cannot say
    is recorded as unavailable: the USN journal's state and the $MFT bitmap
    live elsewhere on the volume. A $LogFile beside the $MFT is read when
    the collection brought one. None when the checks cannot start."""
    try:
        from ntfs_integrity import IntegrityRun, run_kwargs
        from ntfs_digest_map import runlist_hash
        from utils.ntfs_runs import unnamed_data_runs, fixup_stride
        runs, objid = None, None
        with open(mft_path, 'rb') as fh:
            rec0 = fh.read(record_size)
            fh.seek(3 * record_size)
            rec3 = fh.read(record_size)
        for raw, which in ((rec0, 0), (rec3, 3)):
            if raw[:4] != b'FILE':
                continue
            fixed, _ok = apply_fixups(raw, fixup_stride(record_size, struct.unpack_from('<H', raw, 6)[0]))
            if which == 0:
                runs = unnamed_data_runs(fixed)[0]
            else:
                objid = volume_object_id(fixed)
        identity = {'source': 'file', 'label': volume_label, 'serial': None,
                    'volume_object_id': objid, 'runlist_hash': runlist_hash(runs)}
        run = IntegrityRun(volume=volume_label, source='file', case_dir=case_dir,
                           record_size=record_size, record_count=record_count,
                           identity=identity, reread=None, source_path=mft_path,
                           **run_kwargs(options))
        pre = {'usn': {'available': False, 'note': 'a $MFT file copy does not carry the '
                                                   'USN journal state'}}
        logfile = os.path.join(os.path.dirname(os.path.abspath(mft_path)), '$LogFile')
        if os.path.isfile(logfile):
            from logfile_restart import scan_logfile_path, summary
            pre['logfile'] = summary(scan_logfile_path(logfile))
            pre['logfile']['read'] = logfile
        else:
            pre['logfile'] = {'available': False, 'note': 'no $LogFile beside the $MFT copy'}
        run.begin(db_connection, pre)
        return run
    except Exception as e:
        logger.warning(f"NTFS integrity checks unavailable for {mft_path}: ({e}); "
                       f"parsing every record without them")
        try:
            from utils import custody as _custody
            _custody.ledger(case_dir, "mft baseline reset", volume=volume_label,
                            reason="integrity_unavailable", error=str(e))
        except Exception:
            pass
        return None


def integrity_result(run, manifest):
    """What a caller with its own ledger and its own copy of the chain needs
    from one volume's run (Crow-Eye Sentinel's agent, for one): where
    the map is and whether it waits for ntfs_integrity.commit_map, the
    chain, the manifest, and every custody line the run wrote."""
    m = manifest.get('map') or {}
    return {'map_file': m.get('file'), 'map_pending': bool(m.get('pending')),
            'map_saved_as': m.get('saved_as'),
            'chain': manifest.get('chain'), 'prev_chain': manifest.get('prev_chain'),
            'manifest': manifest, 'custody': list(getattr(run, 'custody_events', []))}


def finish_file_integrity_run(run, db_manager):
    post = {'logfile': run.facts.get('pre', {}).get('logfile'),
            'bitmap': None,
            'bitmap_note': 'a $MFT file copy does not carry the $MFT:$BITMAP (it is in record 0 '
                           'as a non-resident attribute, on the volume)'}
    return run.finish(db_manager.connection, post, db_manager.insert_integrity_findings)


def _finish_integrity_run(run, volume_reader, db_manager):
    """After the parse: the facts read after the records ($LogFile's highest
    LSN must be read AFTER them for D3), then findings, map and manifest."""
    post = {}
    try:
        if run.on['ntfs_integrity_lsn_checks'] or run.on['ntfs_integrity_logfile_continuity']:
            post['logfile'] = live_logfile(volume_reader)
        if run.on['ntfs_integrity_structural'] or run.on['ntfs_integrity_wipe_detect']:
            post['bitmap'], post['bitmap_note'] = live_mft_bitmap(volume_reader)
            # A mismatch on a live volume is judged again on a fresh read.
            post['reread_bitmap'] = lambda: live_mft_bitmap(volume_reader)[0]
        post['usn'] = live_usn_journal(volume_reader.handle)
    except Exception as e:
        logger.warning(f"NTFS integrity facts after the read: {e}")
    return run.finish(db_manager.connection, post, db_manager.insert_integrity_findings)


class VolumeReader:
    """Handles raw volume access for MFT reading"""
    
    def __init__(self, volume_letter: str):
        self.volume_letter = volume_letter.upper()
        self.volume_path = f"\\\\.\\{self.volume_letter}:"
        self.handle = None
        self.bytes_per_sector = 512
        self.sectors_per_cluster = 8
        self.mft_lcn = 0
        self.mft_record_size = 1024
        
        if not HAS_WIN32:
            raise VolumeAccessError("win32 modules not available")
    
    def open(self):
        """Open volume for reading"""
        try:
            self.handle = win32file.CreateFile(
                self.volume_path,
                win32con.GENERIC_READ,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                None,
                win32con.OPEN_EXISTING,
                0,
                None
            )
            
            # Read boot sector to get MFT location
            self._parse_boot_sector()
            self._load_mft_runs()
            logger.info(f"Opened volume {self.volume_letter}: successfully")
            
        except Exception as e:
            raise VolumeAccessError(f"Failed to open volume {self.volume_letter}: {e}")
    
    def _parse_boot_sector(self):
        """Parse NTFS boot sector to get MFT information"""
        try:
            # Read boot sector
            boot_sector = self._read_sectors(0, 1)
            
            if len(boot_sector) < 512:
                raise VolumeAccessError("Failed to read boot sector")
            
            # Verify NTFS signature
            if boot_sector[3:11] != NTFSConstants.SIGNATURE:
                raise VolumeAccessError("Not an NTFS volume")
            
            # Parse boot sector fields
            self.bytes_per_sector = struct.unpack('<H', boot_sector[11:13])[0]
            self.sectors_per_cluster = struct.unpack('<B', boot_sector[13:14])[0]
            
            # Get MFT cluster location
            mft_cluster = struct.unpack('<Q', boot_sector[48:56])[0]
            self.mft_lcn = mft_cluster
            # The volume serial number (0x48): part of the digest map's identity.
            self.volume_serial = struct.unpack('<Q', boot_sector[0x48:0x50])[0]
            
            # Calculate MFT record size
            clusters_per_record = struct.unpack('<b', boot_sector[64:65])[0]
            if clusters_per_record > 0:
                self.mft_record_size = clusters_per_record * self.sectors_per_cluster * self.bytes_per_sector
            else:
                self.mft_record_size = 1 << (-clusters_per_record)
            
            logger.debug(f"MFT located at cluster {self.mft_lcn}, record size {self.mft_record_size}")
            
        except struct.error as e:
            raise VolumeAccessError(f"Failed to parse boot sector: {e}")
    
    def _read_sectors(self, sector: int, count: int) -> bytes:
        """Read sectors from volume"""
        if not self.handle:
            raise VolumeAccessError("Volume not opened")
        
        try:
            offset = sector * self.bytes_per_sector
            win32file.SetFilePointer(self.handle, offset, win32con.FILE_BEGIN)
            
            bytes_to_read = count * self.bytes_per_sector
            _, data = win32file.ReadFile(self.handle, bytes_to_read)
            
            return data
        except Exception as e:
            raise VolumeAccessError(f"Failed to read sectors {sector}-{sector+count-1}: {e}")
    
    def _read_at(self, disk_offset: int, length: int) -> bytes:
        """Read ``length`` bytes at a byte offset of the volume. Both are
        sector multiples here (cluster starts, record-aligned offsets)."""
        win32file.SetFilePointer(self.handle, disk_offset, win32con.FILE_BEGIN)
        _, data = win32file.ReadFile(self.handle, length)
        return data

    def _load_mft_runs(self):
        """Map the whole $MFT through its own data runs (record 0's $DATA).

        The $MFT is fragmented on any volume that has been used for a while;
        record N is NOT at ``mft_lcn*cluster + N*record_size`` once N passes
        the first fragment. Without this, 3.1 of 3.3 million records on one
        C: drive read unrelated clusters and were dropped as "not FILE".
        """
        cluster = self.sectors_per_cluster * self.bytes_per_sector
        self.runmap = None
        self.mft_data_size = 0
        self.mft_allocated_size = 0
        try:
            self.runmap, self.mft_data_size, self.mft_allocated_size = mft_layout(
                self._read_at, self.mft_lcn, cluster, self.mft_record_size)
            logger.info(f"$MFT on {self.volume_letter}: {len(self.runmap.runs)} data run(s), "
                        f"{self.mft_data_size:,} bytes "
                        f"({self.mft_data_size // self.mft_record_size:,} records)")
        except Exception as e:
            # Fall back to one contiguous run from mft_lcn: right for the first
            # fragment, and said out loud so a short parse is explained.
            logger.warning(f"Could not read the $MFT's data runs on {self.volume_letter}: ({e}); "
                           f"reading it as one contiguous run - records past the first "
                           f"fragment will be missing")
            self.runmap = RunMap([(0, self.mft_lcn, 1 << 40)], cluster)

    def read_mft_records(self, first_record: int, count: int) -> bytes:
        """Read ``count`` consecutive MFT records in as few reads as the runs
        allow (one per fragment touched). Holes read as zeros."""
        try:
            return read_stream(self._read_at, self.runmap,
                               first_record * self.mft_record_size,
                               count * self.mft_record_size)
        except Exception as e:
            raise VolumeAccessError(
                f"Failed to read MFT records {first_record}-{first_record + count - 1}: {e}")

    def read_mft_record(self, record_number: int) -> bytes:
        """Read a specific MFT record"""
        return self.read_mft_records(record_number, 1)
    
    def is_valid_file_record(self, record_data: bytes) -> bool:
        """Validate if record data contains a valid FILE record signature
        
        Args:
            record_data: Raw MFT record data
            
        Returns:
            True if record has valid FILE signature and basic structure
        """
        if len(record_data) < 48:  # Minimum size for MFT record header
            return False
            
        # Check FILE signature
        if record_data[0:4] != NTFSConstants.MFT_RECORD_SIGNATURE:
            return False
            
        try:
            # Additional validation: check if fixup array offset is reasonable
            fixup_offset = struct.unpack('<H', record_data[4:6])[0]
            if fixup_offset < 48 or fixup_offset >= len(record_data):
                return False
                
            # Check if first attribute offset is reasonable
            attr_offset = struct.unpack('<H', record_data[20:22])[0]
            if attr_offset < 48 or attr_offset >= len(record_data):
                return False
                
            return True
            
        except (struct.error, IndexError):
            return False
    
    def scan_slack_space_records(self, logical_records: int, allocated_records: int) -> List[int]:
        """Scan for valid FILE records in slack space beyond logical EOF
        
        Args:
            logical_records: Number of records in logical MFT size
            allocated_records: Number of records in allocated MFT size
            
        Returns:
            List of record numbers that contain valid FILE signatures in slack space
        """
        slack_records = []
        
        if allocated_records <= logical_records:
            return slack_records
            
        logger.info(f"Scanning {allocated_records - logical_records:,} potential slack space records...")
        
        for record_num in range(logical_records, allocated_records):
            try:
                record_data = self.read_mft_record(record_num)
                
                if self.is_valid_file_record(record_data):
                    slack_records.append(record_num)
                    logger.debug(f"Found valid FILE record in slack space: {record_num}")
                    
            except Exception as e:
                logger.debug(f"Error reading slack space record {record_num}: {e}")
                continue
                
        if slack_records:
            logger.info(f"Found {len(slack_records):,} valid FILE records in slack space")
        else:
            logger.info("No valid FILE records found in slack space")
            
        return slack_records
    
    def get_mft_size(self) -> Tuple[int, int, int, int]:
        """Get the size of the MFT in records and bytes
        
        Returns:
            Tuple[logical_records, logical_bytes, allocated_records, allocated_bytes]
            - logical_*: Size reported in MFT record (official EOF)
            - allocated_*: Full allocated clusters (may contain slack space records)
        """
        try:
            # The sizes come with the data runs when those were read.
            if getattr(self, 'mft_data_size', 0):
                rs = self.mft_record_size
                return (self.mft_data_size // rs, self.mft_data_size,
                        self.mft_allocated_size // rs, self.mft_allocated_size)
            # Try to read MFT record 0 (MFT itself) if volume is opened
            if hasattr(self, 'handle') and self.handle:
                mft_record = self.read_mft_record(0)
                
                # Parse MFT record to find DATA attribute (its data runs
                # can cross a fixup position like anything else in a record)
                mft_record, _ok = apply_fixups(mft_record)
                if len(mft_record) >= 48:
                    # Verify record signature
                    if mft_record[0:4] == NTFSConstants.MFT_RECORD_SIGNATURE:
                        # Parse attributes to find DATA attribute
                        attr_offset = struct.unpack('<H', mft_record[20:22])[0]
                        logical_size = 0
                        allocated_size = 0
                        
                        while attr_offset < len(mft_record) - 4:
                            attr_type = struct.unpack('<I', mft_record[attr_offset:attr_offset+4])[0]
                            
                            if attr_type == 0xFFFFFFFF:  # End marker
                                break
                                
                            if attr_type == NTFSConstants.ATTR_DATA:  # DATA attribute
                                # Parse DATA attribute to get MFT sizes
                                attr_length = struct.unpack('<I', mft_record[attr_offset+4:attr_offset+8])[0]
                                non_resident = struct.unpack('<B', mft_record[attr_offset+8:attr_offset+9])[0]
                                
                                if non_resident == 0:  # Resident
                                    content_size = struct.unpack('<I', mft_record[attr_offset+16:attr_offset+20])[0]
                                    logical_size = allocated_size = content_size
                                else:  # Non-resident
                                    if attr_offset + 48 <= len(mft_record):
                                        # Get both logical and allocated sizes
                                        logical_size = struct.unpack('<Q', mft_record[attr_offset+48:attr_offset+56])[0]
                                        allocated_size = struct.unpack('<Q', mft_record[attr_offset+40:attr_offset+48])[0]
                                break
                            
                            attr_length = struct.unpack('<I', mft_record[attr_offset+4:attr_offset+8])[0]
                            if attr_length == 0:
                                break
                            attr_offset += attr_length
                        
                        # Calculate number of records for both sizes
                        if allocated_size > 0:
                            logical_records = logical_size // self.mft_record_size
                            allocated_records = allocated_size // self.mft_record_size
                            

                            
                            if allocated_records > logical_records:
                                slack_records = allocated_records - logical_records
                                logger.info(f"Potential slack space records: {slack_records:,}")
                            
                            return logical_records, logical_size, allocated_records, allocated_size
            
            # Fallback: Use a more realistic estimate based on typical NTFS volumes
            # Modern NTFS volumes can have millions of records
            # Use 2 million as a safer upper bound to ensure we don't miss records
            fallback_records = 2000000
            fallback_bytes = fallback_records * self.mft_record_size
            logger.warning(f"Using fallback MFT size estimate: {fallback_records:,} records")
            return fallback_records, fallback_bytes, fallback_records, fallback_bytes
                
        except Exception as e:
            logger.debug(f"Failed to get MFT size: {e}")
            # Fallback: Use a more realistic estimate
            fallback_records = 2000000
            fallback_bytes = fallback_records * self.mft_record_size
            logger.warning(f"Using fallback MFT size estimate: {fallback_records:,} records")
            return fallback_records, fallback_bytes, fallback_records, fallback_bytes
    
    def get_file_count_estimate(self) -> int:
        """Estimate number of files based on MFT usage"""
        try:
            logical_records, _, allocated_records, _ = self.get_mft_size()
            # Use allocated records for estimate since we'll parse the full allocated space
            # Typically 60-80% of MFT records are in use
            return int(allocated_records * 0.7)
        except Exception:
            return 70000  # Default estimate
    
    def close(self):
        """Close volume handle"""
        if self.handle:
            try:
                win32file.CloseHandle(self.handle)
            except Exception:
                pass
            finally:
                self.handle = None





class MFTParser:
    """Main MFT parser class with enhanced architecture"""
    
    def __init__(self, config: MFTClawConfig):
        self.config = config
        self.db_manager = DatabaseManager(config)
        self.attr_registry = AttributeParserRegistry()
        # A caller's NTFS integrity options (main(integrity=...)), None for Settings.
        self.integrity_options = None
        
        # Current volume being processed (for cleanup purposes)
        self.current_volume_letter = None
        
        # Statistics
        self.stats = {
            'total_records': 0,
            'processed_records': 0,
            'total_mft_size_bytes': 0,
            'parsed_data_size_bytes': 0,
            'estimated_file_count': 0,
            'in_use_records': 0,
            'directory_records': 0,
            'file_records': 0,
            'ads_records': 0,
            'errors': 0
        }
        
        # Initialize processing state
        self.state = {
            'start_time': None,
            'volumes_processed': []
        }
        
        # Initialize timer variables
        self.parsing_start_time = None
        self.volume_start_time = None
        
        self._setup_logging()
    
    def _setup_logging(self):
        """Configure logging for the parser.

        Every parser instance used to add a fresh file handler (and console
        handler) to the module logger and never remove them, so the second
        parse in one session wrote each line twice, the third three times,
        and the first run's file was never closed. The previous instance's
        handlers are taken off first.
        """
        log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        for old in getattr(MFTParser, "_installed_handlers", []):
            for lg in (logger, logging.getLogger(__name__ + ".file_only")):
                lg.removeHandler(old)
            try:
                old.close()
            except Exception:
                pass
        MFTParser._installed_handlers = []
        
        # Configure file logging
        file_handler = logging.FileHandler(
            os.path.join(self.config.output_directory, self.config.log_file)
        )
        file_handler.setLevel(self.config.log_level.value)
        file_handler.setFormatter(logging.Formatter(log_format))
        
        # Configure console logging
        if self.config.enable_console_logging:
            console_handler = logging.StreamHandler()
            console_handler.setLevel(self.config.log_level.value)
            console_handler.setFormatter(logging.Formatter(log_format))
            logger.addHandler(console_handler)
        
        logger.addHandler(file_handler)
        logger.setLevel(self.config.log_level.value)
        MFTParser._installed_handlers.append(file_handler)
        if self.config.enable_console_logging:
            MFTParser._installed_handlers.append(console_handler)
        
        # A quieter channel for errors raised mid-parse, so they do not shred the
        # progress bar on the console. It keeps its own file handler and now
        # PROPAGATES: `propagate = False` made every line written through it
        # invisible to the case log by construction, which is the opposite of
        # what a file-only error channel is for. The console noise it was
        # avoiding comes from the root StreamHandler, not from propagation.
        #
        # Named under this module rather than the global 'file_only', which any
        # other component could have grabbed by the same name.
        self.file_logger = logging.getLogger(__name__ + ".file_only")
        self.file_logger.setLevel(logging.DEBUG)
        self.file_logger.addHandler(file_handler)
    
    def _format_elapsed_time(self, start_time: float) -> str:
        """Format elapsed time in human-readable format"""
        if start_time is None:
            return "00:00:00"
        
        elapsed = time.time() - start_time
        hours = int(elapsed // 3600)
        minutes = int((elapsed % 3600) // 60)
        seconds = int(elapsed % 60)
        
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    def parse_volume(self, volume_letter: str) -> bool:
        """Parse MFT from a specific volume"""
        logger.info(f"Starting MFT parsing for volume {volume_letter}:")
        
        # Set current volume for cleanup purposes
        self.current_volume_letter = volume_letter
        
        # Start timer for this volume
        self.volume_start_time = time.time()
        # Progress is per volume: the record count runs across the whole parse,
        # so the second volume read 16580% against its own total (VM F-R).
        self._volume_base = self.stats['processed_records']
        self._last_logged_milestone = 0
        if self.parsing_start_time is None:
            self.parsing_start_time = time.time()
        
        volume_reader = None
        try:
            # Check if volume already processed
            if volume_letter in self.state.get('volumes_processed', []):
                logger.info(f"Volume {volume_letter}: already processed, skipping")
                return True
            
            # Open volume
            volume_reader = VolumeReader(volume_letter)
            volume_reader.open()
            
            # Get MFT size and file count estimates
            logical_records, logical_bytes, allocated_records, allocated_bytes = volume_reader.get_mft_size()
            file_count_estimate = volume_reader.get_file_count_estimate()
            
            # Use allocated size for comprehensive parsing (includes slack space)
            self.stats['logical_records'] = logical_records
            self.stats['logical_mft_size_bytes'] = logical_bytes
            self.stats['total_records'] = allocated_records
            self.stats['total_mft_size_bytes'] = allocated_bytes
            self.stats['estimated_file_count'] = file_count_estimate
            _custody_raw_read(volume_letter, volume_reader, logical_records, allocated_bytes)

            # NTFS integrity checks + delta parse (ntfs_integrity.py): every
            # record is still read and digested; on a re-parse of this volume
            # in this case only the records that changed are parsed. None when
            # they cannot start - then every record is parsed, as before.
            case_dir = os.path.dirname(os.path.abspath(self.config.output_directory))
            integrity = _open_integrity_run(volume_letter, volume_reader, logical_records,
                                            case_dir, self.db_manager.connection,
                                            options=self.integrity_options)
            if integrity is not None:
                logger.info(f"[MFT] {volume_letter}: {integrity.mode} parse"
                            + (f" ({integrity.reason})" if integrity.reason else
                               " - only records changed since the last parse are parsed"))


            
            # Scan for slack space records if allocated size is larger than logical size
            slack_space_records = []
            if allocated_records > logical_records:
                slack_records_count = allocated_records - logical_records
                logger.info(f"Scanning {slack_records_count:,} potential slack space records for deleted evidence...")
                slack_space_records = volume_reader.scan_slack_space_records(logical_records, allocated_records)
                
                if slack_space_records:
                    logger.info(f"Found {len(slack_space_records):,} valid FILE records in slack space - these may contain deleted evidence!")
                    self.stats['slack_space_records_found'] = len(slack_space_records)
            
            # Parse MFT records with optimized batch processing
            # Parse logical records first, then slack space records
            # Per volume (VM F-R). One counter for the whole parse left the
            # first volume's last record - a slack-space number, past its
            # logical end - as the start of the next, so every volume after
            # the first parsed nothing and still reported success.
            start_record = _resume_start(self.state, volume_letter)
            
            # Determine which records to parse: the logical records, then the
            # slack space records beyond logical EOF. A range and the slack
            # list chained, not one list: a list of every record number was
            # 3.3 million ints, about 120 MB held for the whole parse.
            logical = range(start_record, logical_records) \
                if start_record < logical_records else range(0)
            records_to_parse = itertools.chain(logical, slack_space_records)
            total_records_to_parse = len(logical) + len(slack_space_records)
            logger.info(f"Will parse {total_records_to_parse:,} total records ({logical_records - start_record:,} logical + {len(slack_space_records):,} slack space)")
            
            # Initialize path cache and batch containers
            if not hasattr(self, '_path_cache'):
                self._path_cache = {}
            
            batch_records = []
            # One insert + commit per batch: the 1,000 cap made a commit per
            # 1,000 records a tenth of the parse (the offline path uses 10,000).
            batch_size = self.config.batch_size

            # A load large next to what the tables already hold builds the
            # secondary indexes once at the end instead of row by row - kept
            # up per row they made each batch slower than the last (9m47s for
            # 3.3 M records; the same rows load in about half the insert time
            # with them suspended). The same rule as the offline path.
            db = self.db_manager
            try:
                existing = db.connection.execute("SELECT MAX(rowid) FROM mft_records").fetchone()[0] or 0
            except Exception:
                existing = 0
            suspended = []
            if total_records_to_parse >= 50000 and total_records_to_parse * 2 >= existing:
                suspended = db.suspend_secondary_indexes()

            # Read in 1 MB chunks of consecutive records (one read per fragment
            # touched) instead of one 1 KB read per record: a raw volume read
            # costs about the same for 1 KB as for 1 MB.
            rec_size = volume_reader.mft_record_size
            chunk_records = max(1, (1 << 20) // rec_size)
            chunk_first, chunk_data = -1, b''
            self.stats['not_file_records'] = 0
            self.stats.setdefault('unchanged_records', 0)
            want = None                 # records of this chunk to parse (None: all)
            done_before = 0             # records parsed by the workers (progress offset)

            try:
                workers = mft_parse_workers(len(logical))
                if workers and len(logical):
                    logger.info(f"Parsing {len(logical):,} records on {workers} worker processes")
                    big = max(1, (4 << 20) // rec_size)       # 4 MB reads for the workers

                    def _live_chunks():
                        rn = logical.start
                        while rn < logical.stop:
                            n = min(big, logical.stop - rn)
                            yield rn, volume_reader.read_mft_records(rn, n)
                            rn += n

                    def _on_chunk(first, n, parsed, counts):
                        nonlocal done_before
                        counts = counts or {}
                        self.stats['parsed_data_size_bytes'] += 1024 * parsed
                        for key in ('in_use_records', 'directory_records', 'file_records',
                                    'ads_records', 'not_file_records', 'unchanged_records'):
                            self.stats[key] = self.stats.get(key, 0) + counts.get(key, 0)
                        self.stats['deleted_records'] = (self.stats.get('deleted_records', 0)
                                                         + counts.get('deleted_records', 0))
                        self.stats['processed_records'] += n
                        done_before += n
                        _note_processed(self.state, volume_letter, first + n - 1)
                        self._report_progress(done_before / total_records_to_parse * 100,
                                              first + n - 1, total_records_to_parse)

                    _parsed, integrity = parse_chunks_parallel(
                        _live_chunks(), volume_letter, rec_size, self.db_manager, batch_size,
                        workers, on_chunk=_on_chunk, integrity=integrity)
                    records_to_parse = iter(slack_space_records)
                for i, record_num in enumerate(records_to_parse, done_before):
                    try:
                        # Read and parse record
                        if not (chunk_first <= record_num < chunk_first + len(chunk_data) // rec_size):
                            if record_num < logical_records:
                                n = min(chunk_records, logical_records - record_num)
                            else:
                                n = 1
                            chunk_first = record_num
                            chunk_data = volume_reader.read_mft_records(record_num, n)
                            want = None
                            if integrity is not None and record_num < logical_records:
                                try:
                                    want = integrity.scan_chunk(record_num, chunk_data, n)
                                except Exception as e:
                                    # From here on every record is parsed, and no
                                    # map is written (it would be incomplete).
                                    logger.error(f"NTFS integrity scan stopped at record "
                                                 f"{record_num}: {e}; parsing every record")
                                    integrity, want = None, None
                        pos = (record_num - chunk_first) * rec_size
                        raw_record = chunk_data[pos:pos + rec_size]
                        if raw_record[:4] not in (b'FILE', b'BAAD'):
                            # Never-used slot (zeros) or a hole: nothing to parse.
                            self.stats['not_file_records'] += 1
                        if want is not None and record_num not in want:
                            # Unchanged since the last parse: its rows are in
                            # the case already.
                            mft_record = None
                            self.stats['unchanged_records'] += 1
                        else:
                            if integrity is not None:
                                raw_record = integrity.replacement(record_num) or raw_record
                            mft_record = self._parse_mft_record(record_num, volume_letter, raw_record)

                        if mft_record:
                            # Add to batch for bulk processing
                            batch_records.append(mft_record)

                            # Update statistics
                            self._update_statistics(mft_record)

                        self.stats['processed_records'] += 1
                        _note_processed(self.state, volume_letter, record_num)

                        # Process batch when full
                        if len(batch_records) >= batch_size:
                            self._process_record_batch(batch_records)
                            batch_records.clear()
                            self.db_manager.commit()

                        # Less frequent progress reporting for better performance
                        if self.stats['processed_records'] % 500 == 0:
                            progress_pct = (i + 1) / total_records_to_parse * 100
                            self._report_progress(progress_pct, record_num, total_records_to_parse)

                    except Exception as e:
                        self.file_logger.error(f"Error processing record {record_num}: {e}")
                        self.stats['errors'] += 1
                        continue

                # Process remaining records in batch
                if batch_records:
                    self._process_record_batch(batch_records)

                # Final commit and progress report
                self.db_manager.commit()
            finally:
                # Always - a failed parse too: indexes dropped for the bulk
                # load must not stay dropped (the merge below and the
                # correlator read through them).
                if suspended:
                    logger.info(f"Building indexes ({', '.join(suspended)})...")
                    try:
                        db.connection.rollback()        # nothing half-written holds the lock
                        db.restore_secondary_indexes()
                    except Exception as e:
                        logger.error(f"Could not rebuild the MFT indexes: {e}")
            self._report_progress()  # Final progress update
            print()  # Add newline after progress bar
            logger.info(f"{self.stats.get('not_file_records', 0):,} of {total_records_to_parse:,} "
                        f"MFT slots hold no FILE record (never used, or zeroed)")
            merged = merge_extension_records(
                self.db_manager.connection, volume_letter, self.db_manager.child_start_rowid,
                self.db_manager.tally,
                run_extensions=getattr(self.db_manager, "run_extensions", {}).get(volume_letter, {}))
            if merged:
                logger.info(f"Merged {merged:,} extension record(s) into their base records")
            if LAST_MERGE_SKIPPED:
                self.stats.setdefault('extension_records_skipped', 0)
                self.stats['extension_records_skipped'] += len(LAST_MERGE_SKIPPED)
                try:
                    from utils import custody as _custody
                    _custody.warn("MFT %s: %d extension record(s) point at a base record that does "
                                  "not exist (torn or reused records) and were left unmerged."
                                  % (volume_letter, len(LAST_MERGE_SKIPPED)))
                except Exception:
                    pass

            # Who owns each file: $Secure's descriptors, one row per
            # security_id. Read on every parse, delta or full - it is small,
            # and the per-record security_id is already in the digest.
            secure, note = live_secure_owners(volume_reader)
            try:
                import ntfs_secure
                written = self.db_manager.insert_secure_owners(volume_letter, secure,
                                                               ntfs_secure.live_lookup)
                self.stats['secure_owners'] = self.stats.get('secure_owners', 0) + len(secure)
                logger.info(f"[MFT] {volume_letter}: $Secure - {note}; {written:,} new")
            except Exception as e:
                logger.error(f"$Secure owners on {volume_letter} not stored: {e}")

            if integrity is not None:
                try:
                    manifest = _finish_integrity_run(integrity, volume_reader, self.db_manager)
                    self._note_integrity(volume_letter, integrity, manifest)
                except Exception as e:
                    logger.error(f"NTFS integrity checks on {volume_letter} did not finish: {e}")

            # Mark volume as processed
            if 'volumes_processed' not in self.state:
                self.state['volumes_processed'] = []
            self.state['volumes_processed'].append(volume_letter)
            
            logger.info(f"Completed parsing volume {volume_letter}:")
            return True
            
        except Exception as e:
            self.stats['errors'] += 1
            logger.error(f"Failed to parse volume {volume_letter}: {e}")
            print(f"{COLOR_ERROR}ERROR: Failed to parse volume {volume_letter}: {e}{COLOR_RESET}")
            import traceback
            traceback.print_exc()
            return False
        finally:
            if volume_reader:
                volume_reader.close()
    
    def _note_integrity(self, volume_letter, run, manifest):
        """The integrity run's outcome in the stats, the log and the result."""
        c = manifest.get('counts') or {}
        found = manifest.get('findings') or {}
        changed = c.get('semantic_changed', 0) + c.get('new_since_last_parse', 0)
        entry = {'volume': volume_letter, 'mode': run.mode, 'reason': run.reason,
                 'records_read': c.get('records_read', 0),
                 'records_parsed': changed if run.mode == 'delta' else c.get('records_read', 0),
                 'findings': sum(found.values()), 'findings_written': c.get('findings_written', 0),
                 'manifest_id': manifest.get('manifest_id'),
                 'map_written': (manifest.get('map') or {}).get('written')}
        entry.update(integrity_result(run, manifest))
        self.stats.setdefault('integrity', []).append(entry)
        if run.mode == 'delta':
            logger.info(f"[MFT] {volume_letter}: delta parse - {changed:,} of "
                        f"{c.get('records_read', 0):,} records changed since the last parse and "
                        f"were parsed; {c.get('noise_full_changed_semantic_same', 0):,} changed only "
                        f"in what is not stored (access time, run lists, slack)")
        logger.info(f"[MFT] {volume_letter}: NTFS integrity - {entry['findings']:,} finding(s) "
                    f"({', '.join('%s %d' % kv for kv in sorted(found.items())) or 'none'}); "
                    f"manifest {entry['manifest_id']}")

    def _parse_mft_record(self, record_number: int, volume_letter: str, raw_data: bytes) -> Optional[MFTRecord]:
        """Parse a raw MFT record"""
        if len(raw_data) < 48:
            return None
        
        try:
            # Verify record signature
            if raw_data[0:4] != NTFSConstants.MFT_RECORD_SIGNATURE:
                return None

            # The two bytes at the end of each stride are the update sequence
            # number until the fixup array puts the real ones back. The stride
            # comes from the record size and the array's length (512 on every
            # volume seen, 4Kn included), never assumed.
            raw_data, fixups_ok = apply_fixups(
                raw_data, fixup_stride(len(raw_data), struct.unpack_from('<H', raw_data, 6)[0]))
            if not fixups_ok:
                logger.debug(f"MFT record {record_number}: update sequence mismatch (torn write)")

            # Parse record header.Layout per libfsntfs / flatcap NTFS docs:
            #   0x08 LSN (8 B), 0x10 sequence (2 B), 0x12 hardlink count (2 B),
            #   0x14 first attr offset, 0x16 flags, 0x20 base record file ref.
            lsn = struct.unpack('<Q', raw_data[8:16])[0]
            sequence_number = struct.unpack('<H', raw_data[16:18])[0]
            hard_link_count = struct.unpack('<H', raw_data[18:20])[0]
            flags = struct.unpack('<H', raw_data[22:24])[0]
            in_use = bool(flags & NTFSConstants.RECORD_IN_USE)
            is_directory = bool(flags & NTFSConstants.RECORD_IS_DIRECTORY)
            base_ref_raw = struct.unpack('<Q', raw_data[32:40])[0]
            base_record_ref = base_ref_raw & 0xFFFFFFFFFFFF  # lower 48 bits

            # Create MFT record
            record = MFTRecord(
                record_number=record_number,
                volume_letter=volume_letter,
                in_use=in_use,
                is_directory=is_directory,
                flags=flags,
                sequence_number=sequence_number,
                hard_link_count=hard_link_count,
                lsn=lsn,
                base_record_ref=base_record_ref,
                fixup_ok=bool(fixups_ok)
            )

            # Parse attributes
            self._parse_attributes(record, raw_data)

            # Set computed fields
            record.primary_filename = record.get_primary_filename()
            record.file_extension = os.path.splitext(record.primary_filename)[1].lower().lstrip('.')

            # The file's size is its unnamed $DATA stream, resident or not. Named
            # streams (Zone.Identifier and other ADS) have their own rows in
            # mft_data_attributes; adding them in made a 0-byte download with a
            # Zone.Identifier look 100 bytes long.
            for data_attr in record.data_attributes:
                if not data_attr.attr_name:
                    record.file_size = max(record.file_size, data_attr.data.get('size', 0) or 0)

            # Detect Alternate Data Streams: $DATA attrs whose stream name is
            # non-empty, each stream once (a later extent of a fragmented
            # named stream is the same stream, not another one).
            ads_count = 0
            for data_attr in record.data_attributes:
                if data_attr.attr_name and not DatabaseManager._is_later_extent(data_attr):
                    ads_count += 1

            record.has_ads = ads_count > 0
            record.ads_count = ads_count

            if record.standard_info:
                record.file_attributes = record.standard_info.data.get('flags', 0)
            
            return record
            
        except Exception as e:
            logger.debug(f"Failed to parse MFT record {record_number}: {e}")
            return None
    
    def _parse_attributes(self, record: MFTRecord, raw_data: bytes):
        """Parse attributes from MFT record"""
        try:
            # Get first attribute offset
            attr_offset = struct.unpack('<H', raw_data[20:22])[0]
            
            while attr_offset < len(raw_data) - 4:
                # Read attribute header
                attr_type = struct.unpack('<I', raw_data[attr_offset:attr_offset+4])[0]
                
                # End of attributes marker
                if attr_type == 0xFFFFFFFF:
                    break
                
                # Parse attribute
                attr = self._parse_single_attribute(raw_data, attr_offset)
                if attr:
                    self._categorize_attribute(record, attr)
                
                # Move to next attribute
                attr_length = struct.unpack('<I', raw_data[attr_offset+4:attr_offset+8])[0]
                if attr_length == 0:
                    break
                attr_offset += attr_length
                
        except Exception as e:
            logger.debug(f"Error parsing attributes for record {record.record_number}: {e}")
    
    def _parse_single_attribute(self, raw_data: bytes, offset: int) -> Optional[MFTAttribute]:
        """Parse a single attribute from raw data"""
        try:
            if offset + 16 > len(raw_data):
                return None

            # Read attribute header
            attr_type = struct.unpack('<I', raw_data[offset:offset+4])[0]
            attr_length = struct.unpack('<I', raw_data[offset+4:offset+8])[0]
            resident = struct.unpack('<B', raw_data[offset+8:offset+9])[0] == 0
            name_length = struct.unpack('<B', raw_data[offset+9:offset+10])[0]
            name_offset_field = struct.unpack('<H', raw_data[offset+10:offset+12])[0]

            if offset + attr_length > len(raw_data):
                return None

            # Extract attribute stream name (UTF-16LE). Empty for default unnamed
            # streams; non-empty for ADS ($DATA "Zone.Identifier" etc.), the $I30
            # index on directories, and the $EFS / $TXF_DATA logged streams.
            stream_name = ""
            if name_length > 0 and name_offset_field > 0:
                name_start = offset + name_offset_field
                name_end = name_start + (name_length * 2)
                if name_end <= len(raw_data):
                    try:
                        stream_name = raw_data[name_start:name_end].decode(
                            'utf-16le', errors='replace')
                    except Exception:
                        stream_name = ""

            # Get attribute data
            if resident:
                data_offset = struct.unpack('<H', raw_data[offset+20:offset+22])[0]
                data_length = struct.unpack('<I', raw_data[offset+16:offset+20])[0]

                if offset + data_offset + data_length <= len(raw_data):
                    attr_data = raw_data[offset + data_offset:offset + data_offset + data_length]
                else:
                    attr_data = b''
            else:
                # Non-resident attribute - simplified handling
                attr_data = raw_data[offset+16:offset+attr_length]

            # Use registered parser
            parser = self.attr_registry.get_parser(attr_type)
            if parser:
                parsed_attr = parser.parse(attr_type, attr_data, resident)
            else:
                parsed_attr = MFTAttribute(
                    attr_type=attr_type,
                    attr_name=f"ATTR_0x{attr_type:02X}",
                    resident=resident,
                    data={'size': len(attr_data)},
                    raw_data=attr_data if resident else None
                )

            # Carry the stream name into the parsed attribute. For $DATA this is
            # the ADS name (or empty for the default stream) - overriding
            # attr_name lets the ADS detection in _parse_mft_record count only
            # truly named streams. For $INDEX_ROOT / $LOGGED_UTILITY_STREAM the
            # stream name is useful diagnostic data ($I30, $EFS, $TXF_DATA).
            if parsed_attr is not None:
                parsed_attr.data['stream_name'] = stream_name
                if attr_type == NTFSConstants.ATTR_DATA:
                    parsed_attr.attr_name = stream_name  # empty for default stream
                elif stream_name and attr_type in (
                    NTFSConstants.ATTR_INDEX_ROOT,
                    NTFSConstants.ATTR_INDEX_ALLOCATION,
                    NTFSConstants.ATTR_LOGGED_UTILITY_STREAM,
                    NTFSConstants.ATTR_BITMAP,
                ):
                    parsed_attr.data['index_name'] = stream_name

            return parsed_attr

        except Exception as e:
            logger.debug(f"Error parsing attribute at offset {offset}: {e}")
            return None
    
    def _categorize_attribute(self, record: MFTRecord, attr: MFTAttribute):
        """Categorize and store attribute in appropriate record field"""
        t = attr.attr_type
        C = NTFSConstants
        if t == C.ATTR_STANDARD_INFORMATION:
            record.standard_info = attr
        elif t == C.ATTR_ATTRIBUTE_LIST:
            record.attribute_list = attr
            # Capture extension record numbers so they can be cross-referenced later.
            for ext in (attr.data or {}).get('extension_records', []):
                ext_rec = ext.get('extension_record')
                if ext_rec and ext_rec != record.record_number:
                    record.extension_records.append(ext_rec)
                    record.has_extension_records = True
        elif t == C.ATTR_FILE_NAME:
            record.file_names.append(attr)
        elif t == C.ATTR_DATA:
            record.data_attributes.append(attr)
        elif t == C.ATTR_OBJECT_ID:
            record.object_id = attr
        elif t == C.ATTR_SECURITY_DESCRIPTOR:
            record.security_descriptor = attr
        elif t == C.ATTR_VOLUME_NAME:
            record.volume_name = attr
        elif t == C.ATTR_VOLUME_INFORMATION:
            record.volume_info = attr
        elif t == C.ATTR_INDEX_ROOT:
            record.index_roots.append(attr)
        elif t == C.ATTR_REPARSE_POINT:
            record.reparse_point = attr
        elif t == C.ATTR_EA_INFORMATION:
            record.ea_info = attr
        elif t == C.ATTR_EA:
            record.ea = attr
        elif t == C.ATTR_LOGGED_UTILITY_STREAM:
            record.logged_utility_streams.append(attr)
    
    def _update_statistics(self, record: MFTRecord):
        """Update parsing statistics"""
        # Track parsed data size (approximate 1KB per record)
        self.stats['parsed_data_size_bytes'] += 1024
        
        if not record.in_use:
            # A deleted entry: counted on its own, not as a file or directory
            # (the summary said 2.66 M files for 1.70 M records in use).
            self.stats['deleted_records'] = self.stats.get('deleted_records', 0) + 1
            return
        self.stats['in_use_records'] += 1

        if record.is_directory:
            self.stats['directory_records'] += 1
        else:
            self.stats['file_records'] += 1

        if record.has_ads:
            self.stats['ads_records'] += 1
    
    def _process_record_batch(self, records: List[MFTRecord]):
        """Process a batch of records efficiently"""
        if not records:
            return
        
        # Skip path reconstruction during initial parsing phase
        # Paths will be reconstructed in a separate phase after all records are collected
        for record in records:
            record.full_path = ""  # Will be populated later in path reconstruction phase
        
        # Bulk insert all records
        self.db_manager.bulk_insert_mft_records(records)

    def _report_progress(self, progress_pct=None, current_record=None, total_records=None):
        """Report parsing progress on a single line, adapting to terminal width"""
        import shutil
        
        processed = self.stats['processed_records'] - getattr(self, '_volume_base', 0)
        
        # Use provided parameters or calculate from stats
        if progress_pct is not None and total_records is not None:
            percentage = progress_pct
            total = total_records
        else:
            total = self.stats['total_records']
            percentage = (processed / total * 100) if total > 0 else 0
        
        # Get terminal width (default to 80 if unable to detect)
        try:
            terminal_width = shutil.get_terminal_size().columns
        except:
            terminal_width = 80
        
        # Calculate parsed data size (approximate)
        parsed_data_mb = (processed * 1024) / (1024 * 1024)  # Approximate 1KB per record
        total_data_mb = self.stats['total_mft_size_bytes'] / (1024 * 1024)
        
        # Get elapsed time
        elapsed_time = self._format_elapsed_time(self.volume_start_time)
        
        # Add slack space indicator if applicable
        slack_indicator = ""
        if current_record is not None and hasattr(self.stats, 'slack_space_records_found'):
            logical_records = self.stats.get('logical_records', 0)
            if current_record >= logical_records:
                slack_indicator = " [SLACK]"
        
        # Log milestone progress updates for GUI visibility (every 10%)
        if not hasattr(self, '_last_logged_milestone'):
            self._last_logged_milestone = 0
        
        current_milestone = int(percentage // 10) * 10
        if current_milestone > self._last_logged_milestone and current_milestone > 0:
            logger.info(f"[MFT] Progress: {current_milestone}% - {processed:,}/{total:,} records - {elapsed_time}")
            self._last_logged_milestone = current_milestone
        
        # Adaptive formatting based on terminal width
        if terminal_width >= 120:
            # Full format for wide terminals
            bar_width = 30
            filled = int(bar_width * percentage / 100)
            bar = '#' * filled + '-' * (bar_width - filled)
            progress_msg = (
                f"[{bar}] {percentage:5.1f}% | "
                f"Records: {processed:,}{slack_indicator} | "
                f"Data: {parsed_data_mb:.1f}/{total_data_mb:.1f} MB | "
                f"MFT Size: {total_data_mb:.1f} MB | "
                f"Time: {elapsed_time} | "
                f"Errors: {self.stats['errors']:,}"
            )
        elif terminal_width >= 90:
            # Medium format - shorter progress bar
            bar_width = 20
            filled = int(bar_width * percentage / 100)
            bar = '#' * filled + '-' * (bar_width - filled)
            progress_msg = (
                f"[{bar}] {percentage:4.1f}% | "
                f"Rec: {processed:,}{slack_indicator} | "
                f"Data: {parsed_data_mb:.1f}/{total_data_mb:.1f}MB | "
                f"MFT: {total_data_mb:.1f}MB | "
                f"Time: {elapsed_time} | "
                f"Err: {self.stats['errors']:,}"
            )
        elif terminal_width >= 70:
            # Compact format - minimal progress bar
            bar_width = 15
            filled = int(bar_width * percentage / 100)
            bar = '#' * filled + '-' * (bar_width - filled)
            progress_msg = (
                f"[{bar}] {percentage:4.1f}% | "
                f"Rec: {processed:,} | "
                f"Data: {parsed_data_mb:.1f}MB | "
                f"MFT: {total_data_mb:.1f}MB | "
                f"Time: {elapsed_time} | "
                f"Err: {self.stats['errors']:,}"
            )
        else:
            # Minimal format for very small terminals
            bar_width = 10
            filled = int(bar_width * percentage / 100)
            bar = '#' * filled + '-' * (bar_width - filled)
            progress_msg = f"[{bar}] {percentage:4.1f}% | {processed:,} rec | MFT: {total_data_mb:.0f}MB | {elapsed_time}"
        
        # Ensure message doesn't exceed terminal width
        if len(progress_msg) > terminal_width - 2:  # Leave 2 chars margin
            progress_msg = progress_msg[:terminal_width - 5] + "..."
        
        # Print progress on same line (simple approach)
        print(f'\r{COLOR_PROGRESS}{progress_msg}{COLOR_RESET}', end='', flush=True)
    
    def generate_summary_report(self) -> Dict[str, Any]:
        """Generate comprehensive summary report"""
        return {
            'parsing_statistics': self.stats.copy(),
            'configuration': {
                'output_format': self.config.output_format.value,
                'batch_size': self.config.batch_size
            },
            'volumes_processed': self.state.get('volumes_processed', []),
            'analysis_timestamp': get_current_forensic_timestamp()
        }
    
    def _build_parent_child_mapping(self, volume_letter: str) -> Dict[int, List[int]]:
        """Build efficient parent-child mapping for path reconstruction"""
        parent_map = {}
        
        try:
            cursor = self.db_manager.connection.cursor()
            
            # Get all parent-child relationships
            cursor.execute("""
                SELECT record_number, parent_record 
                FROM mft_file_names 
                WHERE volume_letter = ? AND namespace != 2
                ORDER BY record_number, namespace
            """, (volume_letter,))
            
            relationships = cursor.fetchall()
            
            for record_num, parent_record in relationships:
                if parent_record not in parent_map:
                    parent_map[parent_record] = []
                parent_map[parent_record].append(record_num)
        
        except Exception as e:
            logger.debug(f"Error building parent-child mapping: {e}")
        
        return parent_map
    


    def cleanup(self):
        """Cleanup resources"""
        try:
            self.db_manager.close()
        except Exception as e:
            logger.error(f"Error during cleanup: {e}")

def setup_signal_handlers(parser: MFTParser):
    """Setup signal handlers for graceful shutdown (only works in main thread)"""
    try:
        def signal_handler(signum, frame):
            logger.info(f"Received signal {signum}, shutting down gracefully...")
            parser.cleanup()
            sys.exit(0)
        
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
    except ValueError:
        # Signal handlers can only be set in the main thread
        # This is expected when MFT_Claw is called from a background thread
        logger.debug("Skipping signal handler setup (not in main thread)")

def check_admin_privileges() -> bool:
    """Check if running with administrator privileges"""
    if not HAS_WIN32:
        return False
    
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False

def get_available_volumes() -> List[str]:
    """Get list of available NTFS volumes"""
    volumes = []
    
    if not HAS_WIN32:
        return volumes
    
    try:
        drives = win32api.GetLogicalDriveStrings()
        drive_list = drives.split('\000')[:-1]
        
        for drive in drive_list:
            drive_letter = drive[0]
            try:
                drive_type = win32file.GetDriveType(drive)
                if drive_type == win32con.DRIVE_FIXED:  # Fixed disk
                    # Check if NTFS
                    try:
                        fs_type = win32api.GetVolumeInformation(drive)[4]
                        if fs_type == 'NTFS':
                            volumes.append(drive_letter)
                    except Exception:
                        continue
            except Exception:
                continue
    except Exception as e:
        logger.error(f"Error getting available volumes: {e}")
    
    return volumes

# --------------------------------------------------------------------------
# Parallel record parsing
#
# The parse of a record is a pure function of its bytes: no state crosses
# from one record to the next (the integrity run, which does carry state,
# stays in the parent). A first parse of a 3.3 M-record C: spent most of its
# 10-12 minutes in this pure-Python work on one core, so it is spread over a
# few worker processes: the parent reads, runs the integrity scan (which
# decides what to parse) and inserts; the workers turn each chunk's bytes into
# the four tables' rows, timestamps already formatted. Chunks come back in
# order, so the rows - and their rowids - are the ones a single process writes.

class _ChunkParser:
    """What a worker needs of MFTParser: the record parse and nothing else (no
    database, no log files)."""

    def __init__(self):
        self.attr_registry = AttributeParserRegistry()

    _parse_mft_record = MFTParser._parse_mft_record
    _parse_attributes = MFTParser._parse_attributes
    _parse_single_attribute = MFTParser._parse_single_attribute
    _categorize_attribute = MFTParser._categorize_attribute


_WORKER_PARSER = None


def _mft_worker_init(paths):
    for path in reversed(paths or []):
        if path not in sys.path:
            sys.path.insert(0, path)


def _formatted(rows):
    out = []
    for row in rows:
        out.append(tuple(adapt_datetime_value(v) if isinstance(v, datetime.datetime) else v
                         for v in row))
    return out


def parse_chunk_rows(volume_letter, first, data, rec_size, want=None, replacements=None,
                     integrity_ctx=None):
    """Parse the records in ``data`` (consecutive, the first numbered
    ``first``) into the rows of the four MFT tables. ``want``: the record
    numbers to parse (None: all). With ``integrity_ctx`` the chunk's
    integrity work is done here too (ntfs_integrity.precompute_chunk).
    Returns (records in the chunk, records parsed, counts, rows, integrity
    results - None when there was none to do, False when the parent must
    scan this chunk itself; the rows are then not built)."""
    global _WORKER_PARSER
    n = len(data) // rec_size
    pre = None
    if integrity_ctx is not None:
        from ntfs_integrity import precompute_chunk
        pre = precompute_chunk(integrity_ctx, first, data, n)
        if pre is None:
            return n, 0, None, None, False
    if _WORKER_PARSER is None:
        _WORKER_PARSER = _ChunkParser()
    parser = _WORKER_PARSER
    records = []
    counts = {'not_file_records': 0, 'unchanged_records': 0, 'in_use_records': 0,
              'deleted_records': 0, 'directory_records': 0, 'file_records': 0, 'ads_records': 0}
    for k in range(n):
        rn = first + k
        raw = data[k * rec_size:(k + 1) * rec_size]
        if raw[:4] not in (b'FILE', b'BAAD'):
            counts['not_file_records'] += 1
        if want is not None and rn not in want:
            counts['unchanged_records'] += 1
            continue
        if replacements and rn in replacements:
            raw = replacements[rn]
        record = parser._parse_mft_record(rn, volume_letter, raw)
        if not record:
            continue
        records.append(record)
        if not record.in_use:
            counts['deleted_records'] += 1
            continue
        counts['in_use_records'] += 1
        counts['directory_records' if record.is_directory else 'file_records'] += 1
        if record.has_ads:
            counts['ads_records'] += 1
    rows = tuple(_formatted(table) for table in records_to_rows(records))
    return n, len(records), counts, rows, pre


def mft_parse_workers(record_count):
    """How many worker processes parse the records (0: parse in this process).

    CROWEYE_MFT_WORKERS or the 'mft_parse_workers' setting decide when set;
    otherwise up to 4 on a machine with the cores for it, and none for a small
    $MFT, where starting the workers costs more than it saves."""
    value = os.environ.get('CROWEYE_MFT_WORKERS')
    if value in (None, ''):
        try:
            from config.case_history_manager import read_global_setting
            value = read_global_setting('mft_parse_workers', None)
        except Exception:
            value = None
    if value not in (None, '', 'auto'):
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            pass
    if record_count < 50000:
        return 0
    return max(0, min(4, (os.cpu_count() or 1) // 2 - 1))


def parse_chunks_parallel(chunks, volume_letter, rec_size, db_manager, batch_size, workers,
                          on_chunk=None, integrity=None):
    """Parse ``chunks`` - (first, data), in record order - on ``workers``
    processes and insert their rows through ``db_manager``; run the
    ``integrity`` scan (ntfs_integrity.IntegrityRun) over them on the way.

    On a full parse with no prior map the workers do each chunk's integrity
    work as well and this process applies it in order (apply_chunk); with a
    prior map the scan runs here first, as it decides what to parse. A chunk
    a worker cannot finish alone (a live torn read to re-read), a worker that
    died and a pool that would not start are handled here, with the same
    functions, so the scan sees every chunk once and no row is written twice.

    ``on_chunk(first, n, parsed, counts)`` runs here after each chunk, in
    order. Returns (records parsed, the integrity run - None if its scan
    stopped, which is logged, and its map must then not be written)."""
    import collections
    import concurrent.futures
    import multiprocessing
    paths = [os.path.dirname(os.path.abspath(__file__))] + list(sys.path)
    pending = collections.deque()
    tables = ([], [], [], [])
    totals = {'parsed': 0, 'local_chunks': 0}
    state = {'integrity': integrity}
    ictx = None
    if integrity is not None:
        try:
            ictx = integrity.worker_context()
        except Exception:                                    # noqa: BLE001
            ictx = None

    def _stop_integrity(first, e):
        logger.error("NTFS integrity scan stopped at record %s: %s; parsing every record", first, e)
        state['integrity'] = None

    def _scan(first, data, n):
        """The parent's own scan: (records to parse or None, replacements)."""
        run = state['integrity']
        if run is None:
            return None, None
        try:
            want = run.scan_chunk(first, data, n)
        except Exception as e:                               # noqa: BLE001
            _stop_integrity(first, e)
            return None, None
        repl = None
        if run.replacements:
            repl = {rn: b for rn, b in run.replacements.items() if first <= rn < first + n}
        return want, repl

    def _flush():
        if tables[0] or tables[1] or tables[2] or tables[3]:
            db_manager.insert_rows(*tables)
            db_manager.commit()
            for t in tables:
                t.clear()

    def _local(args):
        totals['local_chunks'] += 1
        return parse_chunk_rows(*args)

    def _take(args, result):
        vol, first, data, rs, want, repl, ctx = args
        if result is None:                                   # the worker failed
            result = _local(args)
        n, parsed, counts, rows, pre = result
        if pre is False:
            # Needs this process: scan here (with the re-read), parse here.
            want, repl = _scan(first, data, n)
            n, parsed, counts, rows, pre = _local((vol, first, data, rs, want, repl, None))
        elif pre is not None and state['integrity'] is not None:
            try:
                state['integrity'].apply_chunk(first, n, pre)
            except Exception as e:                           # noqa: BLE001
                _stop_integrity(first, e)
        for t, part in zip(tables, rows):
            t.extend(part)
        totals['parsed'] += parsed
        if on_chunk is not None:
            on_chunk(first, n, parsed, counts)
        if len(tables[0]) >= batch_size:
            _flush()

    def _get(future):
        if future is None:
            return None
        try:
            return future.result()
        except Exception as e:                               # noqa: BLE001 - a worker died
            logger.warning("MFT parse worker failed (%s); that chunk is parsed in this process", e)
            return None

    pool = None
    if workers:
        try:
            pool = concurrent.futures.ProcessPoolExecutor(
                max_workers=workers, mp_context=multiprocessing.get_context('spawn'),
                initializer=_mft_worker_init, initargs=(paths,))
        except Exception as e:                               # noqa: BLE001
            logger.warning("MFT parse workers did not start (%s); parsing in this process", e)
    try:
        for first, data in chunks:
            n = len(data) // rec_size
            use_ctx = ictx if state['integrity'] is not None else None
            if use_ctx is None:
                want, repl = _scan(first, data, n)
            else:
                want, repl = None, None
            args = (volume_letter, first, data, rec_size, want, repl, use_ctx)
            future = None
            if pool is not None:
                try:
                    future = pool.submit(parse_chunk_rows, *args)
                except Exception as e:                       # noqa: BLE001 - broken pool
                    logger.warning("MFT parse workers stopped (%s); parsing in this process", e)
                    pool.shutdown(wait=False, cancel_futures=True)
                    pool = None
            pending.append((args, future))
            while pending and (pool is None or len(pending) > workers * 2):
                args0, fut = pending.popleft()
                _take(args0, _get(fut))
        while pending:
            args0, fut = pending.popleft()
            _take(args0, _get(fut))
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
    _flush()
    if totals['local_chunks']:
        logger.info("%d chunk(s) of the $MFT were parsed in this process", totals['local_chunks'])
    return totals['parsed'], state['integrity']


def main(integrity=None):
    """Main entry point for MFT Claw - Automatic Analysis Mode.

    ``integrity``: a caller's NTFS integrity options (ntfs_integrity.RUN_OPTIONS:
    settings, map_dir, secret, key_dir, agent_id, pending, db_rows_check).
    None reads Settings, as the desktop does. Checked before any volume is
    read: an unknown or mistyped option or setting raises ValueError rather
    than parse with the defaults. Each volume's outcome is in
    LAST_COUNTS['integrity'] (integrity_result)."""
    # This run's counts only: a run that fails early must not hand on the
    # previous run's (the module stays loaded between parses).
    global LAST_COUNTS
    LAST_COUNTS = None
    if integrity is not None:
        try:
            from ntfs_integrity import check_options
        except ImportError:                                  # imported as a package
            from .ntfs_integrity import check_options
        integrity = check_options(integrity)

    print(f"{COLOR_HEADER}{'=' * 60}{COLOR_RESET}")
    print(f"{COLOR_HEADER}MFT CLAW - AUTOMATIC FORENSIC ANALYSIS{COLOR_RESET}")
    print(f"{COLOR_HEADER}{'=' * 60}{COLOR_RESET}")

    # Raw volume reads need elevation. Checked first, and reported with its own
    # exit code (5, utils.parse_status.EXIT_ACCESS_DENIED): without rights the
    # volume list comes back empty, and that used to be reported as a failure
    # to find NTFS volumes rather than as a refusal.
    if not check_admin_privileges():
        print(f"{COLOR_ERROR}ERROR: Administrator privileges are required to read the MFT.{COLOR_RESET}")
        print(f"{COLOR_ERROR}Restart Crow-Eye as Administrator and parse again.{COLOR_RESET}")
        return 5

    # Auto-detect all NTFS volumes
    volumes = get_available_volumes()
    if not volumes:
        print(f"{COLOR_ERROR}ERROR: No NTFS volumes found{COLOR_RESET}")
        return 1
    
    print(f"{COLOR_INFO}Available NTFS volumes detected:{COLOR_RESET}")
    for vol in volumes:
        print(f"{COLOR_SUCCESS}  [OK] {vol}:{COLOR_RESET}")
    
    print(f"\n{COLOR_INFO}Starting automatic analysis of {len(volumes)} volume(s)...{COLOR_RESET}")
    print(f"{COLOR_HEADER}{'=' * 60}{COLOR_RESET}")
    
    # Check win32 availability
    if not HAS_WIN32:
        print(f"{COLOR_ERROR}ERROR: win32 modules not available. Please install pywin32.{COLOR_RESET}")
        return 1
    
    try:
        # Create Target_Artifacts directory for consistent output location
        target_artifacts_dir = os.path.join(".", "Target_Artifacts")
        os.makedirs(target_artifacts_dir, exist_ok=True)
        
        # Create configuration with optimal defaults for automatic analysis
        config = MFTClawConfig(
            output_format=OutputFormat.SQLITE,  # SQLite for best performance
            output_directory=target_artifacts_dir,  # Target_Artifacts subdirectory
            batch_size=10000,                  # records per insert + commit (as offline)
            log_level=LogLevel.INFO           # INFO logging for normal operation
        )
        
        # Create parser
        mft_parser = MFTParser(config)
        mft_parser.integrity_options = integrity
        setup_signal_handlers(mft_parser)
        
        # Start parsing
        logger.info("MFT Claw - Enhanced NTFS MFT Parser")
        logger.info(f"Version: 2.0.0")
        logger.info(f"Output directory: {config.output_directory}")
        logger.info(f"Output format: {config.output_format.value}")
        
        start_time = time.time()
        success_count = 0
        
        for volume in volumes:
            volume = volume.upper()
            logger.info(f"Processing volume {volume}:")
            
            if mft_parser.parse_volume(volume):
                success_count += 1
                logger.info(f"Successfully processed volume {volume}:")
            else:
                logger.error(f"Failed to process volume {volume}:")
        
        # Generate final report
        end_time = time.time()
        duration = end_time - start_time
        
        logger.info("=" * 60)
        logger.info("ANALYSIS COMPLETE")
        logger.info("=" * 60)
        
        summary = mft_parser.generate_summary_report()
        stats = summary['parsing_statistics']
        
        logger.info(f"Total processing time: {duration:.2f} seconds")
        logger.info(f"Volumes processed: {success_count}/{len(volumes)}")
        logger.info(f"Total records processed: {stats['processed_records']}")
        logger.info(f"Records in use: {stats['in_use_records']}")
        logger.info(f"Directory records: {stats['directory_records']}")
        logger.info(f"File records: {stats['file_records']}")
        logger.info(f"Records with ADS: {stats['ads_records']}")
        logger.info(f"Deleted records: {stats.get('deleted_records', 0)}")
        logger.info(f"Parsing errors: {stats['errors']}")
        LAST_COUNTS = mft_parser.db_manager.tally.as_result(
            primary="mft_records",
            volumes=len(volumes), volumes_processed=success_count,
            extension_records_skipped=stats.get('extension_records_skipped', 0),
            unchanged_records=stats.get('unchanged_records', 0),
            integrity=stats.get('integrity', []))
        _t = LAST_COUNTS
        logger.info(f"MFT records: {_t['records']:,} - new: {_t['inserted']:,}, "
                    f"already in the database: {_t['duplicates']:,} "
                    f"(rows written across the MFT tables: {_t['rows']:,})")
        
        # Cleanup
        mft_parser.cleanup()
        
        logger.info(f"Results saved to: {config.output_directory}")
        
        # Return non-zero exit code if no volumes were successfully processed
        if success_count == 0:
            logger.error("No volumes were successfully processed")
            return 1
        
        return 0
        
    except KeyboardInterrupt:
        logger.info("Parsing interrupted by user")
        return 1
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        return 1

if __name__ == "__main__":
    sys.exit(main())