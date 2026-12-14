"""
Parse Artifacts Dialog Module

This module provides a tabbed dialog interface for selecting and parsing
offline artifacts that have been scanned and indexed.

Classes:
    ParseArtifactsDialog: Dialog for selecting and parsing artifacts by category
"""

import logging
import os
import sys
from typing import Dict, List, Optional

# Add parent directory to path to ensure we can import styles and ui modules
# even when this is called from within the package
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../..')))

from PyQt5.QtCore import Qt, pyqtSignal, QThread
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTabWidget, QWidget,
    QTableWidget, QTableWidgetItem, QCheckBox, QPushButton,
    QLabel, QHeaderView, QMessageBox, QProgressDialog
)

try:
    from styles import Colors, CrowEyeStyles
    STYLES_AVAILABLE = True
except ImportError:
    # Try one more path if direct import fails
    try:
        sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        from styles import Colors, CrowEyeStyles
        STYLES_AVAILABLE = True
    except ImportError:
        STYLES_AVAILABLE = False
        # Fallback color definitions
        class Colors:
            BG_PRIMARY = "#0F172A"
            BG_PANELS = "#1E293B"
            TEXT_PRIMARY = "#E2E8F0"
            ACCENT_BLUE = "#3B82F6"
        
        class CrowEyeStyles:
            BUTTON_STYLE = ""
            UNIFIED_TAB_STYLE = ""
            UNIFIED_TABLE_STYLE = ""
            DIALOG_STYLE = ""
            LOADING_DIALOG = ""
            OVERLAY_TITLE = ""
            OVERLAY_STATUS = ""
            OVERLAY_PROGRESS = ""
            OVERLAY_LOG = ""
            MESSAGE_BOX_STYLE = ""
            SECONDARY_BUTTON = ""
            GREEN_BUTTON = ""

from Artifacts_Collectors.Offline_Importer.artifact_scan_index import (
    ArtifactScanIndex, ScannedArtifact
)

# Import LoadingDialog for consistent parsing UI
try:
    from ui.Loading_dialog import LoadingDialog
    LOADING_DIALOG_AVAILABLE = True
except ImportError:
    try:
        # Fallback for different package structures
        from ...ui.Loading_dialog import LoadingDialog
        LOADING_DIALOG_AVAILABLE = True
    except (ImportError, ValueError):
        # ValueError can occur with relative imports if not in a package
        LOADING_DIALOG_AVAILABLE = False
        print("[DEBUG] LoadingDialog not available in ParseArtifactsDialog")



logger = logging.getLogger(__name__)



def _apply_theme(dialog, primary=None, ghost=None, title=None, log_well=None):
    """A dialog this window opens at run time, in the site look like its
    parent: one sheet, the old per-widget sheets read back into roles, the
    buttons in the role family, an error log in the mono log well."""
    try:
        from ui.app_theme import apply_theme, set_variant, set_role, keep_style, log_view_sheet
    except ImportError:
        return
    if log_well is not None:
        log_well.setStyleSheet(log_view_sheet())
        keep_style(log_well)
    apply_theme(dialog)
    if title is not None:
        set_role(title, "subtitle")
    if primary is not None:
        set_variant(primary, "primary")
    if ghost is not None:
        set_variant(ghost, "ghost")

class ParsingWorker(QThread):
    """
    Worker thread for parsing artifacts without blocking the GUI.
    
    Bug Fix #3: Move parsing to separate thread to prevent GUI freezing.
    
    Signals:
        progress_update: Emitted during parsing (current, total, artifact_name, artifact_type)
        parsing_complete: Emitted when parsing finishes successfully (list of ParserResult)
        parsing_error: Emitted if parsing fails (error message string)
        heartbeat: Emitted every 250ms to keep QEventLoop active and animation smooth
    """
    
    progress_update = pyqtSignal(int, int, str, str)  # current, total, artifact_name, artifact_type
    parsing_complete = pyqtSignal(list)  # List of ParserResult
    parsing_error = pyqtSignal(str)  # Error message
    heartbeat = pyqtSignal()  # Emitted every 250ms to keep event loop active
    
    def __init__(self, parser, artifacts, progress_callback, cancellation_check, error_log_path):
        """
        Initialize the parsing worker thread.
        
        Args:
            parser: ParserInvoker instance
            artifacts: List of ScannedArtifact to parse
            progress_callback: Callback function for progress updates
            cancellation_check: Function that returns True if user cancelled
            error_log_path: Path to error log file
        """
        super().__init__()
        self.parser = parser
        self.artifacts = artifacts
        self.progress_callback = progress_callback
        self.cancellation_check = cancellation_check
        self.error_log_path = error_log_path

    def run(self):
        """Execute parsing in background thread."""
        try:
            # The heartbeat comes from the batch itself (heartbeat_callback, at
            # most every 250 ms). A QTimer used to be started here too, but run()
            # has no event loop, so it never fired.
            # Create heartbeat callback that emits the heartbeat signal
            def heartbeat_callback():
                try:
                    self.heartbeat.emit()
                except Exception as e:
                    logger.error(f"Error emitting heartbeat signal: {e}", exc_info=True)
            
            # Create a progress callback that emits the Qt signal to the main thread
            def emit_progress(current, total, artifact_name, artifact_type):
                self.progress_update.emit(current, total, artifact_name, artifact_type)
            
            results = self.parser.parse_artifacts_batch(
                self.artifacts,
                progress_callback=emit_progress,
                cancellation_check=self.cancellation_check,
                error_log_path=self.error_log_path,
                heartbeat_callback=heartbeat_callback
            )
            
            # Emit completion signal with exception handling
            try:
                self.parsing_complete.emit(results)
            except Exception as e:
                logger.error(f"Error emitting parsing_complete signal: {e}", exc_info=True)
                # Try to emit error signal instead
                try:
                    self.parsing_error.emit(f"Failed to emit completion signal: {str(e)}")
                except:
                    pass
                    
        except Exception as e:
            logger.error(f"Worker thread exception during parsing: {e}", exc_info=True)
            try:
                self.parsing_error.emit(str(e))
            except Exception as emit_error:
                logger.error(f"Error emitting parsing_error signal: {emit_error}", exc_info=True)


class ParseArtifactsDialog(QDialog):
    """
    Dialog for selecting and parsing offline artifacts.
    
    Features:
    - Tabbed interface by artifact category
    - Checkbox selection (all or individual)
    - Progress tracking during parsing
    - Direct GUI integration after parsing
    
    Signals:
        artifacts_selected: Emitted when user clicks Parse Selected with list of artifact IDs
    """
    
    artifacts_selected = pyqtSignal(list)  # List of artifact types that were parsed
    
    def __init__(self, case_root: str, parent=None):
        """
        Initialize the Parse Artifacts Dialog.
        
        Args:
            case_root: Root directory of the case
            parent: Parent widget (optional)
        """
        super().__init__(parent)
        self.case_root = case_root
        self.artifact_index = ArtifactScanIndex(case_root)
        
        # Track selection state
        self.category_tables: Dict[str, QTableWidget] = {}
        self.category_select_all: Dict[str, QCheckBox] = {}
        self.selected_artifacts: List[str] = []
        
        self.setup_ui()
        self.load_artifacts()
        # Roles for what the per-widget sheets said, once the tables exist.
        try:
            from ui.app_theme import apply_theme
            apply_theme(self)
        except Exception:
            pass
    
    def showEvent(self, event):
        """
        Override showEvent to center dialog after Qt finalizes geometry.
        
        This ensures the dialog is properly centered on screen after show() is called,
        when Qt has finalized the dialog's geometry. Calling centering before show()
        doesn't work correctly because the geometry is not yet determined.
        
        Args:
            event: The show event from Qt
        """
        super().showEvent(event)  # Call parent class showEvent first
        self._center_on_screen()  # Now center with correct geometry
    
    def setup_ui(self):
        """Set up the dialog UI with Crow-eye styling."""
        self.setWindowTitle("Parse Offline Artifacts")
        self.setMinimumSize(900, 600)
        
        # The site look (ui/app_theme.py), set before the widgets exist.
        try:
            from ui.app_theme import begin_theme
            begin_theme(self)
        except Exception:
            if STYLES_AVAILABLE:
                self.setStyleSheet(f"""
                    QDialog {{
                        background-color: {Colors.BG_PRIMARY};
                        color: {Colors.TEXT_PRIMARY};
                    }}
                """)
        
        # Main layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)
        
        # Title
        title_label = QLabel("Parse Offline Artifacts")
        title_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.ACCENT_BLUE if STYLES_AVAILABLE else '#3B82F6'};
                font-size: 20px;
                font-weight: bold;
                font-family: 'Segoe UI', sans-serif;
            }}
        """)
        layout.addWidget(title_label)
        
        # Tab widget for artifact categories
        self.tab_widget = QTabWidget()
        if STYLES_AVAILABLE:
            self.tab_widget.setStyleSheet(CrowEyeStyles.UNIFIED_TAB_STYLE)
        layout.addWidget(self.tab_widget)
        
        # Button layout
        button_layout = QHBoxLayout()
        
        # Select All button (across all categories)
        self.select_all_button = QPushButton("✓ Select All")
        if STYLES_AVAILABLE:
            self.select_all_button.setStyleSheet(CrowEyeStyles.BUTTON_STYLE)
        self.select_all_button.clicked.connect(self.on_select_all_categories)
        button_layout.addWidget(self.select_all_button)
        
        # Deselect All button
        self.deselect_all_button = QPushButton("✗ Deselect All")
        if STYLES_AVAILABLE:
            self.deselect_all_button.setStyleSheet(CrowEyeStyles.SECONDARY_BUTTON)
        self.deselect_all_button.clicked.connect(self.on_deselect_all_categories)
        button_layout.addWidget(self.deselect_all_button)
        
        button_layout.addStretch()
        
        # Cancel button
        self.cancel_button = QPushButton("Cancel")
        if STYLES_AVAILABLE:
            self.cancel_button.setStyleSheet(CrowEyeStyles.SECONDARY_BUTTON)
        self.cancel_button.clicked.connect(self.reject)
        button_layout.addWidget(self.cancel_button)
        
        # Parse Selected button
        self.parse_button = QPushButton("Parse Selected")
        if STYLES_AVAILABLE:
            self.parse_button.setStyleSheet(CrowEyeStyles.GREEN_BUTTON)
        self.parse_button.clicked.connect(self.on_parse_clicked)
        self.parse_button.setEnabled(False)  # Disabled until artifacts selected
        button_layout.addWidget(self.parse_button)
        
        layout.addLayout(button_layout)
    
    def load_artifacts(self) -> None:
        """Load artifacts from ArtifactScanIndex and create tabs."""
        try:
            all_artifacts = self.artifact_index.get_all_artifacts()
            
            if not all_artifacts:
                # Show message if no artifacts available
                self.show_no_artifacts_message()
                return
            
            # Group artifacts by category
            categories: Dict[str, List[ScannedArtifact]] = {}
            for artifact in all_artifacts:
                category = artifact.artifact_type
                if category not in categories:
                    categories[category] = []
                categories[category].append(artifact)
            
            # Create tab for each category
            for category, artifacts in sorted(categories.items()):
                self.create_category_tab(category, artifacts)
            
            logger.info(f"Loaded {len(all_artifacts)} artifacts across {len(categories)} categories")
            
        except Exception as e:
            logger.error(f"Failed to load artifacts: {e}")
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Critical)
            msg_box.setWindowTitle("Error Loading Artifacts")
            msg_box.setText(f"Failed to load artifacts from index:\n{str(e)}")
            if STYLES_AVAILABLE:
                msg_box.setStyleSheet(CrowEyeStyles.MESSAGE_BOX_STYLE)
            msg_box.exec_()
    
    def show_no_artifacts_message(self):
        """Display message when no artifacts are available."""
        no_artifacts_label = QLabel("No artifacts available to parse.\n\n"
                                    "Please scan artifacts using the Offline Importer first.")
        no_artifacts_label.setAlignment(Qt.AlignCenter)
        no_artifacts_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY if STYLES_AVAILABLE else '#E2E8F0'};
                font-size: 14px;
                font-family: 'Segoe UI', sans-serif;
                padding: 40px;
            }}
        """)
        
        # Add to a tab so the UI doesn't look empty
        empty_widget = QWidget()
        empty_layout = QVBoxLayout(empty_widget)
        empty_layout.addWidget(no_artifacts_label)
        self.tab_widget.addTab(empty_widget, "No Artifacts")
    
    def create_category_tab(self, category: str, artifacts: List[ScannedArtifact]) -> QWidget:
        """
        Create a tab for an artifact category.
        
        Args:
            category: Name of the artifact category
            artifacts: List of artifacts in this category
            
        Returns:
            QWidget containing the tab content
        """
        # Create tab widget
        tab_widget = QWidget()
        tab_layout = QVBoxLayout(tab_widget)
        tab_layout.setContentsMargins(10, 10, 10, 10)
        tab_layout.setSpacing(10)
        
        # Select All checkbox with count
        select_all_layout = QHBoxLayout()
        select_all_checkbox = QCheckBox(f"Select All ({len(artifacts)} artifacts)")
        select_all_checkbox.setStyleSheet(f"""
            QCheckBox {{
                color: {Colors.TEXT_PRIMARY if STYLES_AVAILABLE else '#E2E8F0'};
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
                font-weight: bold;
                spacing: 8px;
                padding: 4px;
            }}
        """)
        select_all_checkbox.stateChanged.connect(
            lambda state: self.on_select_all_changed(category, state == Qt.Checked)
        )
        self.category_select_all[category] = select_all_checkbox
        select_all_layout.addWidget(select_all_checkbox)
        select_all_layout.addStretch()
        tab_layout.addLayout(select_all_layout)
        
        # Create table for artifacts
        table = QTableWidget()
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels(["Select", "File Path", "Size", "Scanned", "Status"])
        table.setRowCount(len(artifacts))
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        
        # Apply table styling
        if STYLES_AVAILABLE:
            CrowEyeStyles.apply_table_styles(table)
        
        # Configure column widths
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)  # Select column
        header.setSectionResizeMode(1, QHeaderView.Stretch)  # File Path
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)  # Size
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)  # Scanned
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)  # Status
        
        # Populate table with artifacts
        for row, artifact in enumerate(artifacts):
            # Checkbox for selection
            checkbox_widget = QWidget()
            checkbox_layout = QHBoxLayout(checkbox_widget)
            checkbox_layout.setContentsMargins(0, 0, 0, 0)
            checkbox_layout.setAlignment(Qt.AlignCenter)
            
            checkbox = QCheckBox()
            checkbox.setProperty("artifact_id", artifact.artifact_id)
            checkbox.stateChanged.connect(
                lambda state, cat=category: self.on_artifact_selection_changed(cat)
            )
            checkbox_layout.addWidget(checkbox)
            table.setCellWidget(row, 0, checkbox_widget)
            
            # File path
            path_item = QTableWidgetItem(artifact.current_path)
            path_item.setToolTip(artifact.current_path)
            table.setItem(row, 1, path_item)
            
            # File size (formatted)
            size_str = self.format_file_size(artifact.file_size)
            size_item = QTableWidgetItem(size_str)
            size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            table.setItem(row, 2, size_item)
            
            # Scan timestamp (formatted)
            scan_time = artifact.scan_timestamp.split('T')[0] if 'T' in artifact.scan_timestamp else artifact.scan_timestamp
            scan_item = QTableWidgetItem(scan_time)
            scan_item.setTextAlignment(Qt.AlignCenter)
            table.setItem(row, 3, scan_item)
            
            # Status
            status = "Parsed" if artifact.parsed else "Not Parsed"
            status_item = QTableWidgetItem(status)
            status_item.setTextAlignment(Qt.AlignCenter)
            if artifact.parsed:
                status_item.setForeground(Qt.green)
            table.setItem(row, 4, status_item)
        
        # Store table reference
        self.category_tables[category] = table
        tab_layout.addWidget(table)
        
        # Add tab to tab widget
        self.tab_widget.addTab(tab_widget, category)
        
        return tab_widget
    
    def format_file_size(self, size_bytes: int) -> str:
        """
        Format file size in human-readable format.
        
        Args:
            size_bytes: Size in bytes
            
        Returns:
            Formatted size string (e.g., "12.5 MB")
        """
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size_bytes < 1024.0:
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.1f} TB"
    
    def on_select_all_categories(self) -> None:
        """Select all artifacts across all categories."""
        for category, checkbox in self.category_select_all.items():
            checkbox.setChecked(True)
        self.update_selection_count()
    
    def on_deselect_all_categories(self) -> None:
        """Deselect all artifacts across all categories."""
        for category, checkbox in self.category_select_all.items():
            checkbox.setChecked(False)
        self.update_selection_count()
    
    def on_select_all_changed(self, category: str, checked: bool) -> None:
        """
        Handle select all checkbox state change.
        
        Args:
            category: Category name
            checked: Whether checkbox is checked
        """
        table = self.category_tables.get(category)
        if not table:
            return
        
        # Update all checkboxes in the table (block signals to avoid recursion)
        for row in range(table.rowCount()):
            checkbox_widget = table.cellWidget(row, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox:
                    checkbox.blockSignals(True)
                    checkbox.setChecked(checked)
                    checkbox.blockSignals(False)
        
        self.update_selection_count()
    
    def on_artifact_selection_changed(self, category: str) -> None:
        """
        Handle individual artifact selection change.
        
        Args:
            category: Category name
        """
        table = self.category_tables.get(category)
        select_all = self.category_select_all.get(category)
        
        if not table or not select_all:
            return
        
        # Count selected items
        selected_count = 0
        total_count = table.rowCount()
        
        for row in range(total_count):
            checkbox_widget = table.cellWidget(row, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox and checkbox.isChecked():
                    selected_count += 1
        
        # Update select all checkbox state
        if selected_count == 0:
            select_all.setCheckState(Qt.Unchecked)
        elif selected_count == total_count:
            select_all.setCheckState(Qt.Checked)
        else:
            select_all.setCheckState(Qt.PartiallyChecked)
        
        self.update_selection_count()
    
    def update_selection_count(self) -> None:
        """Update the parse button text with selection count and enable/disable it."""
        selected_count = 0
        
        # Count all selected artifacts across all categories
        for table in self.category_tables.values():
            for row in range(table.rowCount()):
                checkbox_widget = table.cellWidget(row, 0)
                if checkbox_widget:
                    checkbox = checkbox_widget.findChild(QCheckBox)
                    if checkbox and checkbox.isChecked():
                        selected_count += 1
        
        # Update button text and state
        if selected_count > 0:
            self.parse_button.setText(f"Parse Selected ({selected_count})")
            self.parse_button.setEnabled(True)
        else:
            self.parse_button.setText("Parse Selected")
            self.parse_button.setEnabled(False)
    
    def on_parse_clicked(self) -> None:
        """Handle parse button click - collect selected artifacts and start parsing."""
        selected_artifact_ids = []
        
        # Collect all selected artifact IDs
        for table in self.category_tables.values():
            for row in range(table.rowCount()):
                checkbox_widget = table.cellWidget(row, 0)
                if checkbox_widget:
                    checkbox = checkbox_widget.findChild(QCheckBox)
                    if checkbox and checkbox.isChecked():
                        artifact_id = checkbox.property("artifact_id")
                        if artifact_id:
                            selected_artifact_ids.append(artifact_id)
        
        if selected_artifact_ids:
            logger.info(f"User selected {len(selected_artifact_ids)} artifacts for parsing")
            self.selected_artifacts = selected_artifact_ids
            
            # Get the artifact types before parsing
            selected_artifacts_objs = self.get_selected_artifacts()
            artifact_types_before = list(set(a.artifact_type for a in selected_artifacts_objs))
            
            # Parse artifacts with progress tracking
            success, index_save_success, success_count, error_count, parse_results, loading_dialog = self.parse_selected_artifacts_with_progress()
            
            if success:
                # Get the artifact types that were successfully parsed
                try:
                    # Re-load the index to get updated parsed status (only if save succeeded)
                    if index_save_success:
                        self.artifact_index.load()
                        logger.info("Artifact index reloaded successfully")
                    else:
                        logger.warning("Using in-memory artifact index (save failed)")
                    
                    parsed_artifacts = [a for a in self.artifact_index.get_all_artifacts() 
                                       if a.artifact_id in selected_artifact_ids and a.parsed]
                    parsed_artifact_types = list(set(a.artifact_type for a in parsed_artifacts))
                    
                    # Emit signal with the artifact types that were parsed
                    # This triggers auto-load when connected to refresh_gui_tabs_after_parsing in Crow Eye.py
                    if parsed_artifact_types:
                        logger.info(f"Emitting signal for parsed artifact types: {parsed_artifact_types}")
                        print(f"[DEBUG] About to emit artifacts_selected signal with types: {parsed_artifact_types}")
                        
                        # Ensure we're in the main thread for signal emission
                        from PyQt5.QtCore import QMetaObject, Qt, Q_ARG
                        from PyQt5.QtWidgets import QApplication
                        
                        # Emit the signal
                        self.artifacts_selected.emit(parsed_artifact_types)
                        
                        # Force immediate processing of the signal
                        QApplication.processEvents()
                        
                        print(f"[DEBUG] Signal emitted and processed")
                    else:
                        # Fallback to artifact types before parsing if we can't determine which were successful
                        logger.warning("Could not determine parsed artifact types, using selected types")
                        print(f"[DEBUG] Emitting fallback signal with types: {artifact_types_before}")
                        self.artifacts_selected.emit(artifact_types_before)
                        from PyQt5.QtWidgets import QApplication
                        QApplication.processEvents()
                        print(f"[DEBUG] Fallback signal emitted and processed")
                    
                    # NOTE: Data loading to GUI is handled by the signal connection above.
                    # The parent (Crow Eye or OfflineImporterGUI) connects artifacts_selected signal
                    # to their respective refresh methods. This is the correct Qt architecture pattern.
                    
                    # Process events to ensure signal is handled before closing dialogs
                    from PyQt5.QtWidgets import QApplication
                    QApplication.processEvents()
                    
                    # Give the GUI a moment to process the data loading.
                    # Waited in an event loop, not time.sleep(): sleeping froze
                    # the loading dialog's animation for the whole half second.
                    from PyQt5.QtCore import QEventLoop, QTimer
                    _pause = QEventLoop()
                    QTimer.singleShot(500, _pause.quit)
                    _pause.exec_()
                    
                    # Close loading dialog now that data is loaded
                    if loading_dialog:
                        print("[DEBUG] Closing loading dialog after data load...")
                        loading_dialog.close()
                        print("[DEBUG] Loading dialog closed")
                    
                    # The main window shows the Parse Status Report once its
                    # tables are loaded (ParserInvoker recorded this batch).
                    # Showing this dialog as well stacked two summaries, the
                    # first one titled "Successfully parsed" regardless.
                    if self._parse_status_recorded():
                        print("[ParseArtifacts] Per-artifact results are in the Parse Status Report")
                    else:
                        self._show_parsing_complete_dialog(parse_results, success_count, error_count, selected_artifacts_objs)
                        
                except Exception as e:
                    logger.error(f"Failed to determine parsed artifact types: {e}")
                    # Fallback to artifact types before parsing
                    self.artifacts_selected.emit(artifact_types_before)
                    
                    # Close loading dialog on error
                    if loading_dialog:
                        loading_dialog.close()
                
                self.accept()
        else:
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Warning)
            msg_box.setWindowTitle("No Artifacts Selected")
            msg_box.setText("Please select at least one artifact to parse.")
            if STYLES_AVAILABLE:
                msg_box.setStyleSheet(CrowEyeStyles.MESSAGE_BOX_STYLE)
            msg_box.exec_()
    
    def select_only(self, artifact_ids) -> int:
        """Tick exactly the artifacts in `artifact_ids` (the rest unticked) and
        return how many were found - how the Offline Importer parses what one
        COLLECT brought in, through the same parse as the button."""
        wanted = set(artifact_ids or ())
        n = 0
        for table in self.category_tables.values():
            for row in range(table.rowCount()):
                widget = table.cellWidget(row, 0)
                box = widget.findChild(QCheckBox) if widget else None
                if box is None:
                    continue
                hit = box.property("artifact_id") in wanted
                box.setChecked(hit)
                n += 1 if hit else 0
        return n

    def get_selected_artifacts(self) -> List[ScannedArtifact]:
        """
        Get the full ScannedArtifact objects for selected artifacts.
        
        Returns:
            List of ScannedArtifact objects that were selected
        """
        all_artifacts = self.artifact_index.get_all_artifacts()
        return [
            artifact for artifact in all_artifacts
            if artifact.artifact_id in self.selected_artifacts
        ]
    
    def _center_on_screen(self):
        """Center the dialog on the screen (Bug Fix #5)."""
        from PyQt5.QtWidgets import QApplication
        
        # Get screen geometry
        screen = QApplication.desktop().screenGeometry()
        
        # Calculate center position
        center_x = (screen.width() - self.width()) // 2
        center_y = (screen.height() - self.height()) // 2
        
        # Move dialog to center
        self.move(center_x, center_y)
    
    def _determine_artifact_status(self, artifact_type: str, results: list) -> dict:
        """
        Determine status for an artifact type based on success rate (Bug Fix #4).
        
        Args:
            artifact_type: Type of artifact (Registry, AmCache, etc.)
            results: List of ParserResult for this artifact type
        
        Returns:
            dict with keys: status, files_success, files_total, records_total, details
        """
        total_files = len(results)
        success_files = sum(1 for r in results if r.success)
        success_rate = success_files / total_files if total_files > 0 else 0
        
        # Apply 75% threshold rule
        if success_rate > 0.75:
            status = "✓ Success"
        elif success_rate > 0:
            status = "⚠ Partial"
        else:
            status = "✗ Failed"
        
        # Calculate total records
        records_total = sum(r.records_parsed for r in results)
        
        # Generate details
        failed_count = total_files - success_files
        if failed_count == 0:
            details = "Complete"
        else:
            details = f"{failed_count} failed"
        
        return {
            "status": status,
            "files_success": success_files,
            "files_total": total_files,
            "records_total": records_total,
            "details": details
        }
    
    def _format_results_table(self, results_by_type: dict) -> str:
        """
        Format results as per-artifact-type status table (Bug Fix #4).
        
        Args:
            results_by_type: dict mapping artifact_type to list of ParserResult
        
        Returns:
            Formatted table string
        """
        lines = []
        
        # Header
        lines.append(f"{'Artifact Type':<15} | {'Status':<10} | {'Files':<12} | {'Database':<10} | {'Details':<15}")
        lines.append("─" * 15 + "┼" + "─" * 11 + "┼" + "─" * 13 + "┼" + "─" * 11 + "┼" + "─" * 15)
        
        # Rows
        for artifact_type, results in sorted(results_by_type.items()):
            status_info = self._determine_artifact_status(artifact_type, results)
            
            files_str = f"{status_info['files_success']}/{status_info['files_total']}"
            records_str = f"{status_info['records_total']:,}"
            
            lines.append(
                f"{artifact_type:<15} │ {status_info['status']:<10} │ {files_str:<12} │ "
                f"{records_str:<10} │ {status_info['details']:<15}"
            )
        
        return "\n".join(lines)
    
    def _parse_status_recorded(self) -> bool:
        """True when this parse left a parse-status run for the report to show."""
        try:
            from utils.parse_status import ParseStatusStore
            run = ParseStatusStore(str(self.case_root)).last_run()
            return bool(run and run.get("finished") and run.get("mode") in ("offline", "image"))
        except Exception:
            return False

    def _show_parsing_complete_dialog(self, parse_results: list, success_count: int, error_count: int, selected_artifacts: list):
        """
        Show smart completion dialog with QTableWidget AFTER data has loaded into GUI.
        
        Args:
            parse_results: List of ParserResult objects
            success_count: Number of successful parses
            error_count: Number of failed parses
            selected_artifacts: List of selected ScannedArtifact objects
        """
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView
        from PyQt5.QtCore import Qt
        
        # Group results by artifact type (paired by artifact id, not position)
        from .parser_invoker import pair_results
        results_by_type = {}
        for artifact, result in pair_results(selected_artifacts, parse_results):
            
            if artifact.artifact_type not in results_by_type:
                results_by_type[artifact.artifact_type] = []
            results_by_type[artifact.artifact_type].append(result)
        
        # Calculate total records
        total_records = sum(r.records_parsed for r in parse_results if r.success)
        
        # Create custom dialog
        dialog = QDialog(self)
        dialog.setWindowTitle("✓ Parsing Complete - Data Loaded")
        dialog.setMinimumSize(800, 500)
        
        # Apply Crow-eye styling
        if STYLES_AVAILABLE:
            dialog.setStyleSheet(f"""
                QDialog {{
                    background-color: {Colors.BG_PRIMARY};
                    color: {Colors.TEXT_PRIMARY};
                }}
            """)
        
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)
        
        # Title and summary
        title_label = QLabel(f"✓ Successfully parsed {success_count} artifact(s) and loaded data into GUI")
        title_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.ACCENT_BLUE if STYLES_AVAILABLE else '#3B82F6'};
                font-size: 16px;
                font-weight: bold;
                font-family: 'Segoe UI', sans-serif;
                padding: 10px;
            }}
        """)
        layout.addWidget(title_label)
        
        # Summary stats
        summary_label = QLabel(
            f"📊 Total Records: {total_records:,}  |  "
            f"Artifact Types: {len(results_by_type)}  |  "
            f"Status: All data loaded and ready to view"
        )
        summary_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY if STYLES_AVAILABLE else '#E2E8F0'};
                font-size: 13px;
                font-family: 'Segoe UI', sans-serif;
                padding: 5px 10px;
            }}
        """)
        layout.addWidget(summary_label)
        
        # Smart QTableWidget
        table = QTableWidget()
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels(["Artifact Type", "Status", "Files", "Records", "Details"])
        table.setRowCount(len(results_by_type))
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSortingEnabled(True)  # Make it sortable!
        
        # Apply table styling
        if STYLES_AVAILABLE:
            CrowEyeStyles.apply_table_styles(table)
        
        # Configure column widths
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)  # Artifact Type
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)  # Status
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)  # Files
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)  # Records
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)  # Details
        
        # Populate table
        row = 0
        for artifact_type in sorted(results_by_type.keys()):
            results = results_by_type[artifact_type]
            status_info = self._determine_artifact_status(artifact_type, results)
            
            # Artifact Type
            type_item = QTableWidgetItem(artifact_type)
            table.setItem(row, 0, type_item)
            
            # Status
            status_item = QTableWidgetItem(status_info['status'])
            status_item.setTextAlignment(Qt.AlignCenter)
            # The status in its meaning colour: Success / Partial / Failed
            kind = ("ok" if "Success" in status_info['status'] else
                    "warn" if "Partial" in status_info['status'] else
                    "bad" if "Failed" in status_info['status'] else None)
            if kind:
                try:
                    from ui.app_theme import STATUS_COLORS
                    from PyQt5.QtGui import QColor
                    status_item.setForeground(QColor(STATUS_COLORS[kind]))
                except ImportError:
                    if kind == "ok":
                        status_item.setForeground(Qt.green)
            table.setItem(row, 1, status_item)
            
            # Files
            files_item = QTableWidgetItem(f"{status_info['files_success']}/{status_info['files_total']}")
            files_item.setTextAlignment(Qt.AlignCenter)
            table.setItem(row, 2, files_item)
            
            # Records
            records_item = QTableWidgetItem(f"{status_info['records_total']:,}")
            records_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            table.setItem(row, 3, records_item)
            
            # Details
            details_item = QTableWidgetItem(status_info['details'])
            details_item.setTextAlignment(Qt.AlignCenter)
            table.setItem(row, 4, details_item)
            
            row += 1
        
        layout.addWidget(table)
        
        # OK button
        ok_button = QPushButton("OK")
        ok_button.setMinimumWidth(120)
        if STYLES_AVAILABLE:
            ok_button.setStyleSheet(CrowEyeStyles.GREEN_BUTTON)
        ok_button.clicked.connect(dialog.accept)
        
        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(ok_button)
        layout.addLayout(button_layout)

        _apply_theme(dialog, primary=ok_button, title=title_label)

        # Show dialog
        dialog.exec_()
    
    def show_error_dialog_with_status(self, status_table: str, error_messages: List[tuple], success_count: int, error_count: int) -> None:
        """
        Display enlarged error dialog with per-artifact-type status and parsing results (Bug Fix #4).
        
        Args:
            status_table: Formatted per-artifact-type status table
            error_messages: List of tuples (artifact_type, filename, error_message)
            success_count: Number of successfully parsed artifacts
            error_count: Number of failed artifacts
        """
        from PyQt5.QtWidgets import QTextEdit, QVBoxLayout, QPushButton, QApplication

        # Create custom dialog subclass with showEvent override for proper centering
        class CenteredErrorDialog(QDialog):
            """Error dialog that centers itself after Qt finalizes geometry"""
            def showEvent(self, event):
                """Override showEvent to center dialog after Qt finalizes geometry"""
                super().showEvent(event)
                # Center on screen after geometry is finalized
                screen = QApplication.desktop().screenGeometry()
                center_x = (screen.width() - self.width()) // 2
                center_y = (screen.height() - self.height()) // 2
                self.move(center_x, center_y)
        
        # Create custom dialog with 900x600 size
        error_dialog = CenteredErrorDialog(self)
        error_dialog.setWindowTitle("Parsing Completed with Errors")
        error_dialog.setMinimumSize(900, 600)
        
        # Apply Crow-eye styling
        if STYLES_AVAILABLE:
            error_dialog.setStyleSheet(f"""
                QDialog {{
                    background-color: {Colors.BG_PRIMARY};
                    color: {Colors.TEXT_PRIMARY};
                }}
            """)
        
        # Create layout
        dialog_layout = QVBoxLayout(error_dialog)
        dialog_layout.setContentsMargins(20, 20, 20, 20)
        dialog_layout.setSpacing(15)
        
        # Summary label with status table
        summary_text = (
            f"Artifact parsing finished with some issues.\n\n"
            f"PER-ARTIFACT-TYPE STATUS:\n\n"
            f"{status_table}\n\n"
            f"Total: {success_count} Success, {error_count} Failed"
        )
        summary_label = QLabel(summary_text)
        summary_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY if STYLES_AVAILABLE else '#E2E8F0'};
                font-size: 14px;
                font-weight: bold;
                font-family: 'Consolas', 'Courier New', monospace;
                padding: 10px;
            }}
        """)
        dialog_layout.addWidget(summary_label)
        
        # Error details text edit (scrollable)
        error_text = QTextEdit()
        error_text.setReadOnly(True)
        
        # Bug Fix #4: Group errors by artifact type and show per-type status
        # Group error messages by artifact type
        errors_by_type = {}
        for artifact_type, filename, error_msg in error_messages:
            if artifact_type not in errors_by_type:
                errors_by_type[artifact_type] = []
            errors_by_type[artifact_type].append((filename, error_msg))
        
        # Format error messages with per-artifact-type view
        error_lines = []
        error_lines.append("DETAILED ERROR LOG:")
        error_lines.append("=" * 120)
        error_lines.append("")
        
        for artifact_type in sorted(errors_by_type.keys()):
            error_lines.append(f"[{artifact_type}]")
            error_lines.append("-" * 120)
            for filename, error_msg in errors_by_type[artifact_type]:
                error_lines.append(f"  File: {filename}")
                error_lines.append(f"  Error: {error_msg}")
                error_lines.append("")
        
        error_text.setPlainText("\n".join(error_lines))
        
        # Apply styling to text edit
        if STYLES_AVAILABLE:
            error_text.setStyleSheet(f"""
                QTextEdit {{
                    background-color: {Colors.BG_PANELS};
                    color: {Colors.TEXT_PRIMARY};
                    font-family: 'Consolas', 'Courier New', monospace;
                    font-size: 11px;
                    border: 3px solid {Colors.ACCENT_BLUE};
                    border-radius: 4px;
                    padding: 8px;
                }}
            """)
        else:
            error_text.setStyleSheet("""
                QTextEdit {
                    font-family: 'Consolas', 'Courier New', monospace;
                    font-size: 11px;
                    padding: 8px;
                }
            """)
        
        dialog_layout.addWidget(error_text)
        
        # Close button
        close_button = QPushButton("Close")
        if STYLES_AVAILABLE:
            close_button.setStyleSheet(CrowEyeStyles.BUTTON_STYLE)
        close_button.clicked.connect(error_dialog.accept)
        
        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(close_button)
        dialog_layout.addLayout(button_layout)

        _apply_theme(error_dialog, ghost=close_button, log_well=error_text)

        # Show dialog modally (centering handled by showEvent)
        error_dialog.exec_()

    def on_progress_update(self, current: int, total: int, artifact_name: str, artifact_type: str):
        """Update loading dialog with current parsing status (runs on main thread)."""
        if not hasattr(self, 'loading_dialog') or not self.loading_dialog:
            return
        
        # Ensure dialog stays visible (Bug Fix 3.3)
        if not self.loading_dialog.isVisible():
            logger.warning("LoadingDialog became invisible, re-showing")
            self.loading_dialog.show()
            self.loading_dialog.raise_()
            self.loading_dialog.activateWindow()
        
        # Initialize step progress tracking if not present
        if not hasattr(self, 'step_progress'):
            self.step_progress = {}
            
        # Update progress based on artifact type and ranges
        if hasattr(self, 'type_to_step_index') and self.type_to_step_index:
            total_steps = len(self.type_to_step_index)
            
            # Seed all steps in step_progress first
            for t in self.type_to_step_index:
                if t not in self.step_progress:
                    self.step_progress[t] = 0.0
            
            # Handle overall completion
            if artifact_name == "Complete":
                for t in self.type_to_step_index:
                    self.step_progress[t] = 1.0
                overall_percent = 100
                completed_steps = total_steps
            else:
                if artifact_type and hasattr(self, 'step_ranges') and artifact_type in self.step_ranges:
                    range_info = self.step_ranges[artifact_type]
                    start_count = range_info['start']
                    count = range_info['count']
                    is_directory = range_info['is_directory']
                    
                    if is_directory:
                        # Directory parser runs once; progress is 0.0 while active
                        step_progress = 0.0
                    else:
                        if count > 0:
                            step_progress = min(1.0, max(0.0, (current - start_count) / count))
                        else:
                            step_progress = 1.0
                    
                    self.step_progress[artifact_type] = step_progress
                    
                    # Ensure finished prior steps are marked 1.0, and unstarted subsequent steps are 0.0
                    current_step_idx = self.type_to_step_index[artifact_type]
                    for t, step_idx in self.type_to_step_index.items():
                        if step_idx < current_step_idx:
                            self.step_progress[t] = 1.0
                        elif step_idx > current_step_idx:
                            self.step_progress[t] = 0.0
                else:
                    # Fallback if no step_ranges or unknown type
                    if artifact_type:
                        denom = max(1, total)
                        self.step_progress[artifact_type] = min(1.0, current / denom)
            
            # Calculate overall progress from completed/current steps
            avg_fraction = sum(self.step_progress.values()) / total_steps
            overall_percent = int(avg_fraction * 100)
            completed_steps = sum(1 for f in self.step_progress.values() if f >= 1.0)
            
            filename = os.path.basename(artifact_name)
            
            # If we have a filename, include it in the status
            status_msg = f"Parsing {artifact_type}"
            if filename and filename != artifact_type:
                status_msg += f": {filename}"
            
            # Log the message to the console area in the dialog
            if artifact_type in self.type_to_step_index:
                step_idx = self.type_to_step_index[artifact_type]
                self.loading_dialog.add_log_message(f"Step {step_idx + 1}: {status_msg}")
            else:
                self.loading_dialog.add_log_message(status_msg)
                
            # Update overall progress bar values
            self.loading_dialog.update_overall_progress(overall_percent, completed_steps, total_steps)
            
            # If it's the "Complete" message from ParserInvoker
            if artifact_name == "Complete":
                self.loading_dialog.show_completion("ARTIFACT PARSING COMPLETE")
        
        # No processEvents() here: this handler already runs inside the parse's
        # event loop (loop.exec_()), which repaints on its own. Pumping again
        # from inside a handler re-entered it with the next progress signal,
        # several times a second, the pattern Crow Eye.py removed from its
        # own parse loop.

    def on_parsing_complete(self, results):
        """Handle parsing completion (runs on main thread)."""
        self.parse_results = results
        self.worker_finished = True

    def on_parsing_error(self, error_msg):
        """Handle parsing error (runs on main thread)."""
        self.worker_error = error_msg
        self.worker_finished = True

    def on_heartbeat(self):
        """The worker's heartbeat (runs on the main thread). Nothing to do: the
        parse's event loop keeps the animation running, and pumping events
        from inside this handler, four times a second, only re-entered the
        progress handlers while they were still drawing."""
        return None

    def parse_selected_artifacts_with_progress(self) -> tuple[bool, bool, int, int, list, object]:
        """
        Parse selected artifacts with progress tracking using LoadingDialog.
        
        Returns:
            Tuple of (success, index_save_success, success_count, error_count, parse_results, loading_dialog)
            - success: True if parsing process completed (even with partial failures)
            - index_save_success: True if artifact index was saved successfully
            - success_count: Number of artifacts parsed successfully
            - error_count: Number of artifacts that failed to parse
            - parse_results: List of ParserResult objects for displaying results dialog
            - loading_dialog: LoadingDialog object (kept open for data loading phase)
        """
        selected_artifacts = self.get_selected_artifacts()
        if not selected_artifacts:
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Warning)
            msg_box.setWindowTitle("No Artifacts Selected")
            msg_box.setText("Please select at least one artifact to parse.")
            if STYLES_AVAILABLE:
                msg_box.setStyleSheet(CrowEyeStyles.MESSAGE_BOX_STYLE)
            msg_box.exec_()
            return False, False, 0, 0, [], None
        
        # Create LoadingDialog for consistent UI with live parsers (Requirement 3)
        if LOADING_DIALOG_AVAILABLE:
            # Use self as parent to prevent active modal dialog from blocking this dialog (Fixing modality bug)
            self.loading_dialog = LoadingDialog("PARSING ARTIFACTS", self, phase="parsing")
            
            # The dialog styles itself; per-caller overrides (OVERLAY_*) made the
            # same dialog look different depending on who opened it.
           
            # Requirement 2: Group and order steps by artifact type (same as live parsers)
            canonical_order = [
                'link_jumplist', 'Registry', 'Prefetch', 'EVTX', 'ShimCache', 
                'AmCache', 'RecycleBin', 'SRUM', 'Browser', 'AIAgents', 'MFT', 'USN'
            ]
            
            # Get unique artifact types from selected artifacts
            unique_types = []
            for t in canonical_order:
                if any(a.artifact_type == t for a in selected_artifacts):
                    unique_types.append(t)
            
            # Add any other types not in canonical order
            other_types = sorted(list(set(a.artifact_type for a in selected_artifacts if a.artifact_type not in canonical_order)))
            unique_types.extend(other_types)
            
            # Set steps based on unique artifact types
            steps = [f"Analyzing {t}" for t in unique_types]
            self.loading_dialog.set_steps(steps)
            # The checklist: one row per artifact type, filled in by the parser
            # frames ParserInvoker runs each parser in (utils/parse_logging.py).
            try:
                from utils.parse_status import artifact_label, canonical_artifact
                rows, seen = [], set()
                for t in unique_types:
                    key = canonical_artifact(t)
                    if key and key not in seen:
                        seen.add(key)
                        rows.append((key, artifact_label(key)))
                if 'MFT' in unique_types and 'USN' in unique_types:
                    rows.append(('mft_usn_correlation', artifact_label('mft_usn_correlation')))
                source = (getattr(self, 'run_source', None) or {}).get('image')
                mode = getattr(self, 'source_mode', 'offline')
                self.loading_dialog.set_source(
                    "Parsing %s  (%s)" % (source or os.path.join(self.case_root, 'live_acquisition'),
                                          'forensic image' if mode == 'image' else 'offline'))
                self.loading_dialog.set_checklist(rows)
            except Exception as e:
                logger.debug("Checklist not shown: %s", e)
            self.loading_dialog.show()
            
            # Force dialog to front and ensure visibility (Bug Fix 3.3)
            self.loading_dialog.raise_()  # Bring to front
            self.loading_dialog.activateWindow()  # Activate window
            
            # Force immediate rendering
            from PyQt5.QtWidgets import QApplication
            QApplication.processEvents()
            
            # Debug logging for visibility and window state
            logger.info(f"LoadingDialog visibility: {self.loading_dialog.isVisible()}, window state: {self.loading_dialog.windowState()}")
            
            # Group artifacts by type for progress calculation
            artifacts_by_type = {}
            for a in selected_artifacts:
                if a.artifact_type not in artifacts_by_type:
                    artifacts_by_type[a.artifact_type] = []
                artifacts_by_type[a.artifact_type].append(a)
                
            # Build execution order step ranges
            self.step_ranges = {}
            current_idx = 0
            
            # Sort the artifact types based on canonical order (same as parser_invoker.py)
            ordered_selected_types = sorted(
                artifacts_by_type.keys(),
                key=lambda x: canonical_order.index(x) if x in canonical_order else len(canonical_order)
            )
            
            for t in ordered_selected_types:
                n_files = len(artifacts_by_type.get(t, []))
                if t == 'Unknown':
                    current_idx += n_files
                    continue
                
                is_directory_parser = t in ['Prefetch', 'EVTX', 'SRUM', 'Registry', 'link_jumplist', 'RecycleBin', 'Browser',
                                             'AIAgents', 'AmCache']
                self.step_ranges[t] = {
                    'start': current_idx,
                    'count': n_files,
                    'is_directory': is_directory_parser
                }
                current_idx += n_files

            # Map artifact types to their step index for progress reporting
            self.type_to_step_index = {t: i for i, t in enumerate(unique_types)}
            
            # Start log capture (same as live parsers - Crow Eye.py line 6991)
            self.loading_dialog.start_log_capture()

            # Connect cancellation signal
            def on_cancelled():
                self.cancelled = True
                logger.warning("User clicked cancel in LoadingDialog")
                
                # Update dialog title to show cancellation is in progress
                if LOADING_DIALOG_AVAILABLE:
                    self.loading_dialog.title_label.setText("CANCELLING OPERATION...")
                    self.loading_dialog.add_log_message("\n⚠ Cancellation requested - waiting for current operation to complete...")
                
            self.loading_dialog.cancelled.connect(on_cancelled)
        else:
            # Fallback to QProgressDialog if LoadingDialog not available
            self.loading_dialog = None
            self.type_to_step_index = {}
        
        # Initialize parser
        from Artifacts_Collectors.Offline_Importer.parser_invoker import ParserInvoker
        parser = ParserInvoker(self.case_root)
        # 'image' when opened from ImageParsingDialog; labels the parse status.
        parser.mode = getattr(self, 'source_mode', 'offline')
        # From the image window: the session's issues, what was found but not
        # extracted, and what was read - so its report covers the whole session.
        parser.session_issues = list(getattr(self, 'session_issues', []) or [])
        parser.collection_failures = dict(getattr(self, 'collection_failures', {}) or {})
        parser.run_source = dict(getattr(self, 'run_source', {}) or {})
        parser.extraction_scope = getattr(self, 'extraction_scope', None)
        if self.loading_dialog is not None:
            parser.artifact_progress = self.loading_dialog.on_artifact_event

        # Track results
        self.parse_results = []
        self.cancelled = False
        self.worker_finished = False
        self.worker_error = None
        
        try:
            # Create error log file path (Bug Fix #6: Use offline_parsing_logs.txt)
            error_log_path = os.path.join(self.case_root, "offline_parsing_logs.txt")
            
            # Bug Fix #3: Create and start worker thread
            worker = ParsingWorker(
                parser,
                selected_artifacts,
                None,
                lambda: self.cancelled,
                error_log_path
            )
            
            # Connect worker signals with exception handling using QueuedConnection
            try:
                worker.progress_update.connect(self.on_progress_update, Qt.QueuedConnection)
                worker.parsing_complete.connect(self.on_parsing_complete, Qt.QueuedConnection)
                worker.parsing_error.connect(self.on_parsing_error, Qt.QueuedConnection)
                worker.heartbeat.connect(self.on_heartbeat, Qt.QueuedConnection)
            except Exception as e:
                logger.error(f"Error connecting worker signals: {e}", exc_info=True)
                raise
            
            # The wait loop is connected BEFORE the worker starts: a parse that
            # ends at once (nothing to read) finished before the connect, and
            # loop.exec_() below then never returned.
            from PyQt5.QtCore import QEventLoop
            loop = QEventLoop()
            worker.finished.connect(loop.quit, Qt.QueuedConnection)

            # Start worker thread (non-blocking)
            worker.start()
            # Crow-Eye is busy while this parses: feature windows in the main
            # window refuse to open meanwhile (ui/busy_guard.py). Released by
            # itself when the thread stops; the main-window load that follows
            # marks its own section.
            try:
                from ui import busy_guard
                busy_guard.begin("Parsing offline artifacts", alive=worker.isRunning, writes_case=True)
            except Exception:
                pass

            # Run event loop - this keeps GUI responsive while waiting
            try:
                loop.exec_()
            except Exception as e:
                logger.error(f"Error in event loop execution: {e}", exc_info=True)
                raise
            
            # Check for worker errors
            if self.worker_error:
                raise Exception(self.worker_error)
            
            # Clean up worker thread
            try:
                worker.wait()  # Ensure thread is fully finished
            except Exception as e:
                logger.error(f"Error waiting for worker thread: {e}", exc_info=True)
            
            # Update artifact index with parsed status. Results are paired with
            # their artifacts by id: the invoker returns them grouped by type,
            # so the i-th result was often another file's.
            from .parser_invoker import pair_results
            paired = pair_results(selected_artifacts, self.parse_results)

            # Group results by artifact type to avoid duplicate messages for directory-based parsers
            results_by_type = {}
            for artifact, result in paired:
                
                if artifact.artifact_type not in results_by_type:
                    results_by_type[artifact.artifact_type] = {
                        'artifacts': [],
                        'results': [],
                        'total_records': 0,
                        'success_count': 0,
                        'error_count': 0
                    }
                
                results_by_type[artifact.artifact_type]['artifacts'].append(artifact)
                results_by_type[artifact.artifact_type]['results'].append(result)
                
                if result.success:
                    results_by_type[artifact.artifact_type]['success_count'] += 1
                    results_by_type[artifact.artifact_type]['total_records'] += result.records_parsed
                else:
                    results_by_type[artifact.artifact_type]['error_count'] += 1
            
            # Update index and show ONE summary message per artifact type
            for artifact_type, type_data in results_by_type.items():
                # Mark all successful artifacts as parsed
                for artifact, result in zip(type_data['artifacts'], type_data['results']):
                    if result.success:
                        try:
                            self.artifact_index.mark_as_parsed(artifact.artifact_id)
                        except KeyError as e:
                            logger.error(f"Artifact {artifact.artifact_id} not found in index: {e}", exc_info=True)
                        except Exception as e:
                            logger.error(f"Failed to mark artifact {artifact.artifact_id} as parsed: {e}", exc_info=True)
                
                # Show ONE summary message per artifact type
                if LOADING_DIALOG_AVAILABLE:
                    success_count = type_data['success_count']
                    error_count = type_data['error_count']
                    total_records = type_data['total_records']
                    total_files = len(type_data['artifacts'])
                    
                    if success_count > 0:
                        if success_count == total_files:
                            # All files succeeded
                            self.loading_dialog.add_log_message(f"✓ {artifact_type}: Successfully parsed {total_records} records from {total_files} file(s)")
                        else:
                            # Partial success
                            self.loading_dialog.add_log_message(f"⚠ {artifact_type}: Parsed {total_records} records from {success_count}/{total_files} file(s)")
                    
                    if error_count > 0:
                        # Show error summary
                        error_details = []
                        for result in type_data['results']:
                            if not result.success and result.errors:
                                error_details.extend(result.errors)
                        
                        if error_details:
                            error_summary = error_details[0] if len(error_details) == 1 else f"{len(error_details)} errors"
                            self.loading_dialog.add_log_message(f"✗ {artifact_type}: {error_count} file(s) FAILED - {error_summary}")
            
            # Save updated index with verification
            index_save_success = False
            try:
                print("[DEBUG] About to save artifact index...")
                self.artifact_index.save()
                index_save_success = True
                logger.info("Artifact index saved successfully")
                print("Artifact index saved successfully")
                print("[DEBUG] Index save completed, continuing...")
            except Exception as e:
                logger.error(f"Failed to save artifact index: {e}", exc_info=True)
                print(f"[ERROR] Failed to save artifact index: {e}")
                if LOADING_DIALOG_AVAILABLE:
                    self.loading_dialog.add_log_message(f"⚠ Warning: Failed to save artifact index: {str(e)}")

            # Keep loading_dialog open so it can show data loading progress
            
            # Summary stats
            print("[DEBUG] Calculating summary stats...")
            counted = [r for r in self.parse_results if not getattr(r, "skipped", False)]
            success_count = sum(1 for r in counted if r.success)
            error_count = len(counted) - success_count
            print(f"[DEBUG] Summary: {success_count} success, {error_count} errors")
            
            if LOADING_DIALOG_AVAILABLE:
                try:
                    errors_list = []
                    warnings_list = []
                    for artifact, result in paired:
                        if not result.success and result.errors:
                            for err in result.errors:
                                errors_list.append(f"{artifact.artifact_type}: {err}")
                        if result.warnings:
                            for warn in result.warnings:
                                warnings_list.append(f"{artifact.artifact_type}: {warn}")

                    if errors_list:
                        self.loading_dialog.add_log_message(f"Errors ({len(errors_list)})")
                        for err in errors_list:
                            self.loading_dialog.add_log_message(f" {err}")
                        self.loading_dialog.add_log_message("")
                        
                    if warnings_list:
                        self.loading_dialog.add_log_message(f"Warnings ({len(warnings_list)})")
                        for warn in warnings_list:
                            self.loading_dialog.add_log_message(f" {warn}")
                    
                    # Update dialog to show data loading phase
                    self.loading_dialog.add_log_message("\n📊 LOADING DATA INTO GUI TABLES...")
                    self.loading_dialog.title_label.setText("LOADING DATA INTO GUI")
                    from PyQt5.QtWidgets import QApplication
                    QApplication.processEvents()
                    print("[DEBUG] Loading dialog updated for data loading phase")
                except Exception as e:
                    logger.error(f"Error updating loading dialog: {e}", exc_info=True)
                    print(f"[ERROR] Exception in loading dialog: {e}")
                    import traceback
                    traceback.print_exc()
            
            # Show results summary dialog with enhanced details
            print("[DEBUG] Preparing results data for dialog (will be shown after data loads)...")
            # Don't show dialog here - return the data so it can be shown after GUI loads
            # The dialog will be displayed in on_parse_clicked() after refresh_gui_tabs_after_parsing()
            # Keep loading_dialog open so it can show data loading progress
            
            logger.info(f"Parsing complete: {success_count} success, {error_count} errors")
            return True, index_save_success, success_count, error_count, self.parse_results, self.loading_dialog if LOADING_DIALOG_AVAILABLE else None
            
        except Exception as e:
            logger.error(f"Parsing failed: {e}", exc_info=True)
            if LOADING_DIALOG_AVAILABLE:
                try:
                    self.loading_dialog.add_log_message(f"[Error] Parsing failed: {str(e)}")
                    # Keep error dialog open longer (same as live parsers - Crow Eye.py line 7017)
                    from PyQt5.QtCore import QTimer
                    from PyQt5.QtWidgets import QApplication
                    QApplication.processEvents()
                    QTimer.singleShot(3000, self.loading_dialog.close)
                except Exception as dialog_error:
                    logger.error(f"Failed to update loading dialog: {dialog_error}", exc_info=True)
            
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Critical)
            msg_box.setWindowTitle("Parsing Error")
            msg_box.setText(f"An error occurred during parsing:\n{str(e)}")
            if STYLES_AVAILABLE:
                msg_box.setStyleSheet(CrowEyeStyles.MESSAGE_BOX_STYLE)
            msg_box.exec_()
            return False, False, 0, 0, [], None
        
        finally:
            # Always stop log capture (same as live parsers - Crow Eye.py line 7023)
            if LOADING_DIALOG_AVAILABLE:
                try:
                    self.loading_dialog.stop_log_capture()
                except Exception as e:
                    logger.error(f"Failed to stop log capture: {e}", exc_info=True)
