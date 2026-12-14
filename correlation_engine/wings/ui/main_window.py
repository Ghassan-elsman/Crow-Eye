"""
Wings Creator Main Window
Main GUI for creating and editing Wings.
"""

import os
import json
from PyQt5.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QTextEdit, QSpinBox,
    QFileDialog, QMessageBox, QScrollArea, QGroupBox,
    QMenuBar, QMenu, QAction, QStatusBar, QDialog, QDialogButtonBox,
    QInputDialog, QTabWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QCheckBox, QDoubleSpinBox
)
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QFont, QColor, QIcon

# The site look (ui/app_theme.py); standalone it keeps Qt's own style.
try:
    from ui import app_theme as _theme
except Exception:
    _theme = None


def _look(widget, role=None, status=None, variant=None):
    """A role / meaning colour / button variant through the window sheet."""
    if _theme is None:
        return widget
    widget.setStyleSheet("")
    if role:
        _theme.set_role(widget, role)
    if status:
        _theme.set_status(widget, status)
    if variant:
        _theme.set_variant(widget, variant)
    return widget


# Item colours by meaning (site tones): rule kinds, AND / OR, severities.
_SIMPLE = "#4ADE80"
_ADVANCED = "#22D3EE"
_MUTED = "#64748B"
_LOGIC = {"AND": "#4ADE80", "OR": "#FBBF24"}
_SEVERITY = {"info": "#22D3EE", "low": "#4ADE80", "medium": "#FBBF24",
             "high": "#FDA4AF", "critical": "#FDA4AF"}

# The window's own rules on top of the theme sheet: editors inside table cells
# (weight / tier / minimum score) are dense, or their digits clip.
_WINGS_EXTRA = """
QTableWidget QSpinBox, QTableWidget QDoubleSpinBox { padding: 0 4px; border-radius: 6px;
    min-height: 0; font-size: 12px; }
"""


from ..core.wing_model import Wing, FeatherSpec, CorrelationRules
from ..core.artifact_detector import ArtifactDetector
from ..core.wing_validator import WingValidator
from .feather_widget import FeatherWidget
from .json_viewer import JsonViewerDialog
from .anchor_priority_widget import AnchorPriorityWidget
from .category_dialog import CATEGORY_CHOICES, ask_wing_category
from .behaviour_steps_editor import (
    BehaviourStepsEditor, EDITOR_QSS, find_artifacts_dir,
)
from ...config.wing_config import (
    WING_CATEGORY_BEHAVIOUR, WING_CATEGORY_IDENTITY, WING_CATEGORY_TIME,
    behaviour_fields_of, normalize_wing_category,
)

# The behaviour step editor's own rules (its step well, dense condition rows,
# the violet "Your rule" chip) ride on the window sheet.
_WINGS_EXTRA = _WINGS_EXTRA + EDITOR_QSS

# Import config system
try:
    from ...config import ConfigManager, WingConfig
    from ...config.wing_config import WingFeatherReference
    CONFIG_AVAILABLE = True
except ImportError:
    CONFIG_AVAILABLE = False
    print("Warning: Config system not available")


def build_scoring_config(existing_scoring, interpretation_levels):
    """The scoring dict a saved wing config carries when weighted scoring is on.

    Starts from the wing's own scoring dict so keys the editor has no widget
    for survive the save - `score_excluded_feathers` and `cap_when_present`
    in Execution Without Trace. Rebuilding the dict from `enabled` and
    `score_interpretation` alone dropped them: Prefetch's 0.0 weight then read
    as "unset", took the global default, and AmCache + ShimCache + a present
    Prefetch scored the top "trace gap" label again.
    """
    scoring = dict(existing_scoring or {})
    scoring['enabled'] = True
    scoring['score_interpretation'] = {
        level['level']: {'min': level['min'], 'label': level['label']}
        for level in interpretation_levels
    }
    return scoring


class WingsCreatorWindow(QMainWindow):
    """Main window for Wings Creator"""

    # The path a Wing was saved to (the Execution tab puts it back in the
    # loaded pipeline).
    wing_saved = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.wing = Wing()
        # The file the Wing was opened from, offered first when it is saved.
        self.source_path = None
        self.feather_widgets = []
        self.current_config = None # Store current wing config
        self.config_manager = ConfigManager() if CONFIG_AVAILABLE else None
        self.case_directory = None # Store case directory for feather path resolution
        # The extra sheet, for parts themed after they are built (a new step).
        self._theme_extra = _WINGS_EXTRA
        # Freed when closed: the opener (pipeline_builder) only holds it
        # until it is destroyed, and nothing reads it after it closes.
        self.setAttribute(Qt.WA_DeleteOnClose)
        # The theme sheet BEFORE the children exist, the roles once built.
        if _theme is not None:
            _theme.begin_theme(self, extra=_WINGS_EXTRA)
        self.init_ui()
        self._apply_category_ui()
        self._apply_theme()

    def set_case_directory(self, case_directory: str):
        """Set the case directory for feather path resolution"""
        self.case_directory = case_directory
        print(f"[Wings Creator] Case directory set: {case_directory}")
        # "New behaviour..." tests a table rule on this case's artifacts.
        if hasattr(self, 'behaviour_group'):
            self.behaviour_group.set_artifacts_dir(find_artifacts_dir(case_directory))
    
    def init_ui(self):
        """Initialize the user interface"""
        self.setWindowTitle("Crow-Eye Wings Creator")
        from ...gui.crow_eye_icons import CrowEyeIcons
        self.setWindowIcon(CrowEyeIcons.wing())
        # 1400 x 900, or the screen less its taskbar when that is smaller.
        from PyQt5.QtWidgets import QApplication
        screen = QApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else None
        if area is not None:
            w, h = min(1400, area.width() - 40), min(900, area.height() - 40)
            self.setGeometry(area.x() + (area.width() - w) // 2, area.y() + (area.height() - h) // 2, w, h)
        else:
            self.setGeometry(100, 100, 1400, 900)

        # Create central widget with scroll area
        central_widget = QWidget()
        # The theme paints a window's ground only on QDialog or #siteWindow:
        # without it the header and the tab bar sat on Qt's light grey.
        central_widget.setObjectName("siteWindow")
        self.setCentralWidget(central_widget)
        
        main_layout = QVBoxLayout(central_widget)
        main_layout.setSpacing(8)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        # Create header
        header_layout = self.create_header()
        main_layout.addLayout(header_layout)
        
        # Create tab widget
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabPosition(QTabWidget.North)
        
        # Create tabs
        self.create_basic_tab()
        self.create_scoring_tab()
        self.create_semantic_mappings_tab()
        
        main_layout.addWidget(self.tab_widget)
        
        # Create menu bar
        self.create_menu_bar()
        
        # Create status bar
        self.status_bar = QStatusBar()
        # Outside #siteWindow, so it keeps its own ground (theme sheet has none for it).
        self.status_bar.setProperty("keepStyle", True)
        self.status_bar.setStyleSheet("QStatusBar { background: #0B0F1A; color: #94A3B8; "
                                      "border-top: 1px solid #1E293B; }")
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready to create a new Wing")
    
    def create_header(self):
        """Create header with title and action buttons"""
        header_layout = QHBoxLayout()
        
        # Title
        from ...gui.crow_eye_icons import icon_label_html
        title_label = QLabel(icon_label_html("wing", "WINGS CREATOR", 24))
        if _theme is not None:
            _theme.set_role(title_label, "title")
        else:
            title_label.setFont(QFont("Consolas", 12, QFont.Bold))
        title_label.setAlignment(Qt.AlignLeft)
        header_layout.addWidget(title_label)

        # The Wing's type, always in view: a click opens the type cards again.
        self.type_chip = QPushButton()
        self.type_chip.setObjectName("wingTypeChip")
        self.type_chip.setCursor(Qt.PointingHandCursor)
        self.type_chip.setToolTip("The engine that runs this Wing. Click to change the type.")
        self.type_chip.clicked.connect(self.change_wing_type)
        header_layout.addSpacing(12)
        header_layout.addWidget(self.type_chip)

        header_layout.addStretch()
        
        # Action buttons
        self.view_json_btn = QPushButton("View JSON")
        self.view_json_btn.clicked.connect(self.view_json)
        _look(self.view_json_btn, variant="ghost")
        header_layout.addWidget(self.view_json_btn)
        
        self.save_btn = QPushButton("Save Wing")
        from ...gui.crow_eye_icons import CrowEyeIcons
        self.save_btn.setIcon(CrowEyeIcons.save())
        _look(self.save_btn, variant="primary")
        self.save_btn.clicked.connect(self.save_wing)
        header_layout.addWidget(self.save_btn)
        
        self.test_btn = QPushButton("Test Wing")
        self.test_btn.setIcon(CrowEyeIcons.play())
        _look(self.test_btn, variant="ghost")
        self.test_btn.clicked.connect(self.test_wing)
        header_layout.addWidget(self.test_btn)
        
        return header_layout
    
    def create_basic_tab(self):
        """Create the basic configuration tab"""
        # Create scroll area for form
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        
        form_widget = QWidget()
        form_layout = QVBoxLayout(form_widget)
        form_layout.setSpacing(10)
        
        # Wing basic info
        form_layout.addWidget(self.create_basic_info_section())
        
        # Feathers section (a Behaviour Wing names none: the behaviour step
        # editor below takes its place)
        self.feathers_group = self.create_feathers_section()
        form_layout.addWidget(self.feathers_group)
        self.behaviour_group = self.create_behaviour_section()
        form_layout.addWidget(self.behaviour_group)

        # Correlation rules section (feather rows: not shown for a Behaviour Wing)
        self.correlation_group = self.create_correlation_rules_section()
        form_layout.addWidget(self.correlation_group)
        
        # Wing logic section
        form_layout.addWidget(self.create_wing_logic_section())
        
        form_layout.addStretch()
        
        scroll.setWidget(form_widget)
        self.tab_widget.addTab(scroll, "Basic Configuration")
    
    def create_scoring_tab(self):
        """Create the scoring configuration tab"""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        
        form_widget = QWidget()
        form_layout = QVBoxLayout(form_widget)
        form_layout.setSpacing(10)
        
        # Weighted scoring section
        form_layout.addWidget(self.create_weighted_scoring_section())
        
        # Score interpretation section
        form_layout.addWidget(self.create_score_interpretation_section())
        
        form_layout.addStretch()
        
        scroll.setWidget(form_widget)
        self.tab_widget.addTab(scroll, "Scoring")
    
    def create_basic_info_section(self):
        """Create basic wing information section"""
        group = QGroupBox()
        layout = QVBoxLayout()
        from ...gui.crow_eye_icons import group_title_label
        layout.addWidget(group_title_label("wing", "Wing Information"))
        
        # Wing Name
        name_layout = QHBoxLayout()
        name_label = QLabel("Wing Name:")
        name_label.setMinimumWidth(120)
        self.wing_name_input = QLineEdit()
        self.wing_name_input.setPlaceholderText("Enter wing name...")
        self.wing_name_input.textChanged.connect(self.on_wing_name_changed)
        name_layout.addWidget(name_label)
        name_layout.addWidget(self.wing_name_input)
        layout.addLayout(name_layout)
        
        # Wing ID (read-only)
        id_layout = QHBoxLayout()
        id_label = QLabel("Wing ID:")
        id_label.setMinimumWidth(120)
        self.wing_id_label = QLabel(self.wing.wing_id)
        _look(self.wing_id_label, role="mono", status="info")
        id_layout.addWidget(id_label)
        id_layout.addWidget(self.wing_id_label)
        id_layout.addStretch()
        layout.addLayout(id_layout)

        # Category: the one engine that runs this Wing.
        from PyQt5.QtWidgets import QComboBox
        category_layout = QHBoxLayout()
        category_label = QLabel("Category:")
        category_label.setMinimumWidth(120)
        self.category_combo = QComboBox()
        from ...gui.crow_eye_icons import pair_icon_size, wing_icon
        self.category_combo.setIconSize(pair_icon_size(16))
        self.category_combo.addItem("Choose a category...", None)
        for key, label, _help in CATEGORY_CHOICES:
            engine = {"time": "Time-Window engine", "identity": "Identity engine",
                      "behaviour": "Behavioural engine"}[key]
            self.category_combo.addItem(wing_icon(key), f"{label}  -  {engine}", key)
        self.category_combo.currentIndexChanged.connect(self.on_category_changed)
        category_layout.addWidget(category_label)
        category_layout.addWidget(self.category_combo)
        category_layout.addStretch()
        layout.addLayout(category_layout)

        self.category_note = QLabel("")
        self.category_note.setWordWrap(True)
        _look(self.category_note, role="note", status="warn")
        layout.addWidget(self.category_note)

        # Host scope: whether the Wing's rows must all come from one machine.
        # Declared, never assumed; the Wing does not save without one.
        from ...config.wing_config import HOST_SCOPES, HOST_SCOPE_LABELS
        scope_layout = QHBoxLayout()
        scope_label = QLabel("Host scope:")
        scope_label.setMinimumWidth(120)
        self.host_scope_combo = QComboBox()
        self.host_scope_combo.addItem("Scope not declared - choose one...", None)
        for key in HOST_SCOPES:
            self.host_scope_combo.addItem(HOST_SCOPE_LABELS[key], key)
        self.host_scope_combo.setToolTip(
            "On one case this changes nothing: a case is one machine. Across a fleet "
            "(Crow-Eye Sentinel) a same-host Wing never pairs rows from two machines.")
        self.host_scope_combo.currentIndexChanged.connect(self.on_host_scope_changed)
        scope_layout.addWidget(scope_label)
        scope_layout.addWidget(self.host_scope_combo)
        scope_layout.addStretch()
        layout.addLayout(scope_layout)
        self.host_scope_note = QLabel("")
        self.host_scope_note.setWordWrap(True)
        _look(self.host_scope_note, role="note", status="warn")
        layout.addWidget(self.host_scope_note)
        
        # Description
        desc_label = QLabel("Description:")
        layout.addWidget(desc_label)
        self.description_input = QTextEdit()
        self.description_input.setPlaceholderText("Describe what this wing does...")
        self.description_input.setMaximumHeight(60)
        self.description_input.textChanged.connect(self.on_description_changed)
        layout.addWidget(self.description_input)
        
        # Author
        author_layout = QHBoxLayout()
        author_label = QLabel("Author:")
        author_label.setMinimumWidth(120)
        self.author_input = QLineEdit()
        self.author_input.setPlaceholderText("Your name...")
        self.author_input.textChanged.connect(self.on_author_changed)
        author_layout.addWidget(author_label)
        author_layout.addWidget(self.author_input)
        layout.addLayout(author_layout)
        
        group.setLayout(layout)
        return group
    
    def create_feathers_section(self):
        """Create feathers configuration section"""
        group = QGroupBox()
        layout = QVBoxLayout()
        from ...gui.crow_eye_icons import group_title_label
        layout.addWidget(group_title_label("feather", "Feather Selection (Minimum 2 Required)"))
        
        # Container for feather widgets
        self.feathers_container = QVBoxLayout()
        layout.addLayout(self.feathers_container)
        
        # Add feather button
        add_btn = QPushButton("+ Add Feather")
        # No icon: this is a primary button, whose hover runs indigo -> cyan,
        # the Wing's and the Feather's own colours (the Feather drops to about
        # 1.6:1 on hover). Brand art never sits on a primary button; the
        # section title above carries the Feather.
        add_btn.clicked.connect(self.add_feather)
        _look(add_btn, variant="primary")
        layout.addWidget(add_btn)
        
        group.setLayout(layout)
        return group
    
    def create_behaviour_section(self):
        """A Behaviour Wing's steps, order and time range, subject and alert
        (behaviour_steps_editor.py) - shown in place of the Feathers."""
        editor = BehaviourStepsEditor(self)
        editor.changed.connect(self.on_behaviour_changed)
        editor.status_message.connect(lambda text: self.status_bar.showMessage(text))
        editor.setVisible(False)
        return editor

    def on_behaviour_changed(self):
        """The editor's fields onto the Wing, and the note re-checked."""
        for key, value in self.behaviour_group.behaviour().items():
            setattr(self.wing, key, value)
        self._apply_category_ui()
        self.update_status()

    def _own_rules(self):
        """The Wing's own rules, without the global rules the editor merges in
        for display (those are saved in Settings, not with the Wing)."""
        rules = getattr(self, 'wing_semantic_rules', None)
        if rules is None:
            rules = self.wing.semantic_rules or []

        def scope(rule):
            return rule.get('scope') if isinstance(rule, dict) else getattr(rule, 'scope', None)
        return [r for r in rules if isinstance(r, dict) and scope(r) != 'global']

    def _mark_rules_edited(self):
        """Mark a shipped Wing whose rules the analyst changed, so a reload
        keeps them (config.wing_config.WingConfig.from_dict)."""
        from ...config.wing_config import rules_differ_from_shipped
        self.wing.rules_edited = bool(getattr(self.wing, 'rules_edited', False)) or             rules_differ_from_shipped(self.wing.wing_id, self._own_rules())
        return self.wing.rules_edited

    def _build_wing_config(self, config_name, feather_refs, scoring_config):
        """The WingConfig both saves write. It carries everything the Wing
        has: the two saves built it field by field and left out the rules,
        tags, case types, version and authorship, so a saved Wing reloaded
        with no rules of its own."""
        meta = getattr(self.wing, 'metadata', None)
        # A Behaviour Wing's fields already carry its own rules.
        extra = dict(self._behaviour_config_fields())
        extra.setdefault('semantic_rules', self._own_rules())
        return WingConfig(
            config_name=config_name,
            wing_name=self.wing.wing_name,
            wing_id=self.wing.wing_id,
            description=self.wing.description,
            proves=self.wing.proves,
            author=self.wing.author,
            narrative=getattr(self.wing, 'narrative', '') or '',
            feathers=feather_refs,
            time_window_minutes=self.wing.correlation_rules.time_window_minutes,
            minimum_matches=self.wing.correlation_rules.minimum_matches,
            target_application=self.wing.correlation_rules.target_application,
            target_file_path=self.wing.correlation_rules.target_file_path,
            target_event_id=self.wing.correlation_rules.target_event_id,
            apply_to=self.wing.correlation_rules.apply_to,
            anchor_priority=self.wing.correlation_rules.anchor_priority,
            use_weighted_scoring=self.enable_weighted_scoring_cb.isChecked(),
            scoring=scoring_config,
            wing_category=self.wing.wing_category,
            host_scope=self.wing.host_scope,
            rules_edited=self._mark_rules_edited(),
            tags=list(getattr(meta, 'tags', []) or []),
            case_types=list(getattr(meta, 'case_types', []) or []),
            version=getattr(self.wing, 'version', '1.0') or '1.0',
            eye_authorship=getattr(self.wing, 'eye_authorship', None),
            **extra
        )

    def _behaviour_own_rules(self):
        """A Behaviour Wing's own rules. The global rules the editor merges in
        for Time and Identity Wings match feather rows, which a Behaviour Wing
        has none of: they are not part of it, so they are neither checked nor
        saved with it."""
        rules = getattr(self, 'wing_semantic_rules', None)
        if rules is None:
            rules = self.wing.semantic_rules or []

        def scope(rule):
            return rule.get('scope') if isinstance(rule, dict) else getattr(rule, 'scope', None)
        return [r for r in rules if isinstance(r, dict) and scope(r) != 'global']

    def on_host_scope_changed(self, _index=None):
        self.wing.host_scope = self.host_scope_combo.currentData()
        self._apply_host_scope_ui()

    def _set_host_scope_combo(self, scope):
        from ...config.wing_config import normalize_host_scope, WingScopeError
        try:
            scope = normalize_host_scope(scope)
        except WingScopeError:
            scope = None
        index = self.host_scope_combo.findData(scope)
        blocked = self.host_scope_combo.blockSignals(True)
        self.host_scope_combo.setCurrentIndex(index if index >= 0 else 0)
        self.host_scope_combo.blockSignals(blocked)
        self.wing.host_scope = scope
        self._apply_host_scope_ui()

    def _apply_host_scope_ui(self):
        if not hasattr(self, 'host_scope_note'):
            return
        self.host_scope_note.setText(
            "" if self.wing.host_scope else
            "Scope not declared. Choose same host or any host - the Wing cannot be saved "
            "until it says whether its rows may come from different machines.")
        self.host_scope_note.setVisible(bool(self.host_scope_note.text()))

    def on_category_changed(self, _index=None):
        """Keep the Wing and the editor in step with the chosen category."""
        category = normalize_wing_category(self.category_combo.currentData())
        self.wing.wing_category = category
        if category == WING_CATEGORY_BEHAVIOUR and hasattr(self, 'behaviour_group'):
            self.on_behaviour_changed()
        self._apply_category_ui()

    def _apply_category_ui(self):
        category = self.wing.wing_category
        behaviour = category == WING_CATEGORY_BEHAVIOUR
        if hasattr(self, 'feathers_group'):
            # A Behaviour Wing that still has Feathers keeps the section, so
            # they can be removed.
            self.feathers_group.setVisible(not behaviour or bool(self.feather_widgets))
            self.behaviour_group.setVisible(behaviour)
        # Time window, anchor priority, target application and "minimum
        # matches ... feathers" are the feather engines' settings.
        if hasattr(self, 'correlation_group'):
            self.correlation_group.setVisible(not behaviour)
        if hasattr(self, 'min_matches_spin'):
            self.min_matches_spin.setVisible(not behaviour)
            self.min_matches_label.setVisible(not behaviour)
        # Scoring and Semantic Mappings weigh and label Feather matches; a
        # Behaviour Wing has neither.
        if hasattr(self, 'tab_widget'):
            for i in range(self.tab_widget.count()):
                if self.tab_widget.tabText(i) in ("Scoring", "Semantic Mappings"):
                    self.tab_widget.setTabVisible(i, not behaviour)
        self._update_type_chip(category)
        advanced_present = False
        try:
            from ...config.wing_config import WingConfig
            advanced_present = WingConfig.semantic_rules_are_advanced(
                getattr(self, 'wing_semantic_rules', None) or self.wing.semantic_rules)
        except Exception:
            pass
        if hasattr(self, 'advanced_rules_checkbox'):
            time_wing = category == WING_CATEGORY_TIME
            self.advanced_rules_checkbox.setEnabled(not time_wing or advanced_present)
            self.advanced_rules_checkbox.setToolTip(
                "A Time Wing cannot carry advanced rules: the Time-Window engine cannot "
                "evaluate them. Make it an Identity Wing to use them." if time_wing else "")
            if time_wing and not advanced_present:
                self.advanced_rules_checkbox.setChecked(False)
        if not hasattr(self, 'category_note'):
            return
        from ...config.wing_config import category_problems
        if behaviour:
            # The same check the model validator makes (steps, time range,
            # subject, alert), live as the steps are edited.
            problems = category_problems(category, self._behaviour_own_rules(),
                                         self.feather_widgets,
                                         behaviour=behaviour_fields_of(self.wing))
        else:
            problems = category_problems(category, getattr(self, 'wing_semantic_rules', None)
                                         or self.wing.semantic_rules, [])
        if category is None:
            self.category_note.setText("This Wing has no category, so it does not run. "
                                       "Choose Time, Identity or Behaviour.")
        elif problems:
            self.category_note.setText(" ".join(problems))
        else:
            self.category_note.setText("")
        self.category_note.setVisible(bool(self.category_note.text()))

    _TYPE_COLOURS = {WING_CATEGORY_TIME: "#4ADE80", WING_CATEGORY_IDENTITY: "#60A5FA",
                     WING_CATEGORY_BEHAVIOUR: "#A78BFA"}

    def _update_type_chip(self, category):
        if not hasattr(self, 'type_chip'):
            return
        from ...gui.crow_eye_icons import pair_icon_size, wing_icon
        from ...config.wing_config import WING_CATEGORY_LABELS
        colour = self._TYPE_COLOURS.get(category, "#F59E0B")
        if category in WING_CATEGORY_LABELS:
            self.type_chip.setIcon(wing_icon(category))
            self.type_chip.setIconSize(pair_icon_size(16))
            self.type_chip.setText(f"{WING_CATEGORY_LABELS[category]}   Change")
        else:
            self.type_chip.setIcon(QIcon())
            self.type_chip.setText("Choose the Wing's type")
        self.type_chip.setStyleSheet(
            "QPushButton#wingTypeChip { background: transparent; border: 1px solid %s; "
            "border-radius: 13px; padding: 4px 12px; color: %s; }"
            "QPushButton#wingTypeChip:hover { background: rgba(148, 163, 184, 0.12); }"
            % (colour, colour))

    def change_wing_type(self):
        """The type cards, from the header chip."""
        from .wing_type_dialog import choose_wing_type
        from ...config.wing_config import WingConfig
        advanced = WingConfig.semantic_rules_are_advanced(
            getattr(self, 'wing_semantic_rules', None) or self.wing.semantic_rules)
        choice = choose_wing_type(self, self.wing.wing_category, advanced, changing=True)
        if choice and choice != self.wing.wing_category:
            self._set_category_combo(choice)
            if choice == WING_CATEGORY_BEHAVIOUR and hasattr(self, 'behaviour_group'):
                self.on_behaviour_changed()
            self.status_bar.showMessage(
                f"Type changed: {self.category_combo.currentText()} - save the Wing to keep it")

    def start_new_wing(self, category=None):
        """A blank Wing of the chosen type; asks the type when none is given.
        Returns False when the type cards were cancelled."""
        if category is None:
            from .wing_type_dialog import choose_wing_type
            category = choose_wing_type(self)
            if not category:
                return False
        self.wing = Wing()
        # Load global semantic mappings and rules for the new wing
        self.wing_semantic_mappings = []
        self.wing_semantic_rules = []
        self.load_global_semantic_mappings_silently()
        self.source_path = None
        self.load_wing_to_ui(ask_category=False)
        self._set_category_combo(category)
        if category == WING_CATEGORY_BEHAVIOUR and hasattr(self, 'behaviour_group'):
            self.on_behaviour_changed()
        from ...config.wing_config import WING_CATEGORY_LABELS
        self.status_bar.showMessage(f"New {WING_CATEGORY_LABELS.get(category, 'Wing')}")
        return True

    def _set_category_combo(self, category):
        index = self.category_combo.findData(normalize_wing_category(category))
        blocked = self.category_combo.blockSignals(True)
        self.category_combo.setCurrentIndex(index if index >= 0 else 0)
        self.category_combo.blockSignals(blocked)
        self.wing.wing_category = normalize_wing_category(category)
        self._apply_category_ui()

    def _ask_category_if_missing(self):
        """An uncategorised Wing cannot run: ask before it is edited."""
        if self.wing.wing_category is not None:
            return
        from ...config.wing_config import WingConfig
        advanced = WingConfig.semantic_rules_are_advanced(self.wing.semantic_rules)
        choice = ask_wing_category(self, self.wing.wing_name, advanced)
        if choice:
            self._set_category_combo(choice)
            self.status_bar.showMessage(
                f"Category set: {self.category_combo.currentText()} - save the Wing to keep it")

    def create_correlation_rules_section(self):
        """Create correlation rules section"""
        group = QGroupBox("Correlation Settings")
        layout = QVBoxLayout()
        
        # Target Application Filter (Wing-level)
        filter_label = QLabel("Target Application (applies to ALL feathers):")
        _look(filter_label, role="subtitle")
        layout.addWidget(filter_label)
        
        filter_help = QLabel(
            "Specify which application/file to correlate across all artifacts. "
            "Leave empty or use '*' to correlate all applications."
        )
        filter_help.setWordWrap(True)
        _look(filter_help, role="muted").setContentsMargins(0, 0, 0, 5)
        layout.addWidget(filter_help)
        
        # Apply to selection
        apply_layout = QHBoxLayout()
        apply_label = QLabel("Apply to:")
        apply_label.setMinimumWidth(120)
        
        from PyQt5.QtWidgets import QRadioButton, QButtonGroup
        self.apply_group = QButtonGroup()
        
        self.apply_all_radio = QRadioButton("All Applications")
        self.apply_all_radio.setChecked(True)
        self.apply_all_radio.toggled.connect(self.on_apply_to_changed)
        self.apply_group.addButton(self.apply_all_radio)
        
        self.apply_specific_radio = QRadioButton("Specific Application")
        self.apply_specific_radio.toggled.connect(self.on_apply_to_changed)
        self.apply_group.addButton(self.apply_specific_radio)
        
        apply_layout.addWidget(apply_label)
        apply_layout.addWidget(self.apply_all_radio)
        apply_layout.addWidget(self.apply_specific_radio)
        apply_layout.addStretch()
        layout.addLayout(apply_layout)
        
        # Target application input
        app_layout = QHBoxLayout()
        app_label = QLabel("Application Name:")
        app_label.setMinimumWidth(120)
        self.target_app_input = QLineEdit()
        self.target_app_input.setPlaceholderText("e.g., chrome.exe, notepad.exe, powershell.exe")
        self.target_app_input.setEnabled(False)
        self.target_app_input.textChanged.connect(self.on_target_app_changed)
        app_layout.addWidget(app_label)
        app_layout.addWidget(self.target_app_input)
        layout.addLayout(app_layout)
        
        # Optional path filter
        path_layout = QHBoxLayout()
        path_label = QLabel("Path Filter (optional):")
        path_label.setMinimumWidth(120)
        self.target_path_input = QLineEdit()
        self.target_path_input.setPlaceholderText("e.g., C:\\Windows\\System32\\*")
        self.target_path_input.textChanged.connect(self.on_target_path_changed)
        path_layout.addWidget(path_label)
        path_layout.addWidget(self.target_path_input)
        layout.addLayout(path_layout)
        
        # Event ID filter (for Logs artifacts) - initially hidden
        self.event_id_widget = QWidget()
        event_layout = QHBoxLayout(self.event_id_widget)
        event_layout.setContentsMargins(0, 0, 0, 0)
        event_label = QLabel("Event ID (for Logs):")
        event_label.setMinimumWidth(120)
        self.target_event_input = QLineEdit()
        self.target_event_input.setPlaceholderText("e.g., 4688, 4624, or 4688,4624,4625 for multiple")
        self.target_event_input.textChanged.connect(self.on_target_event_changed)
        event_help = QLabel("(comma-separated)")
        _look(event_help, role="muted")
        event_layout.addWidget(event_label)
        event_layout.addWidget(self.target_event_input)
        event_layout.addWidget(event_help)
        layout.addWidget(self.event_id_widget)
        self.event_id_widget.setVisible(False) # Hidden by default
        
        # Separator
        from PyQt5.QtWidgets import QFrame
        separator = QFrame()
        separator.setFrameShape(QFrame.HLine)
        separator.setFrameShadow(QFrame.Sunken)
        layout.addWidget(separator)
        
        # Time window
        time_layout = QHBoxLayout()
        time_label = QLabel("Time Window:")
        time_label.setMinimumWidth(120)
        self.time_window_spin = QSpinBox()
        self.time_window_spin.setMinimum(1)
        self.time_window_spin.setMaximum(1440)
        self.time_window_spin.setValue(180) # Default: 3 hours for better correlation accuracy
        self.time_window_spin.setSuffix(" minutes")
        self.time_window_spin.valueChanged.connect(self.on_time_window_changed)
        time_help = QLabel("(±tolerance for matching)")
        time_layout.addWidget(time_label)
        time_layout.addWidget(self.time_window_spin)
        time_layout.addWidget(time_help)
        time_layout.addStretch()
        layout.addLayout(time_layout)
        
        # Anchor priority
        priority_label = QLabel("Anchor Priority (drag to reorder):")
        layout.addWidget(priority_label)
        
        self.anchor_priority_widget = AnchorPriorityWidget()
        self.anchor_priority_widget.priority_changed.connect(self.on_anchor_priority_changed)
        layout.addWidget(self.anchor_priority_widget)
        
        group.setLayout(layout)
        return group
    
    def create_wing_logic_section(self):
        """Create wing logic section"""
        group = QGroupBox()
        layout = QVBoxLayout()
        from ...gui.crow_eye_icons import group_title_label
        layout.addWidget(group_title_label("wing", "Wing Logic"))
        
        # Proves
        proves_layout = QHBoxLayout()
        proves_label = QLabel("This Wing proves:")
        proves_label.setMinimumWidth(120)
        self.proves_input = QLineEdit()
        self.proves_input.setPlaceholderText("What does this wing prove?")
        self.proves_input.textChanged.connect(self.on_proves_changed)
        proves_layout.addWidget(proves_label)
        proves_layout.addWidget(self.proves_input)
        layout.addLayout(proves_layout)

        # Narrative: how a match of this Wing reads, in the author's words.
        # Filled only from the match's records; a word of intent is refused
        # (wings.core.narrative - the same list Sentinel's server checks).
        narrative_layout = QHBoxLayout()
        narrative_label = QLabel("Narrative:")
        narrative_label.setMinimumWidth(120)
        narrative_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.narrative_input = QTextEdit()
        self.narrative_input.setAcceptRichText(False)
        self.narrative_input.setFixedHeight(64)
        self.narrative_input.setPlaceholderText(
            "How a match reads, e.g. {executable_name} ran at {when}; Prefetch recorded it "
            "({Prefetch.run_count} runs). Optional.")
        self.narrative_input.setToolTip(
            "A sentence filled only from the match's records.\n"
            "{column} - the first record in the match that has it (the anchor's first)\n"
            "{feather_id.column} - that feather's record\n"
            "{when} {first_time} {last_time} {records} {feathers} - the match itself\n"
            "Say what the records show (who, which program, when, what followed), never why:\n"
            "words of intent (tried, meant, in order to, because, malicious...) are refused.")
        self.narrative_input.textChanged.connect(self.on_narrative_changed)
        narrative_layout.addWidget(narrative_label)
        narrative_layout.addWidget(self.narrative_input)
        layout.addLayout(narrative_layout)
        self.narrative_status = QLabel("")
        self.narrative_status.setObjectName("narrative_status")
        self.narrative_status.setWordWrap(True)
        layout.addWidget(self.narrative_status)
        
        # Minimum matches
        matches_layout = QHBoxLayout()
        # It counts the feathers that must CORROBORATE the one a match is
        # anchored on. "Minimum matches required: 1 feathers" read as one
        # feather in total, while the validator wanted two.
        matches_label = QLabel("Corroborating feathers:")
        matches_label.setMinimumWidth(120)
        self.min_matches_label = matches_label
        self.min_matches_spin = QSpinBox()
        self.min_matches_spin.setMinimum(1)
        self.min_matches_spin.setMaximum(10)
        self.min_matches_spin.setValue(1)
        self.min_matches_spin.setSuffix(" + the anchor")
        self.min_matches_spin.setToolTip(
            "How many other feathers must hold the same evidence as the one the match is anchored on. "
            "1 means two feathers in all; it must be less than the number of feathers in the Wing.")
        self.min_matches_spin.valueChanged.connect(self.on_min_matches_changed)
        matches_layout.addWidget(matches_label)
        matches_layout.addWidget(self.min_matches_spin)
        matches_layout.addStretch()
        layout.addLayout(matches_layout)
        
        group.setLayout(layout)
        return group
    
    def create_weighted_scoring_section(self):
        """Create weighted scoring configuration section"""
        group = QGroupBox("Weighted Scoring Configuration")
        layout = QVBoxLayout()
        
        # Enable weighted scoring checkbox
        self.enable_weighted_scoring_cb = QCheckBox("Enable Weighted Scoring")
        if _theme is not None:
            self.enable_weighted_scoring_cb.setFont(_theme.font("ui", 13, QFont.Bold))
        self.enable_weighted_scoring_cb.stateChanged.connect(self.on_weighted_scoring_toggled)
        layout.addWidget(self.enable_weighted_scoring_cb)
        
        # Help text
        help_text = QLabel(
            "Weighted scoring calculates match confidence based on the forensic strength of each Feather. "
            "Assign weights (0.0-1.0) to each Feather based on its evidential value."
        )
        help_text.setWordWrap(True)
        _look(help_text, role="muted").setContentsMargins(0, 0, 0, 10)
        layout.addWidget(help_text)
        
        # Feather weights table
        table_label = QLabel("Feather Weights:")
        _look(table_label, role="label").setContentsMargins(0, 10, 0, 0)
        layout.addWidget(table_label)
        
        self.weights_table = QTableWidget()
        self.weights_table.setColumnCount(5)
        self.weights_table.setHorizontalHeaderLabels([
            "Feather", "Weight (0.0-1.0)", "Tier", "Tier Name", "Artifact Type"
        ])
        self.weights_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.weights_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.weights_table.setMinimumHeight(200)
        self.weights_table.setEnabled(False) # Disabled until weighted scoring is enabled
        self.weights_table.itemChanged.connect(self.on_weight_changed)
        layout.addWidget(self.weights_table)
        
        # Total weight display
        total_layout = QHBoxLayout()
        total_label = QLabel("Total Weight:")
        _look(total_label, role="label")
        self.total_weight_label = QLabel("0.00")
        _look(self.total_weight_label, role="label", status="info")
        total_layout.addWidget(total_label)
        total_layout.addWidget(self.total_weight_label)
        total_layout.addStretch()
        layout.addLayout(total_layout)
        
        # Warning label
        self.weight_warning_label = QLabel("")
        _look(self.weight_warning_label, role="muted", status="bad")
        self.weight_warning_label.setVisible(False)
        layout.addWidget(self.weight_warning_label)
        
        group.setLayout(layout)
        return group
    
    def create_score_interpretation_section(self):
        """Create score interpretation thresholds section"""
        group = QGroupBox("Score Interpretation Thresholds")
        layout = QVBoxLayout()
        
        # Help text
        help_text = QLabel(
            "Define how match scores should be interpreted. Scores are calculated as the sum of weights "
            "from matched Feathers. Set minimum thresholds for each interpretation level."
        )
        help_text.setWordWrap(True)
        _look(help_text, role="muted").setContentsMargins(0, 0, 0, 10)
        layout.addWidget(help_text)
        
        # Interpretation table
        self.interpretation_table = QTableWidget()
        self.interpretation_table.setColumnCount(3)
        self.interpretation_table.setHorizontalHeaderLabels([
            "Level", "Label", "Minimum Score"
        ])
        self.interpretation_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.interpretation_table.setMinimumHeight(150)
        self.interpretation_table.setEnabled(False) # Disabled until weighted scoring is enabled
        self.interpretation_table.itemChanged.connect(self.on_interpretation_changed)
        
        # Add default interpretation levels
        self.interpretation_levels = [
            {"level": "confirmed", "label": "Confirmed Evidence", "min": 0.70},
            {"level": "probable", "label": "Probable Match", "min": 0.40},
            {"level": "weak", "label": "Weak / Partial Evidence", "min": 0.20},
            {"level": "insufficient", "label": "Insufficient Evidence", "min": 0.0}
        ]
        
        layout.addWidget(self.interpretation_table)
        
        # Buttons
        button_layout = QHBoxLayout()
        
        self.add_level_btn = QPushButton("+ Add Level")
        self.add_level_btn.clicked.connect(self.add_interpretation_level)
        self.add_level_btn.setEnabled(False)
        _look(self.add_level_btn, variant="primary")
        
        self.remove_level_btn = QPushButton("− Remove Level")
        self.remove_level_btn.clicked.connect(self.remove_interpretation_level)
        self.remove_level_btn.setEnabled(False)
        _look(self.remove_level_btn, variant="danger")
        
        from ...gui.crow_eye_icons import CrowEyeIcons
        self.reset_levels_btn = QPushButton("Reset to Defaults")
        self.reset_levels_btn.setIcon(CrowEyeIcons.refresh())
        self.reset_levels_btn.clicked.connect(self.reset_interpretation_levels)
        self.reset_levels_btn.setEnabled(False)
        _look(self.reset_levels_btn, variant="ghost")
        
        button_layout.addWidget(self.add_level_btn)
        button_layout.addWidget(self.remove_level_btn)
        button_layout.addWidget(self.reset_levels_btn)
        button_layout.addStretch()
        
        layout.addLayout(button_layout)
        
        group.setLayout(layout)
        return group
    
    def create_semantic_mappings_tab(self):
        """Create the semantic mappings configuration tab"""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        
        form_widget = QWidget()
        form_layout = QVBoxLayout(form_widget)
        form_layout.setSpacing(10)
        
        # Single unified semantic mappings section (shows both Simple and Advanced rules)
        form_layout.addWidget(self.create_semantic_mappings_section())
        
        # Note: Removed separate Advanced Semantic Rules section - all rules now in one table
        
        form_layout.addStretch()
        
        scroll.setWidget(form_widget)
        self.tab_widget.addTab(scroll, "Semantic Mappings")
    
    def create_semantic_mappings_section(self):
        """Create semantic mappings configuration section - unified table for Simple and Advanced rules"""
        group = QGroupBox("Semantic Mappings (Simple && Advanced Rules)")
        layout = QVBoxLayout()
        
        # Help text
        help_text = QLabel(
            "All semantic mappings for this Wing. Simple mappings translate single values (e.g., Event ID → meaning). "
            "Advanced rules use AND/OR logic with multiple conditions. Global mappings are loaded automatically."
        )
        help_text.setWordWrap(True)
        _look(help_text, role="muted").setContentsMargins(0, 0, 0, 10)
        layout.addWidget(help_text)

        # Opt-in: advanced rule capabilities. New wings default to Simple.
        # Enabling this unlocks rule types (absence / sequence / threshold),
        # nested groups, cross-feather and negation in the rule editor
        # (SemanticMappingDialog). These run on the Identity engine only.
        from PyQt5.QtWidgets import QCheckBox
        self.advanced_rules_checkbox = QCheckBox(
            "Enable advanced rules (absence / sequence / threshold / nested / cross-feather)"
        )
        self.advanced_rules_checkbox.setChecked(False)
        if _theme is not None:
            self.advanced_rules_checkbox.setFont(_theme.font("ui", 13, QFont.Bold))
        self.advanced_rules_checkbox.toggled.connect(self._toggle_advanced_rules)
        layout.addWidget(self.advanced_rules_checkbox)

        from ...gui.crow_eye_icons import status_label_html
        self.advanced_rules_note = QLabel()
        self.advanced_rules_note.setTextFormat(Qt.RichText)
        self.advanced_rules_note.setText(status_label_html(
            "bolt",
            "Advanced rules need an Identity Wing: the Time-Window engine cannot evaluate "
            "them, and a Time Wing that carries them is refused when saved or run.",
            size_px=12,
        ))
        self.advanced_rules_note.setWordWrap(True)
        _look(self.advanced_rules_note, role="note", status="warn").setContentsMargins(0, 2, 0, 6)
        self.advanced_rules_note.setVisible(False)
        layout.addWidget(self.advanced_rules_note)

        # Semantic mappings table - unified table showing both Simple and Advanced rules
        table_label = QLabel("All Semantic Rules (Simple + Advanced):")
        _look(table_label, role="subtitle").setContentsMargins(0, 10, 0, 0)
        layout.addWidget(table_label)
        
        self.semantic_mappings_table = QTableWidget()
        self.semantic_mappings_table.setColumnCount(8)
        self.semantic_mappings_table.setHorizontalHeaderLabels([
            "Type", "Name", "Logic", "Conditions/Value", "Semantic Value", "Severity", "Feathers", "Description"
        ])
        # Make all columns user-resizable with Interactive mode
        header = self.semantic_mappings_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive) # Allow user to resize all columns
        # Set initial widths
        header.resizeSection(0, 80) # Type
        header.resizeSection(1, 200) # Name
        header.resizeSection(2, 60) # Logic
        header.resizeSection(3, 400) # Conditions/Value - wider for readability
        header.resizeSection(4, 200) # Semantic Value
        header.resizeSection(5, 80) # Severity
        header.resizeSection(6, 150) # Feathers
        header.resizeSection(7, 300) # Description
        # Make last column stretch to fill remaining space
        header.setStretchLastSection(True)
        self.semantic_mappings_table.setMinimumHeight(450) # Increased height for all rules
        self.semantic_mappings_table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.semantic_mappings_table)
        
        # Buttons
        button_layout = QHBoxLayout()
        
        from ...gui.crow_eye_icons import CrowEyeIcons
        self.load_global_mappings_btn = QPushButton("Load Global Mappings")
        self.load_global_mappings_btn.setIcon(CrowEyeIcons.download())
        self.load_global_mappings_btn.setToolTip("Load semantic mappings from global configuration")
        self.load_global_mappings_btn.clicked.connect(self.load_global_semantic_mappings)
        _look(self.load_global_mappings_btn, variant="ghost")
        
        self.add_mapping_btn = QPushButton("Add Mapping")
        self.add_mapping_btn.clicked.connect(self.add_semantic_mapping)
        _look(self.add_mapping_btn, variant="primary")
        
        self.edit_mapping_btn = QPushButton("Edit Mapping")
        self.edit_mapping_btn.clicked.connect(self.edit_semantic_mapping)
        _look(self.edit_mapping_btn, variant="ghost")
        
        self.delete_mapping_btn = QPushButton("Delete Mapping")
        self.delete_mapping_btn.clicked.connect(self.delete_semantic_mapping)
        _look(self.delete_mapping_btn, variant="danger")
        
        button_layout.addWidget(self.load_global_mappings_btn)
        button_layout.addWidget(self.add_mapping_btn)
        button_layout.addWidget(self.edit_mapping_btn)
        button_layout.addWidget(self.delete_mapping_btn)
        button_layout.addStretch()
        
        layout.addLayout(button_layout)
        
        # Info label
        info_label = QLabel(
            "Tip: Simple mappings (green) translate single values. Advanced rules (cyan) use AND/OR logic with multiple conditions. "
            "All 36 default rules are loaded automatically. Wing-specific rules take priority over global rules."
        )
        info_label.setWordWrap(True)
        _look(info_label, role="muted", status="info").setContentsMargins(0, 10, 0, 0)
        layout.addWidget(info_label)
        
        # Initialize wing_semantic_mappings list and wing_semantic_rules, then load global mappings by default
        self.wing_semantic_mappings = []
        self.wing_semantic_rules = []
        self.load_global_semantic_mappings_silently()
        
        # Show info message if no mappings or rules were loaded
        if not self.wing_semantic_mappings and not self.wing_semantic_rules:
            info_msg = QLabel(
                "[INFO] No semantic mappings loaded. Click 'Load Global Mappings' to import global mappings, "
                "or use 'Add Mapping' to create wing-specific mappings."
            )
            info_msg.setWordWrap(True)
            _look(info_msg, role="note")
            layout.addWidget(info_msg)
        
        group.setLayout(layout)
        return group
    
    def create_advanced_semantic_rules_section(self):
        """Create advanced semantic rules configuration section with AND/OR logic and wildcards"""
        from PyQt5.QtWidgets import QListWidget, QListWidgetItem, QCheckBox

        group = QGroupBox("Advanced Semantic Rules")
        layout = QVBoxLayout()

        # Help text
        help_text = QLabel(
            "Define advanced semantic rules with multi-value conditions, AND/OR logic, and wildcard (*) support. "
            "These rules allow complex matching patterns for identity-level semantic classification."
        )
        help_text.setWordWrap(True)
        _look(help_text, role="muted").setContentsMargins(0, 0, 0, 10)
        layout.addWidget(help_text)

        # Opt-in: advanced rule capabilities. New wings default to Simple —
        # exactly the historical behaviour. Enabling this unlocks rule types
        # (absence / sequence / threshold), nested groups, cross-feather and
        # negation in the rule editor. These run on the Identity engine only.
        self.advanced_rules_checkbox = QCheckBox(
            "Enable advanced rules (absence / sequence / threshold / nested / cross-feather)"
        )
        self.advanced_rules_checkbox.setChecked(False)
        if _theme is not None:
            self.advanced_rules_checkbox.setFont(_theme.font("ui", 13, QFont.Bold))
        self.advanced_rules_checkbox.toggled.connect(self._toggle_advanced_rules)
        layout.addWidget(self.advanced_rules_checkbox)

        from ...gui.crow_eye_icons import status_label_html
        self.advanced_rules_note = QLabel()
        self.advanced_rules_note.setTextFormat(Qt.RichText)
        self.advanced_rules_note.setText(status_label_html(
            "bolt",
            "Advanced rules need an Identity Wing: the Time-Window engine cannot evaluate "
            "them, and a Time Wing that carries them is refused when saved or run.",
            size_px=12,
        ))
        self.advanced_rules_note.setWordWrap(True)
        _look(self.advanced_rules_note, role="note", status="warn").setContentsMargins(0, 2, 0, 6)
        self.advanced_rules_note.setVisible(False)
        layout.addWidget(self.advanced_rules_note)
        
        # Semantic rules list
        rules_label = QLabel("Wing Semantic Rules:")
        _look(rules_label, role="subtitle")
        layout.addWidget(rules_label)
        
        self.semantic_rules_list = QListWidget()
        self.semantic_rules_list.setMaximumHeight(150)
        self.semantic_rules_list.setToolTip("Wing-specific semantic rules with AND/OR logic and wildcard support")
        self.semantic_rules_list.itemSelectionChanged.connect(self._on_semantic_rule_selection_changed)
        self.semantic_rules_list.itemDoubleClicked.connect(self._edit_semantic_rule)
        layout.addWidget(self.semantic_rules_list)
        
        # Buttons
        button_layout = QHBoxLayout()
        
        self.add_semantic_rule_btn = QPushButton("+ Add Rule")
        self.add_semantic_rule_btn.clicked.connect(self._add_semantic_rule)
        self.add_semantic_rule_btn.setToolTip("Add a new advanced semantic rule")
        _look(self.add_semantic_rule_btn, variant="primary")
        button_layout.addWidget(self.add_semantic_rule_btn)
        
        self.edit_semantic_rule_btn = QPushButton("Edit")
        self.edit_semantic_rule_btn.clicked.connect(self._edit_semantic_rule)
        self.edit_semantic_rule_btn.setEnabled(False)
        self.edit_semantic_rule_btn.setToolTip("Edit the selected semantic rule")
        _look(self.edit_semantic_rule_btn, variant="ghost")
        button_layout.addWidget(self.edit_semantic_rule_btn)
        
        self.remove_semantic_rule_btn = QPushButton("Remove")
        self.remove_semantic_rule_btn.clicked.connect(self._remove_semantic_rule)
        self.remove_semantic_rule_btn.setEnabled(False)
        self.remove_semantic_rule_btn.setToolTip("Remove the selected semantic rule")
        _look(self.remove_semantic_rule_btn, variant="danger")
        button_layout.addWidget(self.remove_semantic_rule_btn)
        
        button_layout.addStretch()
        layout.addLayout(button_layout)
        
        # Info label
        info_label = QLabel(
            "Tip: Advanced rules support: AND/OR logic operators, wildcard (*) matching, "
            "and multi-value conditions. Wing rules take priority over global rules."
        )
        info_label.setWordWrap(True)
        _look(info_label, role="muted", status="info").setContentsMargins(0, 10, 0, 0)
        layout.addWidget(info_label)
        
        # Note: wing_semantic_rules is already initialized in create_semantic_mappings_section()
        # Do NOT reinitialize here as it would clear the loaded rules
        
        group.setLayout(layout)
        return group
    
    def _on_semantic_rule_selection_changed(self):
        """Handle semantic rule selection change"""
        has_selection = self.semantic_rules_list.currentItem() is not None
        self.edit_semantic_rule_btn.setEnabled(has_selection)
        self.remove_semantic_rule_btn.setEnabled(has_selection)

    def _toggle_advanced_rules(self, checked):
        """Show/hide the Identity-engine-only note when advanced rules are opted in."""
        if hasattr(self, 'advanced_rules_note'):
            self.advanced_rules_note.setVisible(bool(checked))

    def _advanced_rules_allowed(self) -> bool:
        """Whether the wing has opted into advanced rule authoring."""
        return bool(getattr(self, 'advanced_rules_checkbox', None)
                    and self.advanced_rules_checkbox.isChecked())
    
    def _add_semantic_rule(self):
        """Add a new advanced semantic rule to the wing"""
        try:
            from .semantic_mapping_dialog import SemanticMappingDialog
            from PyQt5.QtWidgets import QListWidgetItem
            
            # Get available feathers from the wing
            available_feathers = []
            for feather in self.wing.feathers:
                available_feathers.append(feather.feather_id)
            
            # Open the semantic mapping dialog in advanced mode
            dialog = SemanticMappingDialog(
                parent=self,
                mapping=None,
                scope='wing',
                wing_id=self.wing.wing_id,
                available_feathers=available_feathers,
                mode='advanced',
                allow_advanced=self._advanced_rules_allowed()
            )
            
            if dialog.exec_():
                rule_data = dialog.get_rule_data()
                if rule_data:
                    # Add to list
                    rule_name = rule_data.get('name', 'Unnamed Rule')
                    semantic_value = rule_data.get('semantic_value', '')
                    item = QListWidgetItem(f"{rule_name} → {semantic_value}")
                    item.setData(Qt.UserRole, rule_data)
                    item.setToolTip(self._format_rule_tooltip(rule_data))
                    self.semantic_rules_list.addItem(item)
                    
                    # Update wing semantic rules
                    self._update_wing_semantic_rules()
                    
        except ImportError as e:
            QMessageBox.warning(
                self,
                "Import Error",
                f"Could not import SemanticMappingDialog: {e}\n\nPlease ensure the semantic mapping module is available."
            )
        except Exception as e:
            QMessageBox.critical(
                self,
                "Error",
                f"Failed to add semantic rule: {e}"
            )
    
    def _edit_semantic_rule(self):
        """Edit the selected semantic rule"""
        current_item = self.semantic_rules_list.currentItem()
        if not current_item:
            return
        
        try:
            from .semantic_mapping_dialog import SemanticMappingDialog
            
            rule_data = current_item.data(Qt.UserRole)
            
            # Get available feathers from the wing
            available_feathers = []
            for feather in self.wing.feathers:
                available_feathers.append(feather.feather_id)
            
            # Open the semantic mapping dialog with existing rule
            dialog = SemanticMappingDialog(
                parent=self,
                mapping=rule_data,
                scope='wing',
                wing_id=self.wing.wing_id,
                available_feathers=available_feathers,
                mode='advanced',
                allow_advanced=self._advanced_rules_allowed()
            )
            
            if dialog.exec_():
                updated_rule = dialog.get_rule_data()
                if updated_rule:
                    # Update list item
                    rule_name = updated_rule.get('name', 'Unnamed Rule')
                    semantic_value = updated_rule.get('semantic_value', '')
                    current_item.setText(f"{rule_name} → {semantic_value}")
                    current_item.setData(Qt.UserRole, updated_rule)
                    current_item.setToolTip(self._format_rule_tooltip(updated_rule))
                    
                    # Update wing semantic rules
                    self._update_wing_semantic_rules()
                    
        except ImportError as e:
            QMessageBox.warning(
                self,
                "Import Error",
                f"Could not import SemanticMappingDialog: {e}"
            )
        except Exception as e:
            QMessageBox.critical(
                self,
                "Error",
                f"Failed to edit semantic rule: {e}"
            )
    
    def _remove_semantic_rule(self):
        """Remove the selected semantic rule"""
        current_item = self.semantic_rules_list.currentItem()
        if current_item:
            self.semantic_rules_list.takeItem(self.semantic_rules_list.row(current_item))
            self._update_wing_semantic_rules()
    
    def _format_rule_tooltip(self, rule_data: dict) -> str:
        """Format a tooltip for a semantic rule"""
        lines = [
            f"Name: {rule_data.get('name', 'Unnamed')}",
            f"Semantic Value: {rule_data.get('semantic_value', '')}",
            f"Logic: {rule_data.get('logic_operator', 'AND')}",
            f"Conditions: {len(rule_data.get('conditions', []))}"
        ]
        
        conditions = rule_data.get('conditions', [])
        if conditions:
            lines.append("")
            lines.append("Conditions:")
            for cond in conditions[:3]: # Show first 3 conditions
                feather = cond.get('feather_id', '')
                field = cond.get('field_name', '')
                op = cond.get('operator', 'equals')
                value = cond.get('value', '')
                lines.append(f" • {feather}.{field} {op} '{value}'")
            if len(conditions) > 3:
                lines.append(f" ... and {len(conditions) - 3} more")
        
        return "\n".join(lines)
    
    def _update_wing_semantic_rules(self):
        """Update the wing's semantic_rules from the list widget"""
        rules = []
        for i in range(self.semantic_rules_list.count()):
            item = self.semantic_rules_list.item(i)
            rule_data = item.data(Qt.UserRole)
            if rule_data:
                rules.append(rule_data)
        
        self.wing_semantic_rules = rules
        self.wing.semantic_rules = rules
    
    def _load_semantic_rules_to_ui(self):
        """Load semantic rules from wing to UI"""
        from PyQt5.QtWidgets import QListWidgetItem
        
        self.semantic_rules_list.clear()
        self.wing_semantic_rules = self.wing.semantic_rules if hasattr(self.wing, 'semantic_rules') else []
        
        print(f"[Wing Creator] _load_semantic_rules_to_ui: Loading {len(self.wing_semantic_rules)} semantic rules")
        
        for rule_data in self.wing_semantic_rules:
            rule_name = rule_data.get('name', 'Unnamed Rule')
            semantic_value = rule_data.get('semantic_value', '')
            logic_op = rule_data.get('logic_operator', 'AND')
            print(f"[Wing Creator] - Rule: {rule_name} ({logic_op}) → {semantic_value}")
            item = QListWidgetItem(f"{rule_name} → {semantic_value}")
            item.setData(Qt.UserRole, rule_data)
            item.setToolTip(self._format_rule_tooltip(rule_data))
            self.semantic_rules_list.addItem(item)

        # Auto opt-in to advanced authoring when the loaded wing already
        # contains advanced rules, so they remain fully editable.
        if hasattr(self, 'advanced_rules_checkbox'):
            try:
                from ...config.wing_config import WingConfig
                if WingConfig.semantic_rules_are_advanced(self.wing_semantic_rules):
                    self.advanced_rules_checkbox.setChecked(True)
            except Exception:
                pass
    
    def _load_scoring_to_ui(self):
        """Load weighted scoring configuration from wing to UI"""
        # Load weighted scoring enabled state
        use_weighted_scoring = getattr(self.wing, 'use_weighted_scoring', True)
        self.enable_weighted_scoring_cb.setChecked(use_weighted_scoring)
        
        # Load feather weights from feathers - use update_weights_table which handles this properly
        if use_weighted_scoring:
            self.weights_table.setEnabled(True)
            self.interpretation_table.setEnabled(True)
            self.add_level_btn.setEnabled(True)
            self.remove_level_btn.setEnabled(True)
            self.reset_levels_btn.setEnabled(True)
            self.update_weights_table()
        else:
            self.weights_table.setEnabled(False)
            self.interpretation_table.setEnabled(False)
            self.add_level_btn.setEnabled(False)
            self.remove_level_btn.setEnabled(False)
            self.reset_levels_btn.setEnabled(False)
        
        # Load score interpretation thresholds
        scoring = getattr(self.wing, 'scoring', {})
        if scoring and 'score_interpretation' in scoring:
            self.interpretation_levels = []
            for level_key, level_data in scoring['score_interpretation'].items():
                if not isinstance(level_data, dict):
                    # A bare threshold: Wing.from_dict's default for a file
                    # with no scoring (every Behaviour Wing) is
                    # CentralizedScoreConfig's {level: min}.
                    try:
                        level_data = {'min': float(level_data or 0.0)}
                    except (TypeError, ValueError):
                        level_data = {}
                self.interpretation_levels.append({
                    'level': level_key,
                    'label': level_data.get('label', level_key),
                    'min': level_data.get('min', 0.0)
                })
            # Sort by min score descending for proper display
            self.interpretation_levels.sort(key=lambda x: x['min'], reverse=True)
            self.update_interpretation_table()
        else:
            # Load default interpretation levels
            self.interpretation_levels = [
                {'level': 'confirmed', 'label': 'Confirmed Evidence', 'min': 0.70},
                {'level': 'probable', 'label': 'Probable Match', 'min': 0.40},
                {'level': 'weak', 'label': 'Weak / Partial Evidence', 'min': 0.20},
                {'level': 'insufficient', 'label': 'Insufficient Evidence', 'min': 0.0}
            ]
            self.update_interpretation_table()

    def create_menu_bar(self):
        """Create menu bar"""
        menubar = self.menuBar()
        
        # File menu
        file_menu = menubar.addMenu("File")
        
        # Each File action works on a Wing file, so each shows the Wing.
        from ...gui.crow_eye_icons import CrowEyeIcons
        new_action = QAction(CrowEyeIcons.wing(), "New Wing", self)
        new_action.setShortcut("Ctrl+N")
        new_action.triggered.connect(self.new_wing)
        file_menu.addAction(new_action)
        
        open_action = QAction(CrowEyeIcons.wing(), "Open Wing", self)
        open_action.setShortcut("Ctrl+O")
        open_action.triggered.connect(self.open_wing)
        file_menu.addAction(open_action)
        
        save_action = QAction(CrowEyeIcons.wing(), "Save Wing", self)
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self.save_wing)
        file_menu.addAction(save_action)
        
        save_as_action = QAction(CrowEyeIcons.wing(), "Save Wing As...", self)
        save_as_action.setShortcut("Ctrl+Shift+S")
        save_as_action.triggered.connect(self.save_wing_as)
        file_menu.addAction(save_as_action)
        
        file_menu.addSeparator()
        
        exit_action = QAction("Exit", self)
        exit_action.setShortcut("Ctrl+Q")
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)
        
        # Config menu
        if CONFIG_AVAILABLE:
            config_menu = menubar.addMenu("Config")
            
            save_config_action = QAction("Save as Configuration...", self)
            save_config_action.triggered.connect(self.save_wing_config)
            config_menu.addAction(save_config_action)
            
            load_config_action = QAction("Load Configuration...", self)
            load_config_action.triggered.connect(self.load_wing_config)
            config_menu.addAction(load_config_action)
            
            config_menu.addSeparator()
            
            list_configs_action = QAction("List Configurations", self)
            list_configs_action.triggered.connect(self.list_wing_configs)
            config_menu.addAction(list_configs_action)
        
        # Help menu
        help_menu = menubar.addMenu("Help")
        
        about_action = QAction("About", self)
        about_action.triggered.connect(self.show_about)
        help_menu.addAction(about_action)
    
    def _apply_theme(self, root=None):
        """The site look (ui/app_theme.py) - one sheet, the site fonts.

        It used to load wings/ui/wings_styles.qss (and an inline fallback
        theme when the file was missing). ``root``: a part built later (a
        feather row added with + Add Feather) is themed on its own."""
        if _theme is not None:
            _theme.apply_theme(self, root=root, extra=_WINGS_EXTRA)

    # Event handlers
    def on_wing_name_changed(self, text):
        """Handle wing name change"""
        self.wing.wing_name = text
        self.update_status()
    
    def on_description_changed(self):
        """Handle description change"""
        self.wing.description = self.description_input.toPlainText()
    
    def on_author_changed(self, text):
        """Handle author change"""
        self.wing.author = text
    
    def on_proves_changed(self, text):
        """Handle proves change"""
        self.wing.proves = text

    def on_narrative_changed(self):
        """The narrative as typed, checked as typed: a word of intent or a
        placeholder naming a feather this Wing does not use is named under
        the box (and the validator refuses the Wing until it is fixed)."""
        text = self.narrative_input.toPlainText().strip()
        self.wing.narrative = text
        if not text:
            self.narrative_status.setText("")
            return
        from correlation_engine.wings.core.narrative import problems
        ids = [getattr(f, 'feather_id', '') for f in (self.wing.feathers or [])]
        found = problems(text, [i for i in ids if i] or None)
        if found:
            self.narrative_status.setStyleSheet("color: #fbbf24;")
            self.narrative_status.setText(" ".join(found))
        else:
            self.narrative_status.setStyleSheet("color: #94a3b8;")
            self.narrative_status.setText("Filled only from each match's records.")
    
    def on_time_window_changed(self, value):
        """Handle time window change"""
        self.wing.correlation_rules.time_window_minutes = value
    
    def on_min_matches_changed(self, value):
        """Handle minimum matches change"""
        self.wing.correlation_rules.minimum_matches = value
    
    def on_anchor_priority_changed(self, priority):
        """Handle anchor priority change"""
        self.wing.correlation_rules.anchor_priority = priority
    
    def on_apply_to_changed(self):
        """Handle apply to radio button change"""
        if self.apply_specific_radio.isChecked():
            self.wing.correlation_rules.apply_to = "specific"
            self.target_app_input.setEnabled(True)
        else:
            self.wing.correlation_rules.apply_to = "all"
            self.target_app_input.setEnabled(False)
            self.target_app_input.clear()
    
    def on_target_app_changed(self, text):
        """Handle target application change"""
        self.wing.correlation_rules.target_application = text
    
    def on_target_path_changed(self, text):
        """Handle target path change"""
        self.wing.correlation_rules.target_file_path = text
    
    def on_target_event_changed(self, text):
        """Handle target event ID change"""
        self.wing.correlation_rules.target_event_id = text
    
    def update_event_id_visibility(self):
        """Show/hide Event ID field based on whether Logs feather exists"""
        has_logs = False
        
        for feather_widget in self.feather_widgets:
            feather_spec = feather_widget.get_feather_spec()
            if feather_spec.artifact_type == "Logs":
                has_logs = True
                break
        
        self.event_id_widget.setVisible(has_logs)
    
    def add_feather(self):
        """Add a new feather widget"""
        feather_widget = FeatherWidget(len(self.feather_widgets) + 1)
        feather_widget.feather_changed.connect(self.on_feather_changed)
        feather_widget.remove_requested.connect(self.remove_feather)
        
        self.feather_widgets.append(feather_widget)
        self.feathers_container.addWidget(feather_widget)
        self._apply_theme(root=feather_widget)
        
        self.update_status()
        self.update_event_id_visibility()
    
    def remove_feather(self, widget):
        """Remove a feather widget"""
        if widget in self.feather_widgets:
            self.feather_widgets.remove(widget)
            self.feathers_container.removeWidget(widget)
            widget.deleteLater()
            
            # Renumber remaining feathers
            for i, fw in enumerate(self.feather_widgets, 1):
                fw.set_feather_number(i)
            
            self.wing.feathers = [fw.get_feather_spec() for fw in self.feather_widgets]
            self.update_status()
            self.update_event_id_visibility()
            self._apply_category_ui()
    
    def on_feather_changed(self):
        """Handle feather configuration change"""
        # Update wing feathers from widgets
        self.wing.feathers = [fw.get_feather_spec() for fw in self.feather_widgets]
        self.update_status()
        self.update_event_id_visibility()
        
        # Update weights table if weighted scoring is enabled
        if self.enable_weighted_scoring_cb.isChecked():
            self.update_weights_table()
    
    def on_weighted_scoring_toggled(self, state):
        """Handle weighted scoring checkbox toggle"""
        enabled = state == Qt.Checked
        self.weights_table.setEnabled(enabled)
        self.interpretation_table.setEnabled(enabled)
        self.add_level_btn.setEnabled(enabled)
        self.remove_level_btn.setEnabled(enabled)
        self.reset_levels_btn.setEnabled(enabled)
        
        if enabled:
            self.update_weights_table()
            self.update_interpretation_table()
        else:
            # Clear tables when disabled
            self.weights_table.setRowCount(0)
            self.interpretation_table.setRowCount(0)
    
    def update_weights_table(self):
        """Update the weights table with current feathers"""
        self.weights_table.blockSignals(True) # Prevent triggering itemChanged
        
        self.weights_table.setRowCount(len(self.feather_widgets))
        
        # Default weights based on artifact type forensic strength
        default_weights = {
            'MFT': 0.25,
            'Prefetch': 0.20,
            'ShimCache': 0.15,
            'AmCache': 0.15,
            'Registry': 0.10,
            'Logs': 0.10,
            'LNK': 0.05,
            'Jumplists': 0.05,
            'RecycleBin': 0.05,
            'SRUM': 0.10
        }
        
        for i, feather_widget in enumerate(self.feather_widgets):
            feather_spec = feather_widget.get_feather_spec()
            
            # Feather name (read-only)
            name_item = QTableWidgetItem(feather_spec.feather_id or f"Feather {i+1}")
            from ...gui.crow_eye_icons import CrowEyeIcons
            name_item.setIcon(CrowEyeIcons.feather())
            name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
            self.weights_table.setItem(i, 0, name_item)
            
            # Get default weight if not set
            if not hasattr(feather_spec, 'weight') or feather_spec.weight == 0.0:
                feather_spec.weight = default_weights.get(feather_spec.artifact_type, 0.10)
            
            # Weight (editable with spin box)
            weight_spin = QDoubleSpinBox()
            weight_spin.setRange(0.0, 1.0)
            weight_spin.setSingleStep(0.05)
            weight_spin.setDecimals(2)
            weight_spin.setValue(feather_spec.weight)
            weight_spin.valueChanged.connect(lambda v, row=i: self.on_weight_spin_changed(row, v))
            self.weights_table.setCellWidget(i, 1, weight_spin)
            
            # Tier (editable)
            tier_spin = QSpinBox()
            tier_spin.setRange(0, 10)
            tier_spin.setValue(getattr(feather_spec, 'tier', 0))
            tier_spin.valueChanged.connect(lambda v, row=i: self.on_tier_changed(row, v))
            self.weights_table.setCellWidget(i, 2, tier_spin)
            
            # Tier name (editable)
            tier_name_item = QTableWidgetItem(getattr(feather_spec, 'tier_name', ''))
            self.weights_table.setItem(i, 3, tier_name_item)
            
            # Artifact type (read-only)
            artifact_item = QTableWidgetItem(feather_spec.artifact_type)
            artifact_item.setFlags(artifact_item.flags() & ~Qt.ItemIsEditable)
            self.weights_table.setItem(i, 4, artifact_item)
        
        self.weights_table.blockSignals(False)
        self.update_total_weight()
    
    def on_weight_spin_changed(self, row, value):
        """Handle weight spin box change"""
        if row < len(self.feather_widgets):
            feather_spec = self.feather_widgets[row].get_feather_spec()
            feather_spec.weight = value
            self.update_total_weight()
    
    def on_tier_changed(self, row, value):
        """Handle tier change"""
        if row < len(self.feather_widgets):
            feather_spec = self.feather_widgets[row].get_feather_spec()
            feather_spec.tier = value
    
    def on_weight_changed(self, item):
        """Handle weight table item change (for tier name)"""
        if item.column() == 3: # Tier name column
            row = item.row()
            if row < len(self.feather_widgets):
                feather_spec = self.feather_widgets[row].get_feather_spec()
                feather_spec.tier_name = item.text()
    
    def update_total_weight(self):
        """Update the total weight display"""
        total = 0.0
        for i in range(self.weights_table.rowCount()):
            weight_widget = self.weights_table.cellWidget(i, 1)
            if weight_widget:
                total += weight_widget.value()
        
        self.total_weight_label.setText(f"{total:.2f}")
        
        # Update total weight label color based on value
        if total > 1.0:
            _look(self.total_weight_label, status="warn")
        elif total >= 0.8:
            _look(self.total_weight_label, status="ok")
        else:
            _look(self.total_weight_label, status="info")
        
        # Show informative message based on total weight
        if total > 1.0:
            self.weight_warning_label.setText(
                f"[INFO] Total weight ({total:.2f}) exceeds 1.0 - Scores will be normalized. "
                "This is valid for relative scoring where feather importance is compared."
            )
            _look(self.weight_warning_label, status="warn")
            self.weight_warning_label.show()
        elif total < 0.5:
            self.weight_warning_label.setText(
                f"Tip: Total weight ({total:.2f}) is low. Consider increasing weights for more meaningful scores."
            )
            _look(self.weight_warning_label, status="info")
            self.weight_warning_label.show()
        else:
            self.weight_warning_label.hide()
    
    def update_interpretation_table(self):
        """Update the interpretation table with current levels"""
        self.interpretation_table.blockSignals(True)
        
        self.interpretation_table.setRowCount(len(self.interpretation_levels))
        
        for i, level in enumerate(self.interpretation_levels):
            # Level (read-only)
            level_item = QTableWidgetItem(level['level'])
            level_item.setFlags(level_item.flags() & ~Qt.ItemIsEditable)
            self.interpretation_table.setItem(i, 0, level_item)
            
            # Label (editable)
            label_item = QTableWidgetItem(level['label'])
            self.interpretation_table.setItem(i, 1, label_item)
            
            # Minimum score (editable with spin box)
            min_spin = QDoubleSpinBox()
            min_spin.setRange(0.0, 1.0)
            min_spin.setSingleStep(0.05)
            min_spin.setDecimals(2)
            min_spin.setValue(level['min'])
            min_spin.valueChanged.connect(lambda v, row=i: self.on_min_score_changed(row, v))
            self.interpretation_table.setCellWidget(i, 2, min_spin)
        
        self.interpretation_table.blockSignals(False)
    
    def on_interpretation_changed(self, item):
        """Handle interpretation table item change"""
        if item.column() == 1: # Label column
            row = item.row()
            if row < len(self.interpretation_levels):
                self.interpretation_levels[row]['label'] = item.text()
    
    def on_min_score_changed(self, row, value):
        """Handle minimum score change"""
        if row < len(self.interpretation_levels):
            self.interpretation_levels[row]['min'] = value
    
    def add_interpretation_level(self):
        """Add a new interpretation level"""
        level_name, ok = QInputDialog.getText(
            self, "Add Interpretation Level",
            "Enter level name (e.g., 'high', 'medium', 'low'):"
        )
        
        if ok and level_name:
            new_level = {
                "level": level_name.lower().replace(' ', '_'),
                "label": level_name,
                "min": 0.5
            }
            self.interpretation_levels.append(new_level)
            self.update_interpretation_table()
    
    def remove_interpretation_level(self):
        """Remove selected interpretation level"""
        current_row = self.interpretation_table.currentRow()
        if current_row >= 0 and current_row < len(self.interpretation_levels):
            reply = QMessageBox.question(
                self, "Remove Level",
                f"Remove interpretation level '{self.interpretation_levels[current_row]['label']}'?",
                QMessageBox.Yes | QMessageBox.No
            )
            
            if reply == QMessageBox.Yes:
                self.interpretation_levels.pop(current_row)
                self.update_interpretation_table()
    
    def reset_interpretation_levels(self):
        """Reset interpretation levels to defaults"""
        reply = QMessageBox.question(
            self, "Reset to Defaults",
            "Reset interpretation levels to default values?",
            QMessageBox.Yes | QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            self.interpretation_levels = [
                {"level": "confirmed", "label": "Confirmed Evidence", "min": 0.70},
                {"level": "probable", "label": "Probable Match", "min": 0.40},
                {"level": "weak", "label": "Weak / Partial Evidence", "min": 0.20},
                {"level": "insufficient", "label": "Insufficient Evidence", "min": 0.0}
            ]
            self.update_interpretation_table()
    
    def add_semantic_mapping(self):
        """Add a new semantic mapping (Simple or Advanced)"""
        from .semantic_mapping_dialog import SemanticMappingDialog
        
        # Pass wing_id to enable wing-specific scope selection.
        # allow_advanced surfaces the advanced rule-type editors (absence /
        # sequence / threshold / nested / cross-feather) when opted in.
        dialog = SemanticMappingDialog(
            parent=self,
            mapping=None,
            scope='wing', # Default to wing scope when opened from Wings Creator
            wing_id=self.wing.wing_id,
            allow_advanced=self._advanced_rules_allowed()
        )
        if dialog.exec_() == QDialog.Accepted:
            mapping = dialog.get_mapping()
            mode = mapping.get('mode', 'simple')
            
            if mode == 'advanced':
                # Add to advanced rules list
                print(f"[Wing Creator] Adding new advanced rule: {mapping.get('name', 'Unnamed')}")
                self.wing_semantic_rules.append(mapping)
            else:
                # Add to simple mappings list
                print(f"[Wing Creator] Adding new simple mapping: {mapping.get('source', '')}.{mapping.get('field', '')}")
                self.wing_semantic_mappings.append(mapping)
            
            # Update the unified table
            self.update_semantic_mappings_table()
            print(f"[Wing Creator] Total: {len(self.wing_semantic_mappings)} mappings + {len(self.wing_semantic_rules)} rules")
    
    def edit_semantic_mapping(self):
        """Edit selected semantic mapping (Simple or Advanced)"""
        current_row = self.semantic_mappings_table.currentRow()
        if current_row < 0:
            QMessageBox.warning(
                self, "No Selection",
                "Please select a semantic mapping to edit."
            )
            return
        
        # Determine if this is a simple mapping or advanced rule based on row position
        # Simple mappings are first, then advanced rules
        num_mappings = len(self.wing_semantic_mappings)
        num_rules = len(self.wing_semantic_rules)
        total_rows = num_mappings + num_rules
        
        if current_row >= total_rows:
            QMessageBox.warning(
                self, "Invalid Selection",
                "Please select a valid row to edit."
            )
            return
        
        from .semantic_mapping_dialog import SemanticMappingDialog
        
        if current_row < num_mappings:
            # Editing a simple mapping
            mapping = self.wing_semantic_mappings[current_row]
            mapping['mode'] = 'simple' # Ensure mode is set
            print(f"[Wing Creator] Editing simple mapping at row {current_row}")
        else:
            # Editing an advanced rule
            rule_index = current_row - num_mappings
            mapping = self.wing_semantic_rules[rule_index]
            # Convert SemanticRule object to dict via its OWN serializer so
            # every advanced field survives (rule_type, condition_groups,
            # sequence/absence/threshold specs, technique_id/tactic, and
            # per-condition negate/compare_to_*). The old hand-built dict
            # dropped them, silently downgrading advanced rules to flat match.
            if hasattr(mapping, 'to_dict'):
                mapping = mapping.to_dict()
                mapping['mode'] = 'advanced'
            elif isinstance(mapping, dict):
                mapping['mode'] = 'advanced' # Ensure mode is set
            print(f"[Wing Creator] Editing advanced rule at row {current_row} (rule index {rule_index})")
        
        # Pass wing_id to enable wing-specific scope selection.
        # allow_advanced surfaces the advanced rule-type editors when opted in
        # (editing an already-advanced rule auto-enables them regardless).
        dialog = SemanticMappingDialog(
            parent=self,
            mapping=mapping,
            scope=mapping.get('scope', 'wing'),
            wing_id=self.wing.wing_id,
            allow_advanced=self._advanced_rules_allowed()
        )
        if dialog.exec_() == QDialog.Accepted:
            updated_mapping = dialog.get_mapping()
            new_mode = updated_mapping.get('mode', 'simple')
            
            if current_row < num_mappings:
                # Was a simple mapping
                if new_mode == 'advanced':
                    # Changed to advanced - remove from mappings, add to rules
                    self.wing_semantic_mappings.pop(current_row)
                    self.wing_semantic_rules.append(updated_mapping)
                    print(f"[Wing Creator] Converted simple mapping to advanced rule")
                else:
                    # Still simple - update in place
                    self.wing_semantic_mappings[current_row] = updated_mapping
            else:
                # Was an advanced rule
                rule_index = current_row - num_mappings
                if new_mode == 'simple':
                    # Changed to simple - remove from rules, add to mappings
                    self.wing_semantic_rules.pop(rule_index)
                    self.wing_semantic_mappings.append(updated_mapping)
                    print(f"[Wing Creator] Converted advanced rule to simple mapping")
                else:
                    # Still advanced - update in place
                    self.wing_semantic_rules[rule_index] = updated_mapping
            
            self.update_semantic_mappings_table()
            print(f"[Wing Creator] Total: {len(self.wing_semantic_mappings)} mappings + {len(self.wing_semantic_rules)} rules")
    
    def delete_semantic_mapping(self):
        """Delete selected semantic mapping (Simple or Advanced)"""
        current_row = self.semantic_mappings_table.currentRow()
        if current_row < 0:
            QMessageBox.warning(
                self, "No Selection",
                "Please select a semantic mapping to delete."
            )
            return
        
        # Determine if this is a simple mapping or advanced rule based on row position
        num_mappings = len(self.wing_semantic_mappings)
        num_rules = len(self.wing_semantic_rules)
        total_rows = num_mappings + num_rules
        
        if current_row >= total_rows:
            QMessageBox.warning(
                self, "Invalid Selection",
                "Please select a valid row to delete."
            )
            return
        
        if current_row < num_mappings:
            # Deleting a simple mapping
            mapping = self.wing_semantic_mappings[current_row]
            item_name = f"{mapping.get('source', '')}.{mapping.get('field', '')} = {mapping.get('technical_value', '')}"
            item_type = "simple mapping"
        else:
            # Deleting an advanced rule
            rule_index = current_row - num_mappings
            rule = self.wing_semantic_rules[rule_index]
            if hasattr(rule, 'name'):
                item_name = rule.name
            else:
                item_name = rule.get('name', 'Unnamed Rule')
            item_type = "advanced rule"
        
        reply = QMessageBox.question(
            self, "Delete Mapping",
            f"Delete {item_type}: {item_name}?",
            QMessageBox.Yes | QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            if current_row < num_mappings:
                self.wing_semantic_mappings.pop(current_row)
                print(f"[Wing Creator] Deleted simple mapping: {item_name}")
            else:
                rule_index = current_row - num_mappings
                self.wing_semantic_rules.pop(rule_index)
                print(f"[Wing Creator] Deleted advanced rule: {item_name}")
            
            self.update_semantic_mappings_table()
            print(f"[Wing Creator] Total: {len(self.wing_semantic_mappings)} mappings + {len(self.wing_semantic_rules)} rules")
    
    def load_global_mappings(self):
        """Load global semantic mappings"""
        try:
            from ...config.semantic_mapping import SemanticMappingManager
            
            # Create semantic mapping manager
            semantic_manager = SemanticMappingManager()
            
            # Get all global mappings
            global_mappings = semantic_manager.get_all_mappings(scope="global")
            
            if not global_mappings:
                QMessageBox.information(
                    self, "No Global Mappings",
                    "No global semantic mappings found."
                )
                return
            
            # Ask user if they want to replace or merge
            reply = QMessageBox.question(
                self, "Load Global Mappings",
                f"Found {len(global_mappings)} global semantic mappings.\n\n"
                "Do you want to:\n"
                "• Yes: Replace all Wing-specific mappings\n"
                "• No: Merge with existing Wing-specific mappings",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel
            )
            
            if reply == QMessageBox.Cancel:
                return
            
            if reply == QMessageBox.Yes:
                # Replace all mappings
                self.wing_semantic_mappings = []
            
            # Add global mappings
            for mapping in global_mappings:
                mapping_dict = {
                    'source': mapping.source,
                    'field': mapping.field,
                    'technical_value': mapping.technical_value,
                    'semantic_value': mapping.semantic_value,
                    'description': mapping.description
                }
                
                # Check if mapping already exists (avoid duplicates when merging)
                exists = any(
                    m['source'] == mapping_dict['source'] and
                    m['field'] == mapping_dict['field'] and
                    m['technical_value'] == mapping_dict['technical_value']
                    for m in self.wing_semantic_mappings
                )
                
                if not exists:
                    self.wing_semantic_mappings.append(mapping_dict)
            
            self.update_semantic_mappings_table()
            
            QMessageBox.information(
                self, "Mappings Loaded",
                f"Successfully loaded {len(global_mappings)} global semantic mappings."
            )
            
        except Exception as e:
            QMessageBox.critical(
                self, "Load Error",
                f"Failed to load global mappings:\n{str(e)}"
            )
    
    def load_global_semantic_mappings(self):
        """Load global semantic mappings and advanced rules with user feedback"""
        try:
            from ...config.semantic_mapping import SemanticMappingManager
            
            # Create semantic mapping manager
            semantic_manager = SemanticMappingManager()
            
            # Get all global mappings
            global_mappings = semantic_manager.get_all_mappings(scope="global")
            
            # Get all global rules (advanced semantic rules with AND/OR logic)
            global_rules = semantic_manager.get_rules(scope="global")
            
            if not global_mappings and not global_rules:
                QMessageBox.information(
                    self,
                    "No Global Mappings",
                    "No global semantic mappings or advanced rules found.\n\n"
                    "You can create global mappings in the Semantic Mapping configuration."
                )
                return
            
            # Ask user if they want to replace or merge
            existing_mappings = len(self.wing_semantic_mappings)
            existing_rules = len(self.wing_semantic_rules) if hasattr(self, 'wing_semantic_rules') else 0
            
            if existing_mappings > 0 or existing_rules > 0:
                reply = QMessageBox.question(
                    self,
                    "Load Global Mappings",
                    f"Found {len(global_mappings)} global mappings and {len(global_rules)} advanced rules.\n"
                    f"You currently have {existing_mappings} mappings and {existing_rules} rules.\n\n"
                    "Do you want to:\n"
                    "• Yes - Replace all existing mappings and rules\n"
                    "• No - Merge (add new, keep existing)",
                    QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel
                )
                
                if reply == QMessageBox.Cancel:
                    return
                elif reply == QMessageBox.Yes:
                    # Replace all
                    self.wing_semantic_mappings = []
                    self.wing_semantic_rules = []
            
            # Initialize wing_semantic_rules if not exists
            if not hasattr(self, 'wing_semantic_rules'):
                self.wing_semantic_rules = []
            
            # Add global mappings
            added_mappings = 0
            skipped_mappings = 0
            
            for mapping in global_mappings:
                mapping_dict = {
                    'source': mapping.source,
                    'field': mapping.field,
                    'technical_value': mapping.technical_value,
                    'semantic_value': mapping.semantic_value,
                    'description': mapping.description
                }
                
                # Check if mapping already exists (for merge mode)
                exists = False
                for existing in self.wing_semantic_mappings:
                    if (existing.get('source') == mapping_dict['source'] and
                        existing.get('field') == mapping_dict['field'] and
                        existing.get('technical_value') == mapping_dict['technical_value']):
                        exists = True
                        skipped_mappings += 1
                        break
                
                if not exists:
                    self.wing_semantic_mappings.append(mapping_dict)
                    added_mappings += 1
            
            # Add global rules
            added_rules = 0
            skipped_rules = 0
            
            for rule in global_rules:
                # Check if rule already exists (for merge mode)
                exists = False
                for existing_rule in self.wing_semantic_rules:
                    if existing_rule.rule_id == rule.rule_id:
                        exists = True
                        skipped_rules += 1
                        break
                
                if not exists:
                    self.wing_semantic_rules.append(rule)
                    added_rules += 1
            
            self.update_semantic_mappings_table()
            
            # Show result
            message = f"[OK] Loaded {added_mappings} global semantic mappings.\n"
            message += f"[OK] Loaded {added_rules} advanced semantic rules (with AND/OR logic)."
            if skipped_mappings > 0 or skipped_rules > 0:
                message += f"\n⊘ Skipped {skipped_mappings} duplicate mappings and {skipped_rules} duplicate rules."
            
            QMessageBox.information(self, "Global Mappings Loaded", message)
            self.status_bar.showMessage(f"Loaded {added_mappings} mappings and {added_rules} rules")
            
        except Exception as e:
            QMessageBox.warning(
                self,
                "Load Error",
                f"Failed to load global semantic mappings:\n{str(e)}"
            )
    
    def load_global_semantic_mappings_silently(self):
        """Load global semantic mappings and advanced rules silently on initialization"""
        try:
            from ...config.semantic_mapping import SemanticMappingManager
            
            print("[Wing Creator] Loading global semantic mappings and rules silently...")
            
            # Create semantic mapping manager
            semantic_manager = SemanticMappingManager()
            
            # Get all global mappings
            global_mappings = semantic_manager.get_all_mappings(scope="global")
            
            # Get all global rules (advanced semantic rules with AND/OR logic)
            global_rules = semantic_manager.get_rules(scope="global")
            
            print(f"[Wing Creator] Found {len(global_mappings)} global semantic mappings")
            print(f"[Wing Creator] Found {len(global_rules)} global semantic rules (advanced with AND/OR logic)")
            
            if not global_mappings and not global_rules:
                print("[Wing Creator] No global semantic mappings or rules found - table will be empty")
                return
            
            # Initialize lists if not already done
            if not hasattr(self, 'wing_semantic_mappings'):
                self.wing_semantic_mappings = []
            if not hasattr(self, 'wing_semantic_rules'):
                self.wing_semantic_rules = []
            
            # Add global mappings
            added_mappings = 0
            for mapping in global_mappings:
                mapping_dict = {
                    'source': mapping.source,
                    'field': mapping.field,
                    'technical_value': mapping.technical_value,
                    'semantic_value': mapping.semantic_value,
                    'description': mapping.description,
                    'severity': mapping.severity if hasattr(mapping, 'severity') else 'info',
                    'category': mapping.category if hasattr(mapping, 'category') else ''
                }
                self.wing_semantic_mappings.append(mapping_dict)
                added_mappings += 1
            
            # Add global rules (advanced semantic rules)
            added_rules = 0
            for rule in global_rules:
                self.wing_semantic_rules.append(rule)
                added_rules += 1
            
            print(f"[Wing Creator] Added {added_mappings} global semantic mappings to wing")
            print(f"[Wing Creator] Added {added_rules} global semantic rules to wing")
            print(f"[Wing Creator] Total: {len(self.wing_semantic_mappings)} mappings + {len(self.wing_semantic_rules)} rules = {len(self.wing_semantic_mappings) + len(self.wing_semantic_rules)} items")
            
            # Update the table
            if hasattr(self, 'semantic_mappings_table'):
                self.update_semantic_mappings_table()
                print(f"[Wing Creator] Table updated - now has {self.semantic_mappings_table.rowCount()} rows")
            else:
                print("[Wing Creator] WARNING: semantic_mappings_table not yet created!")
            
        except Exception as e:
            # Log the error with full traceback
            print(f"[Wing Creator] ERROR loading global semantic mappings/rules: {e}")
            import traceback
            traceback.print_exc()
    
    # Operator → compact symbol for the Conditions column (full advanced set).
    _OP_SYMBOL = {
        "equals": "=", "not_equals": "≠", "contains": "~", "wildcard": "*",
        "regex": "≈", "greater_than": ">", "less_than": "<",
        "greater_equal": "≥", "less_equal": "≤", "in": "∈",
    }
    _RULE_TYPE_LABEL = {
        "match": "Advanced", "absence": "Absence",
        "threshold": "Threshold", "sequence": "Sequence",
    }

    @classmethod
    def _advanced_type_label(cls, rule_type: str) -> str:
        """Display label for the Type column of an advanced rule."""
        return cls._RULE_TYPE_LABEL.get(rule_type or "match", "Advanced")

    def _fmt_condition(self, c: dict, feathers: set) -> str:
        """Render one condition: NOT-prefix, operator symbol, and a
        cross-feather RHS (feather.field) when set. Collects feather ids."""
        fid = c.get('feather_id', '')
        fld = c.get('field_name', '')
        op = self._OP_SYMBOL.get(c.get('operator', 'equals'), '=')
        neg = 'NOT ' if c.get('negate') else ''
        if fid:
            feathers.add(fid)
        cf, cfld = c.get('compare_to_feather'), c.get('compare_to_field')
        if cf and cfld:
            rhs = f"{cf}.{cfld}"
            feathers.add(cf)
        else:
            rhs = str(c.get('value', ''))
        return f"{neg}{fid}.{fld}{op}{rhs}"

    def _describe_advanced_rule(self, rd: dict):
        """Return (conditions_str, tooltip, feathers_set) describing an
        advanced rule dict — renders the absence/threshold/sequence spec and
        nested condition_groups, not just flat match conditions."""
        feathers = set()
        rule_type = rd.get('rule_type', 'match')
        tip = []

        def render_conds(conds, logic):
            return f" {logic} ".join(self._fmt_condition(c, feathers) for c in (conds or []))

        if rule_type == 'absence':
            spec = rd.get('absence') or {}
            exp = render_conds(spec.get('expect_present'), 'AND')
            ab = render_conds(spec.get('require_absent'), 'AND')
            within = spec.get('within_minutes', 0)
            parts = []
            if exp:
                parts.append(f"expect: {exp}")
            parts.append(f"absent: {ab or '(any)'}")
            if within:
                parts.append(f"within {within} min")
            conditions_str = " | ".join(parts)
            tip = ["Absence rule", f"Expect present: {exp or '(none)'}",
                   f"Require absent: {ab or '(any)'}", f"Within: {within or 0} min"]

        elif rule_type == 'threshold':
            spec = rd.get('threshold') or {}
            cond = spec.get('condition') or (spec.get('conditions') or [{}])[0]
            cond_str = self._fmt_condition(cond, feathers) if cond else ''
            n = spec.get('min_count', 0)
            within = spec.get('within_minutes', 0)
            gb = spec.get('group_by')
            conditions_str = f"≥{n} × {cond_str}"
            if within:
                conditions_str += f" within {within} min"
            if gb:
                conditions_str += f" group_by {gb}"
            tip = ["Threshold rule", f"Min count: {n}", f"Condition: {cond_str}",
                   f"Within: {within or 0} min", f"Group by: {gb or '(none)'}"]

        elif rule_type == 'sequence':
            spec = rd.get('sequence') or {}
            steps = spec.get('steps') or []
            labels = []
            for s in steps:
                if isinstance(s, dict):
                    labels.append(self._fmt_condition(s, feathers) if 'field_name' in s
                                  else str(s.get('ref', s.get('name', 'step'))))
                else:
                    labels.append(str(s))
            gap = spec.get('max_gap_minutes')
            conditions_str = " → ".join(labels)
            if gap:
                conditions_str += f"  (gap ≤ {gap} min)"
            tip = ["Sequence rule", "Steps: " + (" → ".join(labels) or "(none)"),
                   f"Max gap: {gap or '(none)'} min"]

        else:  # match (+ nested groups)
            logic = rd.get('logic_operator', 'AND')
            flat = render_conds(rd.get('conditions'), logic)
            group_strs = []
            for g in rd.get('condition_groups') or []:
                gl = g.get('logic_operator', 'AND')
                inner = render_conds(g.get('conditions'), gl)
                if inner:
                    group_strs.append(f"({inner})")
            top = rd.get('logic_operator', 'AND')
            all_parts = ([flat] if flat else []) + group_strs
            conditions_str = f" {top} ".join(all_parts)
            tip = [f"Match rule ({logic})"] + [f"• {self._fmt_condition(c, feathers)}"
                                               for c in (rd.get('conditions') or [])]
            for g in rd.get('condition_groups') or []:
                tip.append(f"Group ({g.get('logic_operator', 'AND')}): "
                           + render_conds(g.get('conditions'), g.get('logic_operator', 'AND')))

        return conditions_str, "\n".join(tip), feathers

    @staticmethod
    def _attack_suffix(rd: dict) -> str:
        """Compact MITRE ATT&CK label for the Description column, e.g.
        ' [ATT&CK: T1070.004 / defense-evasion]'. Empty when no tags."""
        techs = rd.get('technique_id') or []
        tacs = rd.get('tactic') or []
        if not techs and not tacs:
            return ""
        left = ", ".join(techs[:2]) + (f" +{len(techs) - 2}" if len(techs) > 2 else "")
        right = ", ".join(tacs[:2]) if tacs else ""
        inner = " / ".join(p for p in (left, right) if p)
        return f"  [ATT&CK: {inner}]"

    def update_semantic_mappings_table(self):
        """Update the semantic mappings table to show both simple mappings and advanced rules with detailed columns"""
        self.semantic_mappings_table.blockSignals(True)
        
        # Clear table
        self.semantic_mappings_table.setRowCount(0)
        
        # Add simple mappings first
        for mapping in self.wing_semantic_mappings:
            row = self.semantic_mappings_table.rowCount()
            self.semantic_mappings_table.insertRow(row)
            
            # Type (Simple - green)
            type_item = QTableWidgetItem("Simple")
            type_item.setFlags(type_item.flags() & ~Qt.ItemIsEditable)
            type_item.setForeground(QColor(_SIMPLE))
            self.semantic_mappings_table.setItem(row, 0, type_item)
            
            # Name (Source.Field)
            name_item = QTableWidgetItem(f"{mapping.get('source', '')}.{mapping.get('field', '')}")
            name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
            self.semantic_mappings_table.setItem(row, 1, name_item)
            
            # Logic (N/A for simple)
            logic_item = QTableWidgetItem("-")
            logic_item.setFlags(logic_item.flags() & ~Qt.ItemIsEditable)
            logic_item.setForeground(QColor(_MUTED))
            self.semantic_mappings_table.setItem(row, 2, logic_item)
            
            # Conditions/Value
            value_item = QTableWidgetItem(f"= {mapping.get('technical_value', '')}")
            value_item.setFlags(value_item.flags() & ~Qt.ItemIsEditable)
            self.semantic_mappings_table.setItem(row, 3, value_item)
            
            # Semantic Value (cyan)
            semantic_item = QTableWidgetItem(mapping.get('semantic_value', ''))
            semantic_item.setFlags(semantic_item.flags() & ~Qt.ItemIsEditable)
            semantic_item.setForeground(QColor(_ADVANCED))
            self.semantic_mappings_table.setItem(row, 4, semantic_item)
            
            # Severity
            severity = mapping.get('severity', 'info')
            severity_item = QTableWidgetItem(severity)
            severity_item.setFlags(severity_item.flags() & ~Qt.ItemIsEditable)
            severity_item.setForeground(QColor(_SEVERITY.get(severity, _MUTED)))
            self.semantic_mappings_table.setItem(row, 5, severity_item)
            
            # Feathers
            feather_item = QTableWidgetItem(mapping.get('source', ''))
            feather_item.setFlags(feather_item.flags() & ~Qt.ItemIsEditable)
            self.semantic_mappings_table.setItem(row, 6, feather_item)
            
            # Description
            desc_item = QTableWidgetItem(mapping.get('description', ''))
            desc_item.setFlags(desc_item.flags() & ~Qt.ItemIsEditable)
            self.semantic_mappings_table.setItem(row, 7, desc_item)
        
        # Add advanced rules (if they exist)
        if hasattr(self, 'wing_semantic_rules') and self.wing_semantic_rules:
            for rule in self.wing_semantic_rules:
                row = self.semantic_mappings_table.rowCount()
                self.semantic_mappings_table.insertRow(row)

                # Normalize to a dict via the model's own serializer so every
                # advanced field (rule_type, specs, groups, negate/compare,
                # ATT&CK) is available regardless of object-vs-dict storage.
                if isinstance(rule, dict):
                    rd = rule
                elif hasattr(rule, 'to_dict'):
                    rd = rule.to_dict()
                else:
                    rd = {'name': getattr(rule, 'name', 'Unnamed')}

                rule_type = rd.get('rule_type', 'match')

                # Type — shows the actual rule type (Absence/Threshold/Sequence)
                type_item = QTableWidgetItem(self._advanced_type_label(rule_type))
                type_item.setFlags(type_item.flags() & ~Qt.ItemIsEditable)
                type_item.setForeground(QColor(_ADVANCED))
                font = type_item.font()
                font.setBold(True)
                type_item.setFont(font)
                self.semantic_mappings_table.setItem(row, 0, type_item)

                # Name (rule name - bold)
                name_item = QTableWidgetItem(rd.get('name', 'Unnamed'))
                name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
                name_item.setFont(font)
                self.semantic_mappings_table.setItem(row, 1, name_item)

                # Logic (AND/OR with color) — for spec rules show the type
                if rule_type == 'match':
                    logic_op = rd.get('logic_operator', 'AND')
                    logic_color = _LOGIC["AND"] if logic_op == "AND" else _LOGIC["OR"]
                else:
                    logic_op = rule_type.upper()
                    logic_color = _ADVANCED
                logic_item = QTableWidgetItem(logic_op)
                logic_item.setFlags(logic_item.flags() & ~Qt.ItemIsEditable)
                logic_item.setForeground(QColor(logic_color))
                logic_item.setFont(font)
                self.semantic_mappings_table.setItem(row, 2, logic_item)

                # Conditions/Value — renders the absence/threshold/sequence spec
                # and nested groups, incl. negate / cross-feather / all operators
                conditions_str, cond_tooltip, feathers = self._describe_advanced_rule(rd)
                conditions_item = QTableWidgetItem(conditions_str)
                conditions_item.setFlags(conditions_item.flags() & ~Qt.ItemIsEditable)
                conditions_item.setToolTip(cond_tooltip)
                self.semantic_mappings_table.setItem(row, 3, conditions_item)

                # Semantic Value (cyan bold)
                semantic_item = QTableWidgetItem(rd.get('semantic_value', ''))
                semantic_item.setFlags(semantic_item.flags() & ~Qt.ItemIsEditable)
                semantic_item.setForeground(QColor(_ADVANCED))
                semantic_item.setFont(font)
                self.semantic_mappings_table.setItem(row, 4, semantic_item)

                # Severity (color-coded)
                severity = rd.get('severity', 'info')
                severity_item = QTableWidgetItem(severity)
                severity_item.setFlags(severity_item.flags() & ~Qt.ItemIsEditable)
                severity_item.setForeground(QColor(_SEVERITY.get(severity, _MUTED)))
                severity_item.setFont(font)
                self.semantic_mappings_table.setItem(row, 5, severity_item)

                # Feathers (unique list — collected across flat + spec + groups)
                feathers_str = ", ".join(sorted(f for f in feathers if f))
                feather_item = QTableWidgetItem(feathers_str)
                feather_item.setFlags(feather_item.flags() & ~Qt.ItemIsEditable)
                self.semantic_mappings_table.setItem(row, 6, feather_item)

                # Description (+ MITRE ATT&CK tags, full list in tooltip)
                description = rd.get('description', '')
                attack = self._attack_suffix(rd)
                desc_item = QTableWidgetItem(f"{description}{attack}")
                desc_item.setFlags(desc_item.flags() & ~Qt.ItemIsEditable)
                if attack:
                    techs = rd.get('technique_id') or []
                    tacs = rd.get('tactic') or []
                    desc_item.setToolTip(
                        (f"{description}\n\n" if description else "")
                        + "MITRE ATT&CK\n"
                        + (f"Techniques: {', '.join(techs)}\n" if techs else "")
                        + (f"Tactics: {', '.join(tacs)}" if tacs else "")
                    )
                self.semantic_mappings_table.setItem(row, 7, desc_item)
        
        self.semantic_mappings_table.blockSignals(False)
        print(f"[Wing Creator] update_semantic_mappings_table completed - {self.semantic_mappings_table.rowCount()} rows in table")
    
    def update_status(self):
        """Update status bar"""
        if self.wing.wing_category == WING_CATEGORY_BEHAVIOUR:
            steps = len(self.wing.steps or [])
            self.status_bar.showMessage(
                (f"Wing: {self.wing.wing_name} | " if self.wing.wing_name else "")
                + f"Behaviour steps: {steps}")
            return
        feather_count = len(self.feather_widgets)
        if self.wing.wing_name:
            self.status_bar.showMessage(
                f"Wing: {self.wing.wing_name} | Feathers: {feather_count}"
            )
        else:
            self.status_bar.showMessage(f"Feathers: {feather_count}")
    
    def view_json(self):
        """Show JSON viewer dialog"""
        self._sync_behaviour_to_wing()
        dialog = JsonViewerDialog(self.wing, self)
        dialog.exec_()
    
    def save_wing(self):
        """Save wing to file"""
        self._sync_behaviour_to_wing()
        # Validate wing
        is_valid, errors = WingValidator.validate_wing(self.wing)
        
        if not is_valid:
            error_msg = "Cannot save wing. Please fix the following errors:\n\n"
            error_msg += "\n".join(f"• {error}" for error in errors)
            QMessageBox.warning(self, "Validation Errors", error_msg)
            return
        
        # Get save path
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Wing",
            self.source_path or (f"{self.wing.wing_name}.json" if self.wing.wing_name else "wing.json"),
            "JSON Files (*.json);;All Files (*)"
        )
        
        if file_path:
            try:
                # Update wing with semantic mappings and rules before saving
                self.wing.semantic_mappings = self.wing_semantic_mappings
                self.wing.semantic_rules = self.wing_semantic_rules if hasattr(self, 'wing_semantic_rules') else []
                self._sync_behaviour_to_wing()
                self._mark_rules_edited()

                self.wing.save_to_file(file_path)
                self.source_path = file_path

                # Auto-save wing configuration after saving wing
                self._auto_save_wing_config()
                self.wing_saved.emit(file_path)
                
                QMessageBox.information(
                    self,
                    "Success",
                    f"Wing saved successfully to:\n{file_path}"
                )
                self.status_bar.showMessage(f"Wing saved: {file_path}")
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Save Error",
                    f"Failed to save wing:\n{str(e)}"
                )
    
    def _sync_behaviour_to_wing(self):
        """A Behaviour Wing carries what the step editor shows, and only its
        own rules (not the global ones merged in for display)."""
        if self.wing.wing_category != WING_CATEGORY_BEHAVIOUR:
            return
        for key, value in self.behaviour_group.behaviour().items():
            setattr(self.wing, key, value)
        self.wing.semantic_rules = self._behaviour_own_rules()

    def _behaviour_config_fields(self):
        """The behaviour fields a saved WingConfig carries (none for a Time or
        Identity Wing, whose files save exactly as before)."""
        if self.wing.wing_category != WING_CATEGORY_BEHAVIOUR:
            return {}
        self._sync_behaviour_to_wing()
        fields = behaviour_fields_of(self.wing)
        fields['semantic_rules'] = list(self.wing.semantic_rules or [])
        return fields

    def save_wing_as(self):
        """Save wing as new file"""
        self.save_wing()
    
    def open_wing(self):
        """Open wing from file"""
        print("[Wing Creator] open_wing called")
        
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Wing",
            "",
            "JSON Files (*.json);;All Files (*)"
        )
        
        if file_path:
            print(f"[Wing Creator] Selected file: {file_path}")
            try:
                # Try to load as Wing first
                try:
                    print("[Wing Creator] Attempting to load as Wing format...")
                    self.wing = Wing.load_from_file(file_path)
                    print(f"[Wing Creator] Loaded as Wing format successfully")
                    print(f"[Wing Creator] Wing has {len(self.wing.feathers)} feathers")
                except Exception as wing_error:
                    print(f"[Wing Creator] Failed to load as Wing format: {wing_error}")
                    # If that fails, try loading as WingConfig (default wings format)
                    try:
                        print("[Wing Creator] Attempting to load as WingConfig format...")
                        from ...config.wing_config import WingConfig
                        wing_config = WingConfig.load_from_file(file_path)
                        print(f"[Wing Creator] Loaded as WingConfig successfully")
                        print(f"[Wing Creator] WingConfig has {len(wing_config.feathers)} feathers")
                        # Convert WingConfig to Wing
                        self.wing = self._convert_wing_config_to_wing(wing_config)
                        print(f"[Wing Creator] Converted to Wing with {len(self.wing.feathers)} feathers")
                    except Exception as config_error:
                        print(f"[Wing Creator] Failed to load as WingConfig format: {config_error}")
                        # If both fail, raise the original error
                        raise wing_error
                
                print("[Wing Creator] Calling load_wing_to_ui...")
                self.load_wing_to_ui()
                self.status_bar.showMessage(f"Wing loaded: {file_path}")
                print("[Wing Creator] Wing loaded successfully")
            except Exception as e:
                import traceback
                error_msg = f"Failed to load wing:\n{str(e)}\n\nTraceback:\n{traceback.format_exc()}"
                print(f"[Wing Creator] ERROR: {error_msg}")
                QMessageBox.critical(
                    self,
                    "Load Error",
                    error_msg
                )
    
    def _convert_wing_config_to_wing(self, wing_config) -> Wing:
        """
        Convert WingConfig (pipeline format) to Wing (creator format).
        This is needed for loading default wings which are stored in WingConfig format.
        """
        from ..core.wing_model import Wing, FeatherSpec, CorrelationRules
        
        print(f"[Wing Creator] Converting WingConfig to Wing")
        print(f"[Wing Creator] Wing name: {wing_config.wing_name}")
        print(f"[Wing Creator] Number of feathers in config: {len(wing_config.feathers)}")
        
        # Convert feathers from WingConfig format to Wing format
        feathers = []
        for i, feather in enumerate(wing_config.feathers):
            print(f"[Wing Creator] Converting feather {i+1}: {feather.feather_id}")
            print(f"[Wing Creator] - artifact_type: {feather.artifact_type}")
            print(f"[Wing Creator] - feather_database_path: {feather.feather_database_path}")
            
            # Create FeatherSpec directly instead of using from_dict
            # This preserves the full database path
            feather_spec = FeatherSpec(
                feather_id=feather.feather_id,
                database_filename=feather.feather_database_path, # Keep full path
                artifact_type=feather.artifact_type,
                detection_confidence='high', # Default for config-based feathers
                manually_overridden=True, # Config-based feathers are manually configured
                detection_method='metadata',
                feather_config_name=getattr(feather, 'feather_config_name', None),
                weight=getattr(feather, 'weight', 0.0),
                tier=getattr(feather, 'tier', 0),
                tier_name=getattr(feather, 'tier_name', '')
            )
            
            feathers.append(feather_spec)
            print(f"[Wing Creator] - Created FeatherSpec with database_filename: {feather_spec.database_filename}")
        
        print(f"[Wing Creator] Converted {len(feathers)} feathers")
        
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
        
        # Get semantic rules from WingConfig
        semantic_rules = getattr(wing_config, 'semantic_rules', [])
        print(f"[Wing Creator] Semantic rules from config: {len(semantic_rules)}")
        
        # Get weighted scoring configuration from WingConfig
        use_weighted_scoring = getattr(wing_config, 'use_weighted_scoring', True)
        scoring = getattr(wing_config, 'scoring', {
            'enabled': True,
            'score_interpretation': {
                'confirmed': {'min': 0.8, 'label': 'Confirmed Execution'},
                'probable': {'min': 0.5, 'label': 'Probable Match'},
                'weak': {'min': 0.2, 'label': 'Weak Evidence'},
                'minimal': {'min': 0.0, 'label': 'Minimal Evidence'}
            }
        })
        print(f"[Wing Creator] Use weighted scoring: {use_weighted_scoring}")
        
        # Create Wing object with all fields including semantic rules and scoring
        wing = Wing(
            wing_id=wing_config.wing_id,
            wing_name=wing_config.wing_name,
            version=wing_config.version,
            author=wing_config.author,
            created_date=wing_config.created_date,
            description=wing_config.description,
            proves=wing_config.proves,
            feathers=feathers,
            correlation_rules=correlation_rules,
            semantic_rules=semantic_rules,
            use_weighted_scoring=use_weighted_scoring,
            scoring=scoring,
            wing_category=getattr(wing_config, 'wing_category', None),
            host_scope=getattr(wing_config, 'host_scope', None),
            # A Behaviour Wing's steps, time range, subject and alert.
            **behaviour_fields_of(wing_config)
        )

        print(f"[Wing Creator] Created Wing with {len(wing.feathers)} feathers")
        print(f"[Wing Creator] Wing has {len(wing.semantic_rules)} semantic rules")
        print(f"[Wing Creator] Wing use_weighted_scoring: {wing.use_weighted_scoring}")
        
        return wing
    
    def load_wing_to_ui(self, ask_category=True):
        """Load wing data into UI.

        An opened Wing with no category is asked for one first (modal); a new
        blank Wing (``ask_category=False``) chooses it in the form.
        """
        print(f"[Wing Creator] load_wing_to_ui called")
        print(f"[Wing Creator] Wing name: {self.wing.wing_name}")
        print(f"[Wing Creator] Number of feathers in wing: {len(self.wing.feathers)}")
        
        # Load basic info
        self.wing_name_input.setText(self.wing.wing_name)
        self.wing_id_label.setText(self.wing.wing_id)
        self.description_input.setPlainText(self.wing.description)
        self.author_input.setText(self.wing.author)
        self.proves_input.setText(self.wing.proves)
        self.narrative_input.setPlainText(getattr(self.wing, 'narrative', '') or '')
        
        # Load correlation rules
        self.time_window_spin.setValue(self.wing.correlation_rules.time_window_minutes)
        self.min_matches_spin.setValue(self.wing.correlation_rules.minimum_matches)
        self.anchor_priority_widget.set_priority(self.wing.correlation_rules.anchor_priority)
        
        # Load filter settings
        if self.wing.correlation_rules.apply_to == "specific":
            self.apply_specific_radio.setChecked(True)
            self.target_app_input.setEnabled(True)
        else:
            self.apply_all_radio.setChecked(True)
            self.target_app_input.setEnabled(False)
        
        self.target_app_input.setText(self.wing.correlation_rules.target_application)
        self.target_path_input.setText(self.wing.correlation_rules.target_file_path)
        self.target_event_input.setText(self.wing.correlation_rules.target_event_id)
        
        # Load feathers
        # Clear existing feather widgets
        for widget in self.feather_widgets:
            self.feathers_container.removeWidget(widget)
            widget.deleteLater()
        self.feather_widgets.clear()
        
        print(f"[Wing Creator] Creating {len(self.wing.feathers)} feather widgets")
        
        # Add feather widgets
        for i, feather in enumerate(self.wing.feathers):
            print(f"[Wing Creator] Creating widget for feather {i+1}: {feather.feather_id}")
            print(f"[Wing Creator] - database_filename: {feather.database_filename}")
            print(f"[Wing Creator] - artifact_type: {feather.artifact_type}")
            
            feather_widget = FeatherWidget(len(self.feather_widgets) + 1)
            # Set case directory if available
            if self.case_directory:
                feather_widget.set_case_directory(self.case_directory)
            feather_widget.set_feather_spec(feather)
            feather_widget.feather_changed.connect(self.on_feather_changed)
            feather_widget.remove_requested.connect(self.remove_feather)
            
            self.feather_widgets.append(feather_widget)
            self.feathers_container.addWidget(feather_widget)
            self._apply_theme(root=feather_widget)
            feather_widget.show() # Explicitly show the widget
            print(f"[Wing Creator] - Widget added and shown")
        
        print(f"[Wing Creator] Created {len(self.feather_widgets)} feather widgets")
        
        # Force UI update to ensure widgets are visible
        self.feathers_container.update()
        if hasattr(self, 'scroll_area'):
            self.scroll_area.update()
        
        # Update Event ID visibility
        self.update_event_id_visibility()
        
        # Load semantic mappings - ALWAYS load global rules first, then add wing-specific
        print("[Wing Creator] Loading semantic mappings for wing...")
        
        # First, load all global semantic mappings and rules
        self.wing_semantic_mappings = []
        self.wing_semantic_rules = []
        self.load_global_semantic_mappings_silently()
        
        # Then, add any wing-specific mappings (if they exist and are different)
        wing_mappings = self.wing.semantic_mappings if hasattr(self.wing, 'semantic_mappings') else []
        wing_rules = self.wing.semantic_rules if hasattr(self.wing, 'semantic_rules') else []
        
        print(f"[Wing Creator] Wing has {len(wing_mappings)} wing-specific mappings")
        print(f"[Wing Creator] Wing has {len(wing_rules)} wing-specific rules")
        
        # Add wing-specific mappings that aren't already in global
        for mapping in wing_mappings:
            # Check if this mapping is already in global (by source.field.technical_value)
            mapping_key = f"{mapping.get('source', '')}.{mapping.get('field', '')}.{mapping.get('technical_value', '')}"
            existing_keys = [f"{m.get('source', '')}.{m.get('field', '')}.{m.get('technical_value', '')}" for m in self.wing_semantic_mappings]
            if mapping_key not in existing_keys:
                self.wing_semantic_mappings.append(mapping)
                print(f"[Wing Creator] Added wing-specific mapping: {mapping_key}")
        
        # Add wing-specific rules that aren't already in global
        for rule in wing_rules:
            # Check if this rule is already in global (by rule_id or name)
            rule_id = rule.get('rule_id', '') if isinstance(rule, dict) else getattr(rule, 'rule_id', '')
            rule_name = rule.get('name', '') if isinstance(rule, dict) else getattr(rule, 'name', '')
            existing_ids = [r.get('rule_id', '') if isinstance(r, dict) else getattr(r, 'rule_id', '') for r in self.wing_semantic_rules]
            existing_names = [r.get('name', '') if isinstance(r, dict) else getattr(r, 'name', '') for r in self.wing_semantic_rules]
            if rule_id not in existing_ids and rule_name not in existing_names:
                self.wing_semantic_rules.append(rule)
                print(f"[Wing Creator] Added wing-specific rule: {rule_name}")
        
        print(f"[Wing Creator] Total: {len(self.wing_semantic_mappings)} mappings + {len(self.wing_semantic_rules)} rules")

        # A Behaviour Wing: its steps, order and time range, subject, alert.
        self.behaviour_group.set_behaviour(behaviour_fields_of(self.wing))

        # Update the table with all rules
        self.update_semantic_mappings_table()

        # Auto opt-in to advanced authoring when the loaded wing already
        # contains advanced rules, so they stay fully editable.
        if hasattr(self, 'advanced_rules_checkbox'):
            try:
                from ...config.wing_config import WingConfig
                if WingConfig.semantic_rules_are_advanced(self.wing_semantic_rules):
                    self.advanced_rules_checkbox.setChecked(True)
            except Exception:
                pass

        # Load weighted scoring configuration
        self._load_scoring_to_ui()

        self._set_category_combo(getattr(self.wing, 'wing_category', None))
        self._set_host_scope_combo(getattr(self.wing, 'host_scope', None))
        if ask_category:
            self._ask_category_if_missing()

    def new_wing(self):
        """Create new wing"""
        reply = QMessageBox.question(
            self,
            "New Wing",
            "Create a new wing? Any unsaved changes will be lost.",
            QMessageBox.Yes | QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            self.start_new_wing()
    
    def test_wing(self):
        """Test wing configuration"""
        self._sync_behaviour_to_wing()
        is_valid, errors = WingValidator.validate_wing(self.wing)
        
        if is_valid:
            QMessageBox.information(
                self,
                "Validation Success",
                "Wing configuration is valid and ready to use!"
            )
        else:
            error_msg = "Wing has the following validation errors:\n\n"
            error_msg += "\n".join(f"• {error}" for error in errors)
            QMessageBox.warning(self, "Validation Errors", error_msg)
    
    def show_about(self):
        """Show about dialog"""
        QMessageBox.about(
            self,
            "About Wings Creator",
            "Crow-Eye Wings Creator v0.1.0\n\n"
            "Visual tool for creating forensic correlation rules (Wings).\n"
            "Part of the Correlation Engine system."
        )

    # Configuration Methods
    
    def save_wing_config(self):
        """Save current wing as a configuration"""
        if not CONFIG_AVAILABLE:
            QMessageBox.warning(self, "Not Available", "Configuration system not available")
            return
        
        # Validate wing first
        self._sync_behaviour_to_wing()
        # No "save anyway" for a missing host scope: it is never defaulted.
        from ...config.wing_config import host_scope_problems
        scope_problems = host_scope_problems(self.wing.host_scope)
        if scope_problems:
            QMessageBox.warning(self, "Host scope", " ".join(scope_problems))
            return
        is_valid, errors = WingValidator.validate_wing(self.wing)
        if not is_valid:
            reply = QMessageBox.question(
                self, "Validation Errors",
                f"Wing has validation errors:\n\n" + "\n".join(errors[:5]) + "\n\nSave anyway?",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply == QMessageBox.No:
                return
        
        # Get config name from user
        config_name, ok = QInputDialog.getText(
            self, "Save Configuration",
            "Enter configuration name:",
            QLineEdit.Normal,
            self.wing.wing_name.lower().replace(' ', '_') if self.wing.wing_name else "wing_config"
        )
        
        if not ok or not config_name:
            return
        
        try:
            # Create wing config with feather references
            feather_refs = []
            for feather_widget in self.feather_widgets:
                feather_spec = feather_widget.get_feather_spec()
                feather_refs.append(
                    WingFeatherReference(
                        feather_config_name="", # Can be linked later
                        feather_database_path=feather_spec.database_filename,
                        artifact_type=feather_spec.artifact_type,
                        feather_id=feather_spec.feather_id,
                        weight=getattr(feather_spec, 'weight', 0.0),
                        tier=getattr(feather_spec, 'tier', 0),
                        tier_name=getattr(feather_spec, 'tier_name', '')
                    )
                )
            
            # Build scoring configuration
            scoring_config = {}
            if self.enable_weighted_scoring_cb.isChecked():
                scoring_config = build_scoring_config(
                    getattr(self.wing, 'scoring', None),
                    self.interpretation_levels)
            
            config = self._build_wing_config(config_name, feather_refs, scoring_config)

            # Save configuration
            saved_path = self.config_manager.save_wing_config(config)
            
            QMessageBox.information(
                self, "Configuration Saved",
                f"Wing configuration saved successfully:\n{saved_path}\n\n"
                f"You can reuse this wing in other cases by loading this configuration."
            )
            
            self.current_config = config
            self.status_bar.showMessage(f"Configuration saved: {config_name}")
            
        except Exception as e:
            QMessageBox.critical(
                self, "Save Error",
                f"Failed to save configuration:\n{str(e)}"
            )
    
    def _auto_save_wing_config(self):
        """Automatically save wing configuration after saving wing"""
        if not CONFIG_AVAILABLE or not self.config_manager:
            return
        
        try:
            # Generate config name from wing name
            config_name = self.wing.wing_name.replace(' ', '_').lower() if self.wing.wing_name else "wing_config"
            
            # Create wing config with feather references
            feather_refs = []
            for feather_widget in self.feather_widgets:
                feather_spec = feather_widget.get_feather_spec()
                feather_refs.append(
                    WingFeatherReference(
                        feather_config_name="",
                        feather_database_path=feather_spec.database_filename,
                        artifact_type=feather_spec.artifact_type,
                        feather_id=feather_spec.feather_id,
                        weight=getattr(feather_spec, 'weight', 0.0),
                        tier=getattr(feather_spec, 'tier', 0),
                        tier_name=getattr(feather_spec, 'tier_name', '')
                    )
                )
            
            # Build scoring configuration
            scoring_config = {}
            if self.enable_weighted_scoring_cb.isChecked():
                scoring_config = build_scoring_config(
                    getattr(self.wing, 'scoring', None),
                    self.interpretation_levels)
            
            config = self._build_wing_config(config_name, feather_refs, scoring_config)

            # Save configuration silently
            saved_path = self.config_manager.save_wing_config(config)
            self.current_config = config
            self.status_bar.showMessage(f"[OK] Config auto-saved: {config_name}")
            
        except Exception as e:
            # Don't show error to user, just log it
            print(f"Auto-save wing config failed: {e}")
    
    def _wing_feather_ref_to_feather_spec(self, feather_ref, case_directory=None):
        """
        Convert WingFeatherReference to FeatherSpec.
        
        Args:
            feather_ref: WingFeatherReference from wing config
            case_directory: Optional case directory for path resolution
            
        Returns:
            FeatherSpec object ready for FeatherWidget
        """
        from ..core.wing_model import FeatherSpec
        
        # Create FeatherSpec with proper field mapping
        feather_spec = FeatherSpec(
            feather_id=feather_ref.feather_id,
            database_filename=feather_ref.feather_database_path,
            artifact_type=feather_ref.artifact_type,
            detection_confidence="high", # Default for loaded configs
            manually_overridden=False
        )
        
        # Add weighted scoring fields if present
        if hasattr(feather_ref, 'weight'):
            feather_spec.weight = feather_ref.weight
        if hasattr(feather_ref, 'tier'):
            feather_spec.tier = feather_ref.tier
        if hasattr(feather_ref, 'tier_name'):
            feather_spec.tier_name = feather_ref.tier_name
        
        # Store feather_config_name for path resolution
        if hasattr(feather_ref, 'feather_config_name'):
            feather_spec.feather_config_name = feather_ref.feather_config_name
        
        return feather_spec
    
    def load_wing_config(self):
        """Load a wing configuration"""
        if not CONFIG_AVAILABLE:
            QMessageBox.warning(self, "Not Available", "Configuration system not available")
            return
        
        try:
            # Get list of available configs
            configs = self.config_manager.list_wing_configs()
            
            if not configs:
                QMessageBox.information(
                    self, "No Configurations",
                    "No saved wing configurations found.\n\n"
                    "Create a wing and save its configuration first."
                )
                return
            
            # Let user select a config
            config_name, ok = QInputDialog.getItem(
                self, "Load Configuration",
                "Select wing configuration to load:",
                configs, 0, False
            )
            
            if not ok or not config_name:
                return
            
            # Load the configuration
            config = self.config_manager.load_wing_config(config_name)
            
            # Apply configuration to UI
            self.wing_name_input.setText(config.wing_name)
            self.wing_id_label.setText(config.wing_id)
            self.description_input.setPlainText(config.description)
            self.author_input.setText(config.author)
            self.proves_input.setText(config.proves)
            self.narrative_input.setPlainText(getattr(config, 'narrative', '') or '')
            
            # Load correlation rules
            self.time_window_spin.setValue(config.time_window_minutes)
            self.min_matches_spin.setValue(config.minimum_matches)
            self.target_app_input.setText(config.target_application)
            self.target_path_input.setText(config.target_file_path)
            self.target_event_input.setText(config.target_event_id)
            
            if config.apply_to == "specific":
                self.apply_specific_radio.setChecked(True)
            else:
                self.apply_all_radio.setChecked(True)
            
            # Load weighted scoring configuration
            self.enable_weighted_scoring_cb.setChecked(config.use_weighted_scoring)
            if config.use_weighted_scoring and config.scoring:
                # Load interpretation levels
                if 'score_interpretation' in config.scoring:
                    self.interpretation_levels = []
                    for level_key, level_data in config.scoring['score_interpretation'].items():
                        self.interpretation_levels.append({
                            'level': level_key,
                            'label': level_data.get('label', level_key),
                            'min': level_data.get('min', 0.0)
                        })
                    self.update_interpretation_table()
            
            # Load feathers with proper conversion and error handling
            # Clear existing feather widgets
            for widget in self.feather_widgets:
                self.feathers_container.removeWidget(widget)
                widget.deleteLater()
            self.feather_widgets.clear()
            
            # Track loading results
            loaded_count = 0
            failed_feathers = []
            
            # Add feather widgets from config
            for i, feather_ref in enumerate(config.feathers):
                try:
                    # Convert WingFeatherReference to FeatherSpec
                    feather_spec = self._wing_feather_ref_to_feather_spec(
                        feather_ref,
                        self.case_directory
                    )
                    
                    # Create feather widget
                    feather_widget = FeatherWidget(len(self.feather_widgets) + 1)
                    
                    # Set case directory if available
                    if self.case_directory:
                        feather_widget.set_case_directory(self.case_directory)
                    
                    # Set feather spec (this will resolve paths and populate UI)
                    feather_widget.set_feather_spec(feather_spec)
                    
                    # Connect signals
                    feather_widget.feather_changed.connect(self.on_feather_changed)
                    feather_widget.remove_requested.connect(self.remove_feather)
                    
                    # Add to container
                    self.feather_widgets.append(feather_widget)
                    self.feathers_container.addWidget(feather_widget)
                    self._apply_theme(root=feather_widget)
                    
                    loaded_count += 1
                    print(f"[Wings Creator] Loaded feather {i+1}: {feather_ref.feather_id}")
                    
                except Exception as e:
                    feather_id = getattr(feather_ref, 'feather_id', f'feather_{i+1}')
                    error_msg = str(e)
                    failed_feathers.append((feather_id, error_msg))
                    print(f"[Wings Creator] Failed to load feather {feather_id}: {error_msg}")
            
            # Update weights table if weighted scoring is enabled
            if config.use_weighted_scoring and loaded_count > 0:
                self.update_weights_table()
            
            # Show configuration details with loading results
            if failed_feathers:
                # Partial load - show warning
                failed_list = "\n".join([f" • {fid}: {err}" for fid, err in failed_feathers])
                details = (
                    f"Configuration: {config.config_name}\n"
                    f"Wing: {config.wing_name}\n"
                    f"Feathers Loaded: {loaded_count}/{len(config.feathers)}\n"
                    f"Target: {config.target_application or 'All applications'}\n"
                    f"Weighted Scoring: {'Enabled' if config.use_weighted_scoring else 'Disabled'}\n\n"
                    f"[WARN] Warning: Some feathers failed to load:\n{failed_list}\n\n"
                    f"You may need to manually select the feather database files."
                )
                QMessageBox.warning(
                    self, "Configuration Partially Loaded",
                    details
                )
            else:
                # Full success
                details = (
                    f"Configuration: {config.config_name}\n"
                    f"Wing: {config.wing_name}\n"
                    f"Feathers: {loaded_count} loaded successfully\n"
                    f"Target: {config.target_application or 'All applications'}\n"
                    f"Weighted Scoring: {'Enabled' if config.use_weighted_scoring else 'Disabled'}\n"
                    f"Created: {config.created_date}\n\n"
                    f"[OK] All feathers loaded successfully!"
                )
                QMessageBox.information(
                    self, "Configuration Loaded",
                    details
                )
            
            # A Behaviour Wing's steps, time range, subject and alert (and
            # its join_on, none when this configuration sets none).
            self.wing.join_on = None
            for key, value in behaviour_fields_of(config).items():
                setattr(self.wing, key, value)
            self.behaviour_group.set_behaviour(behaviour_fields_of(config))

            self.current_config = config
            self.status_bar.showMessage(f"Configuration loaded: {config_name}")
            self._set_category_combo(getattr(config, 'wing_category', None))
            self._set_host_scope_combo(getattr(config, 'host_scope', None))
            self._ask_category_if_missing()
            
        except Exception as e:
            QMessageBox.critical(
                self, "Load Error",
                f"Failed to load configuration:\n{str(e)}"
            )
    
    def list_wing_configs(self):
        """List all available wing configurations"""
        if not CONFIG_AVAILABLE:
            QMessageBox.warning(self, "Not Available", "Configuration system not available")
            return
        
        try:
            configs = self.config_manager.list_wing_configs()
            
            if not configs:
                QMessageBox.information(
                    self, "No Configurations",
                    "No saved wing configurations found."
                )
                return
            
            # Build list of configs with details
            config_list = []
            for config_name in configs:
                try:
                    info = self.config_manager.get_config_info("wing", config_name)
                    config_list.append(
                        f"• {config_name}\n"
                        f" Wing: {info.get('wing_name', 'Unknown')}\n"
                        f" Feathers: {info.get('feathers', 0)}\n"
                        f" Proves: {info.get('proves', 'N/A')}\n"
                    )
                except Exception as e:
                    config_list.append(f"• {config_name}\n")
            
            message = "Available Wing Configurations:\n\n" + "\n".join(config_list)
            
            QMessageBox.information(
                self, "Wing Configurations",
                message
            )
            
        except Exception as e:
            QMessageBox.critical(
                self, "Error",
                f"Failed to list configurations:\n{str(e)}"
            )
