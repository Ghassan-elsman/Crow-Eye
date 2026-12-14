"""
VHDX/VHD Access Strategy Implementation

This module implements the VHDXAccessStrategy for accessing VHDX/VHD
virtual disk images: pyvhdi (libyal, LGPL-3.0) reads the container.
"""

import logging as _logging_mod
_log = _logging_mod.getLogger("image_parsing.strategies.vhdx_access_strategy")
import os
import time
from typing import List, Optional

# The container is read by the libyal library for its format (LGPL-3.0) or Crow-Eye's own
# code, not by the AGPL dissect.target. disk_streams raises in words naming
# the image when it cannot open or read it.
try:
    if __package__ or "." in __name__:
        from ..disk_streams import open_vhd
    else:
        from disk_streams import open_vhd
except (ImportError, ValueError):
    from disk_streams import open_vhd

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


class VHDXAccessStrategy(FileAccessStrategy):
    """
    Strategy for accessing VHDX/VHD disk images through pyvhdi.
    """
    
    VHDX_EXTENSIONS = {'.vhdx', '.vhd'}
    
    def __init__(self):
        self.img_info = None
        self.error_handler = ErrorHandler()
    
    def can_handle(self, file_path: str, artifact_type: str) -> bool:
        if not os.path.exists(file_path):
            return False
        
        file_ext = os.path.splitext(file_path)[1].lower()
        if file_ext not in self.VHDX_EXTENSIONS:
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
                    strategy_used="vhdx",
                    error="Failed to open VHDX/VHD image",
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
                strategy_used="vhdx",
                file_size=file_size,
                duration_seconds=duration,
                status="success"
            )
            
        except Exception as e:
            duration = time.time() - start_time
            error_classification = self.error_handler.classify_error(e, "VHDX image access")
            
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vhdx",
                error=error_classification.user_message,
                duration_seconds=duration,
                status="failed"
            )
    
    def requires_admin(self) -> bool:
        return False
    
    def _open_image(self, file_path) -> bool:
        if isinstance(file_path, (list, tuple)):
            file_path = file_path[0]
        self._close_image()
        try:
            self.img_info = open_vhd(file_path)
            return True
        except Exception as e:
            self.last_error = str(e)
            _log.error(f"Failed to open VHDX image: {e}")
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
