"""
Pipeline Builder Widget
Interface for creating and editing pipeline configurations.
"""

import os
from datetime import datetime
from typing import Optional, List
from pathlib import Path

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel, QLineEdit,
    QTextEdit, QPushButton, QListWidget, QListWidgetItem, QFileDialog,
    QMessageBox, QSplitter, QFormLayout, QMenu
)
from PyQt5.QtCore import Qt, pyqtSignal, QTimer, QSize
from .crow_eye_icons import CrowEyeIcons, engine_icon, pair_icon_size, wing_icon
from PyQt5.QtGui import QIcon
from ui.app_theme import set_variant, set_status, font as theme_font
from PyQt5.QtGui import QFont


from ..config import PipelineConfig, FeatherConfig, WingConfig
from ..engine import engine_registry
from ..config.wing_config import behaviour_fields_of, wing_category_label
from ..integration.feather_mappings import (
    detect_artifact_type_from_name,
    get_artifact_type_info,
    get_parent_artifact_type,
    ENHANCED_ARTIFACT_TYPES
)
from .crow_eye_icons import apply_status_to_label


class PipelineBuilderWidget(QWidget):
    """Widget for building and editing pipeline configurations"""
    
    pipeline_modified = pyqtSignal()
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        self.current_pipeline: Optional[PipelineConfig] = None
        self.config_manager = None # Will be set by correlation integration
        self.case_directory = None # Case directory for extracting case name
        self.case_name = None # Extracted case name
        
        # File monitoring
        self._feathers_watch_dir = None
        self._wings_watch_dir = None
        self._known_feather_configs = set()
        self._known_wing_configs = set()
        self._watch_timer = QTimer()
        self._watch_timer.timeout.connect(self._check_for_new_configs)
        self._watch_timer.setInterval(2000) # Check every 2 seconds

        # Spawned Feather/Wing Creator windows are held here so Qt doesn't
        # garbage-collect them while they're visible. Each entry is released
        # via _track_child_window when the window is destroyed.
        self._child_windows = []

        self._init_ui()

    def _track_child_window(self, window):
        """Hold a reference to a spawned child window and release it on close
        so the list doesn't grow unbounded across the widget's lifetime."""
        self._child_windows.append(window)
        window.destroyed.connect(
            lambda _=None, w=window: (
                self._child_windows.remove(w) if w in self._child_windows else None
            )
        )

    def closeEvent(self, event):
        """Stop the 2-second config watcher when the builder is closed so the
        timer doesn't keep polling for the rest of the app's lifetime."""
        if self._watch_timer.isActive():
            self._watch_timer.stop()
        super().closeEvent(event)

    def set_config_manager(self, config_manager):
        """
        Set Configuration Manager and connect its live-update signals.

        Args:
            config_manager: a ``config.configuration_manager.ConfigurationManager``
                (the app-level QObject singleton). Anything else is accepted, but
                only the parts of it that exist are wired up.

        These signals drive REFRESH ONLY -- the builder is fully usable without
        them, so a manager that does not provide them must not stop the window
        from opening. It used to: connecting unconditionally meant a caller
        passing correlation_engine.config.ConfigManager (a plain file-IO class
        with no signals at all, and an easy name to confuse) raised
        AttributeError, which the caller's try/except turned into "Failed to open
        Pipeline Builder". Degrading to "no live updates" is always better than
        losing the editor.
        """
        self.config_manager = config_manager
        if not self.config_manager:
            return

        connected, missing = [], []
        for signal_name, handler in (
            ("feather_added", self._on_feather_added),
            ("feather_removed", self._on_feather_removed),
            ("wing_added", self._on_wing_added),
            ("wing_removed", self._on_wing_removed),
            ("configurations_loaded", self._on_configurations_loaded),
        ):
            signal = getattr(self.config_manager, signal_name, None)
            if signal is None or not hasattr(signal, "connect"):
                missing.append(signal_name)
                continue
            try:
                signal.connect(handler)
                connected.append(signal_name)
            except Exception as e:
                missing.append(f"{signal_name} ({e})")

        if connected:
            print(f"[Pipeline Builder] Connected to Configuration Manager signals: "
                  f"{', '.join(connected)}")
        if missing:
            # Named rather than swallowed: this is the symptom of being handed the
            # wrong manager, and it should be obvious in the log.
            print(f"[Pipeline Builder] No live updates for: {', '.join(missing)} "
                  f"(manager is {type(self.config_manager).__name__})")
    
    def set_case_directory(self, case_directory: str):
        """
        Set the case directory and extract case name.
        
        Args:
            case_directory: Path to the case directory
        """
        self.case_directory = case_directory
        self.case_name = self._extract_case_name(case_directory)
        
        # Update case name display
        self.case_name_display.setText(self.case_name)
        
        # Update pipeline name if it's empty or default
        if self.name_input.text().strip() == "" or self.name_input.text().strip() == "New Pipeline":
            self._set_default_pipeline_name()
        
        # Set up watch directories for the case's Correlation folder
        from pathlib import Path
        correlation_dir = Path(case_directory) / "Correlation"
        self._feathers_watch_dir = correlation_dir / "feathers"
        self._wings_watch_dir = correlation_dir / "wings"
        
        # Initialize known configs
        if self._feathers_watch_dir.exists():
            self._known_feather_configs = set(f.stem for f in self._feathers_watch_dir.glob("*.json"))
        else:
            self._known_feather_configs = set()
            
        if self._wings_watch_dir.exists():
            self._known_wing_configs = set(f.stem for f in self._wings_watch_dir.glob("*.json"))
        else:
            self._known_wing_configs = set()
        
        # Start watching for new configs immediately
        if not self._watch_timer.isActive():
            self._watch_timer.start()

        print(f"[Pipeline Builder] Case directory set: {case_directory}")
        print(f"[Pipeline Builder] Extracted case name: {self.case_name}")
        print(f"[Pipeline Builder] Feathers watch dir: {self._feathers_watch_dir}")
        print(f"[Pipeline Builder] Wings watch dir: {self._wings_watch_dir}")
    
    def _extract_case_name(self, case_directory: str) -> str:
        """
        Extract case name from case directory path.
        
        Args:
            case_directory: Path to the case directory
            
        Returns:
            Extracted case name
        """
        from pathlib import Path
        
        # Get the directory name (last component of path)
        case_path = Path(case_directory)
        case_name = case_path.name
        
        # Clean up the case name (remove special characters, keep alphanumeric and spaces)
        import re
        case_name = re.sub(r'[^\w\s-]', '', case_name)
        case_name = case_name.strip()
        
        # If empty after cleaning, use a default
        if not case_name:
            case_name = "UnknownCase"
        
        return case_name
    
    def _set_default_pipeline_name(self):
        """Set default pipeline name based on case name."""
        if self.case_name:
            default_name = f"{self.case_name}_Pipeline"
            self.name_input.setText(default_name)
            print(f"[Pipeline Builder] Set default pipeline name: {default_name}")
    
    def _validate_pipeline_name_uniqueness(self, pipeline_name: str) -> tuple[bool, Optional[str]]:
        """
        Validate that pipeline name is unique in the case directory.
        
        Args:
            pipeline_name: Pipeline name to validate
            
        Returns:
            Tuple of (is_unique, error_message)
        """
        if not self.case_directory:
            return (True, None) # Can't validate without case directory
        
        from pathlib import Path
        
        # Check pipelines directory
        pipelines_dir = Path(self.case_directory) / "Correlation" / "pipelines"
        
        if not pipelines_dir.exists():
            return (True, None) # No pipelines yet, so it's unique
        
        # Generate config name from pipeline name
        config_name = pipeline_name.strip().replace(' ', '_').lower()
        expected_filename = f"{config_name}.json"
        
        # Check if file exists
        pipeline_file = pipelines_dir / expected_filename
        
        # If we're editing an existing pipeline, allow the same name
        if self.current_pipeline and self.current_pipeline.pipeline_name == pipeline_name:
            return (True, None)
        
        if pipeline_file.exists():
            return (False, f"A pipeline named '{pipeline_name}' already exists in this case")
        
        return (True, None)
    
    def _init_ui(self):
        """Initialize the user interface"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Metadata, then the Feathers and Wings it runs, then validation.
        # The metadata used to be one field per row under a right-aligned
        # Output Directory bar: about 560 px of form above the lists, so on a
        # 768 px screen the Feathers and Wings - the work of this page - began
        # below the fold. Two columns of fields put the lists in view, and the
        # lists take every pixel the window has left (2026-11-02).
        layout.addWidget(self._create_metadata_section())

        components_widget = QWidget()
        components_layout = QHBoxLayout(components_widget)
        components_layout.setContentsMargins(0, 0, 0, 0)
        components_layout.addWidget(self._create_feathers_section())
        components_layout.addWidget(self._create_wings_section())
        # The lists keep room for about six rows; below that the page scrolls.
        components_widget.setMinimumHeight(300)
        layout.addWidget(components_widget, 1)

        layout.addWidget(self._create_validation_section())

    def _create_output_dir_row(self) -> QWidget:
        """Output directory field with its Browse button, as one form field."""
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)

        self.output_dir_input = QLineEdit()
        self.output_dir_input.setPlaceholderText("Output directory for results and configs")
        self.output_dir_input.setText(self._default_output_dir_text())
        self.output_dir_input.textChanged.connect(self._on_modified)
        row_layout.addWidget(self.output_dir_input, 1)

        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_output_dir)
        set_variant(browse_btn, "ghost")
        row_layout.addWidget(browse_btn)
        return row

    @staticmethod
    def _default_output_dir_text() -> str:
        """The output folder when no case is loaded: the configs folder's
        output/ (per-user in the installed app), never the working folder.
        A loaded case replaces it with <case>/Correlation/output."""
        from correlation_engine.config.config_manager import resolve_output_directory
        return str(resolve_output_directory())

    def _output_dir_text(self) -> str:
        """The output folder typed in the field, as an absolute path. Empty
        gives the default; a relative path is taken under the configs
        folder (resolve_output_directory), never the working folder."""
        from correlation_engine.config.config_manager import resolve_output_directory
        return str(resolve_output_directory(self.output_dir_input.text().strip()))

    def _create_metadata_section(self) -> QGroupBox:
        """Create metadata input section: label/field pairs in two columns."""
        from PyQt5.QtWidgets import QGridLayout
        group = QGroupBox("Pipeline Metadata")
        layout = QGridLayout()
        # The theme's group box already leaves room for its title; the default
        # margins added another empty band above the first row.
        layout.setContentsMargins(14, 6, 14, 12)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(8)
        layout.setColumnStretch(1, 1)
        layout.setColumnStretch(3, 1)

        def label(text):
            lab = QLabel(text)
            lab.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            return lab

        # Case name display (read-only, auto-populated)
        self.case_name_display = QLabel("Not set")
        self.case_name_display.setFont(theme_font("ui", 13, QFont.Bold))
        set_status(self.case_name_display, "info")

        # Pipeline name
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Enter pipeline name...")
        self.name_input.textChanged.connect(self._on_pipeline_name_changed)

        # Pipeline name validation label (empty, so it takes no height, until it speaks)
        self.name_validation_label = QLabel("")
        self.name_validation_label.setWordWrap(True)
        self.name_validation_label.setVisible(False)

        # Description
        self.description_input = QTextEdit()
        self.description_input.setPlaceholderText("Enter pipeline description...")
        # Beside the three optional fields, spanning their rows: at least two
        # lines inside the 3 px outline.
        self.description_input.setMinimumHeight(64)
        self.description_input.textChanged.connect(self._on_modified)

        # Case information (optional additional fields)
        self.case_name_input = QLineEdit()
        self.case_name_input.setPlaceholderText("Optional case name override...")
        self.case_name_input.textChanged.connect(self._on_modified)

        self.case_id_input = QLineEdit()
        self.case_id_input.setPlaceholderText("Optional case ID...")
        self.case_id_input.textChanged.connect(self._on_modified)

        self.investigator_input = QLineEdit()
        self.investigator_input.setPlaceholderText("Optional investigator name...")
        self.investigator_input.textChanged.connect(self._on_modified)

        # The engine decides which Wings run: each Wing has one category, and
        # a Wing of another category is skipped (with its reason) at run time.
        from PyQt5.QtWidgets import QComboBox
        self.engine_combo = QComboBox()
        for spec in engine_registry.all_specs():
            self.engine_combo.addItem(engine_icon(spec.type_id),
                                      f"{spec.selector_name}  -  runs "
                                      f"{wing_category_label(spec.wing_category)}s",
                                      spec.type_id)
        index = self.engine_combo.findData(engine_registry.IDENTITY_BASED)
        self.engine_combo.setCurrentIndex(max(index, 0))
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)

        # Case | Engine, Pipeline Name | Output Directory, the name warning
        # (hidden until it has one), then the three optional fields on the
        # left with Description beside them across their three rows.
        layout.addWidget(label("Case:"), 0, 0)
        layout.addWidget(self.case_name_display, 0, 1)
        layout.addWidget(label("Engine:"), 0, 2)
        layout.addWidget(self.engine_combo, 0, 3)
        layout.addWidget(label("Pipeline Name:"), 1, 0)
        layout.addWidget(self.name_input, 1, 1)
        layout.addWidget(label("Output Directory:"), 1, 2)
        layout.addWidget(self._create_output_dir_row(), 1, 3)
        layout.addWidget(self.name_validation_label, 2, 1, 1, 3)
        for r, (text, field) in enumerate((("Case Name:", self.case_name_input),
                                           ("Case ID:", self.case_id_input),
                                           ("Investigator:", self.investigator_input)), start=3):
            layout.addWidget(label(text), r, 0)
            layout.addWidget(field, r, 1)
        desc_label = label("Description:")
        layout.addWidget(desc_label, 3, 2, Qt.AlignRight | Qt.AlignTop)
        desc_label.setMinimumHeight(self.case_name_input.sizeHint().height())
        layout.addWidget(self.description_input, 3, 3, 3, 1)
        self.case_name_input.setToolTip("Optional: overrides the case name in the results")

        group.setLayout(layout)
        return group

    def _selected_engine_type(self) -> str:
        return self.engine_combo.currentData() or engine_registry.IDENTITY_BASED

    def _on_engine_changed(self, _index=None):
        if self.current_pipeline is not None:
            self.current_pipeline.engine_type = self._selected_engine_type()
        self._refresh_wing_labels()
        self._on_modified()
        self.validate_pipeline()

    def _wing_label_and_reason(self, wing_config):
        """List text for a Wing: its category, and why it will not run here."""
        if self._is_behaviour_wing(wing_config):
            steps = len(getattr(wing_config, 'steps', None) or [])
            name = f"{wing_config.wing_name} ({steps} step{'s' if steps != 1 else ''})"
        else:
            name = f"{wing_config.wing_name} ({len(wing_config.feathers)} feathers)"
        label = wing_category_label(getattr(wing_config, 'wing_category', None))
        ok, reason = engine_registry.check_wing(wing_config, self._selected_engine_type())
        text = f"[{label}] {name}"
        if not ok:
            text += f"  -  {engine_registry.needed_engine_label(wing_config)}"
        return text, ok, reason

    def _refresh_wing_labels(self):
        from PyQt5.QtGui import QColor
        from ui.app_theme import STATUS_COLORS
        for i in range(self.wings_list.count()):
            item = self.wings_list.item(i)
            wing_config = item.data(Qt.UserRole)
            if wing_config is None:
                continue
            text, ok, reason = self._wing_label_and_reason(wing_config)
            item.setText(text)
            item.setIcon(wing_icon(wing_config))
            # Another engine's Wing is normal: muted, not amber. Only a real problem
            # (no category, Identity-only rules on a Time Wing) is a warning.
            other = (not ok) and engine_registry.for_other_engine(wing_config, self._selected_engine_type())
            item.setForeground(QColor("#64748B") if other else
                               QColor(STATUS_COLORS["warn"]) if not ok else QColor(STATUS_COLORS["neutral"]))
            if self._is_behaviour_wing(wing_config):
                steps = self._behaviour_steps_text(wing_config)
                item.setToolTip((reason + "\n\n" if not ok else "") + steps)
            else:
                item.setToolTip(reason if not ok
                                else f"Time window: {wing_config.time_window_minutes} minutes")

    @staticmethod
    def _is_behaviour_wing(wing_config) -> bool:
        from ..config.wing_config import WING_CATEGORY_BEHAVIOUR, normalize_wing_category
        return normalize_wing_category(
            getattr(wing_config, 'wing_category', None)) == WING_CATEGORY_BEHAVIOUR

    @staticmethod
    def _behaviour_steps_text(wing_config) -> str:
        """A Behaviour Wing's steps, read-only (they are edited in the Wing
        Creator, which double-clicking the Wing opens)."""
        from ..config.wing_config import behaviour_step_label
        lines = []
        for i, step in enumerate(getattr(wing_config, 'steps', None) or []):
            line = behaviour_step_label(step, i)
            if isinstance(step, dict):
                what = step.get('rule_id') or step.get('activity') or ''
                what = ", ".join(what) if isinstance(what, (list, tuple)) else str(what)
                if what and what != step.get('label'):
                    line += f": {what}"
                if step.get('actor', 'person') != 'person':
                    line += f" [{step.get('actor')}]"
            lines.append(line)
        within = getattr(wing_config, 'within_minutes', None)
        order = "in order" if getattr(wing_config, 'ordered', True) is not False else "in any order"
        head = f"Behaviour steps, {order}" + (f", within {within} minutes" if within else "")
        return "\n".join([head + ":"] + (lines or ["(no steps)"])
                         + ["", "Double-click to edit in the Wing Creator."])
    
    def _on_pipeline_name_changed(self):
        """Handle pipeline name change with validation."""
        pipeline_name = self.name_input.text().strip()
        
        if pipeline_name:
            # Validate uniqueness
            is_unique, error_msg = self._validate_pipeline_name_uniqueness(pipeline_name)
            
            if not is_unique:
                apply_status_to_label(self.name_validation_label, "WARN", f"{error_msg}")
                set_status(self.name_validation_label, "warn")
                self.name_validation_label.setVisible(True)
            else:
                self.name_validation_label.setText("")
                self.name_validation_label.setVisible(False)
        else:
            self.name_validation_label.setText("")
            self.name_validation_label.setVisible(False)
        
        self._on_modified()
    
    def _create_feathers_section(self) -> QGroupBox:
        """Create feathers list section"""
        group = QGroupBox()
        layout = QVBoxLayout()
        from .crow_eye_icons import group_title_label
        layout.addWidget(group_title_label("feather", "Feathers"))
        
        # Feathers list
        self.feathers_list = QListWidget()
        self.feathers_list.setIconSize(QSize(16, 16))  # the Feather art, at the Wing pair's height
        self.feathers_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.feathers_list.customContextMenuRequested.connect(self._show_feather_context_menu)
        self.feathers_list.itemDoubleClicked.connect(self._edit_feather)
        layout.addWidget(self.feathers_list)
        
        # Buttons
        buttons_layout = QHBoxLayout()
        
        self.add_feather_btn = QPushButton("Add Feather")
        # No icon: the primary button's hover runs indigo -> cyan (#818CF8 ->
        # #22D3EE), and the cyan end is the Feather art's own colour (about
        # 1.6:1 on hover). Brand art never sits on a primary button; Create
        # Feather beside it, on the dark button, keeps the Feather.
        self.add_feather_btn.clicked.connect(self._add_feather)
        set_variant(self.add_feather_btn, "primary")
        buttons_layout.addWidget(self.add_feather_btn)
        
        self.create_feather_btn = QPushButton("Create Feather")
        self.create_feather_btn.setIcon(CrowEyeIcons.feather())
        self.create_feather_btn.clicked.connect(self._create_feather)
        buttons_layout.addWidget(self.create_feather_btn)
        
        self.remove_feather_btn = QPushButton("Remove")
        self.remove_feather_btn.clicked.connect(self._remove_feather)
        self.remove_feather_btn.setEnabled(False)
        set_variant(self.remove_feather_btn, "danger")
        buttons_layout.addWidget(self.remove_feather_btn)
        
        layout.addLayout(buttons_layout)
        
        # Connect selection change
        self.feathers_list.itemSelectionChanged.connect(self._on_feather_selection_changed)
        
        group.setLayout(layout)
        return group
    
    def _create_wings_section(self) -> QGroupBox:
        """Create wings list section"""
        group = QGroupBox()
        layout = QVBoxLayout()
        from .crow_eye_icons import group_title_label
        layout.addWidget(group_title_label("wing", "Wings"))
        
        # Wings list
        self.wings_list = QListWidget()
        # Each Wing shows two icons: the wing, then the engine that runs it.
        self.wings_list.setIconSize(pair_icon_size(16))
        self.wings_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.wings_list.customContextMenuRequested.connect(self._show_wing_context_menu)
        self.wings_list.itemDoubleClicked.connect(self._edit_wing)
        layout.addWidget(self.wings_list)
        
        # Buttons
        buttons_layout = QHBoxLayout()
        
        self.add_wing_btn = QPushButton("Add Wing")
        # No icon: the Wing art is the primary button's own indigo (#6366F2 on
        # #6366F1, contrast 1.0) and would vanish into it. Brand art never sits
        # on a primary button; Create Wing beside it, on the dark button, keeps
        # the Wing.
        self.add_wing_btn.clicked.connect(self._add_wing)
        set_variant(self.add_wing_btn, "primary")
        buttons_layout.addWidget(self.add_wing_btn)
        
        self.create_wing_btn = QPushButton("Create Wing")
        self.create_wing_btn.setIcon(CrowEyeIcons.wing())
        self.create_wing_btn.clicked.connect(self._create_wing)
        buttons_layout.addWidget(self.create_wing_btn)
        
        self.remove_wing_btn = QPushButton("Remove")
        self.remove_wing_btn.clicked.connect(self._remove_wing)
        self.remove_wing_btn.setEnabled(False)
        set_variant(self.remove_wing_btn, "danger")
        buttons_layout.addWidget(self.remove_wing_btn)
        
        layout.addLayout(buttons_layout)
        
        # Connect selection change
        self.wings_list.itemSelectionChanged.connect(self._on_wing_selection_changed)
        
        group.setLayout(layout)
        return group
    
    def _create_validation_section(self) -> QGroupBox:
        """Create validation status section"""
        group = QGroupBox("Validation Status")
        layout = QVBoxLayout()
        
        self.validation_label = QLabel("No pipeline loaded")
        self.validation_label.setWordWrap(True)
        layout.addWidget(self.validation_label)
        
        group.setLayout(layout)
        return group
    
    def load_pipeline(self, pipeline: PipelineConfig):
        """
        Load pipeline configuration into builder.
        
        Args:
            pipeline: Pipeline configuration to load
        """
        self.current_pipeline = pipeline
        
        # Update case name display if we have a case name
        if self.case_name:
            self.case_name_display.setText(self.case_name)
        
        # Load metadata
        self.name_input.setText(pipeline.pipeline_name)
        self.description_input.setPlainText(pipeline.description)
        self.output_dir_input.setText(pipeline.output_directory or self._default_output_dir_text())
        self.case_name_input.setText(pipeline.case_name)
        self.case_id_input.setText(pipeline.case_id)
        self.investigator_input.setText(pipeline.investigator)
        engine_index = self.engine_combo.findData(
            engine_registry.normalize_engine_type(getattr(pipeline, 'engine_type', None)
                                                  or engine_registry.IDENTITY_BASED))
        blocked = self.engine_combo.blockSignals(True)
        self.engine_combo.setCurrentIndex(max(engine_index, 0))
        self.engine_combo.blockSignals(blocked)
        
        # Load feathers
        self.feathers_list.clear()
        for feather_config in pipeline.feather_configs:
            self._add_feather_to_list(feather_config)
        
        # Load wings
        self.wings_list.clear()
        for wing_config in pipeline.wing_configs:
            self._add_wing_to_list(wing_config)
        
        # Validate
        self.validate_pipeline()
    
    def get_pipeline_config(self) -> Optional[PipelineConfig]:
        """
        Get current pipeline configuration.
        
        Returns:
            PipelineConfig object or None if invalid
        """
        output_dir = self._output_dir_text()
        
        if not self.current_pipeline:
            # Create new pipeline
            config_name = self.name_input.text().strip().replace(' ', '_').lower()
            if not config_name:
                return None
            
            # Use extracted case name if available, otherwise use optional input
            case_name_value = self.case_name if self.case_name else self.case_name_input.text().strip()
            
            self.current_pipeline = PipelineConfig(
                config_name=config_name,
                pipeline_name=self.name_input.text().strip(),
                description=self.description_input.toPlainText().strip(),
                case_name=case_name_value,
                case_id=self.case_id_input.text().strip(),
                investigator=self.investigator_input.text().strip(),
                output_directory=output_dir,
                created_date=datetime.now().isoformat(),
                last_modified=datetime.now().isoformat(),
                engine_type=self._selected_engine_type()
            )
        else:
            # Update existing pipeline
            self.current_pipeline.pipeline_name = self.name_input.text().strip()
            self.current_pipeline.description = self.description_input.toPlainText().strip()
            
            # Use extracted case name if available, otherwise use optional input
            case_name_value = self.case_name if self.case_name else self.case_name_input.text().strip()
            self.current_pipeline.case_name = case_name_value
            
            self.current_pipeline.case_id = self.case_id_input.text().strip()
            self.current_pipeline.investigator = self.investigator_input.text().strip()
            self.current_pipeline.output_directory = output_dir
            self.current_pipeline.engine_type = self._selected_engine_type()
            self.current_pipeline.last_modified = datetime.now().isoformat()
        
        # Use default scoring config (semantic rules managed elsewhere)
        if not self.current_pipeline.scoring_config:
            self.current_pipeline.scoring_config = {
                'enabled': True,
                'use_weighted_scoring': True,
                'thresholds': {
                    'low': 0.3,
                    'medium': 0.5,
                    'high': 0.7,
                    'critical': 0.9
                },
                'default_tier_weights': {
                    'tier1': 1.0,
                    'tier2': 0.8,
                    'tier3': 0.6,
                    'tier4': 0.4
                }
            }
        
        # Create output directory structure
        from pathlib import Path
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        
        # Create subdirectories for configs
        (output_path / "configs").mkdir(exist_ok=True)
        (output_path / "results").mkdir(exist_ok=True)
        
        return self.current_pipeline
    
    def validate_pipeline(self) -> tuple[bool, List[str]]:
        """
        Validate current pipeline configuration.
        
        Returns:
            Tuple of (is_valid, list_of_errors)
        """
        errors = []
        
        # Check pipeline name
        if not self.name_input.text().strip():
            errors.append("Pipeline name is required")
        else:
            # Check pipeline name uniqueness
            pipeline_name = self.name_input.text().strip()
            is_unique, error_msg = self._validate_pipeline_name_uniqueness(pipeline_name)
            if not is_unique:
                errors.append(error_msg)
        
        # Check feathers
        if self.feathers_list.count() == 0:
            errors.append("At least one feather is required")
        
        # Check wings
        if self.wings_list.count() == 0:
            errors.append("At least one wing is required")
        
        # Check wing references
        # Build a set of available feather database filenames
        feather_db_files = set()
        for i in range(self.feathers_list.count()):
            item = self.feathers_list.item(i)
            feather_data = item.data(Qt.UserRole)
            if feather_data:
                # Extract database filename
                db_path = None
                if hasattr(feather_data, 'output_database'):
                    db_path = feather_data.output_database
                elif isinstance(feather_data, dict):
                    db_path = feather_data.get('database_path', '')
                
                if db_path:
                    import os
                    db_filename = os.path.basename(db_path)
                    feather_db_files.add(db_filename)
        
        # Check if wings reference valid feathers
        for i in range(self.wings_list.count()):
            item = self.wings_list.item(i)
            wing_config = item.data(Qt.UserRole)
            if wing_config:
                for feather_ref in wing_config.feathers:
                    # Check by database filename (from feather_database_path)
                    ref_db_filename = os.path.basename(feather_ref.feather_database_path)
                    
                    if ref_db_filename not in feather_db_files:
                        errors.append(
                            f"Wing '{wing_config.wing_name}' references unknown feather "
                            f"'{ref_db_filename}'"
                        )
        
        # Wings the chosen engine will not run: not an error (the run skips
        # them and says why), but named here so it is never a surprise.
        not_run, other_engine = [], []
        engine_type = self._selected_engine_type()
        for i in range(self.wings_list.count()):
            wing_config = self.wings_list.item(i).data(Qt.UserRole)
            if wing_config is None or engine_registry.check_wing(wing_config, engine_type)[0]:
                continue
            if engine_registry.for_other_engine(wing_config, engine_type):
                other_engine.append(wing_config.wing_name)       # normal: each engine runs its own
            else:
                not_run.append(wing_config.wing_name)            # a real problem with the Wing

        spec = engine_registry.get_spec(engine_type)
        other_note = ""
        if other_engine:
            other_note = (f"<br><span style='color:#94A3B8'>{len(other_engine)} Wing"
                          f"{'s are' if len(other_engine) != 1 else ' is'} for other engines and "
                          f"{'are' if len(other_engine) != 1 else 'is'} run by them, not by the "
                          f"{spec.display_name}.</span>")
            self.validation_label.setToolTip("For other engines:\n" + "\n".join(other_engine))

        # Update validation label
        if not errors and not_run:
            body = (f"Pipeline configuration is valid, but {len(not_run)} Wing"
                    f"{'s' if len(not_run) != 1 else ''} cannot run until fixed:<br>"
                    + "<br>".join(f"&bull; {n}" for n in not_run) + other_note)
            apply_status_to_label(self.validation_label, "WARN", body)
            set_status(self.validation_label, "warn")
            return (True, errors)
        if errors:
            # Rich-text body so the Crow-Eye error icon sits next to the
            # heading; the bullet list keeps the existing line-per-error
            # layout (escaped <br> instead of \n for richtext rendering).
            body = "Validation failed:<br>" + "<br>".join(f"&bull; {e}" for e in errors)
            apply_status_to_label(self.validation_label, "ERROR", body)
            set_status(self.validation_label, "bad")
        else:
            apply_status_to_label(self.validation_label, "OK", "Pipeline configuration is valid" + other_note)
            set_status(self.validation_label, "ok")
        
        return (len(errors) == 0, errors)
    
    def _add_feather(self):
        """Add feather from file"""
        # Use output directory's configs/feathers folder
        from pathlib import Path
        output_dir = self._output_dir_text()
        feathers_dir = Path(output_dir) / "configs" / "feathers"
        feathers_dir.mkdir(parents=True, exist_ok=True)
        
        filepath, _ = QFileDialog.getOpenFileName(
            self,
            "Add Feather Configuration",
            str(feathers_dir),
            "Feather Config Files (*.json);;All Files (*)"
        )
        
        if filepath:
            try:
                feather_config = FeatherConfig.load_from_file(filepath)
                self._add_feather_to_list(feather_config)
                self._on_modified()
                self.validate_pipeline()
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Load Error",
                    f"Failed to load feather configuration:\n{str(e)}"
                )
    
    def _create_feather(self):
        """Launch Feather Creator"""
        try:
            from PyQt5.QtWidgets import QApplication
            from correlation_engine.feather.ui.main_window import FeatherBuilderWindow
            from correlation_engine.config import ConfigManager
            from pathlib import Path
            
            # Get output directory and create configs subdirectory
            output_dir = self._output_dir_text()
            configs_dir = Path(output_dir) / "configs"
            feathers_dir = configs_dir / "feathers"
            feathers_dir.mkdir(parents=True, exist_ok=True)
            
            # Set up monitoring
            self._feathers_watch_dir = feathers_dir
            self._known_feather_configs = set(f.stem for f in feathers_dir.glob("*.json"))
            
            # Start watching for new configs
            if not self._watch_timer.isActive():
                self._watch_timer.start()
            
            # Create a new window instance
            feather_window = FeatherBuilderWindow()
            
            # Replace the config manager with one pointing to our output directory
            feather_window.config_manager = ConfigManager(str(configs_dir))
            
            # Set the save location path in the UI
            feather_window.feather_path = str(feathers_dir)
            feather_window.feather_path_input.setText(str(feathers_dir))
            
            feather_window.show()
            self._track_child_window(feather_window)

        except Exception as e:
            QMessageBox.critical(
                self,
                "Launch Error",
                f"Failed to open Feather Creator:\n{str(e)}"
            )
    
    def _enhance_artifact_type_display(self, feather_config: FeatherConfig) -> str:
        """
        Enhance artifact type display with detailed information.
        
        Args:
            feather_config: Feather configuration
            
        Returns:
            Enhanced display string with artifact type and forensic value
        """
        artifact_type = feather_config.artifact_type
        
        # Try to detect enhanced artifact type if not already specific
        if artifact_type in ['Registry', 'AmCache', 'SRUM', 'Logs', 'Jumplists']:
            # Try to detect more specific type from feather name
            enhanced_type = detect_artifact_type_from_name(
                feather_config.feather_name,
                getattr(feather_config, 'source_table', None),
                getattr(feather_config, 'source_database', None)
            )
            if enhanced_type != artifact_type and enhanced_type in ENHANCED_ARTIFACT_TYPES:
                artifact_type = enhanced_type
        
        # Get artifact type info
        type_info = get_artifact_type_info(artifact_type)
        
        # Create enhanced display
        display_name = f"{feather_config.feather_name} ({artifact_type})"
        
        # Add forensic value indicator
        forensic_value = type_info.get('forensic_value', 'Unknown')
        if 'High' in forensic_value:
            display_name += " " # High value
        elif 'Medium' in forensic_value:
            display_name += " " # Medium value
        else:
            display_name += " " # Low/Unknown value
            
        return display_name
    
    def _create_enhanced_tooltip(self, feather_config: FeatherConfig, wing_name: str = None) -> str:
        """
        Create enhanced tooltip with artifact type information.
        
        Args:
            feather_config: Feather configuration
            wing_name: Optional wing name
            
        Returns:
            Enhanced tooltip string
        """
        artifact_type = feather_config.artifact_type
        
        # Try to detect enhanced artifact type
        if artifact_type in ['Registry', 'AmCache', 'SRUM', 'Logs', 'Jumplists']:
            enhanced_type = detect_artifact_type_from_name(
                feather_config.feather_name,
                getattr(feather_config, 'source_table', None),
                getattr(feather_config, 'source_database', None)
            )
            if enhanced_type != artifact_type and enhanced_type in ENHANCED_ARTIFACT_TYPES:
                artifact_type = enhanced_type
        
        # Get detailed info
        type_info = get_artifact_type_info(artifact_type)
        parent_type = get_parent_artifact_type(artifact_type)
        
        # Build tooltip
        tooltip_parts = []
        
        if hasattr(feather_config, 'output_database'):
            tooltip_parts.append(f"Database: {feather_config.output_database}")
        
        tooltip_parts.append(f"Artifact Type: {artifact_type}")
        
        if parent_type != artifact_type:
            tooltip_parts.append(f"Category: {parent_type}")
        
        tooltip_parts.append(f"Description: {type_info.get('description', 'No description')}")
        tooltip_parts.append(f"Forensic Value: {type_info.get('forensic_value', 'Unknown')}")
        
        if wing_name:
            tooltip_parts.append(f"From Wing: {wing_name}")
        
        return "\n".join(tooltip_parts)
    
    def _add_feather_to_list(self, feather_config: FeatherConfig):
        """Add feather config to list widget with enhanced artifact type display"""
        display_name = self._enhance_artifact_type_display(feather_config)
        
        item = QListWidgetItem(display_name)
        item.setData(Qt.UserRole, feather_config)
        
        # Enhanced tooltip
        tooltip = self._create_enhanced_tooltip(feather_config)
        item.setToolTip(tooltip)
        
        item.setIcon(CrowEyeIcons.feather())
        self.feathers_list.addItem(item)
        
        # Add to pipeline if exists
        if self.current_pipeline:
            if feather_config not in self.current_pipeline.feather_configs:
                self.current_pipeline.add_feather_config(feather_config)
    
    def _remove_feather(self):
        """Remove selected feather"""
        current_item = self.feathers_list.currentItem()
        if current_item:
            feather_config = current_item.data(Qt.UserRole)
            
            # Remove from pipeline
            if self.current_pipeline and feather_config in self.current_pipeline.feather_configs:
                self.current_pipeline.feather_configs.remove(feather_config)
            
            # Remove from list
            self.feathers_list.takeItem(self.feathers_list.row(current_item))
            
            self._on_modified()
            self.validate_pipeline()
    
    def _add_wing(self):
        """Add wing from file"""
        # Use output directory's configs/wings folder
        from pathlib import Path
        output_dir = self._output_dir_text()
        wings_dir = Path(output_dir) / "configs" / "wings"
        wings_dir.mkdir(parents=True, exist_ok=True)
        
        filepath, _ = QFileDialog.getOpenFileName(
            self,
            "Add Wing Configuration",
            str(wings_dir),
            "Wing Config Files (*.json);;All Files (*)"
        )
        
        if filepath:
            try:
                wing_config = WingConfig.load_from_file(filepath)
                self._add_wing_to_list(wing_config)
                self._on_modified()
                self.validate_pipeline()
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Load Error",
                    f"Failed to load wing configuration:\n{str(e)}"
                )
    
    def _create_wing(self):
        """Launch Wing Creator"""
        try:
            from PyQt5.QtWidgets import QApplication
            from correlation_engine.wings.ui.wing_type_dialog import choose_wing_type
            # The type first: the Creator opens shaped for it. Cancelled, no Creator.
            category = choose_wing_type(self)
            if not category:
                return
            from correlation_engine.wings.ui.main_window import WingsCreatorWindow
            from correlation_engine.config import ConfigManager
            from pathlib import Path
            
            # Get output directory and create configs subdirectory
            output_dir = self._output_dir_text()
            configs_dir = Path(output_dir) / "configs"
            wings_dir = configs_dir / "wings"
            wings_dir.mkdir(parents=True, exist_ok=True)
            
            # Set up monitoring
            self._wings_watch_dir = wings_dir
            self._known_wing_configs = set(f.stem for f in wings_dir.glob("*.json"))
            
            # Start watching for new configs
            if not self._watch_timer.isActive():
                self._watch_timer.start()
            
            # Create a new window instance
            wing_window = WingsCreatorWindow()
            
            # Set case directory for feather path resolution
            case_directory = configs_dir.parent # Go up from Correlation to case directory
            wing_window.set_case_directory(str(case_directory))
            
            # Replace the config manager with one pointing to our output directory
            wing_window.config_manager = ConfigManager(str(configs_dir))

            wing_window.start_new_wing(category)
            # A saved Wing joins the list at once, not at the watcher's next tick.
            wing_window.wing_saved.connect(lambda _path: self._check_for_new_configs())

            wing_window.show()
            self._track_child_window(wing_window)

        except Exception as e:
            QMessageBox.critical(
                self,
                "Launch Error",
                f"Failed to open Wing Creator:\n{str(e)}"
            )
    
    def _add_wing_to_list(self, wing_config: WingConfig):
        """Add wing config to list widget and automatically add its feathers"""
        item = QListWidgetItem(
            f"{wing_config.wing_name} ({len(wing_config.feathers)} feathers)"
        )
        item.setData(Qt.UserRole, wing_config)
        item.setToolTip(f"Time window: {wing_config.time_window_minutes} minutes")
        self.wings_list.addItem(item)
        self._refresh_wing_labels()
        
        # Add to pipeline if exists
        if self.current_pipeline:
            if wing_config not in self.current_pipeline.wing_configs:
                self.current_pipeline.add_wing_config(wing_config)
        
        # Automatically add feathers from this Wing to the feathers list
        self._add_wing_feathers_to_list(wing_config)
    
    def _add_wing_feathers_to_list(self, wing_config: WingConfig):
        """
        Automatically add feathers from a Wing to the feathers list.
        
        This method implements Requirement 5: Feather Loading from Wings
        - Automatically loads all feathers referenced by the wing
        - Resolves feather paths relative to case Correlation directory
        - Creates placeholder entries for missing feathers
        - Avoids adding duplicate feathers
        - Validates that feather database files exist
        
        Args:
            wing_config: WingConfig object containing feather references
        """
        if not wing_config.feathers:
            print(f"[Pipeline Builder] Wing '{wing_config.wing_name}' has no feathers to load")
            return
        
        print(f"[Pipeline Builder] Auto-loading {len(wing_config.feathers)} feathers from Wing '{wing_config.wing_name}'")
        
        # Get feathers directory - check both output dir and case correlation dir
        output_dir = self._output_dir_text()
        feathers_dir = Path(output_dir) / "configs" / "feathers"
        
        # Resolve feather paths relative to case's Correlation/feathers/ directory (Requirement 5.2)
        case_feathers_dir = None
        if self.case_directory:
            case_feathers_dir = Path(self.case_directory) / "Correlation" / "feathers"
            print(f"[Pipeline Builder] Case feathers directory: {case_feathers_dir}")
        else:
            # Try to infer case directory from output directory
            # Output is typically: <case_dir>/Correlation/output
            output_path = Path(output_dir)
            if output_path.is_absolute():
                # Check if parent is "Correlation" folder
                if output_path.parent.name == "Correlation":
                    case_feathers_dir = output_path.parent / "feathers"
                    print(f"[Pipeline Builder] Inferred case feathers directory from output: {case_feathers_dir}")
                elif "Correlation" in str(output_path):
                    # Try to find Correlation folder in path
                    parts = output_path.parts
                    for i, part in enumerate(parts):
                        if part == "Correlation" and i < len(parts) - 1:
                            correlation_path = Path(*parts[:i+1])
                            case_feathers_dir = correlation_path / "feathers"
                            print(f"[Pipeline Builder] Found Correlation folder in path: {case_feathers_dir}")
                            break
        
        feathers_added = 0
        feathers_skipped = 0
        placeholders_created = 0
        
        for feather_ref in wing_config.feathers:
            # Extract feather name from reference
            feather_name = feather_ref.feather_config_name
            
            # Requirement 5.4: Avoid adding duplicate feathers
            already_added = False
            
            for i in range(self.feathers_list.count()):
                existing_item = self.feathers_list.item(i)
                existing_config = existing_item.data(Qt.UserRole)
                if existing_config:
                    # Check both FeatherConfig objects and metadata dicts
                    existing_name = None
                    if hasattr(existing_config, 'feather_name'):
                        existing_name = existing_config.feather_name
                    elif hasattr(existing_config, 'config_name'):
                        existing_name = existing_config.config_name
                    elif isinstance(existing_config, dict):
                        existing_name = existing_config.get('feather_id', '') or existing_config.get('feather_name', '')
                    
                    # Exact-name equality only. Substring matching (e.g.
                    # "MFT" in "MFT_USN") would silently dedup distinct
                    # feathers that share a prefix.
                    if existing_name and existing_name == feather_name:
                        already_added = True
                        feathers_skipped += 1
                        print(f"[Pipeline Builder] Skipping duplicate feather: {feather_name}")
                        break
            
            if already_added:
                continue
            
            # Try to load feather config from JSON file - check multiple locations
            feather_json_path = None
            
            # First, try case feathers directory (primary location for case feathers)
            if case_feathers_dir:
                test_path = case_feathers_dir / f"{feather_name}.json"
                if test_path.exists():
                    feather_json_path = test_path
            
            # If not found, try output directory
            if not feather_json_path:
                test_path = feathers_dir / f"{feather_name}.json"
                if test_path.exists():
                    feather_json_path = test_path
            
            # Requirement 5.1: Load feather config if it exists
            if feather_json_path:
                try:
                    from ..config import FeatherConfig
                    feather_config = FeatherConfig.load_from_file(str(feather_json_path))
                    
                    # Requirement 5.5: Validate that feather database file exists
                    db_path = Path(feather_config.output_database)
                    if not db_path.is_absolute() and case_feathers_dir:
                        # First try relative to case Correlation directory
                        db_path = case_feathers_dir.parent / feather_config.output_database
                        if not db_path.exists():
                            # Fallback: try just the filename in feathers directory
                            db_path = case_feathers_dir / Path(feather_config.output_database).name
                    
                    if db_path.exists():
                        # Add to feathers list with enhanced display
                        display_name = self._enhance_artifact_type_display(feather_config)
                        item = QListWidgetItem(display_name)
                        item.setData(Qt.UserRole, feather_config)
                        
                        # Enhanced tooltip
                        tooltip = self._create_enhanced_tooltip(feather_config, wing_config.wing_name)
                        item.setToolTip(tooltip)
                        
                        item.setIcon(CrowEyeIcons.feather())
                        self.feathers_list.addItem(item)
                        
                        # Add to pipeline if exists
                        if self.current_pipeline:
                            if feather_config not in self.current_pipeline.feather_configs:
                                self.current_pipeline.add_feather_config(feather_config)
                        
                        feathers_added += 1
                        print(f"[Pipeline Builder] [OK] Auto-added feather from Wing: {feather_name} (DB exists)")
                    else:
                        print(f"[Pipeline Builder] [WARN] Warning: Feather database not found: {db_path}")
                        # Still add it but with a warning and enhanced display
                        display_name = self._enhance_artifact_type_display(feather_config) + " [WARN]"
                        item = QListWidgetItem(display_name)
                        item.setData(Qt.UserRole, feather_config)
                        
                        # Enhanced tooltip with warning
                        tooltip = self._create_enhanced_tooltip(feather_config, wing_config.wing_name)
                        tooltip = f"[WARN] Database not found: {feather_config.output_database}\n\n{tooltip}"
                        item.setToolTip(tooltip)
                        
                        item.setIcon(CrowEyeIcons.feather())
                        self.feathers_list.addItem(item)
                        
                        # Add to pipeline if exists
                        if self.current_pipeline:
                            if feather_config not in self.current_pipeline.feather_configs:
                                self.current_pipeline.add_feather_config(feather_config)
                        
                        feathers_added += 1
                    
                except Exception as e:
                    print(f"[Pipeline Builder] [WARN] Error loading feather config {feather_name}: {e}")
                    # Fall through to create placeholder
                    feather_json_path = None
            
            # Requirement 5.3: Create placeholder entry for missing feathers
            if not feather_json_path:
                # Try to find the .db file to validate it exists
                feather_db_path = None
                db_exists = False
                
                # Resolve feather database path relative to case Correlation directory
                if case_feathers_dir:
                    # Try using the feather_database_path from the reference
                    if feather_ref.feather_database_path:
                        # First try the path as-is relative to case Correlation directory
                        potential_db = case_feathers_dir.parent / feather_ref.feather_database_path
                        if potential_db.exists():
                            feather_db_path = str(potential_db)
                            db_exists = True
                        else:
                            # Fallback: Extract just the filename if it's a path
                            db_filename = Path(feather_ref.feather_database_path).name
                            potential_db = case_feathers_dir / db_filename
                            if potential_db.exists():
                                feather_db_path = str(potential_db)
                                db_exists = True
                    
                    # Also try with feather_name
                    if not db_exists:
                        potential_db = case_feathers_dir / f"{feather_name}.db"
                        if potential_db.exists():
                            feather_db_path = str(potential_db)
                            db_exists = True
                
                # If still not found, use the reference path as-is
                if not feather_db_path:
                    feather_db_path = feather_ref.feather_database_path
                
                # Create a minimal FeatherConfig for the placeholder so it can be used by correlation engine
                try:
                    from ..config import FeatherConfig
                    
                    # Create minimal FeatherConfig with required fields
                    placeholder_config = FeatherConfig(
                        config_name=feather_name,
                        feather_name=feather_name,
                        artifact_type=feather_ref.artifact_type,
                        source_database="", # Unknown for placeholder
                        source_table="", # Unknown for placeholder
                        selected_columns=[], # Unknown for placeholder
                        column_mapping={}, # Unknown for placeholder
                        timestamp_column="timestamp", # Default assumption
                        timestamp_format="", # Unknown for placeholder
                        output_database=feather_db_path
                    )
                    
                    # Create display entry
                    display_name = f"{feather_name} ({feather_ref.artifact_type})"
                    if not db_exists:
                        display_name += " [WARN]"
                        print(f"[Pipeline Builder] [WARN] Warning: Creating placeholder for missing feather: {feather_name}")
                    
                    item = QListWidgetItem(display_name)
                    item.setData(Qt.UserRole, placeholder_config)
                    
                    tooltip = f"From Wing: {wing_config.wing_name}\nDatabase: {feather_db_path}"
                    if not db_exists:
                        tooltip = f"[WARN] Feather not created yet - Click 'Create Feather' to build it\n{tooltip}"
                    item.setToolTip(tooltip)
                    
                    item.setIcon(CrowEyeIcons.feather())
                    self.feathers_list.addItem(item)
                    
                    # Add to pipeline if exists
                    if self.current_pipeline:
                        if placeholder_config not in self.current_pipeline.feather_configs:
                            self.current_pipeline.add_feather_config(placeholder_config)
                    
                    placeholders_created += 1
                    print(f"[Pipeline Builder] [OK] Created placeholder FeatherConfig for: {feather_name}")
                    
                except Exception as e:
                    print(f"[Pipeline Builder] [WARN] Error creating placeholder FeatherConfig for {feather_name}: {e}")
                    # Fallback to dict-based placeholder
                    display_name = f"{feather_name} ({feather_ref.artifact_type})"
                    if not db_exists:
                        display_name += " [WARN]"
                    
                    item = QListWidgetItem(display_name)
                    item.setData(Qt.UserRole, {
                        'feather_id': feather_ref.feather_id,
                        'feather_name': feather_name,
                        'artifact_type': feather_ref.artifact_type,
                        'database_path': feather_db_path,
                        'is_placeholder': True
                    })
                    
                    tooltip = f"From Wing: {wing_config.wing_name}\nDatabase: {feather_db_path}"
                    if not db_exists:
                        tooltip = f"[WARN] Feather not created yet - Click 'Create Feather' to build it\n{tooltip}"
                    item.setToolTip(tooltip)
                    
                    item.setIcon(CrowEyeIcons.feather())
                    self.feathers_list.addItem(item)
                    placeholders_created += 1
        
        # Log summary
        print(f"[Pipeline Builder] Feather auto-load summary for Wing '{wing_config.wing_name}':")
        print(f" - Added: {feathers_added}")
        print(f" - Skipped (duplicates): {feathers_skipped}")
        print(f" - Placeholders created: {placeholders_created}")
        
        # Trigger validation after adding feathers
        if feathers_added > 0 or placeholders_created > 0:
            self._on_modified()
    
    def _remove_wing(self):
        """Remove selected wing"""
        current_item = self.wings_list.currentItem()
        if current_item:
            wing_config = current_item.data(Qt.UserRole)
            
            # Remove from pipeline
            if self.current_pipeline and wing_config in self.current_pipeline.wing_configs:
                self.current_pipeline.wing_configs.remove(wing_config)
            
            # Remove from list
            self.wings_list.takeItem(self.wings_list.row(current_item))
            
            self._on_modified()
            self.validate_pipeline()
    
    def _on_feather_selection_changed(self):
        """Handle feather selection change"""
        self.remove_feather_btn.setEnabled(self.feathers_list.currentItem() is not None)
    
    def _edit_feather(self, item: QListWidgetItem):
        """
        Edit selected feather by opening FeatherBuilder with the feather loaded.
        
        Args:
            item: The list widget item that was double-clicked
        """
        feather_config = item.data(Qt.UserRole)
        if not feather_config:
            QMessageBox.warning(
                self,
                "Edit Error",
                "Cannot edit this feather - no configuration data available."
            )
            return
        
        try:
            from PyQt5.QtWidgets import QApplication
            from correlation_engine.feather.ui.main_window import FeatherBuilderWindow
            from correlation_engine.config import ConfigManager
            from pathlib import Path
            
            # Get output directory
            output_dir = self._output_dir_text()
            configs_dir = Path(output_dir) / "configs"
            feathers_dir = configs_dir / "feathers"
            feathers_dir.mkdir(parents=True, exist_ok=True)
            
            # Create a new window instance
            feather_window = FeatherBuilderWindow()
            
            # Replace the config manager with one pointing to our output directory
            feather_window.config_manager = ConfigManager(str(configs_dir))
            
            # Set the save location path in the UI
            feather_window.feather_path = str(feathers_dir)
            feather_window.feather_path_input.setText(str(feathers_dir))
            
            # Load the feather database if it exists
            if hasattr(feather_config, 'output_database'):
                db_path = feather_config.output_database
            elif isinstance(feather_config, dict):
                db_path = feather_config.get('database_path', '')
            else:
                db_path = ''
            
            if db_path and os.path.exists(db_path):
                # Set feather name and path
                feather_window.feather_path = os.path.dirname(db_path)
                feather_window.feather_name = os.path.splitext(os.path.basename(db_path))[0]
                feather_window.feather_name_input.setText(feather_window.feather_name)
                feather_window.feather_path_input.setText(feather_window.feather_path)
                
                # Detect artifact type from opened database
                feather_window.detect_artifact_type_from_database()
                
                # Initialize and load the database
                feather_window.initialize_feather_database()
                feather_window.data_viewer.set_feather_database(feather_window.feather_db)
                feather_window.data_viewer.refresh_data()
                
                feather_window.status_bar.showMessage(f"Editing feather: {db_path}")
            else:
                # Set feather name from config
                if hasattr(feather_config, 'feather_name'):
                    feather_window.feather_name_input.setText(feather_config.feather_name)
                elif isinstance(feather_config, dict):
                    feather_window.feather_name_input.setText(feather_config.get('feather_id', ''))
            
            # Set up monitoring for changes
            self._feathers_watch_dir = feathers_dir
            if not self._watch_timer.isActive():
                self._watch_timer.start()
            
            feather_window.show()
            self._track_child_window(feather_window)

            print(f"[Pipeline Builder] Opened feather for editing: {feather_config}")
            
        except Exception as e:
            QMessageBox.critical(
                self,
                "Edit Error",
                f"Failed to open Feather Builder for editing:\n{str(e)}"
            )
            import traceback
            traceback.print_exc()
    
    def _edit_wing(self, item: QListWidgetItem):
        """
        Edit selected wing by opening WingsCreator with the wing loaded.
        
        Args:
            item: The list widget item that was double-clicked
        """
        wing_config = item.data(Qt.UserRole)
        if not wing_config:
            QMessageBox.warning(
                self,
                "Edit Error",
                "Cannot edit this wing - no configuration data available."
            )
            return
        
        try:
            from PyQt5.QtWidgets import QApplication
            from correlation_engine.wings.ui.main_window import WingsCreatorWindow
            from correlation_engine.config import ConfigManager
            from pathlib import Path
            
            # Get output directory
            output_dir = self._output_dir_text()
            configs_dir = Path(output_dir) / "configs"
            wings_dir = configs_dir / "wings"
            wings_dir.mkdir(parents=True, exist_ok=True)
            
            # Create a new window instance
            wing_window = WingsCreatorWindow()
            
            # Set case directory for feather path resolution
            case_directory = configs_dir.parent # Go up from Correlation to case directory
            print(f"[Pipeline Builder] configs_dir: {configs_dir}")
            print(f"[Pipeline Builder] case_directory: {case_directory}")
            wing_window.set_case_directory(str(case_directory))
            
            # Replace the config manager with one pointing to our output directory
            wing_window.config_manager = ConfigManager(str(configs_dir))
            
            # Load the wing configuration
            if hasattr(wing_config, 'wing_name'):
                # Convert WingConfig to Wing model
                from correlation_engine.wings.core.wing_model import Wing
                
                try:
                    # Try multiple possible filenames for the wing
                    possible_filenames = []
                    
                    # First try the source filename if available
                    if hasattr(wing_config, '_source_filename'):
                        possible_filenames.append(wing_config._source_filename)
                    
                    # Then try other variations
                    possible_filenames.extend([
                        f"{wing_config.config_name}.json",
                        f"{wing_config.wing_name}.json",
                        f"{wing_config.wing_id}.json"
                    ])
                    
                    wing_file = None
                    for filename in possible_filenames:
                        test_path = wings_dir / filename
                        print(f"[Pipeline Builder] Trying wing file: {test_path}")
                        if test_path.exists():
                            wing_file = test_path
                            print(f"[Pipeline Builder] Found wing file: {wing_file}")
                            break
                    
                    if wing_file and wing_file.exists():
                        wing_window.wing = Wing.load_from_file(str(wing_file))
                        wing_window.load_wing_to_ui()
                        wing_window.status_bar.showMessage(f"Editing wing: {wing_config.wing_name}")
                        print(f"[Pipeline Builder] Loaded wing with {len(wing_window.wing.feathers)} feathers")
                        print(f"[Pipeline Builder] Opened wing for editing: {wing_config.wing_name}")
                    else:
                        print(f"[Pipeline Builder] Wing file not found in: {wings_dir}")
                        print(f"[Pipeline Builder] Tried filenames: {possible_filenames}")
                        print(f"[Pipeline Builder] Converting WingConfig to Wing with {len(wing_config.feathers)} feathers")
                        
                        # Convert WingConfig feathers to FeatherSpec objects
                        from correlation_engine.wings.core.wing_model import FeatherSpec, CorrelationRules
                        
                        feathers = []
                        for feather_ref in wing_config.feathers:
                            feather_spec = FeatherSpec(
                                feather_id=feather_ref.feather_id,
                                database_filename=feather_ref.feather_database_path,
                                artifact_type=feather_ref.artifact_type,
                                detection_confidence='high',
                                manually_overridden=True,
                                detection_method='metadata',
                                feather_config_name=getattr(feather_ref, 'feather_config_name', None),
                                weight=getattr(feather_ref, 'weight', 0.0),
                                tier=getattr(feather_ref, 'tier', 0),
                                tier_name=getattr(feather_ref, 'tier_name', '')
                            )
                            feathers.append(feather_spec)
                            print(f"[Pipeline Builder] Converted feather: {feather_spec.feather_id}")
                        
                        # Create correlation rules
                        correlation_rules = CorrelationRules(
                            time_window_minutes=wing_config.time_window_minutes,
                            minimum_matches=wing_config.minimum_matches,
                            target_application=wing_config.target_application or "",
                            target_file_path=wing_config.target_file_path or "",
                            target_event_id=wing_config.target_event_id or "",
                            apply_to=wing_config.apply_to,
                            anchor_priority=wing_config.anchor_priority
                        )
                        
                        # Create Wing with feathers. The rules and the category
                        # come along: without them the editor saved the Wing
                        # back with no rules and asked for a category it had.
                        wing_window.wing = Wing(
                            wing_id=wing_config.wing_id,
                            wing_name=wing_config.wing_name,
                            description=wing_config.description,
                            proves=wing_config.proves,
                            author=wing_config.author,
                            created_date=wing_config.created_date,
                            feathers=feathers,
                            correlation_rules=correlation_rules,
                            semantic_rules=list(wing_config.semantic_rules or []),
                            use_weighted_scoring=getattr(wing_config, 'use_weighted_scoring', True),
                            scoring=getattr(wing_config, 'scoring', None) or {},
                            wing_category=getattr(wing_config, 'wing_category', None),
                            host_scope=getattr(wing_config, 'host_scope', None),
                            # A Behaviour Wing's steps, time range, subject, alert.
                            **behaviour_fields_of(wing_config)
                        )
                        wing_window.load_wing_to_ui()
                        wing_window.status_bar.showMessage(f"Editing wing: {wing_config.wing_name}")
                        print(f"[Pipeline Builder] Created wing with {len(wing_window.wing.feathers)} feathers")
                except Exception as e:
                    print(f"[Pipeline Builder] Error loading wing: {e}")
                    import traceback
                    traceback.print_exc()
                    QMessageBox.warning(
                        self,
                        "Load Error",
                        f"Failed to load wing configuration:\n{str(e)}"
                    )
                    return
            else:
                QMessageBox.warning(
                    self,
                    "Edit Error",
                    "Cannot edit this wing - invalid configuration format."
                )
                return
            
            # Set up monitoring for changes
            self._wings_watch_dir = wings_dir
            if not self._watch_timer.isActive():
                self._watch_timer.start()
            
            wing_window.show()
            self._track_child_window(wing_window)

            print(f"[Pipeline Builder] Opened wing for editing: {wing_config.wing_name}")
            
        except Exception as e:
            QMessageBox.critical(
                self,
                "Edit Error",
                f"Failed to open Wings Creator for editing:\n{str(e)}"
            )
            import traceback
            traceback.print_exc()

    
    def _on_wing_selection_changed(self):
        """Handle wing selection change"""
        self.remove_wing_btn.setEnabled(self.wings_list.currentItem() is not None)
    
    def _show_feather_context_menu(self, position):
        """Show context menu for feather item"""
        item = self.feathers_list.itemAt(position)
        if not item:
            return
        
        menu = QMenu(self)
        
        extract_action = menu.addAction("Extract Feather")
        extract_action.triggered.connect(lambda: self._extract_feather(item))
        
        menu.exec_(self.feathers_list.mapToGlobal(position))
    
    def _show_wing_context_menu(self, position):
        """Show context menu for wing item"""
        item = self.wings_list.itemAt(position)
        if not item:
            return
        
        menu = QMenu(self)
        
        extract_action = menu.addAction("Extract Wing")
        extract_action.triggered.connect(lambda: self._extract_wing(item))
        
        menu.exec_(self.wings_list.mapToGlobal(position))
    
    def _extract_feather(self, item: QListWidgetItem):
        """Extract feather to standalone config file"""
        feather_config = item.data(Qt.UserRole)
        if not feather_config:
            return
        
        # Ensure the feathers directory exists
        from pathlib import Path
        # The configs folder's feathers/ (per-user in the installed app),
        # never a relative folder in the working folder
        from correlation_engine.config.config_manager import resolve_config_directory
        feathers_dir = resolve_config_directory() / "feathers"
        feathers_dir.mkdir(parents=True, exist_ok=True)
        
        # Show save dialog
        default_name = f"{feather_config.config_name}.json"
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Extract Feather Configuration",
            str(feathers_dir / default_name),
            "JSON Files (*.json);;All Files (*)"
        )
        
        if filepath:
            try:
                # Ensure .json extension
                if not filepath.endswith('.json'):
                    filepath += '.json'
                
                # Save feather config
                feather_config.save_to_file(filepath)
                
                QMessageBox.information(
                    self,
                    "Extract Successful",
                    f"Feather configuration extracted to:\n{filepath}"
                )
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Extract Error",
                    f"Failed to extract feather:\n{str(e)}"
                )
    
    def _extract_wing(self, item: QListWidgetItem):
        """Extract wing to standalone config file"""
        wing_config = item.data(Qt.UserRole)
        if not wing_config:
            return
        
        # Ensure the wings directory exists
        from pathlib import Path
        # The configs folder's wings/ (per-user in the installed app), never
        # a relative folder in the working folder
        from correlation_engine.config.config_manager import resolve_config_directory
        wings_dir = resolve_config_directory() / "wings"
        wings_dir.mkdir(parents=True, exist_ok=True)
        
        # Show save dialog
        default_name = f"{wing_config.config_name}.json"
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Extract Wing Configuration",
            str(wings_dir / default_name),
            "JSON Files (*.json);;All Files (*)"
        )
        
        if filepath:
            try:
                # Ensure .json extension
                if not filepath.endswith('.json'):
                    filepath += '.json'
                
                # Save wing config
                wing_config.save_to_file(filepath)
                
                QMessageBox.information(
                    self,
                    "Extract Successful",
                    f"Wing configuration extracted to:\n{filepath}"
                )
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Extract Error",
                    f"Failed to extract wing:\n{str(e)}"
                )
    
    def _on_modified(self):
        """Handle modification of pipeline"""
        self.pipeline_modified.emit()
        # Auto-validate when content changes
        self.validate_pipeline()
    
    def _browse_output_dir(self):
        """Browse for output directory"""
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Output Directory",
            self._output_dir_text()
        )
        
        if directory:
            self.output_dir_input.setText(directory)
            self._on_modified()
    
    def load_existing_configs(self):
        """Load all existing feather and wing configs from watch directories immediately"""
        print("[Pipeline Builder] Loading existing configs...")
        
        # Load existing feathers
        if self._feathers_watch_dir and self._feathers_watch_dir.exists():
            feather_files = list(self._feathers_watch_dir.glob("*.json"))
            print(f"[Pipeline Builder] Found {len(feather_files)} feather files in {self._feathers_watch_dir}")
            
            for config_path in feather_files:
                try:
                    feather_config = FeatherConfig.load_from_file(str(config_path))
                    
                    # Check if not already in list
                    already_added = False
                    for i in range(self.feathers_list.count()):
                        item = self.feathers_list.item(i)
                        existing_data = item.data(Qt.UserRole)
                        if existing_data:
                            # Handle both FeatherConfig objects and metadata dicts
                            existing_name = None
                            if hasattr(existing_data, 'config_name'):
                                existing_name = existing_data.config_name
                            elif isinstance(existing_data, dict):
                                existing_name = existing_data.get('feather_id')
                            
                            if existing_name == feather_config.config_name:
                                already_added = True
                                break
                    
                    if not already_added:
                        self._add_feather_to_list(feather_config)
                        print(f"[Pipeline Builder] [OK] Loaded feather: {feather_config.feather_name}")
                except Exception as e:
                    print(f"[Pipeline Builder] Error loading feather {config_path.name}: {e}")
            
            # Update known configs
            self._known_feather_configs = set(f.stem for f in feather_files)
        
        # Load existing wings
        if self._wings_watch_dir and self._wings_watch_dir.exists():
            wing_files = list(self._wings_watch_dir.glob("*.json"))
            print(f"[Pipeline Builder] Found {len(wing_files)} wing files in {self._wings_watch_dir}")
            
            for config_path in wing_files:
                try:
                    wing_config = WingConfig.load_from_file(str(config_path))
                    
                    # Store the original filename for later reference
                    wing_config._source_filename = config_path.name
                    
                    # Debug: print config details
                    print(f"[Pipeline Builder] Wing loaded from: {config_path.name}")
                    print(f"[Pipeline Builder] config_name: {wing_config.config_name}")
                    print(f"[Pipeline Builder] wing_name: {wing_config.wing_name}")
                    print(f"[Pipeline Builder] wing_id: {wing_config.wing_id}")
                    print(f"[Pipeline Builder] feathers: {len(wing_config.feathers)}")
                    
                    # Check if not already in list
                    already_added = False
                    for i in range(self.wings_list.count()):
                        item = self.wings_list.item(i)
                        existing_config = item.data(Qt.UserRole)
                        if existing_config and existing_config.config_name == wing_config.config_name:
                            already_added = True
                            break
                    
                    if not already_added:
                        self._add_wing_to_list(wing_config)
                        print(f"[Pipeline Builder] [OK] Loaded wing: {wing_config.wing_name}")
                except Exception as e:
                    print(f"[Pipeline Builder] Error loading wing {config_path.name}: {e}")
            
            # Update known configs
            self._known_wing_configs = set(f.stem for f in wing_files)
        
        # Validate after loading
        self.validate_pipeline()
        print(f"[Pipeline Builder] Loaded {self.feathers_list.count()} feathers and {self.wings_list.count()} wings")
    
    def _check_for_new_configs(self):
        """Check for new and modified feather and wing configs and auto-add/update them"""
        # Assigned inside the feathers branch below but read unconditionally at
        # the end. With no feathers directory yet - the normal state before a
        # case is opened - that raised UnboundLocalError on every tick of the
        # watch timer, and Qt swallowed it to stderr, so the watcher looked
        # alive while doing nothing.
        new_configs = set()

        # Check for new and modified feathers
        if self._feathers_watch_dir and self._feathers_watch_dir.exists():
            current_configs = set(f.stem for f in self._feathers_watch_dir.glob("*.json"))
            new_configs = current_configs - self._known_feather_configs
            
            # Check for new feathers
            for config_name in new_configs:
                try:
                    config_path = self._feathers_watch_dir / f"{config_name}.json"
                    feather_config = FeatherConfig.load_from_file(str(config_path))
                    
                    # Check if not already in list
                    already_added = False
                    for i in range(self.feathers_list.count()):
                        item = self.feathers_list.item(i)
                        existing_config = item.data(Qt.UserRole)
                        if existing_config and existing_config.config_name == feather_config.config_name:
                            already_added = True
                            break
                    
                    if not already_added:
                        self._add_feather_to_list(feather_config)
                        self._on_modified()
                        self.show_notification(f"[OK] New feather added: {feather_config.feather_name}")
                        print(f"[Pipeline Builder] [OK] Added new feather: {feather_config.feather_name}")
                except Exception as e:
                    print(f"[Pipeline Builder] Error auto-adding feather {config_name}: {e}")
            
            # Check for modified feathers (existing configs that have been updated)
            for i in range(self.feathers_list.count()):
                item = self.feathers_list.item(i)
                existing_config = item.data(Qt.UserRole)
                if existing_config and hasattr(existing_config, 'config_name'):
                    config_name = existing_config.config_name
                    config_path = self._feathers_watch_dir / f"{config_name}.json"
                    
                    if config_path.exists():
                        try:
                            # Check if file was modified
                            file_mtime = config_path.stat().st_mtime
                            
                            # Store last modified time in item data if not present
                            if not hasattr(item, '_last_mtime'):
                                item._last_mtime = file_mtime
                            elif item._last_mtime < file_mtime:
                                # File was modified, reload it
                                updated_config = FeatherConfig.load_from_file(str(config_path))
                                item.setData(Qt.UserRole, updated_config)
                                item.setText(f"{updated_config.feather_name} ({updated_config.artifact_type})")
                                item.setToolTip(f"Database: {updated_config.output_database}")
                                item._last_mtime = file_mtime
                                
                                # Update in pipeline
                                if self.current_pipeline:
                                    for j, fc in enumerate(self.current_pipeline.feather_configs):
                                        if fc.config_name == config_name:
                                            self.current_pipeline.feather_configs[j] = updated_config
                                            break
                                
                                self._on_modified()
                                self.show_notification(f"[OK] Feather updated: {updated_config.feather_name}")
                                print(f"[Pipeline Builder] [OK] Updated feather: {updated_config.feather_name}")
                        except Exception as e:
                            print(f"[Pipeline Builder] Error checking feather modification {config_name}: {e}")
            
            self._known_feather_configs = current_configs
        
        # Check for new and modified wings
        if self._wings_watch_dir and self._wings_watch_dir.exists():
            current_configs = set(f.stem for f in self._wings_watch_dir.glob("*.json"))
            new_configs = current_configs - self._known_wing_configs
            
            # Check for new wings
            for config_name in new_configs:
                try:
                    config_path = self._wings_watch_dir / f"{config_name}.json"
                    wing_config = WingConfig.load_from_file(str(config_path))
                    
                    # Check if not already in list
                    already_added = False
                    for i in range(self.wings_list.count()):
                        item = self.wings_list.item(i)
                        existing_config = item.data(Qt.UserRole)
                        if existing_config and existing_config.config_name == wing_config.config_name:
                            already_added = True
                            break
                    
                    if not already_added:
                        self._add_wing_to_list(wing_config)
                        self._on_modified()
                        self.show_notification(f"[OK] New wing added: {wing_config.wing_name}")
                        print(f"[Pipeline Builder] [OK] Added new wing: {wing_config.wing_name}")
                except Exception as e:
                    print(f"[Pipeline Builder] Error auto-adding wing {config_name}: {e}")
            
            # Check for modified wings (existing configs that have been updated)
            for i in range(self.wings_list.count()):
                item = self.wings_list.item(i)
                existing_config = item.data(Qt.UserRole)
                if existing_config and hasattr(existing_config, 'config_name'):
                    config_name = existing_config.config_name
                    config_path = self._wings_watch_dir / f"{config_name}.json"
                    
                    if config_path.exists():
                        try:
                            # Check if file was modified
                            file_mtime = config_path.stat().st_mtime
                            
                            # Store last modified time in item data if not present
                            if not hasattr(item, '_last_mtime'):
                                item._last_mtime = file_mtime
                            elif item._last_mtime < file_mtime:
                                # File was modified, reload it
                                updated_config = WingConfig.load_from_file(str(config_path))
                                item.setData(Qt.UserRole, updated_config)
                                item.setText(f"{updated_config.wing_name} ({len(updated_config.feathers)} feathers)")
                                item.setToolTip(f"Time window: {updated_config.time_window_minutes} minutes")
                                item._last_mtime = file_mtime
                                
                                # Update in pipeline
                                if self.current_pipeline:
                                    for j, wc in enumerate(self.current_pipeline.wing_configs):
                                        if wc.config_name == config_name:
                                            self.current_pipeline.wing_configs[j] = updated_config
                                            break
                                
                                self._on_modified()
                                self.show_notification(f"[OK] Wing updated: {updated_config.wing_name}")
                                print(f"[Pipeline Builder] [OK] Updated wing: {updated_config.wing_name}")
                        except Exception as e:
                            print(f"[Pipeline Builder] Error checking wing modification {config_name}: {e}")
            
            self._known_wing_configs = current_configs
        
        # Validate if configs were added or modified
        if new_configs:
            self.validate_pipeline()
    
    def show_notification(self, message: str):
        """Show a brief notification"""
        # This would ideally show a toast notification
        # For now, just update validation label briefly.
        #
        # The state to come back to is what the label showed BEFORE any notice:
        # a second notice within 3 s used to capture the first notice as the
        # "original" and restore to it. And the restore only happens while the
        # label still shows this notice - a validation in between wins.
        label = self.validation_label
        pending = getattr(self, "_notice", None)
        if pending and label.text() == pending[0]:
            original_text, original_status = pending[1], pending[2]
        else:
            original_text, original_status = label.text(), label.property("status")
        self._notice = (message, original_text, original_status)

        label.setText(message)
        set_status(label, "ok")

        def _restore(msg=message):
            try:
                if label.text() != msg:
                    return
                label.setText(original_text)
                set_status(label, original_status)
                self._notice = None
            except RuntimeError:                    # the builder was closed
                pass

        # Reset after 3 seconds
        QTimer.singleShot(3000, _restore)
    
    def clear(self):
        """Clear all inputs"""
        self.current_pipeline = None
        self.name_input.clear()
        self.description_input.clear()
        self.output_dir_input.setText(self._default_output_dir_text())
        self.case_name_input.clear()
        self.case_id_input.clear()
        self.investigator_input.clear()
        self.feathers_list.clear()
        self.wings_list.clear()
        self.validation_label.setText("No pipeline loaded")
        set_status(self.validation_label, None)
        
        # Clear semantic configuration
        self.semantic_rules_list.clear()
        self.enable_scoring_checkbox.setChecked(True)
        self.threshold_low.setValue(0.3)
        self.threshold_medium.setValue(0.5)
        self.threshold_high.setValue(0.7)
        self.threshold_critical.setValue(0.9)

    def _on_feather_added(self, feather_metadata: dict):
        """
        Handle feather added signal from Configuration Manager.
        
        Args:
            feather_metadata: Dictionary containing feather metadata
        """
        try:
            # Check if feather already in list
            feather_id = feather_metadata.get('feather_id')
            for i in range(self.feathers_list.count()):
                item = self.feathers_list.item(i)
                existing_config = item.data(Qt.UserRole)
                if existing_config and existing_config.get('feather_id') == feather_id:
                    print(f"[Pipeline Builder] Feather already in list: {feather_id}")
                    return
            
            # Create FeatherConfig from metadata
            from ..config import FeatherConfig
            feather_config = FeatherConfig(
                config_name=feather_metadata.get('feather_id', 'unknown'),
                feather_name=feather_metadata.get('feather_name', 'Unknown'),
                artifact_type=feather_metadata.get('artifact_type', 'Unknown'),
                output_database=feather_metadata.get('database_path', '')
            )
            
            # Add to list
            self._add_feather_to_list(feather_config)
            
            # Scroll to new item
            self.feathers_list.scrollToBottom()
            
            # Show notification
            self.show_notification(f"[OK] New feather added: {feather_config.feather_name}")
            
            # Validate pipeline
            self.validate_pipeline()
            
            print(f"[Pipeline Builder] Added feather from signal: {feather_config.feather_name}")
            
        except Exception as e:
            print(f"[Pipeline Builder] Error handling feather_added signal: {e}")
    
    def _on_feather_removed(self, feather_id: str):
        """
        Handle feather removed signal from Configuration Manager.
        
        Args:
            feather_id: ID of removed feather
        """
        try:
            # Find and remove from list
            for i in range(self.feathers_list.count()):
                item = self.feathers_list.item(i)
                feather_config = item.data(Qt.UserRole)
                if feather_config and feather_config.config_name == feather_id:
                    self.feathers_list.takeItem(i)
                    print(f"[Pipeline Builder] Removed feather: {feather_id}")
                    self.validate_pipeline()
                    break
                    
        except Exception as e:
            print(f"[Pipeline Builder] Error handling feather_removed signal: {e}")
    
    def _on_wing_added(self, wing_path: str):
        """
        Handle wing added signal from Configuration Manager.
        
        Args:
            wing_path: Path to wing configuration file
        """
        try:
            # Check if wing already in list
            for i in range(self.wings_list.count()):
                item = self.wings_list.item(i)
                wing_config = item.data(Qt.UserRole)
                if wing_config and hasattr(wing_config, 'config_path'):
                    if wing_config.config_path == wing_path:
                        print(f"[Pipeline Builder] Wing already in list: {wing_path}")
                        return
            
            # Load wing config
            from ..config import WingConfig
            wing_config = WingConfig.load_from_file(wing_path)
            
            # Add to list
            self._add_wing_to_list(wing_config)
            
            # Scroll to new item
            self.wings_list.scrollToBottom()
            
            # Show notification
            self.show_notification(f"[OK] New wing added: {wing_config.wing_name}")
            
            # Validate pipeline
            self.validate_pipeline()
            
            print(f"[Pipeline Builder] Added wing from signal: {wing_config.wing_name}")
            
        except Exception as e:
            print(f"[Pipeline Builder] Error handling wing_added signal: {e}")
    
    def _on_wing_removed(self, wing_path: str):
        """
        Handle wing removed signal from Configuration Manager.
        
        Args:
            wing_path: Path to removed wing configuration
        """
        try:
            # Find and remove from list
            for i in range(self.wings_list.count()):
                item = self.wings_list.item(i)
                wing_config = item.data(Qt.UserRole)
                if wing_config and hasattr(wing_config, 'config_path'):
                    if wing_config.config_path == wing_path:
                        self.wings_list.takeItem(i)
                        print(f"[Pipeline Builder] Removed wing: {wing_path}")
                        self.validate_pipeline()
                        break
                        
        except Exception as e:
            print(f"[Pipeline Builder] Error handling wing_removed signal: {e}")
    
    def _on_configurations_loaded(self):
        """Handle configurations loaded signal from Configuration Manager."""
        print("[Pipeline Builder] Configurations loaded signal received")
        
        # Load feathers from Configuration Manager. Guarded for the same reason as
        # the signals above: get_all_feathers() belongs to the app-level
        # ConfigurationManager, and a manager without it must not break the load.
        if self.config_manager and hasattr(self.config_manager, "get_all_feathers"):
            try:
                feathers = self.config_manager.get_all_feathers()
                print(f"[Pipeline Builder] Loading {len(feathers)} feathers from Configuration Manager")
                
                for feather_metadata in feathers:
                    try:
                        # Check if not already in list
                        feather_id = feather_metadata.get('feather_id')
                        already_added = False
                        
                        for i in range(self.feathers_list.count()):
                            item = self.feathers_list.item(i)
                            existing_data = item.data(Qt.UserRole)
                            
                            # Check both FeatherConfig objects and metadata dicts
                            if existing_data:
                                if hasattr(existing_data, 'config_name'):
                                    # It's a FeatherConfig object
                                    if existing_data.config_name == feather_id:
                                        already_added = True
                                        break
                                elif isinstance(existing_data, dict):
                                    # It's a metadata dict
                                    if existing_data.get('feather_id') == feather_id:
                                        already_added = True
                                        break
                        
                        if not already_added:
                            # Try to create FeatherConfig from metadata
                            try:
                                from ..config import FeatherConfig
                                feather_config = FeatherConfig(
                                    config_name=feather_metadata.get('feather_id', 'unknown'),
                                    feather_name=feather_metadata.get('feather_id', 'Unknown'),
                                    artifact_type=feather_metadata.get('artifact_type', 'Unknown'),
                                    output_database=feather_metadata.get('database_path', '')
                                )
                                
                                self._add_feather_to_list(feather_config)
                                print(f"[Pipeline Builder] [OK] Loaded feather: {feather_config.feather_name}")
                            
                            except Exception as e:
                                # Fallback: Add feather directly without FeatherConfig
                                print(f"[Pipeline Builder] FeatherConfig creation failed, using fallback: {e}")
                                
                                from PyQt5.QtWidgets import QListWidgetItem
                                feather_name = feather_metadata.get('feather_id', 'Unknown')
                                artifact_type = feather_metadata.get('artifact_type', 'Unknown')
                                db_path = feather_metadata.get('database_path', '')
                                
                                item = QListWidgetItem(f"{feather_name} ({artifact_type})")
                                item.setData(Qt.UserRole, feather_metadata) # Store metadata directly
                                item.setToolTip(f"Database: {db_path}")
                                item.setIcon(CrowEyeIcons.feather())
                                self.feathers_list.addItem(item)
                                
                                print(f"[Pipeline Builder] [OK] Loaded feather (fallback): {feather_name}")
                    
                    except Exception as e:
                        print(f"[Pipeline Builder] Error loading feather {feather_id}: {e}")
                        import traceback
                        traceback.print_exc()
            
            except Exception as e:
                print(f"[Pipeline Builder] Error in _on_configurations_loaded: {e}")
                import traceback
                traceback.print_exc()
        
        # Also load from file system (for backward compatibility)
        try:
            self.load_existing_configs()
        except Exception as e:
            print(f"[Pipeline Builder] Error in load_existing_configs: {e}")
        
        # Validate after loading
        try:
            self.validate_pipeline()
        except Exception as e:
            print(f"[Pipeline Builder] Error in validate_pipeline: {e}")