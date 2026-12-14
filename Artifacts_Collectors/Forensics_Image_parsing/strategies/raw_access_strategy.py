"""
Raw/DD Access Strategy Implementation

This module implements the RawAccessStrategy for accessing Raw/DD (bit-for-bit)
disk images: one file, or split pieces read as one disk by Crow-Eye's own code
(disk_streams.ConcatStream).
"""

import logging as _logging_mod
_log = _logging_mod.getLogger("image_parsing.strategies.raw_access_strategy")
import os
import time
from typing import List, Optional, Union

# The container is read by the libyal library for its format (LGPL-3.0) or Crow-Eye's own
# code, not by the AGPL dissect.target. disk_streams raises in words naming
# the image when it cannot open or read it.
try:
    if __package__ or "." in __name__:
        from ..disk_streams import open_raw
    else:
        from disk_streams import open_raw
except (ImportError, ValueError):
    from disk_streams import open_raw

# Handle both relative and absolute imports
try:
    if __package__ or "." in __name__:
        from ...crow_claw.core.access_strategy import FileAccessStrategy
        from ...crow_claw.core.access_result import AccessResult
        from ..data_models import PartitionInfo
        from ..partition_detector import detect_partitions
        from ..error_handler import ErrorHandler
    else:
        from Artifacts_Collectors.crow_claw.core.access_strategy import FileAccessStrategy
        from Artifacts_Collectors.crow_claw.core.access_result import AccessResult
        from data_models import PartitionInfo
        from partition_detector import detect_partitions
        from error_handler import ErrorHandler
except (ImportError, ValueError):
    # Fallback attempt
    try:
        from crow_claw.core.access_strategy import FileAccessStrategy
        from crow_claw.core.access_result import AccessResult
    except ImportError:
        from Artifacts_Collectors.crow_claw.core.access_strategy import FileAccessStrategy
        from Artifacts_Collectors.crow_claw.core.access_result import AccessResult
    from data_models import PartitionInfo
    from partition_detector import detect_partitions
    from error_handler import ErrorHandler


class RawAccessStrategy(FileAccessStrategy):
    """
    Strategy for accessing Raw/DD (bit-for-bit) disk images.
    
    Raw/DD images are uncompressed, unencrypted bit-for-bit copies of storage devices.
    They have no container format or metadata - just raw disk data, read as it is.
    """
    
    # Raw/DD file extensions
    RAW_EXTENSIONS = {'.dd', '.raw', '.img', '.001'}
    
    def __init__(self):
        """Initialize the Raw/DD access strategy."""
        self.img_info = None
        self.error_handler = ErrorHandler()
    
    def can_handle(self, file_path: str, artifact_type: str) -> bool:
        if not os.path.exists(file_path):
            return False
        
        file_ext = os.path.splitext(file_path)[1].lower()
        if file_ext not in self.RAW_EXTENSIONS:
            return False
            
        return True
    
    def access_file(self, file_path: str, dest_path: str) -> AccessResult:
        start_time = time.time()
        
        try:
            if not self._open_image(file_path):
                duration = time.time() - start_time
                return AccessResult(
                    success=False,
                    source_path=file_path,
                    dest_path=dest_path,
                    strategy_used="raw",
                    error="Failed to open Raw/DD image",
                    duration_seconds=duration,
                    status="failed"
                )
            
            # Get image size
            self.img_info.seek(0, 2)
            file_size = self.img_info.tell()
            self.img_info.seek(0)
            
            duration = time.time() - start_time
            
            return AccessResult(
                success=True,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="raw",
                file_size=file_size,
                duration_seconds=duration,
                status="success"
            )
            
        except Exception as e:
            duration = time.time() - start_time
            error_classification = self.error_handler.classify_error(e, "Raw/DD image access")
            
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="raw",
                error=error_classification.user_message,
                duration_seconds=duration,
                status="failed"
            )
    
    def requires_admin(self) -> bool:
        return False
    
    def _open_image(self, file_source: Union[str, List[str]]) -> bool:
        """One raw file, or its split pieces: a list given, or found beside a .001 / .01."""
        self._close_image()
        try:
            if isinstance(file_source, (list, tuple)):
                file_source = [str(s) for s in file_source]
                if len(file_source) > 1:
                    _log.info(f"Chaining {len(file_source)} explicit Raw/DD segments")
            else:
                file_source = str(file_source)
            self.img_info = open_raw(file_source)
            if getattr(self.img_info, "kind", "") == "split":
                _log.info(f"Raw/DD image read as {len(self.img_info.paths)} segments "
                          f"starting with {os.path.basename(self.img_info.paths[0])}")
            self._segment_handles = []
            return True
        except Exception as e:
            self.last_error = str(e)
            _log.error(f"Failed to open Raw/DD image: {e}")
            return False

    def _close_image(self):
        if self.img_info:
            try:
                # The stream closes the files it opened (every piece of a split image)
                if hasattr(self.img_info, 'close'):
                    self.img_info.close()
                # Handles an older caller opened, if any
                if hasattr(self, '_segment_handles'):
                    for fh in self._segment_handles:
                        try: fh.close()
                        except: pass
            except Exception:
                pass
            self.img_info = None
    
    def _list_partitions(self) -> List[PartitionInfo]:
        if not self.img_info:
            return []
        try:
            return detect_partitions(self.img_info)
        except Exception as e:
            _log.error(f"Failed to detect partitions: {e}")
            return []
    
    def get_img_info(self):
        return self.img_info
    
    def list_partitions(self) -> List[PartitionInfo]:
        return self._list_partitions()
