"""
E01 Access Strategy Implementation

This module implements the E01AccessStrategy for accessing E01/Ex01 (Expert Witness)
disk images: pyewf (libewf, LGPL-3.0) reads the segments.
"""

import logging as _logging_mod
_log = _logging_mod.getLogger("image_parsing.strategies.e01_access_strategy")
import os
import time
from typing import List, Optional, Union

# The container is read by the libyal library for its format (LGPL-3.0) or Crow-Eye's own
# code, not by the AGPL dissect.target. disk_streams raises in words naming
# the image when it cannot open or read it.
try:
    if __package__ or "." in __name__:
        from ..disk_streams import open_ewf
    else:
        from disk_streams import open_ewf
except (ImportError, ValueError):
    from disk_streams import open_ewf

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


class E01AccessStrategy(FileAccessStrategy):
    """
    Strategy for accessing E01/Ex01 disk images through pyewf.
    """
    
    E01_EXTENSIONS = {'.e01', '.ex01'}
    
    def __init__(self):
        self.img_info = None
        self.error_handler = ErrorHandler()
    
    def can_handle(self, file_path: str, artifact_type: str) -> bool:
        if not os.path.exists(file_path):
            return False
        
        file_ext = os.path.splitext(file_path)[1].lower()
        if file_ext not in self.E01_EXTENSIONS:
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
                    strategy_used="e01",
                    error="Failed to open E01 image",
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
                strategy_used="e01",
                file_size=file_size,
                duration_seconds=duration,
                status="success"
            )
            
        except Exception as e:
            duration = time.time() - start_time
            error_classification = self.error_handler.classify_error(e, "E01 image access")
            
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="e01",
                error=error_classification.user_message,
                duration_seconds=duration,
                status="failed"
            )
    
    def requires_admin(self) -> bool:
        return False
    
    def _open_image(self, file_source: Union[str, List[str]]) -> bool:
        # The first segment: the others are found beside it (disk_streams.ewf_segments).
        primary_path = file_source[0] if isinstance(file_source, list) else file_source
        self._close_image()
        try:
            # A set with a missing or damaged segment opens on the segments before it, and
            # says so in the log; reads past them fail naming the image. Each chunk's
            # checksum is checked as it is first read (libewf zero-fills a corrupt chunk).
            self.img_info = open_ewf(primary_path)
            return True
        except Exception as e:
            self.last_error = str(e)
            _log.error(f"Failed to open E01 image: {e}")
            return False

    def _close_image(self):
        if self.img_info:
            try:
                self.img_info.close()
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
