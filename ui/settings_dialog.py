"""
Settings Dialog for Crow Eye Forensic Tool

This module provides a centralized settings interface with sections for:
- General Settings (global application preferences)
- Case Management (view and manage all cases)
- Case Settings (case-specific configuration)
"""

from PyQt5 import QtWidgets, QtCore, QtGui
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QMessageBox, QFileDialog

import os
import sys
import json
from datetime import datetime
from pathlib import Path

# Import styles
from styles import CrowEyeStyles
from ui.app_theme import (apply_theme, begin_theme, set_role, set_variant, set_card, keep_style,
                           level_pill, log_view_sheet, font as theme_font)

# Eye AI settings persistence (pure JSON helpers, no Qt)
try:
    from config.eye_ai_settings import read_eye_ai_settings, write_eye_ai_settings
except Exception:
    read_eye_ai_settings = None
    write_eye_ai_settings = None

# Auto-updater (EXE build only). The 'update' package ships only in the packaged
# distribution; guard the import so running from source never fails.
try:
    from update import update_core as _update_core, update_ui as _update_ui
    _UPDATER_AVAILABLE = True
except Exception:
    _update_core = None
    _update_ui = None
    _UPDATER_AVAILABLE = False

# Import semantic mapping manager
try:
    from correlation_engine.config.semantic_mapping import SemanticMappingManager, SemanticMapping
except ImportError:
    # Fallback if correlation engine not available
    SemanticMappingManager = None
    SemanticMapping = None

# Import advanced semantic mapping dialog
try:
    from correlation_engine.wings.ui.semantic_mapping_dialog import SemanticMappingDialog as AdvancedSemanticMappingDialog
except ImportError:
    AdvancedSemanticMappingDialog = None

# Import pipeline management tab
try:
    from correlation_engine.gui.pipeline_management_tab import PipelineManagementTab
except ImportError:
    # Fallback if correlation engine not available
    PipelineManagementTab = None



def _ce_icon(name):
    """Return a cached Crow-Eye QIcon by factory name (emoji-free iconography)."""
    from correlation_engine.gui.crow_eye_icons import CrowEyeIcons
    return getattr(CrowEyeIcons, name)()


def _mk_btn(text, icon_name=None):
    """QPushButton with an optional Crow-Eye icon (replaces emoji-in-label buttons)."""
    b = QtWidgets.QPushButton(text)
    if icon_name:
        b.setIcon(_ce_icon(icon_name))
        b.setIconSize(QtCore.QSize(16, 16))
    return b


def _tip_label(text):
    """QLabel help text prefixed with the Crow-Eye 'tip' icon. Rendered as rich text
    so multi-line help keeps its line breaks (newlines become <br>)."""
    from correlation_engine.gui.crow_eye_icons import CrowEyeIcons
    lbl = QtWidgets.QLabel()
    body = (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace(chr(10), "<br>"))
    lbl.setText(f'<img src="{CrowEyeIcons.icon_path("tip")}" width="13" height="13">&nbsp;{body}')
    lbl.setTextFormat(QtCore.Qt.RichText)
    return lbl


class _CheckLabel(QtWidgets.QLabel):
    """The text of a wrapping checkbox: clicking it toggles the box, and it
    greys out whenever the box is disabled (an event filter on the box)."""
    clicked = QtCore.pyqtSignal()

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.EnabledChange:
            self.setEnabled(obj.isEnabled())
        return False

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


def _wrap_checkbox_text(cb, text_style):
    """Let a QCheckBox's text wrap, which QCheckBox itself cannot do.

    A long checkbox label set the width of the whole Eye AI page: the
    longest one is ~620 px, so at the 900 px minimum window the right side
    of every row (and the Test / Change backend buttons) was cut off with
    no horizontal scroll bar. The text moves into a word-wrapped label next
    to an empty box; clicking the label toggles the box, the label greys out
    with it, and the box keeps every signal and its checked state.
    """
    text = cb.text()
    holder = cb.parentWidget()
    lay = holder.layout() if holder is not None else None
    if not text or lay is None:
        return None
    row = QtWidgets.QWidget(holder)
    h = QtWidgets.QHBoxLayout(row)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(10)
    if lay.replaceWidget(cb, row) is None:
        row.deleteLater()
        return None
    label = _CheckLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet(text_style)
    label.setToolTip(cb.toolTip())
    label.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
    label.setMinimumWidth(0)
    label.setCursor(Qt.PointingHandCursor)
    label.setEnabled(cb.isEnabled())
    cb.installEventFilter(label)
    label.clicked.connect(lambda: cb.isEnabled() and cb.toggle())
    cb.setText("")
    cb.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
    h.addWidget(cb, 0, Qt.AlignTop)
    h.addWidget(label, 1)
    cb._wrapped_label = label
    return label


# Settings draws its outlines 3 px wide - cards, fields, buttons, tables, tabs and
# the outlined labels - in the theme's colours made solid (ui/app_theme.thick_outlines).
from ui.app_theme import thick_outlines as _thick_outlines
_SETTINGS_OUTLINES = _thick_outlines("QDialog#CrowEyeSettings")


class SettingsDialog(QtWidgets.QDialog):
    """Centralized settings dialog for Crow Eye."""
    
    def __init__(self, case_history_manager, current_case_path=None, parent=None,
                 clone_case_callback=None, app_version=None):
        """Initialize the settings dialog.

        Args:
            case_history_manager: CaseHistoryManager instance
            current_case_path: Path to currently active case (optional)
            parent: Parent widget
            clone_case_callback: Optional callable invoked (after this dialog
                closes) when the user picks "Import Case Data from Another Case…".
        """
        super().__init__(parent)

        self.case_history_manager = case_history_manager
        self.current_case_path = current_case_path
        self.current_case = None
        self._clone_case_callback = clone_case_callback
        self._clone_requested = False
        self._app_version = app_version or ""
        self._update_check_thread = None
        
        if current_case_path:
            self.current_case = case_history_manager.get_case_by_path(current_case_path)
        
        # Initialize semantic mapping manager
        self.semantic_manager = None
        if SemanticMappingManager:
            self.semantic_manager = SemanticMappingManager()
            self._load_semantic_mappings()
        
        self.setObjectName("CrowEyeSettings")
        begin_theme(self, extra=_SETTINGS_OUTLINES)
        self.setup_ui()
        self.apply_styles()
        self.load_settings()
        
    def setup_ui(self):
        """Set up the dialog UI components."""
        # Set dialog properties
        self.setWindowTitle("Crow Eye - Settings")
        self.setMinimumSize(900, 700)
        self.setModal(True)
        # A real window rather than a bare dialog, with minimize and maximize:
        # Settings is somewhere an investigator reads and compares, and a dialog
        # that cannot be sent to the taskbar has nowhere to show its name.
        self.setWindowFlags(QtCore.Qt.Window
                            | QtCore.Qt.WindowMinimizeButtonHint
                            | QtCore.Qt.WindowMaximizeButtonHint
                            | QtCore.Qt.WindowCloseButtonHint)
        # Owned windows get no taskbar button on Windows, whatever their title
        # says - so a minimized Crow-Eye window had nowhere to show its name.
        # See CrowEyeStyles.give_window_a_taskbar_button for the measurements.
        try:
            from styles import CrowEyeStyles as _CES
            _CES.give_window_a_taskbar_button(self)
        except Exception:
            pass
        
        # Main layout
        main_layout = QtWidgets.QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        # Sidebar navigation
        sidebar = self.create_sidebar()
        main_layout.addWidget(sidebar)
        
        # Content area
        self.content_stack = QtWidgets.QStackedWidget()
        main_layout.addWidget(self.content_stack, 1)
        
        # Create content panels
        self.general_panel = self.create_general_settings_panel()
        self.case_mgmt_panel = self.create_case_management_panel()
        self.case_settings_panel = self.create_case_settings_panel()
        self.semantic_mappings_panel = self.create_semantic_mappings_panel()
        self.pipeline_mgmt_panel = self.create_pipeline_management_panel()
        self.parsing_panel = self.create_parsing_panel()
        self.eye_ai_panel = self.create_eye_ai_panel()
        # Updates section is EXE-only: build it only when the updater package ships
        # (the main/portable build has no `update/` -> no auto-update UI at all).
        self.updates_panel = self.create_updates_panel() if _UPDATER_AVAILABLE else None
        self.user_behavior_panel = self.create_user_behavior_panel()
        self.logs_panel = self.create_logs_panel()

        self.content_stack.addWidget(self.general_panel)
        self.content_stack.addWidget(self.case_mgmt_panel)
        self.content_stack.addWidget(self.case_settings_panel)
        self.content_stack.addWidget(self.semantic_mappings_panel)
        self.content_stack.addWidget(self.pipeline_mgmt_panel)
        self.content_stack.addWidget(self.parsing_panel)
        self.content_stack.addWidget(self.eye_ai_panel)
        if self.updates_panel is not None:
            self.content_stack.addWidget(self.updates_panel)
        # User Behavior sits just before Logs: index 8 with the Updates page, 7
        # without - matching its nav button below.
        self.content_stack.addWidget(self.user_behavior_panel)
        # Logs is added LAST so its stack index is a fixed function of whether the
        # Updates page exists (9 with it, 8 without) - matching the nav button below.
        self.content_stack.addWidget(self.logs_panel)
        
        # Bottom buttons
        buttons_layout = QtWidgets.QHBoxLayout()
        buttons_layout.setContentsMargins(20, 10, 20, 20)
        buttons_layout.setSpacing(15)
        
        save_button = QtWidgets.QPushButton("Save")
        save_button.setFixedHeight(36)
        save_button.setMinimumWidth(140)
        save_button.clicked.connect(self.save_settings)
        set_variant(save_button, "primary")

        cancel_button = QtWidgets.QPushButton("Cancel")
        cancel_button.setFixedHeight(36)
        cancel_button.setMinimumWidth(140)
        cancel_button.clicked.connect(self.reject)
        set_variant(cancel_button, "ghost")
        
        buttons_layout.addStretch()
        buttons_layout.addWidget(save_button)
        buttons_layout.addWidget(cancel_button)
        
        # Add buttons to main layout
        main_widget = QtWidgets.QWidget()
        main_widget_layout = QtWidgets.QVBoxLayout(main_widget)
        main_widget_layout.setContentsMargins(0, 0, 0, 0)
        main_widget_layout.setSpacing(0)
        main_widget_layout.addWidget(self.content_stack, 1)
        main_widget_layout.addLayout(buttons_layout)

        main_layout.addWidget(main_widget, 1)
    
    def create_sidebar(self):
        """Create the sidebar navigation."""
        sidebar = QtWidgets.QWidget()
        sidebar.setObjectName("siteRail")
        sidebar.setAttribute(Qt.WA_StyledBackground, True)
        sidebar.setFixedWidth(210)

        sidebar_layout = QtWidgets.QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 26, 0, 20)
        sidebar_layout.setSpacing(2)

        # Title: the loading dialog's heading, smaller.
        title_label = QtWidgets.QLabel("Settings")
        title_label.setContentsMargins(19, 0, 0, 18)
        set_role(title_label, "title")
        title_label.setFont(theme_font("ui", 22, QtGui.QFont.ExtraBold, upper=True, spacing=104))
        sidebar_layout.addWidget(title_label)
        
        # Navigation buttons
        self.nav_buttons = []
        
        general_btn = self.create_nav_button("General Settings", 0, "settings")
        sidebar_layout.addWidget(general_btn)
        self.nav_buttons.append(general_btn)
        
        case_mgmt_btn = self.create_nav_button("Case Management", 1, "folder")
        sidebar_layout.addWidget(case_mgmt_btn)
        self.nav_buttons.append(case_mgmt_btn)
        
        case_settings_btn = self.create_nav_button("Case Settings", 2, "file")
        sidebar_layout.addWidget(case_settings_btn)
        self.nav_buttons.append(case_settings_btn)
        
        semantic_btn = self.create_nav_button("Semantic Mappings", 3, "text")
        sidebar_layout.addWidget(semantic_btn)
        self.nav_buttons.append(semantic_btn)
        
        pipelines_btn = self.create_nav_button("Pipelines", 4, "link")
        sidebar_layout.addWidget(pipelines_btn)
        self.nav_buttons.append(pipelines_btn)

        parsing_btn = self.create_nav_button("Parsing", 5, "settings")
        sidebar_layout.addWidget(parsing_btn)
        self.nav_buttons.append(parsing_btn)

        eye_ai_btn = self.create_nav_button("Eye AI", 6)
        # the mark fills a third of its canvas: trimmed, it reads at 20 px
        _eye_icon = CrowEyeStyles.resource_icon("GUI Resources", "the Eye AI agent transparent.png", trim=True)
        if _eye_icon is not None:
            eye_ai_btn.setIcon(_eye_icon)
        eye_ai_btn.setIconSize(QtCore.QSize(20, 20))
        sidebar_layout.addWidget(eye_ai_btn)
        self.nav_buttons.append(eye_ai_btn)

        if _UPDATER_AVAILABLE:
            updates_btn = self.create_nav_button("Updates", 7, "download")
            sidebar_layout.addWidget(updates_btn)
            self.nav_buttons.append(updates_btn)

        # User Behavior is the page before Logs: index 8 when the Updates page
        # exists, else 7. switch_panel marks the active button by its position in
        # nav_buttons, so the buttons are appended in stack order.
        uba_index = 8 if _UPDATER_AVAILABLE else 7
        uba_btn = self.create_nav_button("User Behavior", uba_index, "identity")
        # the same drawing as the main window's User Behavior button, in its rose
        try:
            from ui.artifact_icons import tinted_svg_icon
            _uba_icon = tinted_svg_icon(CrowEyeStyles.resource_path("GUI Resources", "icons", "uba.svg") or "", "#FB7185")
            if _uba_icon is not None:
                uba_btn.setIcon(_uba_icon)
        except Exception:
            pass
        sidebar_layout.addWidget(uba_btn)
        self.nav_buttons.append(uba_btn)

        # Logs is the last stack page: index 9 when the Updates page exists, else 8.
        logs_index = uba_index + 1
        logs_btn = self.create_nav_button("Logs", logs_index, "file")
        sidebar_layout.addWidget(logs_btn)
        self.nav_buttons.append(logs_btn)

        # Disable case settings and pipelines if no active case
        if not self.current_case:
            case_settings_btn.setEnabled(False)
            case_settings_btn.setToolTip("No active case")
            pipelines_btn.setEnabled(False)
            pipelines_btn.setToolTip("No active case")
        
        sidebar_layout.addStretch()
        
        # Set first button as active
        general_btn.setProperty("active", True)
        general_btn.style().unpolish(general_btn)
        general_btn.style().polish(general_btn)
        
        return sidebar
    
    def create_nav_button(self, text, index, icon_name=None):
        """Create a navigation button."""
        button = QtWidgets.QPushButton(text)
        if icon_name:
            button.setIcon(_ce_icon(icon_name))
            button.setIconSize(QtCore.QSize(16, 16))
        button.setFixedHeight(42)
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(lambda: self.switch_panel(index))
        set_variant(button, "nav")
        return button
    
    def switch_panel(self, index):
        """Switch to a different settings panel."""
        self.content_stack.setCurrentIndex(index)
        
        # Update button states
        for i, btn in enumerate(self.nav_buttons):
            btn.setProperty("active", i == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
    
    def create_updates_panel(self):
        """Create the Updates settings panel (auto-check toggle + manual check).

        Surfaces the existing EXE auto-updater (``update`` package) in Settings. The
        controls reuse ``update_core``/``update_ui`` directly, so this stays consistent
        with the Help -> "Check for Updates" flow and the startup auto-check. When the
        updater package isn't present (running from source), the panel shows an
        informational note instead.
        """
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("QWidget { background-color: #0F172A; }")

        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)

        title = QtWidgets.QLabel("UPDATES")
        title.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 20px;
                font-weight: 700;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        layout.addWidget(title)

        version_text = f"Current version: v{self._app_version}" if self._app_version else "Current version: unknown"
        version_label = QtWidgets.QLabel(version_text)
        version_label.setStyleSheet("QLabel { color: #E2E8F0; font-size: 14px; }")
        layout.addWidget(version_label)

        if not _UPDATER_AVAILABLE:
            note = QtWidgets.QLabel(
                "Automatic updates are available in the installed (packaged) Crow-Eye "
                "application. This development build does not include the updater."
            )
            note.setWordWrap(True)
            note.setStyleSheet("QLabel { color: #94A3B8; font-size: 13px; }")
            layout.addWidget(note)
            layout.addStretch()
            return panel

        # Auto-update toggle — reads/writes the same config key the startup auto-check
        # uses (auto_check_updates, default True). Set the state BEFORE connecting the
        # signal so building the panel doesn't rewrite the config.
        self.auto_update_checkbox = QtWidgets.QCheckBox("Automatically check for updates on startup")
        self.auto_update_checkbox.setStyleSheet("""
            QCheckBox { color: #E2E8F0; font-size: 14px; spacing: 10px; }
            QCheckBox::indicator { width: 18px; height: 18px; }
            QCheckBox::indicator:unchecked { border: 1px solid #475569; background: #1E293B; border-radius: 3px; }
            QCheckBox::indicator:checked { border: 1px solid #00FFFF; background: #00FFFF; border-radius: 3px; }
        """)
        try:
            self.auto_update_checkbox.setChecked(bool(_update_core.get_auto_check()))
        except Exception as e:
            print(f"[Settings] Could not read auto-update state: {e}")
            self.auto_update_checkbox.setChecked(True)
        self.auto_update_checkbox.toggled.connect(self._on_auto_update_toggled)
        layout.addWidget(self.auto_update_checkbox)

        hint = QtWidgets.QLabel("Crow-Eye checks updates.crow-eye.com shortly after launch and offers any newer release.")
        hint.setWordWrap(True)
        hint.setStyleSheet("QLabel { color: #94A3B8; font-size: 12px; }")
        layout.addWidget(hint)

        # Manual check row
        check_row = QtWidgets.QHBoxLayout()
        check_row.setSpacing(15)
        self._update_check_btn = QtWidgets.QPushButton("Check for New Update")
        self._update_check_btn.setFixedHeight(42)
        self._update_check_btn.setMinimumWidth(200)
        self._update_check_btn.setCursor(Qt.PointingHandCursor)
        self._update_check_btn.setStyleSheet(CrowEyeStyles.GREEN_BUTTON)
        self._update_check_btn.clicked.connect(self._on_check_for_updates)
        check_row.addWidget(self._update_check_btn)

        self._update_status_label = QtWidgets.QLabel("")
        self._update_status_label.setWordWrap(True)
        self._update_status_label.setStyleSheet("QLabel { color: #94A3B8; font-size: 13px; }")
        check_row.addWidget(self._update_status_label, 1)
        layout.addLayout(check_row)

        layout.addStretch()
        return panel

    def _on_auto_update_toggled(self, checked):
        """Persist the auto-update preference to the updater's config."""
        if not _UPDATER_AVAILABLE:
            return
        try:
            _update_core.set_auto_check(bool(checked))
        except Exception as e:
            print(f"[Settings] Could not save auto-update state: {e}")

    def _on_check_for_updates(self):
        """Run a manual update check off the GUI thread (reuses the updater threads)."""
        if not _UPDATER_AVAILABLE:
            return
        self._update_check_btn.setEnabled(False)
        self._update_status_label.setText("Checking…")
        try:
            # Manual check bypasses the 24h throttle + skipped version and surfaces errors.
            self._update_check_thread = _update_ui.UpdateCheckThread(
                self._app_version, is_manual=True, parent=self)
            self._update_check_thread.result.connect(self._on_update_result)
            self._update_check_thread.failed.connect(self._on_update_failed)
            self._update_check_thread.start()
        except Exception as e:
            self._update_check_btn.setEnabled(True)
            self._update_status_label.setText("Check failed.")
            QMessageBox.warning(self, "Check for Updates", f"Could not start the update check:\n\n{e}")

    def _on_update_result(self, decision):
        """Handle a completed manual check: offer the update or report up-to-date."""
        self._update_check_btn.setEnabled(True)
        try:
            routes = (_update_core.ROUTE_DELTA, _update_core.ROUTE_FULL)
            if decision and decision.get("route") in routes:
                latest = decision.get("latest_version")
                self._update_status_label.setText(f"Update available: v{latest}")
                _update_ui.UpdateNotificationDialog(decision, self._app_version, parent=self).exec_()
            else:
                self._update_status_label.setText("You are on the latest version.")
        except Exception as e:
            self._update_status_label.setText("Check completed with errors.")
            print(f"[Settings] Update result handling failed: {e}")

    def _on_update_failed(self, message):
        """Handle a failed manual check."""
        self._update_check_btn.setEnabled(True)
        self._update_status_label.setText("Check failed.")
        QMessageBox.warning(self, "Check for Updates", f"Could not check for updates:\n\n{message}")

    def create_general_settings_panel(self):
        """Create the general settings panel."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("""
            QWidget {
                background-color: #0F172A;
            }
        """)
        
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)
        
        # Title
        title = QtWidgets.QLabel("GENERAL SETTINGS")
        title.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 20px;
                font-weight: 700;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        layout.addWidget(title)
        
        # Form layout
        form_widget = QtWidgets.QWidget()
        form_layout = QtWidgets.QFormLayout(form_widget)
        form_layout.setSpacing(20)
        form_layout.setLabelAlignment(Qt.AlignRight)
        form_layout.setContentsMargins(20, 20, 20, 20)
        
        # Enhanced label style
        label_style = """
            QLabel {
                color: #E2E8F0;
                font-size: 14px;
                font-weight: 600;
                font-family: 'Segoe UI', sans-serif;
                padding-right: 15px;
            }
        """
        
        # Default case directory
        dir_label = QtWidgets.QLabel("Default Case Directory:")
        dir_label.setStyleSheet(label_style)
        
        dir_layout = QtWidgets.QHBoxLayout()
        self.default_dir_input = QtWidgets.QLineEdit()
        self.default_dir_input.setStyleSheet(CrowEyeStyles.INPUT_FIELD + """
            QLineEdit {
                min-height: 35px;
                font-size: 13px;
                padding: 8px 12px;
            }
        """)
        from config.data_models import default_cases_dir
        self.default_dir_input.setPlaceholderText(default_cases_dir())
        
        browse_btn = QtWidgets.QPushButton("Browse")
        browse_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE + """
            QPushButton {
                min-height: 35px;
                padding: 8px 16px;
                font-size: 12px;
            }
        """)
        browse_btn.clicked.connect(self.browse_default_directory)
        
        dir_layout.addWidget(self.default_dir_input, 1)
        dir_layout.addWidget(browse_btn)
        
        form_layout.addRow(dir_label, dir_layout)
        
        # Recent cases display count with description
        recent_label = QtWidgets.QLabel("Recent Cases Display:")
        recent_label.setStyleSheet(label_style)
        recent_label.setToolTip("How many recent cases to show in the startup menu")
        
        recent_container = QtWidgets.QWidget()
        recent_layout = QtWidgets.QVBoxLayout(recent_container)
        recent_layout.setContentsMargins(0, 0, 0, 0)
        recent_layout.setSpacing(5)
        
        self.recent_count_spin = QtWidgets.QSpinBox()
        self.recent_count_spin.setRange(5, 20)
        self.recent_count_spin.setValue(10)
        self.recent_count_spin.setStyleSheet("""
            QSpinBox {
                background-color: #1E293B;
                color: #FFFFFF;
                border: 3px solid #475569;
                border-radius: 6px;
                padding: 8px 12px;
                min-height: 35px;
                font-size: 16px;
                font-weight: 700;
                font-family: 'Segoe UI', sans-serif;
            }
            QSpinBox:hover {
                border: 3px solid #00FFFF;
                background-color: #263449;
            }
            QSpinBox:focus {
                border: 3px solid #00FFFF;
                background-color: #263449;
            }
            QSpinBox::up-button {
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 30px;
                border-left: 2px solid #475569;
                border-top-right-radius: 6px;
                background-color: #334155;
            }
            QSpinBox::up-button:hover {
                background-color: #3B82F6;
            }
            QSpinBox::up-arrow {
                image: none;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-bottom: 6px solid #00FFFF;
                width: 0;
                height: 0;
            }
            QSpinBox::down-button {
                subcontrol-origin: border;
                subcontrol-position: bottom right;
                width: 30px;
                border-left: 2px solid #475569;
                border-bottom-right-radius: 6px;
                background-color: #334155;
            }
            QSpinBox::down-button:hover {
                background-color: #3B82F6;
            }
            QSpinBox::down-arrow {
                image: none;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-top: 6px solid #00FFFF;
                width: 0;
                height: 0;
            }
        """)
        self.recent_count_spin.setToolTip("Number of recent cases shown in startup menu (5-20)")
        
        recent_desc = _tip_label("Controls how many cases appear in the startup menu")
        recent_desc.setStyleSheet("""
            QLabel {
                color: #94A3B8;
                font-size: 11px;
                font-style: italic;
                padding-top: 3px;
            }
        """)
        
        recent_layout.addWidget(self.recent_count_spin)
        recent_layout.addWidget(recent_desc)
        
        form_layout.addRow(recent_label, recent_container)
        
        # Max history size with description
        max_label = QtWidgets.QLabel("Max History Size:")
        max_label.setStyleSheet(label_style)
        max_label.setToolTip("Maximum number of cases to keep in history")
        
        max_container = QtWidgets.QWidget()
        max_layout = QtWidgets.QVBoxLayout(max_container)
        max_layout.setContentsMargins(0, 0, 0, 0)
        max_layout.setSpacing(5)
        
        self.max_history_spin = QtWidgets.QSpinBox()
        self.max_history_spin.setRange(50, 500)
        self.max_history_spin.setValue(200)
        self.max_history_spin.setStyleSheet("""
            QSpinBox {
                background-color: #1E293B;
                color: #FFFFFF;
                border: 3px solid #475569;
                border-radius: 6px;
                padding: 8px 12px;
                min-height: 35px;
                font-size: 16px;
                font-weight: 700;
                font-family: 'Segoe UI', sans-serif;
            }
            QSpinBox:hover {
                border: 3px solid #00FFFF;
                background-color: #263449;
            }
            QSpinBox:focus {
                border: 3px solid #00FFFF;
                background-color: #263449;
            }
            QSpinBox::up-button {
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 30px;
                border-left: 2px solid #475569;
                border-top-right-radius: 6px;
                background-color: #334155;
            }
            QSpinBox::up-button:hover {
                background-color: #3B82F6;
            }
            QSpinBox::up-arrow {
                image: none;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-bottom: 6px solid #00FFFF;
                width: 0;
                height: 0;
            }
            QSpinBox::down-button {
                subcontrol-origin: border;
                subcontrol-position: bottom right;
                width: 30px;
                border-left: 2px solid #475569;
                border-bottom-right-radius: 6px;
                background-color: #334155;
            }
            QSpinBox::down-button:hover {
                background-color: #3B82F6;
            }
            QSpinBox::down-arrow {
                image: none;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-top: 6px solid #00FFFF;
                width: 0;
                height: 0;
            }
        """)
        self.max_history_spin.setToolTip("Maximum cases stored in history (50-500)")
        
        max_desc = _tip_label("Total cases remembered (oldest removed when limit reached)")
        max_desc.setStyleSheet("""
            QLabel {
                color: #94A3B8;
                font-size: 11px;
                font-style: italic;
                padding-top: 3px;
            }
        """)
        
        max_layout.addWidget(self.max_history_spin)
        max_layout.addWidget(max_desc)
        
        form_layout.addRow(max_label, max_container)
        
        # Identity Semantic Phase setting with description
        semantic_label = QtWidgets.QLabel("Identity Semantic Phase:")
        semantic_label.setStyleSheet(label_style)
        semantic_label.setToolTip("Enable identity-level semantic mapping for optimized correlation analysis")
        
        semantic_container = QtWidgets.QWidget()
        semantic_layout = QtWidgets.QVBoxLayout(semantic_container)
        semantic_layout.setContentsMargins(0, 0, 0, 0)
        semantic_layout.setSpacing(5)
        
        self.identity_semantic_phase_checkbox = QtWidgets.QCheckBox("Enable identity-level semantic mapping")
        self.identity_semantic_phase_checkbox.setChecked(True)
        self.identity_semantic_phase_checkbox.setStyleSheet("""
            QCheckBox {
                color: #E2E8F0;
                font-size: 13px;
                font-weight: 600;
                font-family: 'Segoe UI', sans-serif;
                spacing: 10px;
            }
            QCheckBox::indicator {
                width: 24px;
                height: 24px;
                border: 1px solid #475569;
                border-radius: 4px;
                background-color: #1E293B;
            }
            QCheckBox::indicator:hover {
                border: 1px solid #00FFFF;
                background-color: #263449;
            }
            QCheckBox::indicator:checked {
                background-color: #00FFFF;
                border: 1px solid #00FFFF;
                image: none;
            }
        """)
        self.identity_semantic_phase_checkbox.setToolTip(
            "When enabled, semantic mappings are applied once per identity after correlation completes,\n"
            "reducing redundant processing and improving performance. Recommended for most use cases."
        )
        
        semantic_desc = _tip_label("Applies semantic mappings at identity-level for better performance\n"
            "   (Recommended: Enabled for optimized correlation analysis)"
        )
        semantic_desc.setStyleSheet("""
            QLabel {
                color: #94A3B8;
                font-size: 11px;
                font-style: italic;
                padding-top: 3px;
            }
        """)
        
        semantic_layout.addWidget(self.identity_semantic_phase_checkbox)
        semantic_layout.addWidget(semantic_desc)
        
        form_layout.addRow(semantic_label, semantic_container)
        
        # Wings Semantic Mapping setting with description
        wings_semantic_label = QtWidgets.QLabel("Wings Semantic Mapping:")
        wings_semantic_label.setStyleSheet(label_style)
        wings_semantic_label.setToolTip("Enable semantic mapping for Wings correlation results")
        
        wings_semantic_container = QtWidgets.QWidget()
        wings_semantic_layout = QtWidgets.QVBoxLayout(wings_semantic_container)
        wings_semantic_layout.setContentsMargins(0, 0, 0, 0)
        wings_semantic_layout.setSpacing(5)
        
        self.wings_semantic_mapping_checkbox = QtWidgets.QCheckBox("Enable semantic mapping for Wings")
        self.wings_semantic_mapping_checkbox.setChecked(True)  # On by default
        self.wings_semantic_mapping_checkbox.setStyleSheet("""
            QCheckBox {
                color: #E2E8F0;
                font-size: 13px;
                font-weight: 600;
                font-family: 'Segoe UI', sans-serif;
                spacing: 10px;
            }
            QCheckBox::indicator {
                width: 24px;
                height: 24px;
                border: 1px solid #475569;
                border-radius: 4px;
                background-color: #1E293B;
            }
            QCheckBox::indicator:hover {
                border: 1px solid #00FFFF;
                background-color: #263449;
            }
            QCheckBox::indicator:checked {
                background-color: #00FFFF;
                border: 1px solid #00FFFF;
                image: none;
            }
        """)
        self.wings_semantic_mapping_checkbox.setToolTip(
            "When enabled, semantic mappings are applied to Wings correlation results\n"
            "after correlation completes. Disable to skip semantic mapping phase."
        )
        
        wings_semantic_desc = _tip_label("Applies semantic rules to Wings correlation results\n"
            "   (Recommended: Enabled for enhanced correlation analysis)"
        )
        wings_semantic_desc.setStyleSheet("""
            QLabel {
                color: #94A3B8;
                font-size: 11px;
                font-style: italic;
                padding-top: 3px;
            }
        """)
        wings_semantic_layout.addWidget(self.wings_semantic_mapping_checkbox)
        wings_semantic_layout.addWidget(wings_semantic_desc)

        form_layout.addRow(wings_semantic_label, wings_semantic_container)

        # Cascade Tree Expansion setting
        cascade_label = QtWidgets.QLabel("Cascade Tree Expansion:")
        cascade_label.setStyleSheet(label_style)
        cascade_label.setToolTip("Enable recursive expansion of tree items (Identity -> Anchor -> Evidence) on single click")

        cascade_container = QtWidgets.QWidget()
        cascade_layout = QtWidgets.QVBoxLayout(cascade_container)
        cascade_layout.setContentsMargins(0, 0, 0, 0)
        cascade_layout.setSpacing(5)

        self.cascade_expansion_checkbox = QtWidgets.QCheckBox("Enable cascade tree expansion")
        self.cascade_expansion_checkbox.setChecked(True)  # On by default
        self.cascade_expansion_checkbox.setStyleSheet("""
            QCheckBox {
                color: #E2E8F0;
                font-size: 13px;
                font-weight: 600;
                font-family: 'Segoe UI', sans-serif;
                spacing: 10px;
            }
            QCheckBox::indicator {
                width: 24px;
                height: 24px;
                border: 1px solid #475569;
                border-radius: 4px;
                background-color: #1E293B;
            }
            QCheckBox::indicator:hover {
                border: 1px solid #00FFFF;
                background-color: #263449;
            }
            QCheckBox::indicator:checked {
                background-color: #00FFFF;
                border: 1px solid #00FFFF;
                image: none;
            }
        """)

        cascade_desc = _tip_label("Automatically expands all underlying levels (Identity/Anchor/Evidence) when an item is clicked\n"
            "   (Recommended: Enabled for faster investigation)"
        )
        cascade_desc.setStyleSheet("""
            QLabel {
                color: #94A3B8;
                font-size: 11px;
                font-style: italic;
                padding-top: 3px;
            }
        """)

        cascade_layout.addWidget(self.cascade_expansion_checkbox)
        cascade_layout.addWidget(cascade_desc)

        form_layout.addRow(cascade_label, cascade_container)

        # File and program links (round CE48-ID, ruling Q3): how far a
        # Prefetch run reaches past its start when no time window is chosen.
        reach_tip = ("Prefetch records when a program started, not when it stopped. With no time window "
                     "chosen on the file and program map, a file change this many minutes after a run "
                     "started is shown as \"changed while it ran\" (a nearby link, never proof).")
        reach_label = QtWidgets.QLabel("File links - Prefetch run reach:")
        reach_label.setStyleSheet(label_style)
        reach_label.setToolTip(reach_tip)
        reach_container = QtWidgets.QWidget()
        reach_layout = QtWidgets.QVBoxLayout(reach_container)
        reach_layout.setContentsMargins(0, 0, 0, 0)
        reach_layout.setSpacing(5)
        self.file_links_reach_spin = QtWidgets.QSpinBox()
        self.file_links_reach_spin.setRange(1, 240)
        self.file_links_reach_spin.setSingleStep(1)
        self.file_links_reach_spin.setSuffix(" minutes")
        self.file_links_reach_spin.setValue(10)
        self.file_links_reach_spin.setMaximumWidth(220)
        self.file_links_reach_spin.setToolTip(reach_tip)
        reach_desc = _tip_label("How long after a Prefetch run starts a file change still counts as nearby\n"
            "   (Recommended: 10 minutes)"
        )
        reach_desc.setStyleSheet(cascade_desc.styleSheet())
        reach_layout.addWidget(self.file_links_reach_spin)
        reach_layout.addWidget(reach_desc)
        form_layout.addRow(reach_label, reach_container)

        # Add form to panel layout
        layout.addWidget(form_widget)
        layout.addStretch()

        return panel

    def create_case_management_panel(self):
        """Create the case management panel."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("""
            QWidget {
                background-color: #0F172A;
            }
        """)
        
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)
        
        # Title
        title = QtWidgets.QLabel("CASE MANAGEMENT")
        title.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 20px;
                font-weight: 700;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        layout.addWidget(title)
        
        # Search bar
        search_layout = QtWidgets.QHBoxLayout()
        self.search_input = QtWidgets.QLineEdit()
        self.search_input.setPlaceholderText("Search cases...")
        self.search_input.setStyleSheet(CrowEyeStyles.INPUT_FIELD + """
            QLineEdit {
                min-height: 40px;
                font-size: 14px;
                padding: 10px 15px;
                border: 3px solid #475569;
            }
            QLineEdit:focus {
                border: 3px solid #00FFFF;
            }
        """)
        self.search_input.textChanged.connect(self.filter_cases)
        search_layout.addWidget(self.search_input)
        layout.addLayout(search_layout)
        
        # Cases table (NO Actions or Description columns)
        self.cases_table = QtWidgets.QTableWidget()
        self.cases_table.setColumnCount(4)  # Removed Actions and Description columns
        self.cases_table.setHorizontalHeaderLabels([
            "Case Name", "Path", "Created", "Last Opened"
        ])
        self.cases_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.cases_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        CrowEyeStyles.apply_table_styles(self.cases_table)
        
        # Enhanced table styling for better visibility
        self.cases_table.setStyleSheet(CrowEyeStyles.UNIFIED_TABLE_STYLE + """
            QTableWidget {
                font-size: 13px;
            }
            QTableWidget::item {
                padding: 10px 8px;
                font-size: 13px;
                color: #F8FAFC;
            }
            QHeaderView::section {
                padding: 10px 8px;
                font-size: 12px;
            }
        """)
        
        self.cases_table.horizontalHeader().setStretchLastSection(True)
        self.cases_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Interactive)
        self.cases_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.cases_table.setMinimumHeight(400)
        
        layout.addWidget(self.cases_table)
        
        # Action buttons BELOW the table
        actions_layout = QtWidgets.QHBoxLayout()
        actions_layout.setSpacing(15)
        actions_layout.setContentsMargins(0, 15, 0, 0)
        
        # Remove Selected Case button
        self.remove_case_btn = _mk_btn("Remove Selected Case", "delete")
        self.remove_case_btn.setFixedHeight(45)
        self.remove_case_btn.setMinimumWidth(200)
        self.remove_case_btn.setStyleSheet("""
            QPushButton {
                background-color: #DC2626;
                color: #FFFFFF;
                border: 3px solid #EF4444;
                border-radius: 8px;
                padding: 12px 24px;
                font-weight: 700;
                font-size: 13px;
                font-family: 'Segoe UI', sans-serif;
            }
            QPushButton:hover {
                background-color: #EF4444;
                border: 3px solid #F87171;
            }
            QPushButton:pressed {
                background-color: #B91C1C;
            }
            QPushButton:disabled {
                background-color: #64748B;
                color: #94A3B8;
                border: 3px solid #475569;
            }
        """)
        self.remove_case_btn.setToolTip("Remove the selected case from history (files will not be deleted)")
        self.remove_case_btn.clicked.connect(self.remove_selected_case)
        self.remove_case_btn.setEnabled(False)  # Disabled until a row is selected
        
        # Enable/disable button based on selection
        self.cases_table.itemSelectionChanged.connect(self.on_case_selection_changed)
        
        actions_layout.addWidget(self.remove_case_btn)

        actions_layout.addStretch()

        layout.addLayout(actions_layout)

        # Load cases into table
        self.load_cases_table()

        return panel

    def _on_clone_case_data(self):
        """Close Settings, then invoke the controller's clone handler (which opens
        its own file pickers + loading dialog — avoids a nested modal)."""
        self._clone_requested = True
        self.accept()
    
    def create_case_settings_panel(self):
        """Create the case settings panel."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("""
            QWidget {
                background-color: #0F172A;
            }
        """)
        
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)
        
        # Title
        title = QtWidgets.QLabel("CASE SETTINGS")
        title.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 20px;
                font-weight: 700;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        layout.addWidget(title)
        
        if self.current_case:
            # Current case info
            info_label = QtWidgets.QLabel(f"Current Case: {self.current_case.name}")
            info_label.setStyleSheet("""
                QLabel {
                    color: #94A3B8;
                    font-size: 14px;
                    font-family: 'Segoe UI', sans-serif;
                    padding: 10px;
                    background-color: #1E293B;
                    border-radius: 6px;
                }
            """)
            layout.addWidget(info_label)
            
            # Case-specific settings would go here
            # For now, just a placeholder
            placeholder = QtWidgets.QLabel("Case-specific settings will be added here.")
            placeholder.setStyleSheet("""
                QLabel {
                    color: #64748B;
                    font-size: 13px;
                    font-family: 'Segoe UI', sans-serif;
                    padding: 20px;
                }
            """)
            layout.addWidget(placeholder)
        else:
            # No active case message
            no_case_label = QtWidgets.QLabel("No active case.\nCase settings are only available when a case is open.")
            no_case_label.setAlignment(Qt.AlignCenter)
            no_case_label.setStyleSheet("""
                QLabel {
                    color: #64748B;
                    font-size: 14px;
                    font-family: 'Segoe UI', sans-serif;
                    padding: 40px;
                }
            """)
            layout.addWidget(no_case_label)

        # Import Case Data from Another Case — copies another case's parsed + collected
        # artifacts INTO the current case and loads them into the GUI, WITHOUT its Eye
        # memory or correlation results. Enabled only when a case is currently open.
        self.clone_case_btn = QtWidgets.QPushButton("⧉ Import Case Data from Another Case…")
        self.clone_case_btn.setFixedHeight(45)
        self.clone_case_btn.setMinimumWidth(240)
        self.clone_case_btn.setStyleSheet("""
            QPushButton {
                background-color: #0E7490;
                color: #FFFFFF;
                border: 3px solid #22D3EE;
                border-radius: 8px;
                padding: 12px 24px;
                font-weight: 700;
                font-size: 13px;
                font-family: 'Segoe UI', sans-serif;
            }
            QPushButton:hover {
                background-color: #0891B2;
                border: 3px solid #67E8F9;
            }
            QPushButton:pressed {
                background-color: #155E75;
            }
            QPushButton:disabled {
                background-color: #64748B;
                color: #94A3B8;
                border: 3px solid #475569;
            }
        """)
        self.clone_case_btn.setToolTip(
            "Copy another case's parsed + collected artifacts into THIS case and load them "
            "into the GUI (no Eye memory / correlation results imported)."
        )
        self.clone_case_btn.setEnabled(bool(self.current_case_path))
        if not self.current_case_path:
            self.clone_case_btn.setToolTip("Open a case first to import another case's data into it.")
        self.clone_case_btn.clicked.connect(self._on_clone_case_data)
        layout.addWidget(self.clone_case_btn)

        layout.addStretch()

        return panel

    def create_semantic_mappings_panel(self):
        """Create the semantic mappings configuration panel."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("""
            QWidget {
                background-color: #0F172A;
            }
        """)
        
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)
        
        # Title
        title = QtWidgets.QLabel("SEMANTIC MAPPINGS")
        title.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 20px;
                font-weight: 700;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        layout.addWidget(title)
        
        # Info text
        info_label = QtWidgets.QLabel(
            "Configure global semantic mappings that apply to all Wings. "
            "Map technical values (e.g., Event IDs) to human-readable meanings."
        )
        info_label.setWordWrap(True)
        info_label.setStyleSheet("""
            QLabel {
                color: #94A3B8;
                font-size: 13px;
                font-family: 'Segoe UI', sans-serif;
                padding: 10px;
                background-color: #1E293B;
                border-radius: 6px;
            }
        """)
        layout.addWidget(info_label)

        layout.addWidget(self._create_semantic_engine_group())

        # Toolbar
        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setSpacing(10)

        add_btn = _mk_btn("Add Mapping", "add")
        add_btn.setFixedHeight(40)
        add_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE + """
            QPushButton {
                font-size: 12px;
                padding: 8px 16px;
            }
        """)
        add_btn.clicked.connect(self.add_semantic_mapping)
        
        edit_btn = _mk_btn("Edit Selected", "edit")
        edit_btn.setFixedHeight(40)
        edit_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE + """
            QPushButton {
                font-size: 12px;
                padding: 8px 16px;
            }
        """)
        edit_btn.clicked.connect(self.edit_semantic_mapping)
        
        delete_btn = _mk_btn("Delete Selected", "delete")
        delete_btn.setFixedHeight(40)
        delete_btn.setStyleSheet("""
            QPushButton {
                background-color: #DC2626;
                color: #FFFFFF;
                border: 3px solid #EF4444;
                border-radius: 6px;
                padding: 8px 16px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover {
                background-color: #EF4444;
            }
        """)
        delete_btn.clicked.connect(self.delete_semantic_mapping)
        
        import_btn = _mk_btn("Import", "download")
        import_btn.setFixedHeight(40)
        import_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE + """
            QPushButton {
                font-size: 12px;
                padding: 8px 16px;
            }
        """)
        import_btn.clicked.connect(self.import_semantic_mappings)
        
        export_btn = _mk_btn("Export", "upload")
        export_btn.setFixedHeight(40)
        export_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE + """
            QPushButton {
                font-size: 12px;
                padding: 8px 16px;
            }
        """)
        export_btn.clicked.connect(self.export_semantic_mappings)
        
        reset_btn = _mk_btn("Reset to Defaults", "refresh")
        reset_btn.setFixedHeight(40)
        reset_btn.setStyleSheet("""
            QPushButton {
                background-color: #F59E0B;
                color: #FFFFFF;
                border: 3px solid #FBBF24;
                border-radius: 6px;
                padding: 8px 16px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover {
                background-color: #FBBF24;
            }
        """)
        reset_btn.clicked.connect(self.reset_semantic_mappings)
        
        # Six buttons in one row: the site's dense size, so the uppercase
        # labels fit the 830px page instead of being squeezed and clipped.
        from ui.app_theme import set_dense
        for b in (add_btn, edit_btn, delete_btn, import_btn, export_btn, reset_btn):
            set_dense(b)
        toolbar.addWidget(add_btn)
        toolbar.addWidget(edit_btn)
        toolbar.addWidget(delete_btn)
        toolbar.addStretch()
        toolbar.addWidget(import_btn)
        toolbar.addWidget(export_btn)
        toolbar.addWidget(reset_btn)
        
        layout.addLayout(toolbar)
        
        # Semantic mappings table - 9 columns to show both Simple and Advanced rules
        self.semantic_table = QtWidgets.QTableWidget()
        self.semantic_table.setColumnCount(9)
        self.semantic_table.setHorizontalHeaderLabels([
            "Type", "Category", "Name", "Logic", "Conditions/Value", "Semantic Value", "Severity", "Feathers", "Description"
        ])
        self.semantic_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.semantic_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        CrowEyeStyles.apply_table_styles(self.semantic_table)
        
        self.semantic_table.setStyleSheet(CrowEyeStyles.UNIFIED_TABLE_STYLE + """
            QTableWidget {
                font-size: 13px;
            }
            QTableWidget::item {
                padding: 10px 8px;
                font-size: 13px;
                color: #F8FAFC;
            }
            QHeaderView::section {
                padding: 10px 8px;
                font-size: 12px;
            }
        """)
        
        self.semantic_table.horizontalHeader().setStretchLastSection(True)
        self.semantic_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)  # Type
        self.semantic_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)  # Category
        self.semantic_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)  # Name
        self.semantic_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)  # Logic
        self.semantic_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)  # Conditions/Value
        self.semantic_table.horizontalHeader().setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeToContents)  # Semantic Value
        self.semantic_table.horizontalHeader().setSectionResizeMode(6, QtWidgets.QHeaderView.ResizeToContents)  # Severity
        self.semantic_table.horizontalHeader().setSectionResizeMode(7, QtWidgets.QHeaderView.ResizeToContents)  # Feathers
        self.semantic_table.horizontalHeader().setSectionResizeMode(8, QtWidgets.QHeaderView.Stretch)  # Description
        self.semantic_table.setMinimumHeight(400)
        
        layout.addWidget(self.semantic_table)
        
        # Load semantic mappings into table
        if self.semantic_manager:
            self.load_semantic_mappings_table()
        else:
            # Show message if semantic manager not available
            no_manager_label = QtWidgets.QLabel(
                "⚠ Semantic Mapping Manager not available.\n"
                "Please ensure the correlation engine is properly installed."
            )
            no_manager_label.setAlignment(Qt.AlignCenter)
            no_manager_label.setStyleSheet("""
                QLabel {
                    color: #F59E0B;
                    font-size: 14px;
                    padding: 40px;
                }
            """)
            layout.addWidget(no_manager_label)
        
        return panel
    
    def _create_semantic_engine_group(self):
        """How the semantic phase runs (GlobalConfig semantic_* fields, read by
        correlation_engine/identity_semantic_phase/sql_semantic_mapper.py).
        Every run writes the values it used to <case>/logs/semantic_mapping.log."""
        group = QtWidgets.QGroupBox("Semantic mapping engine")
        group.setStyleSheet("""
            QGroupBox {
                color: #E2E8F0;
                font-size: 14px;
                font-weight: 700;
                border: 3px solid #334155;
                border-radius: 6px;
                margin-top: 12px;
                padding: 18px;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
        """)
        form = QtWidgets.QFormLayout(group)
        form.setLabelAlignment(Qt.AlignLeft)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        form.setSpacing(10)

        def spin(lo, hi, step, suffix, tip):
            box = QtWidgets.QSpinBox()
            box.setRange(lo, hi)
            box.setSingleStep(step)
            if suffix:
                box.setSuffix(suffix)
            box.setMaximumWidth(220)
            box.setToolTip(tip)
            return box

        def row_label(text, tip):
            lbl = QtWidgets.QLabel(text)
            lbl.setStyleSheet("QLabel { color: #CBD5E1; font-size: 13px; font-weight: 600; }")
            lbl.setToolTip(tip)
            return lbl

        tip = "Threads that test the rules against the matches."
        self.semantic_workers_spin = spin(1, 16, 1, "", tip)
        form.addRow(row_label("Worker threads", tip), self.semantic_workers_spin)

        tip = ("When a sample shows the FTS5 prefilter would keep at least this share of the "
               "matches, it is skipped and every match is scanned - building it then costs "
               "more than it saves. Skipping never loses a label.")
        self.semantic_fts_skip_spin = spin(0, 100, 5, " %", tip)
        form.addRow(row_label("Skip the FTS5 prefilter above", tip), self.semantic_fts_skip_spin)

        tip = ("Matches read and tested at a time. Lower uses less memory on a large run; "
               "Stop takes effect between chunks.")
        self.semantic_chunk_spin = spin(1000, 200000, 1000, "", tip)
        form.addRow(row_label("Candidates per chunk", tip), self.semantic_chunk_spin)

        self.semantic_debug_checkbox = QtWidgets.QCheckBox(
            "Write the detailed debug log (one line per rule match)")
        self.semantic_debug_checkbox.setStyleSheet(
            "QCheckBox { color: #E2E8F0; font-size: 13px; font-weight: 600; }")
        self.semantic_debug_checkbox.setToolTip(
            "Written to <case>/logs/semantic_mapping_debug.log. Large on a big run.")
        form.addRow(self.semantic_debug_checkbox)

        note = QtWidgets.QLabel(
            "Each run records the settings it used, the prefilter decision and its progress "
            "in the case's semantic_mapping.log (Settings -> Logs -> Semantic mapping).")
        note.setWordWrap(True)
        note.setStyleSheet("QLabel { color: #94A3B8; font-size: 12px; }")
        form.addRow(note)
        return group

    def create_pipeline_management_panel(self):
        """Create the pipeline management panel."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("""
            QWidget {
                background-color: #0F172A;
            }
        """)
        
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        if self.current_case and PipelineManagementTab:
            # Create pipeline management tab with current case directory
            try:
                self.pipeline_tab = PipelineManagementTab(self.current_case_path, self)
                layout.addWidget(self.pipeline_tab)
            except Exception as e:
                # Show error message if pipeline tab fails to load
                error_label = QtWidgets.QLabel(
                    f"⚠ Failed to load Pipeline Management:\n{str(e)}"
                )
                error_label.setAlignment(Qt.AlignCenter)
                keep_style(error_label)
                error_label.setStyleSheet("""
                    QLabel {
                        color: #F59E0B;
                        font-size: 14px;
                        padding: 40px;
                    }
                """)
                layout.addWidget(error_label)
        else:
            # No active case or PipelineManagementTab not available
            if not self.current_case:
                no_case_label = QtWidgets.QLabel(
                    "No active case.\n\n"
                    "Pipeline management is only available when a case is open."
                )
            else:
                no_case_label = QtWidgets.QLabel(
                    "⚠ Pipeline Management not available.\n\n"
                    "Please ensure the correlation engine is properly installed."
                )
            
            no_case_label.setAlignment(Qt.AlignCenter)
            no_case_label.setStyleSheet("""
                QLabel {
                    color: #64748B;
                    font-size: 14px;
                    font-family: 'Segoe UI', sans-serif;
                    padding: 40px;
                }
            """)
            layout.addWidget(no_case_label)
        
        return panel
    

    def create_parsing_panel(self):
        """How a parse is allowed to reach a locked hive.

        Some hives cannot be read in place at all: SAM denies its own subtree,
        SECURITY denies its root, and every device Properties key under Enum
        denies an elevated administrator. Crow-Eye reads them as files instead -
        an existing shadow copy, raw disk, or an NtSaveKeyEx export.

        The one decision worth surfacing is whether a parse may CREATE a shadow
        copy when none exists, because that writes to the machine under
        investigation.
        """
        panel = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)

        header = QtWidgets.QLabel("PARSING")
        header.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 22px;
                font-weight: 800;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        layout.addWidget(header)

        blurb = QtWidgets.QLabel(
            "Some registry hives cannot be read in place, even as an "
            "administrator. Crow-Eye reads those as files instead, which is "
            "also the only way to recover deleted keys and values.")
        blurb.setWordWrap(True)
        blurb.setStyleSheet("QLabel { color: #94A3B8; font-size: 13px; }")
        layout.addWidget(blurb)

        group = QtWidgets.QGroupBox("Locked hives")
        group.setStyleSheet("""
            QGroupBox {
                color: #E2E8F0;
                font-size: 14px;
                font-weight: 700;
                border: 3px solid #334155;
                border-radius: 6px;
                margin-top: 12px;
                padding: 18px;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
        """)
        group_layout = QtWidgets.QVBoxLayout(group)
        group_layout.setSpacing(12)

        self.snapshot_creation_checkbox = QtWidgets.QCheckBox(
            "Create a shadow copy when one is needed")
        self.snapshot_creation_checkbox.setStyleSheet(
            "QCheckBox { color: #E2E8F0; font-size: 13px; font-weight: 600; }")
        group_layout.addWidget(self.snapshot_creation_checkbox)

        explain = QtWidgets.QLabel(
            "On, a parse creates a Volume Shadow Copy if none exists, so a "
            "locked hive can still be read. This writes to the machine being "
            "examined.\n\n"
            "Off, only shadow copies that already exist are used. The parse "
            "then falls back to raw disk access, and then to a registry export "
            "- which reads every key but cannot recover deleted ones, because "
            "an export contains no freed cells.\n\n"
            "Either way, the route each hive was read by is recorded in the "
            "case, in the Hive State tab.")
        explain.setWordWrap(True)
        explain.setStyleSheet("QLabel { color: #94A3B8; font-size: 12px; }")
        group_layout.addWidget(explain)

        layout.addWidget(group)

        # The same frame for the second group.
        auto_group = QtWidgets.QGroupBox("After a collection")
        auto_group.setStyleSheet(group.styleSheet())
        auto_layout = QtWidgets.QVBoxLayout(auto_group)
        auto_layout.setSpacing(12)

        self.auto_parse_checkbox = QtWidgets.QCheckBox(
            "Parse automatically after collection")
        self.auto_parse_checkbox.setStyleSheet(
            "QCheckBox { color: #E2E8F0; font-size: 13px; font-weight: 600; }")
        auto_layout.addWidget(self.auto_parse_checkbox)

        auto_explain = QtWidgets.QLabel(
            "On, what is collected is parsed straight away and loaded into the "
            "tabs:\n"
            "  •  Offline Importer - after COLLECT, the collected artifacts "
            "are parsed (SCAN only lists them, and still waits for Parse).\n"
            "  •  Parse Offline Artifacts - when the case has acquired files "
            "that were never scanned, they are scanned and parsed without asking.\n"
            "  •  Image Parsing - \"Parse automatically after extraction\" "
            "starts ticked (it can still be changed for one run).\n\n"
            "Off, each of them stops with the Parse button ready, so you can "
            "review what was collected and choose what to parse.")
        auto_explain.setWordWrap(True)
        auto_explain.setStyleSheet("QLabel { color: #94A3B8; font-size: 12px; }")
        auto_layout.addWidget(auto_explain)

        layout.addWidget(auto_group)
        layout.addWidget(self._create_ntfs_integrity_group(group.styleSheet()))
        layout.addWidget(self._create_ai_agents_group(group.styleSheet()))
        layout.addWidget(self._create_processes_group(group.styleSheet()))
        layout.addStretch()

        # Three groups no longer fit a short window: scroll, as the Eye page does.
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(panel)
        scroll.setStyleSheet("QScrollArea{border:none;background:#0F172A;}")
        scroll.viewport().setStyleSheet("background:#0F172A;")
        return scroll

    # The checks the MFT parser runs in this version, in the order shown
    # (key, rule IDs, label). Kept beside ntfs_integrity.BUILT_CHECKS, which
    # test_ntfs_integrity_settings.py compares it with.
    NTFS_INTEGRITY_CHECKS = (
        ('ntfs_integrity_digest_map', 'D1',
         "What changed between parses: deleted and reused records"),
        ('ntfs_integrity_lsn_checks', 'D2, D3',
         "A record changed with its LSN unchanged, or an LSN above every LSN in $LogFile"),
        ('ntfs_integrity_usn_continuity', 'D4',
         "USN journal deleted, recreated, being deleted, or not active"),
        ('ntfs_integrity_logfile_continuity', 'D5',
         "$LogFile restart pages that disagree, or an emptied log"),
        ('ntfs_integrity_offline_detect', 'D6',
         "The volume rolled back, or $LogFile reset, since the last parse"),
        ('ntfs_integrity_timestomp', 'D7',
         "Timestomping: $STANDARD_INFORMATION earlier than $FILE_NAME"),
        ('ntfs_integrity_wipe_detect', 'D9',
         "In-use records wiped or emptied"),
        ('ntfs_integrity_structural', 'D10, D29',
         "Record structure (fixups, BAAD, sizes, link count) and the $MFT bitmap"),
    )

    def _create_ntfs_integrity_group(self, frame_style):
        """Settings -> Parsing -> NTFS integrity checks: the master switch, one
        box per check, and the delta parse - separate, so turning the checks
        off never changes how the MFT is parsed."""
        box = QtWidgets.QGroupBox("NTFS integrity checks")
        box.setStyleSheet(frame_style)
        lay = QtWidgets.QVBoxLayout(box)
        lay.setSpacing(10)
        strong = "QCheckBox { color: #E2E8F0; font-size: 13px; font-weight: 600; }"
        plain = "QCheckBox { color: #E2E8F0; font-size: 12px; }"
        help_style = "QLabel { color: #94A3B8; font-size: 12px; }"

        self.mft_delta_parse_checkbox = QtWidgets.QCheckBox(
            "Re-parse only the MFT records that changed")
        self.mft_delta_parse_checkbox.setStyleSheet(strong)
        lay.addWidget(self.mft_delta_parse_checkbox)
        delta_explain = QtWidgets.QLabel(
            "On a second parse of the same volume in the same case, every MFT record is "
            "still read and compared with a sealed digest of the last parse; only the "
            "records that changed are parsed again. The USN journal is not relied on for "
            "this - it can be deleted, it wraps, and it never sees an offline edit. A "
            "change to the last-access time alone is not re-parsed. Off, every parse reads "
            "the whole MFT as before.")
        delta_explain.setWordWrap(True)
        delta_explain.setStyleSheet(help_style)
        lay.addWidget(delta_explain)

        self.ntfs_integrity_checkbox = QtWidgets.QCheckBox(
            "Check the MFT for signs of tampering")
        self.ntfs_integrity_checkbox.setStyleSheet(strong)
        lay.addWidget(self.ntfs_integrity_checkbox)

        self.ntfs_check_checkboxes = {}
        checks = QtWidgets.QWidget()
        checks_lay = QtWidgets.QVBoxLayout(checks)
        checks_lay.setContentsMargins(24, 0, 0, 0)
        checks_lay.setSpacing(6)
        for key, rules, label in self.NTFS_INTEGRITY_CHECKS:
            cb = QtWidgets.QCheckBox("%s  (%s)" % (label, rules))
            cb.setStyleSheet(plain)
            checks_lay.addWidget(cb)
            self.ntfs_check_checkboxes[key] = cb
        lay.addWidget(checks)
        self._ntfs_checks_widget = checks
        self.ntfs_integrity_checkbox.toggled.connect(checks.setEnabled)

        explain = QtWidgets.QLabel(
            "Run while the MFT is parsed, live or from a collected $MFT. Findings go to the "
            "MFT tab's \"Integrity Findings\" table, and each parse writes an integrity "
            "manifest per volume to the case's chain-of-custody ledger.\n\n"
            "A check that is turned off is written to that ledger at every parse, so an "
            "empty result from a silenced check is never mistaken for a clean one.")
        explain.setWordWrap(True)
        explain.setStyleSheet(help_style)
        lay.addWidget(explain)
        return box

    def _create_ai_agents_group(self, frame_style):
        """AI agents: whether every file copy an agent saved is copied into
        the case at parse time (off: listed and hashed, saved on request)."""
        box = QtWidgets.QGroupBox("AI agents")
        box.setStyleSheet(frame_style)
        lay = QtWidgets.QVBoxLayout(box)
        lay.setSpacing(10)
        self.ai_copy_versions_checkbox = QtWidgets.QCheckBox(
            "Copy every file version an AI agent saved into the case")
        self.ai_copy_versions_checkbox.setStyleSheet(
            "QCheckBox { color: #E2E8F0; font-size: 13px; font-weight: 600; }")
        try:
            from config.case_history_manager import read_global_setting
            self.ai_copy_versions_checkbox.setChecked(
                bool(read_global_setting("ai_agents_copy_file_versions", False)))
        except Exception:
            pass
        lay.addWidget(self.ai_copy_versions_checkbox)
        explain = QtWidgets.QLabel(
            "Claude Code keeps a copy of each file before its agent edits it. Every parse "
            "lists them (path, version, time, size, SHA-1) in the AI Agents tab's File "
            "Versions table; on, each parse also copies them into the case's "
            "AI_Agents\\file_versions folder and checks every copy against its hash, so "
            "they survive a wiped profile. That can add hundreds of megabytes. Off, the "
            "table's \"Save selected into the case\" button copies the ones you choose.")
        explain.setWordWrap(True)
        explain.setStyleSheet("QLabel { color: #94A3B8; font-size: 12px; }")
        lay.addWidget(explain)
        return box

    # (setting value, label) for processes_command_lines, read by
    # Artifacts_Collectors/Process_Claw.command_line_mode.
    PROCESS_COMMAND_LINE_MODES = (
        ("redacted", "Redacted (default): known secret patterns are replaced"),
        ("full", "Full: exactly as Windows holds them"),
        ("off", "Off: command lines are not read"),
    )

    def _create_processes_group(self, frame_style):
        """Running processes: how a snapshot keeps each command line."""
        box = QtWidgets.QGroupBox("Processes")
        box.setStyleSheet(frame_style)
        lay = QtWidgets.QVBoxLayout(box)
        lay.setSpacing(10)
        row = QtWidgets.QHBoxLayout()
        label = QtWidgets.QLabel("Command lines")
        label.setStyleSheet("QLabel { color: #E2E8F0; font-size: 13px; font-weight: 600; }")
        self.process_command_lines_combo = QtWidgets.QComboBox()
        for value, text in self.PROCESS_COMMAND_LINE_MODES:
            self.process_command_lines_combo.addItem(text, value)
        current = "redacted"
        try:
            from config.case_history_manager import read_global_setting
            current = str(read_global_setting("processes_command_lines", "redacted") or "").lower()
        except Exception:
            pass
        index = self.process_command_lines_combo.findData(current)
        self.process_command_lines_combo.setCurrentIndex(index if index >= 0 else 0)
        row.addWidget(label)
        row.addWidget(self.process_command_lines_combo, 1)
        lay.addLayout(row)
        explain = QtWidgets.QLabel(
            "A live parse takes a snapshot of the running processes into the Processes tab. "
            "Command lines can hold passwords, tokens and keys. Redacted keeps the command: "
            "known secret patterns are replaced (password and token flags, connection "
            "strings, URL credentials, bearer tokens, long keys) and an encoded PowerShell "
            "command keeps its length and SHA-256. A password typed as a plain positional "
            "argument (net use, net user) is not caught. Full keeps command lines as they "
            "are; Off does not read them at all. A process that refuses to be read is listed "
            "with what was refused, never forced.")
        explain.setWordWrap(True)
        explain.setStyleSheet("QLabel { color: #94A3B8; font-size: 12px; }")
        lay.addWidget(explain)
        return box

    def _ntfs_integrity_values(self):
        """The group's values, as GlobalConfig fields ({} when not built)."""
        if not hasattr(self, 'ntfs_integrity_checkbox'):
            return {}
        out = {'ntfs_integrity_enabled': self.ntfs_integrity_checkbox.isChecked(),
               'mft_delta_parse': self.mft_delta_parse_checkbox.isChecked()}
        for key, cb in self.ntfs_check_checkboxes.items():
            out[key] = cb.isChecked()
        return out

    def _load_ntfs_integrity(self, config):
        if not hasattr(self, 'ntfs_integrity_checkbox'):
            return
        master = bool(getattr(config, 'ntfs_integrity_enabled', True))
        self.ntfs_integrity_checkbox.setChecked(master)
        self.mft_delta_parse_checkbox.setChecked(bool(getattr(config, 'mft_delta_parse', True)))
        for key, cb in self.ntfs_check_checkboxes.items():
            cb.setChecked(bool(getattr(config, key, True)))
        # toggled() only fires on a change: set the boxes' state explicitly.
        self._ntfs_checks_widget.setEnabled(master)

    # ------------------------------------------------------------------ Logs --
    _LOG_TITLE_STYLE = """
        QLabel {
            color: #00FFFF;
            font-size: 22px;
            font-weight: 800;
            font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
        }
    """

    def _log_component(self, fname):
        """Which Crow-Eye component a log file belongs to (for grouping)."""
        f = (fname or "").lower()
        exact = {
            "crow_eye.log": "Application (all)",
            "console.log": "Console (raw output)",
            "parsers.log": "Parsers",
            "timeline.log": "Timeline",
            "visualizations.log": "Visualizations",
            "correlation.log": "Correlation Engine",
            "semantic_mapping.log": "Semantic mapping",
            "semantic_mapping_debug.log": "Semantic mapping",
            "eye.log": "Eye AI",
            "uba.log": "UBA",
            "dynamic_linking.log": "Dynamic Linking",
            # `ui/` - the dialogs and table widgets. The main window itself
            # prints rather than logging, so its output is under Console.
            "gui.log": "GUI",
            "case_data.log": "Case data",
            "parse_status.log": "Parse status",
            "parse_status.json": "Parse status",
            # The three ways evidence arrives from outside a live parse.
            "offline_importer.log": "Offline Importer",
            "import_results.json": "Offline Importer",
            "artifact_hashes.json": "Offline Importer",
            ".artifact_scan_index.json": "Offline Importer",
            "offline_parsing_logs.txt": "Offline Importer",
            "crow_claw.log": "Crow-Claw",
            "collection_manifest.json": "Crow-Claw",
            "image_parsing.log": "Image parsing",
            "parsing_errors.log": "Image parsing",
            "partition_info.json": "Image parsing",
            "app_acquisition.log": "App Acquisition",
            "app.log": "Application (before a case)",
        }
        if f in exact:
            return exact[f]
        # A rotated backup (crow_eye.log.1, crow_claw.log.3) belongs with its file.
        import re as _re
        base = _re.sub(r"\.\d+$", "", f)
        if base in exact:
            return exact[base]
        if f.startswith("parse_status.log"):
            return "Parse status"
        if f.startswith("mft_usn"):
            return "MFT/USN"
        if f.startswith("mft_claw"):
            return "MFT"
        if f.startswith("usn_claw"):
            return "USN"
        if f.startswith("regclaw_errors"):
            return "Registry"
        if f.startswith("offline") or f.startswith("import_"):
            return "Offline Importer"
        if f.startswith("failed_prefetch"):
            return "Prefetch"
        return "Other"

    def _scan_case_logs(self):
        """{component: [(filename, abspath)]} across this case's log locations."""
        import glob
        groups = {}
        root = self.current_case_path
        seen = set()

        def add(path, comp=None):
            path = os.path.abspath(path)
            if path in seen or not os.path.isfile(path):
                return
            seen.add(path)
            label = comp or self._log_component(os.path.basename(path))
            groups.setdefault(label, []).append((os.path.basename(path), path))

        if not root or not os.path.isdir(root):
            # No case: the application log still holds startup, the tools opened
            # without a case, and any crash on the way - show it rather than an
            # empty panel.
            try:
                from utils.logging_setup import app_logs_dir
                for p in glob.glob(os.path.join(app_logs_dir(), "app.log*")):
                    add(p, "Application (before a case)")
            except Exception:
                pass
            return groups

        # <case>/logs  - the centralized case logs.
        # "*.log.*" catches the rotated backups: logging_setup rotates at 5 MB
        # and keeps three, named crow_eye.log.1 .. .3, and a plain "*.log" glob
        # does not match them - so the moment a log rotated, everything before
        # the rotation became invisible in this panel.
        for pat in ("*.log", "*.txt", "*.log.*"):
            for p in glob.glob(os.path.join(root, "logs", pat)):
                add(p)
        # The machine-readable parse status (latest outcome per artifact) -
        # the only .json kept in <case>/logs, so it is named, not globbed.
        add(os.path.join(root, "logs", "parse_status.json"), "Parse status")
        # One chain-of-custody record per live collection or live parse
        # (utils/custody.py), each with a .sha256 beside it.
        for p in sorted(glob.glob(os.path.join(root, "logs", "custody_*.json")), reverse=True):
            add(p, "Chain of custody")
        # Target_Artifacts - the per-parser logs written during parsing
        ta = os.path.join(root, "Target_Artifacts")
        for pat in ("*.log", "*.txt", "*.log.*"):
            for p in glob.glob(os.path.join(ta, pat)):
                add(p)
        # Known logs/reports at the case root
        for name in ("offline_parsing_logs.txt", "mft_usn_forensic_report.txt",
                     "parsing_errors.log", "import_results.json", "artifact_hashes.json",
                     ".artifact_scan_index.json", "partition_info.json"):
            add(os.path.join(root, name))
        # What Crow-Claw and image parsing leave beside the collected artifacts:
        # the collection manifest (every file with its hashes) and the partition
        # table an image was read with.
        la = os.path.join(root, "live_acquisition")
        add(os.path.join(la, "collection_manifest.json"), "Crow-Claw")
        for p in glob.glob(os.path.join(la, "PartitionInfo", "*.json")):
            add(p, "Image parsing")
        for p in glob.glob(os.path.join(root, "*.log")):
            add(p)
        # Eye AI keeps its audit trail under EYE_Logs/
        el = os.path.join(root, "EYE_Logs")
        if os.path.isdir(el):
            for dp, _dirs, files in os.walk(el):
                for fn in files:
                    if fn.lower().endswith((".log", ".jsonl", ".json")):
                        add(os.path.join(dp, fn), "Eye AI")
        return groups

    def _populate_logs_tree(self):
        tree = self._logs_tree
        tree.clear()
        flt = ""
        if getattr(self, "_logs_filter", None) is not None:
            flt = (self._logs_filter.text() or "").strip().lower()
        groups = self._scan_case_logs()
        if not groups:
            msg = ("Open a case to view its logs (no application log was found either)."
                   if not self.current_case_path
                   else "No logs for this case yet - they appear as parsers run.")
            tree.addTopLevelItem(QtWidgets.QTreeWidgetItem([msg]))
            self._logs_raw = ""
            self._logs_view.setPlainText("")
            self._logs_meta.setText("")
            return
        total = 0
        for comp in sorted(groups):
            files = sorted(groups[comp], key=lambda t: t[0].lower())
            if flt:
                files = [f for f in files if flt in f[0].lower()]
            if not files:
                continue
            parent = QtWidgets.QTreeWidgetItem(["%s  (%d)" % (comp, len(files))])
            # Selectable, so "Open full log" can take a whole component and not
            # only one file. Clicking a group still shows nothing in the right
            # pane - _on_log_selected ignores an item with no path.
            parent.setData(0, Qt.UserRole + 1, [pp for _n, pp in files])
            for name, path in files:
                child = QtWidgets.QTreeWidgetItem([name])
                child.setData(0, Qt.UserRole, path)
                child.setToolTip(0, path)
                parent.addChild(child)
                total += 1
            tree.addTopLevelItem(parent)
            parent.setExpanded(True)
        if total == 0:
            tree.addTopLevelItem(QtWidgets.QTreeWidgetItem(["No files match the filter."]))

    def _on_log_selected(self, item, _column):
        path = item.data(0, Qt.UserRole)
        if path:
            self._load_log_file(path)
            # A custody record reads better as what it is than as JSON: open
            # the viewer beside the raw text.
            base = os.path.basename(path)
            if base.startswith("custody_") and base.endswith(".json"):
                self._open_custody_viewer(path)

    def _open_custody_viewer(self, path):
        try:
            from ui.custody_viewer import CustodyViewerDialog
        except Exception:
            return
        try:
            dlg = CustodyViewerDialog(path, self)
            dlg.show()
            self._custody_windows = getattr(self, "_custody_windows", [])
            self._custody_windows.append(dlg)
        except Exception as exc:
            QMessageBox.warning(self, "Chain of custody", "Could not open the record:\n%s" % exc)

    def _open_full_log(self):
        """Open the selected section in full, in its own window.

        The pane on the right deliberately shows only the last 256 KB so that
        clicking a large log never stalls the dialog. This is the other half of
        that bargain: the whole thing, including the rotated backups a plain
        `*.log` glob never matched, read on a worker thread so the window draws
        while it loads.

        A file selection opens that file and its rotations; a component
        selection opens every file in the component.
        """
        item = self._logs_tree.currentItem() if self._logs_tree else None
        if item is None:
            QMessageBox.information(self, "Logs",
                                    "Select a log file, or a component, first.")
            return

        title = item.text(0)
        path = item.data(0, Qt.UserRole)
        if path:
            try:
                from ui.full_log_dialog import rotation_siblings
                paths = rotation_siblings(path)
            except Exception:
                paths = [path]
        else:
            paths = item.data(0, Qt.UserRole + 1) or []
            if not paths:
                QMessageBox.information(self, "Logs",
                                        "Select a log file, or a component, first.")
                return

        try:
            from ui.full_log_dialog import FullLogDialog
        except Exception as exc:
            QMessageBox.warning(self, "Logs",
                                "Could not open the full log viewer:\n%s" % exc)
            return
        dlg = FullLogDialog(title, paths, self)
        dlg.show()
        # Held so the window is not collected the moment this method returns.
        self._full_log_windows = getattr(self, "_full_log_windows", [])
        self._full_log_windows.append(dlg)
        dlg.destroyed.connect(
            lambda *_a, _d=dlg: self._full_log_windows.remove(_d)
            if _d in self._full_log_windows else None)

    def _load_log_file(self, path):
        max_bytes = 256 * 1024
        note = ""
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as fh:
                if size > max_bytes:
                    fh.seek(size - max_bytes)
                    data = fh.read()
                    note = "   (showing the last %d KB of %d KB)" % (
                        max_bytes // 1024, size // 1024)
                else:
                    data = fh.read()
            text = data.decode("utf-8", errors="replace")
        except Exception as exc:
            text = "Could not read this log:\n%s" % exc
        self._logs_raw = text
        self._logs_note = path + note
        # JSON (custody records, parse status, manifests) gets key colouring.
        self._logs_hl.json_mode = path.lower().endswith((".json", ".jsonl"))
        self._apply_log_level()

    def _apply_log_level(self, level=None):
        """Show the loaded log at the chosen level: all, warnings+errors, errors."""
        from ui.log_highlighter import filter_lines
        if level is not None:
            self._logs_level = level
            for key, btn in self._log_level_btns.items():
                btn.setChecked(key == level)
        raw = getattr(self, "_logs_raw", "") or ""
        shown = filter_lines(raw, getattr(self, "_logs_level", "ALL"))
        self._logs_view.setPlainText(shown)
        self._logs_view.moveCursor(QtGui.QTextCursor.End)
        note = getattr(self, "_logs_note", "")
        if getattr(self, "_logs_level", "ALL") != "ALL" and raw:
            note += "   |   %d of %d line(s) at this level" % (
                len(shown.splitlines()) if shown else 0, len(raw.splitlines()))
        self._logs_meta.setText(note)

    def _toggle_log_wrap(self, on):
        self._logs_view.setLineWrapMode(QtWidgets.QPlainTextEdit.WidgetWidth if on
                                        else QtWidgets.QPlainTextEdit.NoWrap)

    def _refresh_logs(self):
        self._populate_logs_tree()

    def _open_logs_folder(self):
        root = self.current_case_path
        if not root or not os.path.isdir(root):
            return
        logs = os.path.join(root, "logs")
        target = logs if os.path.isdir(logs) else root
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(target))

    # Scrollbars for the Logs panes. Styling a QScrollBar without naming
    # add-page/sub-page leaves PyQt5 painting the groove above and below the
    # handle in the pale native colour - which is exactly what the Logs panel
    # looked like: a styled handle sliding in a light grey trough. The same fix
    # is already spelled out for the settings stack further down this file.
    # Both axes are needed here: the log view is NoWrap, so the horizontal bar
    # is always present, and ::corner covers the square where they meet.
    _LOGS_SCROLLBAR_QSS = """
        QScrollBar:vertical { background: #0B1226; width: 11px; margin: 0; border: none; }
        QScrollBar:horizontal { background: #0B1226; height: 11px; margin: 0; border: none; }
        QScrollBar::handle:vertical { background: #334155; border-radius: 5px; min-height: 30px; }
        QScrollBar::handle:horizontal { background: #334155; border-radius: 5px; min-width: 30px; }
        QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: #475569; }
        QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed { background: #00FFFF; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; background: none; border: none; }
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; background: none; border: none; }
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: #0B1226; }
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: #0B1226; }
        QScrollBar::corner { background: #0B1226; }
    """

    def create_user_behavior_panel(self):
        """Settings -> User Behavior: turn behaviour rules on and off.

        The page lives in ui/uba_rules_settings.py; it writes the same
        uba_disabled_rules setting as the User Behavior window's Rules view.
        """
        from ui.uba_rules_settings import UserBehaviorSettingsPage
        return UserBehaviorSettingsPage()

    def create_logs_panel(self):
        """Browse and read every log this case has produced, grouped by component."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("QWidget { background-color: #0F172A; }")
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(16)

        header = QtWidgets.QLabel("LOGS")
        header.setStyleSheet(self._LOG_TITLE_STYLE)
        layout.addWidget(header)

        blurb = QtWidgets.QLabel(
            "Every parser, the timeline, the visualizations, offline parsing and "
            "the app itself write their logs into this case's logs folder. Browse "
            "them by component on the left and read them on the right.")
        blurb.setWordWrap(True)
        blurb.setStyleSheet("QLabel { color: #CBD5E1; font-size: 14px; }")
        layout.addWidget(blurb)

        # Toolbar: filter + refresh + open folder
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(10)
        self._logs_filter = QtWidgets.QLineEdit()
        self._logs_filter.setPlaceholderText("Filter log files...")
        self._logs_filter.setStyleSheet(CrowEyeStyles.INPUT_FIELD)
        self._logs_filter.textChanged.connect(lambda _t: self._populate_logs_tree())
        refresh_btn = QtWidgets.QPushButton("Refresh")
        refresh_btn.setCursor(Qt.PointingHandCursor)
        refresh_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE)
        refresh_btn.clicked.connect(self._refresh_logs)
        full_btn = QtWidgets.QPushButton("Open full log")
        full_btn.setCursor(Qt.PointingHandCursor)
        full_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE)
        full_btn.setToolTip("Open the selected log in full, including its rotated "
                            "backups - the pane on the right shows only the last 256 KB")
        full_btn.clicked.connect(self._open_full_log)
        open_btn = QtWidgets.QPushButton("Open logs folder")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.setStyleSheet(CrowEyeStyles.BUTTON_STYLE)
        open_btn.clicked.connect(self._open_logs_folder)
        bar.addWidget(self._logs_filter, 1)
        bar.addWidget(refresh_btn)
        bar.addWidget(full_btn)
        bar.addWidget(open_btn)
        layout.addLayout(bar)

        # Split: component tree | file viewer
        split = QtWidgets.QSplitter(Qt.Horizontal)
        self._logs_tree = QtWidgets.QTreeWidget()
        self._logs_tree.setHeaderHidden(True)
        self._logs_tree.setMinimumWidth(240)
        self._logs_tree.setStyleSheet("""
            QTreeWidget { background-color: #0B1226; color: #E2E8F0; border: 3px solid #334155;
                          border-radius: 6px; font-size: 14px; font-weight: 600; }
            QTreeWidget::item { padding: 5px 3px; }
            QTreeWidget::item:selected { background-color: #1E293B; color: #00FFFF; }
        """ + self._LOGS_SCROLLBAR_QSS)
        self._logs_tree.itemClicked.connect(self._on_log_selected)

        # Plain text with an IDE-style highlighter (ui/log_highlighter.py):
        # levels, timestamps, loggers, paths, numbers and hashes each in a colour.
        self._logs_view = QtWidgets.QPlainTextEdit()
        self._logs_view.setReadOnly(True)
        self._logs_view.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        # The loading dialog's log well; kept through the window theme.
        self._logs_view.setStyleSheet(log_view_sheet())
        keep_style(self._logs_view)
        from ui.log_highlighter import LogHighlighter
        self._logs_hl = LogHighlighter(self._logs_view.document())
        self._logs_raw, self._logs_note, self._logs_level = "", "", "ALL"

        # Level filter + wrap, above the viewer.
        right = QtWidgets.QWidget()
        rlay = QtWidgets.QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(6)
        lvl_bar = QtWidgets.QHBoxLayout()
        lvl_bar.setSpacing(6)
        show_lbl = QtWidgets.QLabel("Show:")
        show_lbl.setStyleSheet("QLabel { color: #94A3B8; font-size: 13px; }")
        lvl_bar.addWidget(show_lbl)
        self._log_level_btns = {}
        for key, label, color in (("ALL", "All lines", "#00FFFF"),
                                  ("WARNING", "Warnings + errors", "#FBBF24"),
                                  ("ERROR", "Errors only", "#F87171")):
            b = QtWidgets.QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == "ALL")
            b.setCursor(Qt.PointingHandCursor)
            level_pill(b, key)
            b.clicked.connect(lambda _c=False, k=key: self._apply_log_level(k))
            self._log_level_btns[key] = b
            lvl_bar.addWidget(b)
        lvl_bar.addStretch(1)
        wrap = QtWidgets.QCheckBox("Wrap lines")
        wrap.setStyleSheet("QCheckBox { color: #CBD5E1; font-size: 13px; }")
        wrap.toggled.connect(self._toggle_log_wrap)
        lvl_bar.addWidget(wrap)
        rlay.addLayout(lvl_bar)
        rlay.addWidget(self._logs_view, 1)

        split.addWidget(self._logs_tree)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 600])
        layout.addWidget(split, 1)

        self._logs_meta = QtWidgets.QLabel("")
        self._logs_meta.setWordWrap(True)
        self._logs_meta.setStyleSheet("QLabel { color: #94A3B8; font-size: 12.5px; }")
        layout.addWidget(self._logs_meta)

        self._populate_logs_tree()
        return panel

    def create_eye_ai_panel(self):
        """Create the Eye AI settings panel (Compliance payload storage)."""
        panel = QtWidgets.QWidget()
        panel.setStyleSheet("QWidget { background-color: #0F172A; }")

        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(30, 30, 30, 30)
        layout.setSpacing(20)

        # Brand term is "Eye" / "Eye AI" — never uppercased to "EYE".
        # (PyQt5 ignores text-transform/letter-spacing anyway, so the literal
        # casing is what matters.)
        title_row = QtWidgets.QHBoxLayout()
        title_row.setSpacing(10)
        title_icon = QtWidgets.QLabel()
        # From the install, not the working directory: relative, the icon was
        # missing whenever Crow-Eye was started from another folder.
        _res = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # trimmed: the mark fills only a third of its canvas, so untrimmed it
        # was a speck beside the title
        _eye_pix = QtGui.QPixmap(os.path.join(_res, "GUI Resources", "the Eye AI agent transparent.png"))
        if not _eye_pix.isNull():
            _eye_pix = CrowEyeStyles._trim_transparent(_eye_pix)
        title_icon.setPixmap(_eye_pix.scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        title = QtWidgets.QLabel("Eye AI")
        title.setStyleSheet("""
            QLabel {
                color: #00FFFF;
                font-size: 20px;
                font-weight: 700;
                font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif;
            }
        """)
        title_row.addWidget(title_icon)
        title_row.addWidget(title)
        title_row.addStretch()
        layout.addLayout(title_row)

        info = QtWidgets.QLabel(
            "The model the Eye uses, and how it reasons, remembers and records. "
            "Changes apply the next time the Eye is opened."
        )
        info.setWordWrap(True)
        info.setStyleSheet("""
            QLabel {
                color: #94A3B8; font-size: 13px; font-family: 'Segoe UI', sans-serif;
                padding: 10px; background-color: #1E293B; border-radius: 6px;
            }
        """)
        layout.addWidget(info)

        # The connection, as a card: what is configured, whether its key is
        # stored, a live test, and the way to change it (the setup wizard,
        # opened on its Backend step).
        btn_style = CrowEyeStyles.BUTTON_STYLE + " QPushButton { font-size: 12px; padding: 8px 16px; min-height: 35px; }"
        conn_card = QtWidgets.QFrame()
        conn_card.setObjectName("eyeConnCard")
        conn_card.setStyleSheet(
            "QFrame#eyeConnCard { background-color: #1E293B; border: 3px solid #334155; border-radius: 8px; }"
            "QFrame#eyeConnCard QLabel { background: transparent; border: none; }")
        conn_layout = QtWidgets.QVBoxLayout(conn_card)
        conn_layout.setContentsMargins(16, 14, 16, 14)
        conn_layout.setSpacing(8)
        conn_head = QtWidgets.QLabel("Model connection")
        conn_head.setStyleSheet("QLabel { color: #00FFFF; font-size: 14px; font-weight: 700; }")
        conn_layout.addWidget(conn_head)
        backend_row = QtWidgets.QHBoxLayout()
        self.eye_backend_label = QtWidgets.QLabel("Backend: —")
        self.eye_backend_label.setWordWrap(True)
        self.eye_backend_label.setTextFormat(Qt.RichText)
        self.eye_backend_label.setStyleSheet(
            "QLabel { color: #E2E8F0; font-size: 13px; font-family: 'Segoe UI', sans-serif; }")
        self.eye_test_btn = QtWidgets.QPushButton("Test connection")
        self.eye_test_btn.setStyleSheet(btn_style)
        self.eye_test_btn.setToolTip("Send one short request to the configured model")
        self.eye_test_btn.clicked.connect(self._test_eye_connection)
        self.eye_configure_btn = QtWidgets.QPushButton("Change backend…")
        self.eye_configure_btn.setStyleSheet(btn_style)
        self.eye_configure_btn.setToolTip("Connection type, provider, API key and model")
        self.eye_configure_btn.clicked.connect(self._open_eye_onboarding)
        # The buttons sit under the description, not beside it: beside it
        # they pushed the card wider than the page at the minimum window size.
        backend_row.addWidget(self.eye_backend_label, 1)
        conn_layout.addLayout(backend_row)
        conn_buttons = QtWidgets.QHBoxLayout()
        conn_buttons.setSpacing(10)
        conn_buttons.addWidget(self.eye_test_btn)
        conn_buttons.addWidget(self.eye_configure_btn)
        conn_buttons.addStretch(1)
        conn_layout.addLayout(conn_buttons)

        # Effort: how much the model thinks and works per reply. Claude 5 models and
        # OpenAI's reasoning models take it; the defaults differ by model (Sonnet 5.5
        # runs at high), so the investigator sets it here once. Saved at once.
        effort_row = QtWidgets.QHBoxLayout()
        effort_row.setSpacing(10)
        effort_label = QtWidgets.QLabel("Effort")
        effort_label.setToolTip("How much the model thinks and works on each reply")
        self.eye_effort_combo = QtWidgets.QComboBox()
        for text, value in (("Model default", None), ("Low - fastest, cheapest", "low"),
                            ("Medium - recommended for investigations", "medium"),
                            ("High", "high"), ("Extra high", "xhigh"), ("Max - slowest", "max")):
            self.eye_effort_combo.addItem(text, value)
        self.eye_effort_combo.setToolTip(
            "Claude 5 models (Anthropic) and OpenAI reasoning models take an effort level. "
            "Medium suits the Eye's multi-step investigations; high and above think longer and "
            "cost more. Other models ignore it.")
        try:
            from eye.services.config_manager import ConfigManager as _ECM
            _cur = (_ECM().load_config() or {}).get("effort")
        except Exception:
            _cur = None
        _i = self.eye_effort_combo.findData(_cur)
        self.eye_effort_combo.setCurrentIndex(_i if _i >= 0 else 0)
        self.eye_effort_combo.currentIndexChanged.connect(self._eye_effort_changed)
        effort_row.addWidget(effort_label)
        self.eye_effort_combo.setMaximumWidth(380)
        effort_row.addWidget(self.eye_effort_combo)
        effort_row.addStretch(1)
        conn_layout.addLayout(effort_row)
        self.eye_test_status = QtWidgets.QLabel("")
        keep_style(self.eye_test_status)        # green / red after a test
        self.eye_test_status.setWordWrap(True)
        self.eye_test_status.setTextFormat(Qt.RichText)
        self.eye_test_status.setStyleSheet("QLabel { color: #94A3B8; font-size: 12.5px; }")
        conn_layout.addWidget(self.eye_test_status)
        layout.addWidget(conn_card)

        # Tool-calling capability. The Eye is agentic, so whether the active model
        # can call tools natively is the most consequential fact about it — and it
        # is shown WITH its provenance, because "verified by a live probe" and
        # "assumed because we recognise the name" are very different claims.
        capability_row = QtWidgets.QHBoxLayout()
        self.eye_capability_label = QtWidgets.QLabel("Tool calling: —")
        keep_style(self.eye_capability_label)   # its colour is the verdict
        self.eye_capability_label.setWordWrap(True)
        self.eye_capability_label.setStyleSheet(
            "QLabel { color: #E2E8F0; font-size: 13px; font-weight: 600; font-family: 'Segoe UI', sans-serif; }")
        self.eye_capability_retest_btn = QtWidgets.QPushButton("Re-test")
        self.eye_capability_retest_btn.setStyleSheet(btn_style)
        self.eye_capability_retest_btn.setToolTip(
            "Ask the model to make a real tool call and record what it actually does. "
            "Costs a few hundred tokens; the result is cached until you re-test.")
        self.eye_capability_retest_btn.clicked.connect(self._retest_tool_capability)
        capability_row.addWidget(self.eye_capability_label, 1)
        capability_row.addWidget(self.eye_capability_retest_btn)
        layout.addLayout(capability_row)

        checkbox_style = """
            QCheckBox { color: #E2E8F0; font-size: 13px; font-weight: 600;
                        font-family: 'Segoe UI', sans-serif; spacing: 10px; }
            QCheckBox::indicator { width: 24px; height: 24px; border: 1px solid #475569;
                        border-radius: 4px; background-color: #1E293B; }
            QCheckBox::indicator:hover { border: 1px solid #00FFFF; background-color: #263449; }
            QCheckBox::indicator:checked { background-color: #00FFFF; border: 1px solid #00FFFF; }
        """
        # Style BOTH QSpinBox and QDoubleSpinBox (the Evidence Confidence field is a
        # QDoubleSpinBox and was previously unstyled), and fully style the up/down
        # buttons + arrows — once a spin box is partly stylesheeted Qt stops drawing
        # the native buttons cleanly, which is why they looked "missing the style".
        spin_style = """
            QSpinBox, QDoubleSpinBox {
                background-color: #1E293B; color: #FFFFFF; border: 3px solid #475569;
                border-radius: 6px; padding: 6px 10px; min-height: 30px;
                font-size: 13px; font-weight: 600; font-family: 'Segoe UI', sans-serif;
            }
            QSpinBox:hover, QSpinBox:focus,
            QDoubleSpinBox:hover, QDoubleSpinBox:focus {
                border: 3px solid #00FFFF; background-color: #263449;
            }
            QSpinBox::up-button, QDoubleSpinBox::up-button {
                subcontrol-origin: border; subcontrol-position: top right;
                width: 22px; background-color: #334155;
                border-left: 1px solid #475569; border-top-right-radius: 6px;
            }
            QSpinBox::down-button, QDoubleSpinBox::down-button {
                subcontrol-origin: border; subcontrol-position: bottom right;
                width: 22px; background-color: #334155;
                border-left: 1px solid #475569; border-bottom-right-radius: 6px;
            }
            QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
            QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
                background-color: #00FFFF;
            }
            QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
                width: 0; height: 0;
                border-left: 5px solid transparent; border-right: 5px solid transparent;
                border-bottom: 7px solid #E2E8F0;
            }
            QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
                width: 0; height: 0;
                border-left: 5px solid transparent; border-right: 5px solid transparent;
                border-top: 7px solid #E2E8F0;
            }
            QSpinBox::up-arrow:hover, QDoubleSpinBox::up-arrow:hover {
                border-bottom: 7px solid #0F172A;
            }
            QSpinBox::down-arrow:hover, QDoubleSpinBox::down-arrow:hover {
                border-top: 7px solid #0F172A;
            }
            QSpinBox:disabled, QDoubleSpinBox:disabled {
                background-color: #1E293B; color: #64748B; border: 3px solid #334155;
            }
        """
        desc_style = "QLabel { color: #94A3B8; font-size: 11px; font-style: italic; padding-top: 3px; }"
        # Text-input style matching the spin boxes (the embedding Model/Endpoint fields
        # were previously handed spin_style, whose QSpinBox-only selectors never matched
        # a QLineEdit — so they rendered as default white boxes).
        input_style = """
            QLineEdit {
                background-color: #1E293B; color: #FFFFFF; border: 3px solid #475569;
                border-radius: 6px; padding: 6px 10px; min-height: 30px;
                font-size: 13px; font-weight: 600; font-family: 'Segoe UI', sans-serif;
            }
            QLineEdit:hover, QLineEdit:focus { border: 3px solid #00FFFF; background-color: #263449; }
            QLineEdit:disabled { background-color: #1E293B; color: #64748B; border: 3px solid #334155; }
        """
        # Small non-italic sub-label sitting inline next to an input (e.g. "Model:",
        # "Endpoint:", "Max recalled turns:") — legible, not shrunken like desc_style.
        sublabel_style = "QLabel { color: #94A3B8; font-size: 13px; font-weight: 600; }"
        # Single shared style for every subsection header so they stay identical
        # (cyan, 15px, 700) — previously the Embeddings header drifted to grey 13px.
        section_header_style = (
            "QLabel { color: #00FFFF; font-size: 15px; font-weight: 700; "
            "font-family: 'BBH Sans Bogle', 'Segoe UI', sans-serif; padding-top: 6px; }")

        form_widget = QtWidgets.QWidget()
        form_layout = QtWidgets.QFormLayout(form_widget)
        form_layout.setSpacing(20)
        form_layout.setLabelAlignment(Qt.AlignRight)
        form_layout.setContentsMargins(20, 20, 20, 20)
        form_layout.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        form_layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        label_style = "QLabel { color: #E2E8F0; font-size: 14px; font-weight: 600; padding-right: 8px; }"

        # Store full payload toggle
        store_label = QtWidgets.QLabel("Save Full Sent Payload:")
        store_label.setStyleSheet(label_style)
        store_container = QtWidgets.QWidget()
        store_layout = QtWidgets.QVBoxLayout(store_container)
        store_layout.setContentsMargins(0, 0, 0, 0)
        store_layout.setSpacing(5)
        self.eye_store_full_payload_checkbox = QtWidgets.QCheckBox(
            "Store the exact payload (system prompt + history + tools) per seal")
        self.eye_store_full_payload_checkbox.setStyleSheet(checkbox_style)
        store_desc = _tip_label("Lets the Compliance log REPRODUCE (not just verify) each turn. "
            "Off = only the SHA-256 is kept.")
        store_desc.setWordWrap(True)
        store_desc.setStyleSheet(desc_style)
        store_layout.addWidget(self.eye_store_full_payload_checkbox)
        store_layout.addWidget(store_desc)
        form_layout.addRow(store_label, store_container)

        # Recent-uncompressed window
        recent_label = QtWidgets.QLabel("Messages Before Compress:")
        recent_label.setStyleSheet(label_style)
        recent_container = QtWidgets.QWidget()
        recent_layout = QtWidgets.QVBoxLayout(recent_container)
        recent_layout.setContentsMargins(0, 0, 0, 0)
        recent_layout.setSpacing(5)
        self.eye_recent_uncompressed_spin = QtWidgets.QSpinBox()
        self.eye_recent_uncompressed_spin.setRange(0, 1000)
        self.eye_recent_uncompressed_spin.setValue(10)
        self.eye_recent_uncompressed_spin.setStyleSheet(spin_style)
        recent_desc = _tip_label("Keep this many recent payloads uncompressed; older ones are "
            "compressed (zstd, gzip fallback) and decompressed on demand.")
        recent_desc.setWordWrap(True)
        recent_desc.setStyleSheet(desc_style)
        recent_layout.addWidget(self.eye_recent_uncompressed_spin)
        recent_layout.addWidget(recent_desc)
        form_layout.addRow(recent_label, recent_container)

        # Evidence preservation confidence threshold
        conf_label = QtWidgets.QLabel("Evidence Confidence:")
        conf_label.setStyleSheet(label_style)
        conf_container = QtWidgets.QWidget()
        conf_layout = QtWidgets.QVBoxLayout(conf_container)
        conf_layout.setContentsMargins(0, 0, 0, 0)
        conf_layout.setSpacing(5)
        self.eye_confidence_spin = QtWidgets.QDoubleSpinBox()
        self.eye_confidence_spin.setRange(0.0, 1.0)
        self.eye_confidence_spin.setSingleStep(0.05)
        self.eye_confidence_spin.setDecimals(2)
        self.eye_confidence_spin.setValue(0.70)
        self.eye_confidence_spin.setStyleSheet(spin_style)
        conf_desc = _tip_label("Minimum detector confidence (0–1) to auto-preserve a message as evidence.")
        conf_desc.setWordWrap(True)
        conf_desc.setStyleSheet(desc_style)
        conf_layout.addWidget(self.eye_confidence_spin)
        conf_layout.addWidget(conf_desc)
        form_layout.addRow(conf_label, conf_container)

        # Max context tokens + lock
        ctx_label = QtWidgets.QLabel("Max Context Tokens:")
        ctx_label.setStyleSheet(label_style)
        ctx_container = QtWidgets.QWidget()
        ctx_layout = QtWidgets.QVBoxLayout(ctx_container)
        ctx_layout.setContentsMargins(0, 0, 0, 0)
        ctx_layout.setSpacing(5)
        self.eye_max_tokens_spin = QtWidgets.QSpinBox()
        self.eye_max_tokens_spin.setRange(1000, 2000000)
        self.eye_max_tokens_spin.setSingleStep(1000)
        self.eye_max_tokens_spin.setValue(64000)
        self.eye_max_tokens_spin.setStyleSheet(spin_style)
        self.eye_lock_tokens_checkbox = QtWidgets.QCheckBox(
            "Lock — don't auto-resolve to the model's real window")
        self.eye_lock_tokens_checkbox.setStyleSheet(checkbox_style)
        ctx_desc = _tip_label("Fallback window for unknown models. Locking pins this value instead of "
            "auto-detecting the backend's real context window.")
        ctx_desc.setWordWrap(True)
        ctx_desc.setStyleSheet(desc_style)
        ctx_layout.addWidget(self.eye_max_tokens_spin)
        ctx_layout.addWidget(self.eye_lock_tokens_checkbox)
        ctx_layout.addWidget(ctx_desc)
        form_layout.addRow(ctx_label, ctx_container)

        # Max tool output chars
        tool_label = QtWidgets.QLabel("Max Tool Output Chars:")
        tool_label.setStyleSheet(label_style)
        tool_container = QtWidgets.QWidget()
        tool_layout = QtWidgets.QVBoxLayout(tool_container)
        tool_layout.setContentsMargins(0, 0, 0, 0)
        tool_layout.setSpacing(5)
        self.eye_tool_output_spin = QtWidgets.QSpinBox()
        self.eye_tool_output_spin.setRange(1000, 5000000)
        self.eye_tool_output_spin.setSingleStep(1000)
        self.eye_tool_output_spin.setValue(100000)
        self.eye_tool_output_spin.setStyleSheet(spin_style)
        tool_desc = _tip_label("Floor for how much of a single tool result is kept in the model's context "
            "(scales up with the window).")
        tool_desc.setWordWrap(True)
        tool_desc.setStyleSheet(desc_style)
        tool_layout.addWidget(self.eye_tool_output_spin)
        tool_layout.addWidget(tool_desc)
        form_layout.addRow(tool_label, tool_container)

        # --- Reasoning (Multi-Step Investigation) subsection ----------------
        reasoning_header = QtWidgets.QLabel("Reasoning (Multi-Step Investigation)")
        reasoning_header.setStyleSheet(section_header_style)
        form_layout.addRow(reasoning_header)

        # Decompose multi-part questions
        decomp_label = QtWidgets.QLabel("Question Decomposition:")
        decomp_label.setStyleSheet(label_style)
        decomp_container = QtWidgets.QWidget()
        decomp_layout = QtWidgets.QVBoxLayout(decomp_container)
        decomp_layout.setContentsMargins(0, 0, 0, 0)
        decomp_layout.setSpacing(5)
        self.eye_enable_decomposition_checkbox = QtWidgets.QCheckBox(
            "Split multi-part questions into sub-questions and correlate the answers")
        self.eye_enable_decomposition_checkbox.setStyleSheet(checkbox_style)
        decomp_desc = _tip_label("Each part is investigated to completion, then merged into one consolidated answer.")
        decomp_desc.setWordWrap(True)
        decomp_desc.setStyleSheet(desc_style)
        decomp_layout.addWidget(self.eye_enable_decomposition_checkbox)
        decomp_layout.addWidget(decomp_desc)
        form_layout.addRow(decomp_label, decomp_container)

        # Max sub-questions
        subq_label = QtWidgets.QLabel("Max Sub-Questions:")
        subq_label.setStyleSheet(label_style)
        subq_container = QtWidgets.QWidget()
        subq_layout = QtWidgets.QVBoxLayout(subq_container)
        subq_layout.setContentsMargins(0, 0, 0, 0)
        subq_layout.setSpacing(5)
        self.eye_max_subq_spin = QtWidgets.QSpinBox()
        self.eye_max_subq_spin.setRange(1, 20)
        self.eye_max_subq_spin.setValue(6)
        self.eye_max_subq_spin.setStyleSheet(spin_style)
        subq_desc = _tip_label("Upper bound on how many sub-questions a single query is split into.")
        subq_desc.setWordWrap(True)
        subq_desc.setStyleSheet(desc_style)
        subq_layout.addWidget(self.eye_max_subq_spin)
        subq_layout.addWidget(subq_desc)
        form_layout.addRow(subq_label, subq_container)

        # --- Hierarchical Investigation (verdict → narrative → sub-narrative) ---
        hier_header = QtWidgets.QLabel("Hierarchical Investigation")
        hier_header.setStyleSheet(section_header_style)
        form_layout.addRow(hier_header)

        # Enable the claim-hierarchy engine
        hier_label = QtWidgets.QLabel("Plan-Driven Hierarchy:")
        hier_label.setStyleSheet(label_style)
        hier_container = QtWidgets.QWidget()
        hier_layout = QtWidgets.QVBoxLayout(hier_container)
        hier_layout.setContentsMargins(0, 0, 0, 0)
        hier_layout.setSpacing(5)
        self.eye_enable_hierarchy_checkbox = QtWidgets.QCheckBox(
            "Plan the case as a Verdict → Narrative → Sub-narrative claim hierarchy and prove it step by step")
        self.eye_enable_hierarchy_checkbox.setStyleSheet(checkbox_style)
        hier_desc = _tip_label("The Eye builds the plan up front, seeds it onto the Narrative Map, then proves one "
            "sub-narrative at a time with the right tools — flipping each card as evidence lands. "
            "Off = the classic flat sub-question flow.")
        hier_desc.setWordWrap(True)
        hier_desc.setStyleSheet(desc_style)
        hier_layout.addWidget(self.eye_enable_hierarchy_checkbox)
        hier_layout.addWidget(hier_desc)
        form_layout.addRow(hier_label, hier_container)

        # Max narratives
        narr_label = QtWidgets.QLabel("Max Narratives:")
        narr_label.setStyleSheet(label_style)
        narr_container = QtWidgets.QWidget()
        narr_layout = QtWidgets.QVBoxLayout(narr_container)
        narr_layout.setContentsMargins(0, 0, 0, 0)
        narr_layout.setSpacing(5)
        self.eye_max_narratives_spin = QtWidgets.QSpinBox()
        self.eye_max_narratives_spin.setRange(1, 30)
        self.eye_max_narratives_spin.setValue(4)
        self.eye_max_narratives_spin.setStyleSheet(spin_style)
        narr_desc = _tip_label("Upper bound on the activities/behaviors the plan splits the verdict into.")
        narr_desc.setWordWrap(True)
        narr_desc.setStyleSheet(desc_style)
        narr_layout.addWidget(self.eye_max_narratives_spin)
        narr_layout.addWidget(narr_desc)
        form_layout.addRow(narr_label, narr_container)

        # Max sub-narratives per narrative
        subnarr_label = QtWidgets.QLabel("Max Sub-Narratives:")
        subnarr_label.setStyleSheet(label_style)
        subnarr_container = QtWidgets.QWidget()
        subnarr_layout = QtWidgets.QVBoxLayout(subnarr_container)
        subnarr_layout.setContentsMargins(0, 0, 0, 0)
        subnarr_layout.setSpacing(5)
        self.eye_max_sub_narratives_spin = QtWidgets.QSpinBox()
        self.eye_max_sub_narratives_spin.setRange(1, 20)
        self.eye_max_sub_narratives_spin.setValue(3)
        self.eye_max_sub_narratives_spin.setStyleSheet(spin_style)
        subnarr_desc = _tip_label("Upper bound on the evidence-bearing steps inside EACH narrative.")
        subnarr_desc.setWordWrap(True)
        subnarr_desc.setStyleSheet(desc_style)
        subnarr_layout.addWidget(self.eye_max_sub_narratives_spin)
        subnarr_layout.addWidget(subnarr_desc)
        form_layout.addRow(subnarr_label, subnarr_container)

        # Max iterations (overall model-call budget for one hierarchical run)
        maxiter_label = QtWidgets.QLabel("Max Iterations:")
        maxiter_label.setStyleSheet(label_style)
        maxiter_container = QtWidgets.QWidget()
        maxiter_layout = QtWidgets.QVBoxLayout(maxiter_container)
        maxiter_layout.setContentsMargins(0, 0, 0, 0)
        maxiter_layout.setSpacing(5)
        self.eye_max_iterations_spin = QtWidgets.QSpinBox()
        self.eye_max_iterations_spin.setRange(20, 2000)
        self.eye_max_iterations_spin.setSingleStep(20)
        self.eye_max_iterations_spin.setValue(300)
        self.eye_max_iterations_spin.setStyleSheet(spin_style)
        maxiter_desc = _tip_label("Upper bound on the model-call steps one investigation may use (scaled to plan size, "
            "capped here). Raise it for very large plans; each sub-narrative is still individually bounded.")
        maxiter_desc.setWordWrap(True)
        maxiter_desc.setStyleSheet(desc_style)
        maxiter_layout.addWidget(self.eye_max_iterations_spin)
        maxiter_layout.addWidget(maxiter_desc)
        form_layout.addRow(maxiter_label, maxiter_container)

        # Premise verification
        premise_label = QtWidgets.QLabel("Premise Verification:")
        premise_label.setStyleSheet(label_style)
        premise_container = QtWidgets.QWidget()
        premise_layout = QtWidgets.QVBoxLayout(premise_container)
        premise_layout.setContentsMargins(0, 0, 0, 0)
        premise_layout.setSpacing(5)
        self.eye_enable_premise_checkbox = QtWidgets.QCheckBox(
            "Prove or disprove the investigator's claims against the artifacts")
        self.eye_enable_premise_checkbox.setStyleSheet(checkbox_style)
        premise_desc = _tip_label("Treats stated facts as hypotheses; tells you when a claim is contradicted by evidence.")
        premise_desc.setWordWrap(True)
        premise_desc.setStyleSheet(desc_style)
        premise_layout.addWidget(self.eye_enable_premise_checkbox)
        premise_layout.addWidget(premise_desc)
        form_layout.addRow(premise_label, premise_container)

        # Question memory (reuse prior answers)
        qmem_label = QtWidgets.QLabel("Answer Memory:")
        qmem_label.setStyleSheet(label_style)
        qmem_container = QtWidgets.QWidget()
        qmem_layout = QtWidgets.QVBoxLayout(qmem_container)
        qmem_layout.setContentsMargins(0, 0, 0, 0)
        qmem_layout.setSpacing(5)
        self.eye_enable_question_memory_checkbox = QtWidgets.QCheckBox(
            "Remember prior answers and reuse them on related follow-ups")
        self.eye_enable_question_memory_checkbox.setStyleSheet(checkbox_style)
        qmem_desc = _tip_label("Saves each answer + its findings to the case, so related questions reuse data "
            "instead of re-querying.")
        qmem_desc.setWordWrap(True)
        qmem_desc.setStyleSheet(desc_style)
        qmem_layout.addWidget(self.eye_enable_question_memory_checkbox)
        qmem_layout.addWidget(qmem_desc)
        form_layout.addRow(qmem_label, qmem_container)

        # Prior findings to reuse
        prior_label = QtWidgets.QLabel("Prior Findings to Reuse:")
        prior_label.setStyleSheet(label_style)
        prior_container = QtWidgets.QWidget()
        prior_layout = QtWidgets.QVBoxLayout(prior_container)
        prior_layout.setContentsMargins(0, 0, 0, 0)
        prior_layout.setSpacing(5)
        self.eye_prior_findings_spin = QtWidgets.QSpinBox()
        self.eye_prior_findings_spin.setRange(0, 20)
        self.eye_prior_findings_spin.setValue(3)
        self.eye_prior_findings_spin.setStyleSheet(spin_style)
        prior_desc = _tip_label("How many recent prior-question findings are surfaced to the model for reuse "
            "(0 disables reuse).")
        prior_desc.setWordWrap(True)
        prior_desc.setStyleSheet(desc_style)
        prior_layout.addWidget(self.eye_prior_findings_spin)
        prior_layout.addWidget(prior_desc)
        form_layout.addRow(prior_label, prior_container)

        # --- Resilience subsection (v0.11.2): Gemini 500s, big questions, big data ---
        resilience_header = QtWidgets.QLabel("Resilience (Large Questions & Data)")
        resilience_header.setStyleSheet(section_header_style)
        form_layout.addRow(resilience_header)

        # Model retry attempts (transient 500 backoff)
        retry_label = QtWidgets.QLabel("Model Retry Attempts:")
        retry_label.setStyleSheet(label_style)
        retry_container = QtWidgets.QWidget()
        retry_layout = QtWidgets.QVBoxLayout(retry_container)
        retry_layout.setContentsMargins(0, 0, 0, 0)
        retry_layout.setSpacing(5)
        self.eye_model_retry_spin = QtWidgets.QSpinBox()
        self.eye_model_retry_spin.setRange(1, 6)
        self.eye_model_retry_spin.setValue(3)
        self.eye_model_retry_spin.setStyleSheet(spin_style)
        retry_desc = _tip_label("Attempts (with exponential backoff) when the provider returns a transient error "
            "such as a Gemini 500/INTERNAL. 1 = no retry.")
        retry_desc.setWordWrap(True)
        retry_desc.setStyleSheet(desc_style)
        retry_layout.addWidget(self.eye_model_retry_spin)
        retry_layout.addWidget(retry_desc)
        form_layout.addRow(retry_label, retry_container)

        # Auto-segment big questions
        seg_label = QtWidgets.QLabel("Auto-Segment Big Questions:")
        seg_label.setStyleSheet(label_style)
        seg_container = QtWidgets.QWidget()
        seg_layout = QtWidgets.QVBoxLayout(seg_container)
        seg_layout.setContentsMargins(0, 0, 0, 0)
        seg_layout.setSpacing(5)
        self.eye_auto_segment_checkbox = QtWidgets.QCheckBox(
            "Let the Eye (LLM) break a big/complex question into focused logical sub-questions")
        self.eye_auto_segment_checkbox.setStyleSheet(checkbox_style)
        seg_desc = _tip_label("The model decides the split along logical boundaries (artifacts, time ranges, "
            "entities, claims) and works each in turn, then consolidates. Off = split only "
            "genuinely multi-part questions. (No character-length rule.)")
        seg_desc.setWordWrap(True)
        seg_desc.setStyleSheet(desc_style)
        seg_layout.addWidget(self.eye_auto_segment_checkbox)
        seg_layout.addWidget(seg_desc)
        form_layout.addRow(seg_label, seg_container)

        # Auto map-reduce big data reads
        mr_label = QtWidgets.QLabel("Auto Map-Reduce Big Data:")
        mr_label.setStyleSheet(label_style)
        mr_container = QtWidgets.QWidget()
        mr_layout = QtWidgets.QVBoxLayout(mr_container)
        mr_layout.setContentsMargins(0, 0, 0, 0)
        mr_layout.setSpacing(5)
        self.eye_auto_mapreduce_checkbox = QtWidgets.QCheckBox(
            "Analyze very large query results in full via sealed map-reduce segments")
        self.eye_auto_mapreduce_checkbox.setStyleSheet(checkbox_style)
        self.eye_auto_mapreduce_rows_spin = QtWidgets.QSpinBox()
        self.eye_auto_mapreduce_rows_spin.setRange(100, 1000000)
        self.eye_auto_mapreduce_rows_spin.setSingleStep(100)
        self.eye_auto_mapreduce_rows_spin.setValue(1500)
        self.eye_auto_mapreduce_rows_spin.setStyleSheet(spin_style)
        mr_desc = _tip_label("A query returning at least this many rows is auto-divided and analyzed in full "
            "(every segment sealed in the Compliance log) instead of sampled.")
        mr_desc.setWordWrap(True)
        mr_desc.setStyleSheet(desc_style)
        mr_layout.addWidget(self.eye_auto_mapreduce_checkbox)
        mr_layout.addWidget(self.eye_auto_mapreduce_rows_spin)
        mr_layout.addWidget(mr_desc)
        form_layout.addRow(mr_label, mr_container)

        # --- Reasoning transparency & tuning subsection (v0.11.3) ---
        rtune_header = QtWidgets.QLabel("Reasoning Transparency & Tuning")
        rtune_header.setStyleSheet(section_header_style)
        form_layout.addRow(rtune_header)

        # Reasoning trace (why each sub-question + why each conclusion)
        rtrace_label = QtWidgets.QLabel("Reasoning Trace:")
        rtrace_label.setStyleSheet(label_style)
        rtrace_container = QtWidgets.QWidget()
        rtrace_layout = QtWidgets.QVBoxLayout(rtrace_container)
        rtrace_layout.setContentsMargins(0, 0, 0, 0)
        rtrace_layout.setSpacing(5)
        self.eye_reasoning_trace_checkbox = QtWidgets.QCheckBox(
            "Record WHY each sub-question was created and WHY each conclusion follows from its evidence")
        self.eye_reasoning_trace_checkbox.setStyleSheet(checkbox_style)
        rtrace_desc = _tip_label("After a decomposed question, a sealed pass captures the decomposition + per-conclusion "
            "rationale (with evidence refs) and shows it in the Compliance window.")
        rtrace_desc.setWordWrap(True)
        rtrace_desc.setStyleSheet(desc_style)
        rtrace_layout.addWidget(self.eye_reasoning_trace_checkbox)
        rtrace_layout.addWidget(rtrace_desc)
        form_layout.addRow(rtrace_label, rtrace_container)

        # Answer temperature
        atemp_label = QtWidgets.QLabel("Answer Temperature:")
        atemp_label.setStyleSheet(label_style)
        atemp_container = QtWidgets.QWidget()
        atemp_layout = QtWidgets.QVBoxLayout(atemp_container)
        atemp_layout.setContentsMargins(0, 0, 0, 0)
        atemp_layout.setSpacing(5)
        self.eye_answer_temp_spin = QtWidgets.QDoubleSpinBox()
        self.eye_answer_temp_spin.setRange(0.0, 2.0)
        self.eye_answer_temp_spin.setSingleStep(0.1)
        self.eye_answer_temp_spin.setValue(0.2)
        self.eye_answer_temp_spin.setStyleSheet(spin_style)
        atemp_desc = _tip_label("Sampling temperature for investigative/synthesis answers. Lower = more deterministic, "
            "evidence-faithful output (0.2 recommended for forensics).")
        atemp_desc.setWordWrap(True)
        atemp_desc.setStyleSheet(desc_style)
        atemp_layout.addWidget(self.eye_answer_temp_spin)
        atemp_layout.addWidget(atemp_desc)
        form_layout.addRow(atemp_label, atemp_container)

        # Planning temperature
        ptemp_label = QtWidgets.QLabel("Planning Temperature:")
        ptemp_label.setStyleSheet(label_style)
        ptemp_container = QtWidgets.QWidget()
        ptemp_layout = QtWidgets.QVBoxLayout(ptemp_container)
        ptemp_layout.setContentsMargins(0, 0, 0, 0)
        ptemp_layout.setSpacing(5)
        self.eye_planning_temp_spin = QtWidgets.QDoubleSpinBox()
        self.eye_planning_temp_spin.setRange(0.0, 2.0)
        self.eye_planning_temp_spin.setSingleStep(0.1)
        self.eye_planning_temp_spin.setValue(0.0)
        self.eye_planning_temp_spin.setStyleSheet(spin_style)
        ptemp_desc = _tip_label("Temperature for the planning + reasoning-trace passes. Near-zero for repeatable "
            "decomposition.")
        ptemp_desc.setWordWrap(True)
        ptemp_desc.setStyleSheet(desc_style)
        ptemp_layout.addWidget(self.eye_planning_temp_spin)
        ptemp_layout.addWidget(ptemp_desc)
        form_layout.addRow(ptemp_label, ptemp_container)

        # RAG top-k
        ragk_label = QtWidgets.QLabel("Knowledge Chunks (RAG top-k):")
        ragk_label.setStyleSheet(label_style)
        ragk_container = QtWidgets.QWidget()
        ragk_layout = QtWidgets.QVBoxLayout(ragk_container)
        ragk_layout.setContentsMargins(0, 0, 0, 0)
        ragk_layout.setSpacing(5)
        self.eye_rag_topk_spin = QtWidgets.QSpinBox()
        self.eye_rag_topk_spin.setRange(1, 20)
        self.eye_rag_topk_spin.setValue(5)
        self.eye_rag_topk_spin.setStyleSheet(spin_style)
        ragk_desc = _tip_label("Max ranked knowledge-base chunks retrieved per query (semantic when an embedding "
            "server is present, otherwise the built-in lexical ranker) beyond keyword-mapped docs.")
        ragk_desc.setWordWrap(True)
        ragk_desc.setStyleSheet(desc_style)
        ragk_layout.addWidget(self.eye_rag_topk_spin)
        ragk_layout.addWidget(ragk_desc)
        form_layout.addRow(ragk_label, ragk_container)

        # Sub-question-aware RAG
        ragsq_label = QtWidgets.QLabel("Sub-Question Knowledge:")
        ragsq_label.setStyleSheet(label_style)
        ragsq_container = QtWidgets.QWidget()
        ragsq_layout = QtWidgets.QVBoxLayout(ragsq_container)
        ragsq_layout.setContentsMargins(0, 0, 0, 0)
        ragsq_layout.setSpacing(5)
        self.eye_rag_subq_checkbox = QtWidgets.QCheckBox(
            "Retrieve targeted knowledge for each sub-question (not just the main query)")
        self.eye_rag_subq_checkbox.setStyleSheet(checkbox_style)
        ragsq_desc = _tip_label("After decomposition, each sub-question pulls its own artifact knowledge so multi-part "
            "questions aren't limited to the main query's matches.")
        ragsq_desc.setWordWrap(True)
        ragsq_desc.setStyleSheet(desc_style)
        ragsq_layout.addWidget(self.eye_rag_subq_checkbox)
        ragsq_layout.addWidget(ragsq_desc)
        form_layout.addRow(ragsq_label, ragsq_container)

        # Conversation memory — sliding window size (turns kept verbatim)
        winturns_label = QtWidgets.QLabel("Conversation Window (turns):")
        winturns_label.setStyleSheet(label_style)
        winturns_container = QtWidgets.QWidget()
        winturns_layout = QtWidgets.QVBoxLayout(winturns_container)
        winturns_layout.setContentsMargins(0, 0, 0, 0)
        winturns_layout.setSpacing(5)
        self.eye_history_window_spin = QtWidgets.QSpinBox()
        self.eye_history_window_spin.setRange(1, 50)
        self.eye_history_window_spin.setValue(5)
        self.eye_history_window_spin.setStyleSheet(spin_style)
        winturns_desc = _tip_label("Most-recent turns kept VERBATIM (the sliding window). Older non-evidence turns are "
            "folded into a rolling summary; evidence/pinned turns and the first turn are always kept.")
        winturns_desc.setWordWrap(True)
        winturns_desc.setStyleSheet(desc_style)
        winturns_layout.addWidget(self.eye_history_window_spin)
        winturns_layout.addWidget(winturns_desc)
        form_layout.addRow(winturns_label, winturns_container)

        # Conversation memory — summarization buffer toggle
        sumbuf_label = QtWidgets.QLabel("Summarization Buffer:")
        sumbuf_label.setStyleSheet(label_style)
        sumbuf_container = QtWidgets.QWidget()
        sumbuf_layout = QtWidgets.QVBoxLayout(sumbuf_container)
        sumbuf_layout.setContentsMargins(0, 0, 0, 0)
        sumbuf_layout.setSpacing(5)
        self.eye_summary_buffer_checkbox = QtWidgets.QCheckBox(
            "Summarize older turns before dropping them (Stage 1)")
        self.eye_summary_buffer_checkbox.setStyleSheet(checkbox_style)
        sumbuf_desc = _tip_label("When the window fills, fold older turns into a rolling summary first; the "
            "sliding-window drop (Stage 2) is the hard floor when even that won't fit.")
        sumbuf_desc.setWordWrap(True)
        sumbuf_desc.setStyleSheet(desc_style)
        sumbuf_layout.addWidget(self.eye_summary_buffer_checkbox)
        sumbuf_layout.addWidget(sumbuf_desc)
        form_layout.addRow(sumbuf_label, sumbuf_container)

        # Conversation memory — long-term recall toggle + top-k
        recall_label = QtWidgets.QLabel("Conversation Recall:")
        recall_label.setStyleSheet(label_style)
        recall_container = QtWidgets.QWidget()
        recall_layout = QtWidgets.QVBoxLayout(recall_container)
        recall_layout.setContentsMargins(0, 0, 0, 0)
        recall_layout.setSpacing(5)
        self.eye_conversation_recall_checkbox = QtWidgets.QCheckBox(
            "Recall earlier (summarized / slid-out) turns relevant to the query")
        self.eye_conversation_recall_checkbox.setStyleSheet(checkbox_style)
        recall_topk_row = QtWidgets.QHBoxLayout()
        recall_topk_row.setContentsMargins(0, 0, 0, 0)
        recall_topk_inner_label = QtWidgets.QLabel("Max recalled turns:")
        recall_topk_inner_label.setStyleSheet(sublabel_style)
        self.eye_conversation_recall_topk_spin = QtWidgets.QSpinBox()
        self.eye_conversation_recall_topk_spin.setRange(1, 20)
        self.eye_conversation_recall_topk_spin.setValue(3)
        self.eye_conversation_recall_topk_spin.setStyleSheet(spin_style)
        recall_topk_row.addWidget(recall_topk_inner_label)
        recall_topk_row.addWidget(self.eye_conversation_recall_topk_spin)
        recall_topk_row.addStretch()
        recall_desc = _tip_label("Long-term memory: retrieve specific older turns by relevance and inject a "
            "'Recalled Earlier Conversation' block, so nothing is truly lost when the window fills.")
        recall_desc.setWordWrap(True)
        recall_desc.setStyleSheet(desc_style)
        recall_layout.addWidget(self.eye_conversation_recall_checkbox)
        recall_layout.addLayout(recall_topk_row)
        recall_layout.addWidget(recall_desc)
        form_layout.addRow(recall_label, recall_container)

        # --- Semantic retrieval (embeddings) subsection ---
        emb_header = QtWidgets.QLabel("Semantic Retrieval (Embeddings)")
        emb_header.setStyleSheet(section_header_style)
        form_layout.addRow(emb_header)

        emb_label = QtWidgets.QLabel("Embedding Server:")
        emb_label.setStyleSheet(label_style)
        emb_container = QtWidgets.QWidget()
        emb_layout = QtWidgets.QVBoxLayout(emb_container)
        emb_layout.setContentsMargins(0, 0, 0, 0)
        emb_layout.setSpacing(5)
        self.eye_embedding_enabled_checkbox = QtWidgets.QCheckBox(
            "Enable embedding-backed semantic retrieval (requires a reachable server, e.g. Ollama)")
        self.eye_embedding_enabled_checkbox.setStyleSheet(checkbox_style)
        emb_model_row = QtWidgets.QHBoxLayout()
        emb_model_row.setContentsMargins(0, 0, 0, 0)
        emb_model_lbl = QtWidgets.QLabel("Model:")
        emb_model_lbl.setStyleSheet(sublabel_style)
        self.eye_embedding_model_input = QtWidgets.QLineEdit()
        self.eye_embedding_model_input.setPlaceholderText("nomic-embed-text")
        self.eye_embedding_model_input.setStyleSheet(input_style)
        emb_model_row.addWidget(emb_model_lbl)
        emb_model_row.addWidget(self.eye_embedding_model_input)
        emb_ep_row = QtWidgets.QHBoxLayout()
        emb_ep_row.setContentsMargins(0, 0, 0, 0)
        emb_ep_lbl = QtWidgets.QLabel("Endpoint:")
        emb_ep_lbl.setStyleSheet(sublabel_style)
        self.eye_embedding_endpoint_input = QtWidgets.QLineEdit()
        self.eye_embedding_endpoint_input.setPlaceholderText("http://localhost:11434")
        self.eye_embedding_endpoint_input.setStyleSheet(input_style)
        emb_ep_row.addWidget(emb_ep_lbl)
        emb_ep_row.addWidget(self.eye_embedding_endpoint_input)
        self.eye_embedding_index_evidence_checkbox = QtWidgets.QCheckBox(
            "Build a per-case semantic index over forensic data (enables semantic_search_artifacts)")
        self.eye_embedding_index_evidence_checkbox.setStyleSheet(checkbox_style)
        emb_desc = _tip_label("Optional. When off (or the server is unreachable) the Eye uses the built-in BM25 "
            "lexical ranker — Cloud/CLI deployments are unaffected. Semantic search is a DISCOVERY "
            "aid; exact SQL stays authoritative for counts, timelines, and completeness.")
        emb_desc.setWordWrap(True)
        emb_desc.setStyleSheet(desc_style)
        emb_layout.addWidget(self.eye_embedding_enabled_checkbox)
        emb_layout.addLayout(emb_model_row)
        emb_layout.addLayout(emb_ep_row)
        emb_layout.addWidget(self.eye_embedding_index_evidence_checkbox)
        emb_layout.addWidget(emb_desc)
        form_layout.addRow(emb_label, emb_container)

        layout.addWidget(form_widget)

        # Advanced context / token-budget dialog (existing Eye dialog).
        self.eye_advanced_ctx_btn = QtWidgets.QPushButton("Advanced Context & Token Budget…")
        self.eye_advanced_ctx_btn.setStyleSheet(btn_style)
        self.eye_advanced_ctx_btn.clicked.connect(self._open_eye_context_dialog)
        adv_row = QtWidgets.QHBoxLayout()
        adv_row.addStretch()
        adv_row.addWidget(self.eye_advanced_ctx_btn)
        layout.addLayout(adv_row)

        layout.addStretch()

        # Disable native controls if the helper module could not be imported
        # (the launcher buttons have their own import guards).
        if read_eye_ai_settings is None or write_eye_ai_settings is None:
            for w in (self.eye_store_full_payload_checkbox, self.eye_recent_uncompressed_spin,
                      self.eye_confidence_spin, self.eye_max_tokens_spin,
                      self.eye_lock_tokens_checkbox, self.eye_tool_output_spin,
                      self.eye_enable_decomposition_checkbox, self.eye_max_subq_spin,
                      self.eye_enable_hierarchy_checkbox, self.eye_max_narratives_spin,
                      self.eye_max_sub_narratives_spin, self.eye_max_iterations_spin,
                      self.eye_enable_premise_checkbox, self.eye_enable_question_memory_checkbox,
                      self.eye_prior_findings_spin,
                      self.eye_model_retry_spin, self.eye_auto_segment_checkbox,
                      self.eye_auto_mapreduce_checkbox,
                      self.eye_auto_mapreduce_rows_spin,
                      self.eye_reasoning_trace_checkbox, self.eye_answer_temp_spin,
                      self.eye_planning_temp_spin, self.eye_rag_topk_spin,
                      self.eye_rag_subq_checkbox, self.eye_history_window_spin,
                      self.eye_summary_buffer_checkbox, self.eye_conversation_recall_checkbox,
                      self.eye_conversation_recall_topk_spin,
                      self.eye_embedding_enabled_checkbox, self.eye_embedding_model_input,
                      self.eye_embedding_endpoint_input, self.eye_embedding_index_evidence_checkbox):
                w.setEnabled(False)
            info.setText("Eye AI settings module unavailable (config.eye_ai_settings could not be imported).")

        # Long checkbox texts wrap (see _wrap_checkbox_text), so the page is
        # never wider than the window.
        check_text_style = ("QLabel { color: #E2E8F0; font-size: 13px; font-weight: 600;"
                            " font-family: 'Segoe UI', sans-serif; background: transparent; }"
                            " QLabel:disabled { color: #64748B; }")
        for cb in form_widget.findChildren(QtWidgets.QCheckBox):
            _wrap_checkbox_text(cb, check_text_style)
        # A number does not need the full width of a wide window.
        for sb in form_widget.findChildren(QtWidgets.QAbstractSpinBox):
            sb.setMaximumWidth(360)

        # Wrap the (tall) settings stack in a scroll area so every setting stays
        # reachable on short windows instead of being clipped/collapsed.
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(panel)
        # Scroll bars: the app-wide CrowEyeStyles.SCROLLBAR_STYLE.
        scroll.setStyleSheet("QScrollArea{border:none;background:#0F172A;}")
        scroll.viewport().setStyleSheet("background:#0F172A;")
        return scroll

    def _open_eye_onboarding(self):
        """Launch the existing Eye OnboardingWizard (backend / model / API key)."""
        try:
            from eye.services.config_manager import ConfigManager
            from eye.services.credential_manager import CredentialManager
            from eye.ui.onboarding_wizard import OnboardingWizard
        except Exception as e:
            QMessageBox.warning(self, "Eye AI", f"Eye onboarding is unavailable:\n{e}")
            return
        try:
            cm = ConfigManager()
            start = "backend" if cm.is_configured() else None
            wizard = OnboardingWizard(cm, CredentialManager(), None, self, start_step=start)
            wizard.exec_()
            self.load_settings()  # refresh backend label + any changed values
        except Exception as e:
            QMessageBox.critical(self, "Eye AI", f"Failed to open onboarding wizard:\n{e}")

    def _open_eye_context_dialog(self):
        """Launch the existing Eye ContextWindowSettingsDialog (advanced tuning)."""
        try:
            from eye.services.context_window_config_manager import ContextWindowConfigManager
            from eye.services.config_manager import ConfigManager
            from eye.ui.settings_dialog import ContextWindowSettingsDialog
        except Exception as e:
            QMessageBox.warning(self, "Eye AI", f"Advanced context settings are unavailable:\n{e}")
            return
        try:
            backend = ""
            try:
                backend = ConfigManager().load_config().get("backend", "") or ""
            except Exception:
                pass
            dlg = ContextWindowSettingsDialog(ContextWindowConfigManager(), backend, self)
            dlg.exec_()
            self.load_settings()
        except Exception as e:
            QMessageBox.critical(self, "Eye AI", f"Failed to open advanced context settings:\n{e}")

    def _load_semantic_mappings(self):
        """Load semantic mappings from file."""
        if not self.semantic_manager:
            return
        
        # Get user's home directory
        home_dir = Path.home()
        crow_eye_dir = home_dir / ".crow_eye"
        mappings_file = crow_eye_dir / "semantic_mappings.json"
        
        # Create directory if it doesn't exist
        crow_eye_dir.mkdir(exist_ok=True)
        
        # Load from file if it exists
        if mappings_file.exists():
            try:
                self.semantic_manager.load_from_file(mappings_file)
            except Exception as e:
                print(f"Error loading semantic mappings: {e}")
    
    def load_semantic_mappings_table(self):
        """Load semantic mappings and advanced rules into the table with 9 columns."""
        if not self.semantic_manager:
            return
        
        self.semantic_table.setRowCount(0)
        
        # Get all global mappings (simple)
        mappings = self.semantic_manager.get_all_mappings(scope="global")
        
        # Get all global rules (advanced with AND/OR logic)
        rules = self.semantic_manager.get_rules(scope="global")
        
        print(f"[Settings] Loading {len(mappings)} simple mappings and {len(rules)} advanced rules")
        
        # Categorize mappings
        categories = {
            'user_activity': [],
            'system_events': [],
            'process_execution': [],
            'other': []
        }
        
        for mapping in mappings:
            # Determine category based on source and semantic value
            if 'Login' in mapping.semantic_value or 'Logoff' in mapping.semantic_value or 'Session' in mapping.semantic_value:
                categories['user_activity'].append(mapping)
            elif 'System' in mapping.semantic_value or 'Shutdown' in mapping.semantic_value or 'Startup' in mapping.semantic_value:
                categories['system_events'].append(mapping)
            elif 'Process' in mapping.semantic_value:
                categories['process_execution'].append(mapping)
            else:
                categories['other'].append(mapping)
        
        # Add mappings to table by category
        category_names = {
            'user_activity': 'User Activity',
            'system_events': 'System Events',
            'process_execution': 'Process Execution',
            'other': 'Other'
        }
        
        # Add simple mappings first
        for category_key, category_mappings in categories.items():
            if not category_mappings:
                continue
            
            for mapping in category_mappings:
                row = self.semantic_table.rowCount()
                self.semantic_table.insertRow(row)
                
                # Type (Simple - green)
                type_item = QtWidgets.QTableWidgetItem("Simple")
                type_item.setForeground(QtGui.QColor("#10B981"))
                type_item.setData(Qt.UserRole, mapping)  # Store mapping object
                type_item.setData(Qt.UserRole + 1, "simple")  # Store type
                self.semantic_table.setItem(row, 0, type_item)
                
                # Category
                category_item = QtWidgets.QTableWidgetItem(category_names[category_key])
                self.semantic_table.setItem(row, 1, category_item)
                
                # Name (Source.Field)
                name_item = QtWidgets.QTableWidgetItem(f"{mapping.source}.{mapping.field}")
                self.semantic_table.setItem(row, 2, name_item)
                
                # Logic (N/A for simple)
                logic_item = QtWidgets.QTableWidgetItem("-")
                logic_item.setForeground(QtGui.QColor("#64748B"))
                self.semantic_table.setItem(row, 3, logic_item)
                
                # Conditions/Value
                value_item = QtWidgets.QTableWidgetItem(f"= {mapping.technical_value}")
                self.semantic_table.setItem(row, 4, value_item)
                
                # Semantic Value (cyan)
                semantic_item = QtWidgets.QTableWidgetItem(mapping.semantic_value)
                semantic_item.setForeground(QtGui.QColor("#00FFFF"))
                self.semantic_table.setItem(row, 5, semantic_item)
                
                # Severity
                severity = mapping.severity if hasattr(mapping, 'severity') else 'info'
                severity_item = QtWidgets.QTableWidgetItem(severity)
                severity_colors = {"info": "#3B82F6", "low": "#10B981", "medium": "#F59E0B", "high": "#EF4444", "critical": "#DC2626"}
                severity_item.setForeground(QtGui.QColor(severity_colors.get(severity, "#64748B")))
                self.semantic_table.setItem(row, 6, severity_item)
                
                # Feathers
                feather_item = QtWidgets.QTableWidgetItem(mapping.source)
                self.semantic_table.setItem(row, 7, feather_item)
                
                # Description
                desc_item = QtWidgets.QTableWidgetItem(mapping.description if hasattr(mapping, 'description') else '')
                self.semantic_table.setItem(row, 8, desc_item)
        
        # Add advanced rules
        for rule in rules:
            row = self.semantic_table.rowCount()
            self.semantic_table.insertRow(row)
            
            # Type (Advanced - cyan bold)
            type_item = QtWidgets.QTableWidgetItem("Advanced")
            type_item.setForeground(QtGui.QColor("#00FFFF"))
            font = type_item.font()
            font.setBold(True)
            type_item.setFont(font)
            type_item.setData(Qt.UserRole, rule)  # Store rule object
            type_item.setData(Qt.UserRole + 1, "advanced")  # Store type
            self.semantic_table.setItem(row, 0, type_item)
            
            # Category (determine from conditions)
            category = "Advanced Rule"
            if hasattr(rule, 'conditions') and rule.conditions:
                first_feather = rule.conditions[0].feather_id if rule.conditions else ""
                if "Security" in first_feather:
                    category = "User Activity"
                elif "System" in first_feather:
                    category = "System Events"
                elif "Prefetch" in first_feather or "Process" in first_feather:
                    category = "Process Execution"
            category_item = QtWidgets.QTableWidgetItem(category)
            self.semantic_table.setItem(row, 1, category_item)
            
            # Name (rule name - bold)
            name_item = QtWidgets.QTableWidgetItem(rule.name)
            name_item.setFont(font)
            self.semantic_table.setItem(row, 2, name_item)
            
            # Logic (AND/OR with color)
            logic_item = QtWidgets.QTableWidgetItem(rule.logic_operator)
            logic_color = "#10B981" if rule.logic_operator == "AND" else "#F59E0B"
            logic_item.setForeground(QtGui.QColor(logic_color))
            logic_item.setFont(font)
            self.semantic_table.setItem(row, 3, logic_item)
            
            # Conditions (detailed format with tooltip)
            conditions_parts = []
            for c in rule.conditions:
                op_symbol = {"equals": "=", "contains": "~", "wildcard": "*", "regex": "≈"}.get(c.operator, "=")
                conditions_parts.append(f"{c.feather_id}.{c.field_name}{op_symbol}{c.value}")
            conditions_str = f" {rule.logic_operator} ".join(conditions_parts)
            conditions_item = QtWidgets.QTableWidgetItem(conditions_str)
            conditions_item.setToolTip(f"Conditions ({len(rule.conditions)}):\n" + "\n".join([f"• {c.feather_id}.{c.field_name} {c.operator} '{c.value}'" for c in rule.conditions]))
            self.semantic_table.setItem(row, 4, conditions_item)
            
            # Semantic Value (cyan bold)
            semantic_item = QtWidgets.QTableWidgetItem(rule.semantic_value)
            semantic_item.setForeground(QtGui.QColor("#00FFFF"))
            semantic_item.setFont(font)
            self.semantic_table.setItem(row, 5, semantic_item)
            
            # Severity (color-coded)
            severity = rule.severity if hasattr(rule, 'severity') else 'info'
            severity_item = QtWidgets.QTableWidgetItem(severity)
            severity_colors = {"info": "#3B82F6", "low": "#10B981", "medium": "#F59E0B", "high": "#EF4444", "critical": "#DC2626"}
            severity_item.setForeground(QtGui.QColor(severity_colors.get(severity, "#64748B")))
            severity_item.setFont(font)
            self.semantic_table.setItem(row, 6, severity_item)
            
            # Feathers (unique list)
            feathers = set([c.feather_id for c in rule.conditions])
            feathers_str = ", ".join(sorted(feathers))
            feather_item = QtWidgets.QTableWidgetItem(feathers_str)
            self.semantic_table.setItem(row, 7, feather_item)
            
            # Description
            desc_item = QtWidgets.QTableWidgetItem(rule.description if hasattr(rule, 'description') else '')
            self.semantic_table.setItem(row, 8, desc_item)
        
        print(f"[Settings] Table now has {self.semantic_table.rowCount()} rows")
    
    def add_semantic_mapping(self):
        """Add a new semantic mapping using the advanced dialog."""
        if not self.semantic_manager:
            return
        
        # Use the advanced SemanticMappingDialog if available
        if AdvancedSemanticMappingDialog:
            dialog = AdvancedSemanticMappingDialog(
                parent=self,
                mapping=None,
                scope='global',
                wing_id=None,
                mode='simple'  # Default to simple, user can switch to advanced
            )
            
            if dialog.exec_() == QtWidgets.QDialog.Accepted:
                # Check if it's an advanced rule or simple mapping
                rule = dialog.get_rule()
                
                if rule and len(rule.conditions) > 0:
                    # Advanced rule with conditions
                    self.semantic_manager.add_rule(rule)
                else:
                    # Simple mapping
                    mapping_data = dialog.get_mapping()
                    if mapping_data:
                        mapping = SemanticMapping(
                            source=mapping_data.get('source', ''),
                            field=mapping_data.get('field', ''),
                            technical_value=mapping_data.get('technical_value', ''),
                            semantic_value=mapping_data.get('semantic_value', ''),
                            description=mapping_data.get('description', ''),
                            scope='global'
                        )
                        self.semantic_manager.add_mapping(mapping)
                
                self.load_semantic_mappings_table()
        else:
            # Fallback to simple dialog
            dialog = SimpleSemanticMappingDialog(self)
            if dialog.exec_() == QtWidgets.QDialog.Accepted:
                mapping_data = dialog.get_mapping_data()
                
                mapping = SemanticMapping(
                    source=mapping_data['source'],
                    field=mapping_data['field'],
                    technical_value=mapping_data['technical_value'],
                    semantic_value=mapping_data['semantic_value'],
                    description=mapping_data.get('description', ''),
                    scope='global'
                )
                
                self.semantic_manager.add_mapping(mapping)
                self.load_semantic_mappings_table()
    
    def edit_semantic_mapping(self):
        """Edit the selected semantic mapping or advanced rule using the advanced dialog."""
        if not self.semantic_manager:
            return
        
        selected_rows = self.semantic_table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(self, "No Selection", "Please select a mapping or rule to edit.")
            return
        
        row = selected_rows[0].row()
        type_item = self.semantic_table.item(row, 0)
        item_data = type_item.data(Qt.UserRole)
        item_type = type_item.data(Qt.UserRole + 1)  # "simple" or "advanced"
        
        if not item_data:
            return
        
        # Use the advanced SemanticMappingDialog if available
        if AdvancedSemanticMappingDialog:
            if item_type == "advanced":
                # Editing an advanced rule
                dialog = AdvancedSemanticMappingDialog(
                    parent=self,
                    mapping=None,
                    scope='global',
                    wing_id=None,
                    mode='advanced',
                    rule=item_data  # Pass the rule object
                )
                
                if dialog.exec_() == QtWidgets.QDialog.Accepted:
                    # Remove old rule
                    self.semantic_manager.remove_rule(item_data.name, scope='global')
                    
                    # Add new rule
                    new_rule = dialog.get_rule()
                    if new_rule:
                        self.semantic_manager.add_rule(new_rule)
                    
                    self.load_semantic_mappings_table()
            else:
                # Editing a simple mapping
                mapping = item_data
                mapping_dict = {
                    'source': mapping.source,
                    'field': mapping.field,
                    'technical_value': mapping.technical_value,
                    'semantic_value': mapping.semantic_value,
                    'description': mapping.description or ''
                }
                
                dialog = AdvancedSemanticMappingDialog(
                    parent=self,
                    mapping=mapping_dict,
                    scope='global',
                    wing_id=None,
                    mode='simple'
                )
                
                if dialog.exec_() == QtWidgets.QDialog.Accepted:
                    # Remove old mapping
                    self.semantic_manager.remove_mapping(
                        mapping.source, mapping.field, mapping.technical_value, scope='global'
                    )
                    
                    # Check if it's an advanced rule or simple mapping
                    rule = dialog.get_rule()
                    
                    if rule and len(rule.conditions) > 0:
                        # Advanced rule with conditions
                        self.semantic_manager.add_rule(rule)
                    else:
                        # Simple mapping
                        mapping_data = dialog.get_mapping()
                        if mapping_data:
                            new_mapping = SemanticMapping(
                                source=mapping_data.get('source', ''),
                                field=mapping_data.get('field', ''),
                                technical_value=mapping_data.get('technical_value', ''),
                                semantic_value=mapping_data.get('semantic_value', ''),
                                description=mapping_data.get('description', ''),
                                scope='global'
                            )
                            self.semantic_manager.add_mapping(new_mapping)
                    
                    self.load_semantic_mappings_table()
        else:
            # Fallback to simple dialog (only for simple mappings)
            if item_type == "advanced":
                QMessageBox.warning(self, "Not Supported", "Advanced rule editing requires the advanced dialog.")
                return
            
            mapping = item_data
            dialog = SimpleSemanticMappingDialog(self, mapping)
            if dialog.exec_() == QtWidgets.QDialog.Accepted:
                mapping_data = dialog.get_mapping_data()
                
                # Remove old mapping
                self.semantic_manager.remove_mapping(
                    mapping.source, mapping.field, mapping.technical_value, scope='global'
                )
                
                # Add updated mapping
                new_mapping = SemanticMapping(
                    source=mapping_data['source'],
                    field=mapping_data['field'],
                    technical_value=mapping_data['technical_value'],
                    semantic_value=mapping_data['semantic_value'],
                    description=mapping_data.get('description', ''),
                    scope='global'
                )
                
                self.semantic_manager.add_mapping(new_mapping)
                self.load_semantic_mappings_table()
    
    def delete_semantic_mapping(self):
        """Delete the selected semantic mapping or advanced rule."""
        if not self.semantic_manager:
            return
        
        selected_rows = self.semantic_table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.warning(self, "No Selection", "Please select a mapping or rule to delete.")
            return
        
        row = selected_rows[0].row()
        type_item = self.semantic_table.item(row, 0)
        item_data = type_item.data(Qt.UserRole)
        item_type = type_item.data(Qt.UserRole + 1)  # "simple" or "advanced"
        
        if not item_data:
            return
        
        # Confirm deletion
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Delete Mapping")
        
        if item_type == "advanced":
            msg_box.setText(f"Delete advanced rule '{item_data.name}'?")
        else:
            msg_box.setText(f"Delete mapping for {item_data.source}.{item_data.field} = {item_data.technical_value}?")
        
        msg_box.setIcon(QMessageBox.Question)
        msg_box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        msg_box.setDefaultButton(QMessageBox.No)
        apply_theme(msg_box)
        
        if msg_box.exec_() == QMessageBox.Yes:
            if item_type == "advanced":
                # Delete advanced rule
                self.semantic_manager.remove_rule(item_data.name, scope='global')
            else:
                # Delete simple mapping
                self.semantic_manager.remove_mapping(
                    item_data.source, item_data.field, item_data.technical_value, scope='global'
                )
            self.load_semantic_mappings_table()
    
    def import_semantic_mappings(self):
        """Import semantic mappings from a JSON file."""
        if not self.semantic_manager:
            return
        
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Semantic Mappings",
            "",
            "JSON Files (*.json);;All Files (*)"
        )
        
        if file_path:
            try:
                self.semantic_manager.load_from_file(Path(file_path))
                self.load_semantic_mappings_table()
                
                QMessageBox.information(
                    self,
                    "Import Successful",
                    "Semantic mappings imported successfully."
                )
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Import Error",
                    f"Failed to import semantic mappings:\n{str(e)}"
                )
    
    def export_semantic_mappings(self):
        """Export semantic mappings to a JSON file."""
        if not self.semantic_manager:
            return
        
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Semantic Mappings",
            "semantic_mappings.json",
            "JSON Files (*.json);;All Files (*)"
        )
        
        if file_path:
            try:
                self.semantic_manager.save_to_file(Path(file_path), scope='global')
                
                QMessageBox.information(
                    self,
                    "Export Successful",
                    f"Semantic mappings exported to:\n{file_path}"
                )
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Export Error",
                    f"Failed to export semantic mappings:\n{str(e)}"
                )
    
    def reset_semantic_mappings(self):
        """Reset semantic mappings to defaults."""
        if not self.semantic_manager:
            return
        
        # Confirm reset
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Reset to Defaults")
        msg_box.setText(
            "Reset all semantic mappings to defaults?\n\n"
            "This will remove all custom mappings and restore the default set."
        )
        msg_box.setIcon(QMessageBox.Warning)
        msg_box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        msg_box.setDefaultButton(QMessageBox.No)
        apply_theme(msg_box)
        
        if msg_box.exec_() == QMessageBox.Yes:
            # Clear all global mappings
            self.semantic_manager.global_mappings.clear()
            
            # Reload defaults
            self.semantic_manager._load_default_mappings()
            
            # Refresh table
            self.load_semantic_mappings_table()
            
            QMessageBox.information(
                self,
                "Reset Complete",
                "Semantic mappings have been reset to defaults."
            )
    
    def load_cases_table(self):
        """Load all cases into the table."""
        self.cases_table.setRowCount(0)
        
        cases = self.case_history_manager.case_history
        
        for case in cases:
            row = self.cases_table.rowCount()
            self.cases_table.insertRow(row)
            
            # Store case object in first item for later retrieval
            name_item = QtWidgets.QTableWidgetItem(case.name)
            name_item.setData(Qt.UserRole, case)  # Store case object
            self.cases_table.setItem(row, 0, name_item)
            
            # Path
            path_item = QtWidgets.QTableWidgetItem(case.path)
            self.cases_table.setItem(row, 1, path_item)
            
            # Created date
            created_item = QtWidgets.QTableWidgetItem(self._format_datetime(case.created_date))
            self.cases_table.setItem(row, 2, created_item)
            
            # Last opened
            opened_item = QtWidgets.QTableWidgetItem(self._format_datetime(case.last_opened))
            self.cases_table.setItem(row, 3, opened_item)
    
    def filter_cases(self, text):
        """Filter cases table based on search text."""
        for row in range(self.cases_table.rowCount()):
            show = False
            for col in range(4):  # Check all 4 columns (no actions or description columns)
                item = self.cases_table.item(row, col)
                if item and text.lower() in item.text().lower():
                    show = True
                    break
            self.cases_table.setRowHidden(row, not show)
    
    def on_case_selection_changed(self):
        """Enable/disable remove button based on selection."""
        has_selection = len(self.cases_table.selectedItems()) > 0
        self.remove_case_btn.setEnabled(has_selection)
    
    def remove_selected_case(self):
        """Remove the currently selected case from history."""
        selected_rows = self.cases_table.selectionModel().selectedRows()
        if not selected_rows:
            return
        
        # Get the case object from the first column
        row = selected_rows[0].row()
        name_item = self.cases_table.item(row, 0)
        case = name_item.data(Qt.UserRole)
        
        if not case:
            return
        
        # Create styled message box
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Remove Case")
        msg_box.setText(f"Remove '{case.name}' from history?\n\nThis will not delete the case files.")
        msg_box.setIcon(QMessageBox.Question)
        msg_box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        msg_box.setDefaultButton(QMessageBox.No)
        
        # Apply cyberpunk styling
        apply_theme(msg_box)
        
        reply = msg_box.exec_()
        
        if reply == QMessageBox.Yes:
            self.case_history_manager.remove_case(case.path)
            self.load_cases_table()
            self.remove_case_btn.setEnabled(False)  # Disable after removal
    
    def browse_default_directory(self):
        """Browse for default case directory."""
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Default Case Directory",
            self.default_dir_input.text() or os.path.expanduser("~")
        )
        if directory:
            self.default_dir_input.setText(directory)
    
    def load_settings(self):
        """Load current settings into the form."""
        config = self.case_history_manager.global_config
        
        self.default_dir_input.setText(config.default_case_directory)
        self.recent_count_spin.setValue(config.recent_cases_display_count)
        self.max_history_spin.setValue(config.max_history_size)
        self.identity_semantic_phase_checkbox.setChecked(config.identity_semantic_phase_enabled)
        
        # Load wings semantic mapping setting (default to True if not present)
        wings_semantic_enabled = getattr(config, 'wings_semantic_mapping_enabled', True)
        self.wings_semantic_mapping_checkbox.setChecked(wings_semantic_enabled)
        
        # Load cascade tree expansion setting (default to True if not present)
        cascade_enabled = getattr(config, 'cascade_tree_expansion_enabled', True)
        self.cascade_expansion_checkbox.setChecked(cascade_enabled)
        # File and program links: the Prefetch run reach (minutes)
        if hasattr(self, 'file_links_reach_spin'):
            try:
                reach = int(getattr(config, 'file_links_prefetch_run_reach_minutes', 10))
            except (TypeError, ValueError):
                reach = 10
            self.file_links_reach_spin.setValue(reach)

        # Parsing: may a parse create a shadow copy to reach a locked hive.
        self.snapshot_creation_checkbox.setChecked(
            getattr(config, 'parser_allow_snapshot_creation', True))
        # Parsing: parse straight after a collection (Offline Importer, image).
        self.auto_parse_checkbox.setChecked(
            getattr(config, 'auto_parse_after_collection', True))
        # Parsing: NTFS integrity checks and the delta MFT parse.
        self._load_ntfs_integrity(config)
        # Semantic Mappings: the semantic mapping engine's options.
        if hasattr(self, 'semantic_workers_spin'):
            self.semantic_workers_spin.setValue(int(getattr(config, 'semantic_worker_count', 4)))
            self.semantic_fts_skip_spin.setValue(int(getattr(config, 'semantic_fts_skip_coverage', 50)))
            self.semantic_chunk_spin.setValue(int(getattr(config, 'semantic_candidate_chunk_size', 20000)))
            self.semantic_debug_checkbox.setChecked(bool(getattr(config, 'semantic_debug_log', False)))

        # Load Eye AI settings from configs/eye_config.json
        if read_eye_ai_settings is not None:
            try:
                eye_ai = read_eye_ai_settings()
                self.eye_store_full_payload_checkbox.setChecked(bool(eye_ai["store_full_payload"]))
                self.eye_recent_uncompressed_spin.setValue(int(eye_ai["sealed_payload_recent_uncompressed"]))
                self.eye_confidence_spin.setValue(float(eye_ai["confidence_threshold"]))
                self.eye_max_tokens_spin.setValue(int(eye_ai["max_total_tokens"]))
                self.eye_lock_tokens_checkbox.setChecked(bool(eye_ai["lock_max_total_tokens"]))
                self.eye_tool_output_spin.setValue(int(eye_ai["max_tool_output_chars"]))
                # Reasoning (v0.11.1) — tolerant of missing keys.
                self.eye_enable_decomposition_checkbox.setChecked(bool(eye_ai.get("enable_decomposition", True)))
                self.eye_max_subq_spin.setValue(int(eye_ai.get("max_sub_questions", 6)))
                self.eye_enable_hierarchy_checkbox.setChecked(bool(eye_ai.get("enable_hierarchy", True)))
                self.eye_max_narratives_spin.setValue(int(eye_ai.get("max_narratives", 4)))
                self.eye_max_sub_narratives_spin.setValue(int(eye_ai.get("max_sub_narratives", 3)))
                self.eye_max_iterations_spin.setValue(int(eye_ai.get("max_iterations", 300)))
                self.eye_enable_premise_checkbox.setChecked(bool(eye_ai.get("enable_premise_verification", True)))
                self.eye_enable_question_memory_checkbox.setChecked(bool(eye_ai.get("enable_question_memory", True)))
                self.eye_prior_findings_spin.setValue(int(eye_ai.get("prior_findings_count", 3)))
                self.eye_model_retry_spin.setValue(int(eye_ai.get("model_retry_max_attempts", 3)))
                self.eye_auto_segment_checkbox.setChecked(bool(eye_ai.get("auto_segment_question", True)))
                self.eye_auto_mapreduce_checkbox.setChecked(bool(eye_ai.get("enable_auto_map_reduce", True)))
                self.eye_auto_mapreduce_rows_spin.setValue(int(eye_ai.get("auto_map_reduce_row_threshold", 1500)))
                # Reasoning transparency & tuning (v0.11.3).
                self.eye_reasoning_trace_checkbox.setChecked(bool(eye_ai.get("enable_reasoning_trace", True)))
                self.eye_answer_temp_spin.setValue(float(eye_ai.get("answer_temperature", 0.2)))
                self.eye_planning_temp_spin.setValue(float(eye_ai.get("planning_temperature", 0.0)))
                self.eye_rag_topk_spin.setValue(int(eye_ai.get("rag_top_k", 5)))
                self.eye_rag_subq_checkbox.setChecked(bool(eye_ai.get("rag_subquestion_aware", True)))
                self.eye_history_window_spin.setValue(int(eye_ai.get("history_window_turns", 5)))
                self.eye_summary_buffer_checkbox.setChecked(bool(eye_ai.get("enable_summary_buffer", True)))
                self.eye_conversation_recall_checkbox.setChecked(bool(eye_ai.get("enable_conversation_recall", True)))
                self.eye_conversation_recall_topk_spin.setValue(int(eye_ai.get("conversation_recall_top_k", 3)))
                self.eye_embedding_enabled_checkbox.setChecked(bool(eye_ai.get("embedding_enabled", False)))
                self.eye_embedding_model_input.setText(str(eye_ai.get("embedding_model", "nomic-embed-text")))
                self.eye_embedding_endpoint_input.setText(str(eye_ai.get("embedding_endpoint", "http://localhost:11434")))
                self.eye_embedding_index_evidence_checkbox.setChecked(bool(eye_ai.get("embedding_index_evidence", False)))
                backend = eye_ai.get("backend") or "—"
                model = eye_ai.get("model_name") or "—"
                self.eye_backend_label.setText(self._eye_connection_text(eye_ai))
                self._refresh_tool_capability_label(backend, model)
            except Exception as e:
                print(f"[Settings] Could not load Eye AI settings: {e}")

    def _eye_effort_changed(self, _index):
        """Save the effort level to the Eye's config; an open Eye picks it up on its next start."""
        value = self.eye_effort_combo.currentData()
        try:
            from eye.services.config_manager import ConfigManager
            mgr = ConfigManager()
            conf = mgr.load_config() or {}
            if value:
                conf["effort"] = value
            else:
                conf.pop("effort", None)
            mgr.save_config(conf)
            self.eye_test_status.setText("Effort saved: %s." % (value or "the model's default"))
        except Exception as e:
            self.eye_test_status.setText("<span style='color:#F59E0B'>Effort not saved: %s</span>" % e)

    def _eye_connection_text(self, eye_ai):
        """The connection card's summary: type, provider, model, key state."""
        try:
            from eye.ui.onboarding_wizard import provider_label, INTEGRATIONS
            kinds = {v: t for v, t, _d, _s in INTEGRATIONS}
        except Exception:
            provider_label, kinds = (lambda b: b), {}
        try:
            from eye.services.config_manager import ConfigManager
            eye_ai = dict(ConfigManager().load_config() or {}, **{k: v for k, v in eye_ai.items() if v})
        except Exception:
            pass
        backend = eye_ai.get("backend")
        if not backend:
            return "<span style='color:#F59E0B'>Not set up yet - click Change backend.</span>"
        kind = eye_ai.get("integration_type")
        parts = ["<b>%s</b>" % provider_label(backend),
                 kinds.get(kind, kind or ""),
                 "model <b>%s</b>" % (eye_ai.get("model_name") or "default")]
        if kind == "cloud_api":
            try:
                from eye.services.credential_manager import CredentialManager
                from eye.ui.onboarding_wizard import stored_key_exists
                stored = stored_key_exists(CredentialManager(), backend)
            except Exception:
                stored = None
            parts.append("API key stored" if stored else
                         ("<span style='color:#F59E0B'>no API key stored</span>" if stored is False
                          else "API key: unknown"))
        if eye_ai.get("last_validated"):
            parts.append("last tested %s" % eye_ai.get("last_validated"))
        return " &middot; ".join(p for p in parts if p)

    def _test_eye_connection(self):
        """One short request to the configured model, off the GUI thread."""
        if getattr(self, "_eye_test_worker", None) is not None:
            return
        try:
            from eye.services.config_manager import ConfigManager
            from eye.services.credential_manager import CredentialManager
            from eye.ui.onboarding_wizard import _WizardConnectivityWorker, explain_failure, provider_label
        except Exception as e:
            self.eye_test_status.setText("The test is unavailable: %s" % e)
            return
        config = ConfigManager().load_config() or {}
        if not config.get("backend"):
            self.eye_test_status.setText("<span style='color:#F59E0B'>Nothing to test - set up a "
                                         "backend first.</span>")
            return
        self.eye_test_btn.setEnabled(False)
        self.eye_test_status.setText("Testing the connection to %s..." % provider_label(config["backend"]))
        worker = _WizardConnectivityWorker(dict(config), CredentialManager())
        self._eye_test_worker = worker

        def done(ok, detail, ms):
            self._eye_test_worker = None
            self.eye_test_btn.setEnabled(True)
            if ok:
                self.eye_test_status.setText(
                    "<span style='color:#10B981'><b>&#10003; Connected</b> - %s answered in %.1f s.</span>"
                    % (config.get("model_name") or "the model", ms / 1000.0))
            else:
                self.eye_test_status.setText(
                    "<span style='color:#EF4444'><b>&#10007; Could not connect.</b> %s</span>"
                    % explain_failure(detail, config.get("integration_type")))
        worker.done.connect(done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _refresh_tool_capability_label(self, backend=None, model=None):
        """Show the cached tool-calling verdict for the configured model.

        Read-only and offline: uses the cheap ladder (cache → provider metadata →
        family registry → default) so opening Settings never issues a model call.
        Press Re-test for the live probe.
        """
        try:
            from datetime import datetime
            from eye.services import tool_capability as tc
            from eye.services.tool_capability import ToolCapabilityProbe

            if backend is None or model is None:
                from eye.services.config_manager import ConfigManager
                cfg = ConfigManager().load_config()
                backend = cfg.get("backend") or ""
                model = cfg.get("model_name") or ""

            verdict = ToolCapabilityProbe.read_cached(backend, model)
            if not verdict:
                verdict = tc.registry_lookup(backend, model)
            if not verdict:
                self.eye_capability_label.setText(
                    "Tool calling: not yet determined — press Re-test to verify")
                self.eye_capability_label.setStyleSheet(
                    "QLabel { color: #94A3B8; font-size: 13px; font-weight: 600; }")
                return

            support = verdict.get("support")
            label = {tc.NATIVE: "native function calling",
                     tc.TEXT_PROTOCOL: "text protocol only (degraded)",
                     tc.NONE: "NOT supported"}.get(support, support)
            when = ""
            try:
                if verdict.get("probed_at"):
                    when = f", {datetime.fromtimestamp(float(verdict['probed_at'])):%Y-%m-%d}"
            except Exception:
                pass
            self.eye_capability_label.setText(
                f"Tool calling: {label} — {tc.describe(verdict)}{when}")
            color = {"native": "#10B981"}.get(support, "#F59E0B")
            self.eye_capability_label.setStyleSheet(
                f"QLabel {{ color: {color}; font-size: 13px; font-weight: 600; }}")
        except Exception as e:
            print(f"[Settings] Could not read tool capability: {e}")

    def _retest_tool_capability(self):
        """Force a live capability probe of the configured model.

        Runs on a worker thread — the probe issues real model calls and must never
        freeze the dialog.
        """
        from PyQt5.QtCore import QThread, pyqtSignal

        class _Probe(QThread):
            done = pyqtSignal(bool, str)

            def run(self):
                try:
                    from eye.services.config_manager import ConfigManager
                    from eye.services.credential_manager import CredentialManager
                    from eye.services.model_router import ModelRouter
                    router = ModelRouter(ConfigManager().load_config(), CredentialManager())
                    verdict = router.probe_tool_capability(force=True)
                    self.done.emit(True, str(verdict.get("support")))
                except Exception as exc:
                    self.done.emit(False, str(exc))

        self.eye_capability_retest_btn.setEnabled(False)
        self.eye_capability_label.setText("Tool calling: testing the model now…")
        worker = _Probe(self)
        self._capability_worker = worker  # keep a ref so it isn't GC'd

        def _finished(ok, detail):
            self.eye_capability_retest_btn.setEnabled(True)
            if ok:
                self._refresh_tool_capability_label()
            else:
                self.eye_capability_label.setText(f"Tool calling: test failed — {detail[:120]}")

        worker.done.connect(_finished)
        worker.start()
    
    def _semantic_engine_values(self):
        """The Semantic mapping engine group's values, as GlobalConfig fields
        ({} when the page was not built)."""
        if not hasattr(self, 'semantic_workers_spin'):
            return {}
        return {
            'semantic_worker_count': self.semantic_workers_spin.value(),
            'semantic_fts_skip_coverage': self.semantic_fts_skip_spin.value(),
            'semantic_candidate_chunk_size': self.semantic_chunk_spin.value(),
            'semantic_debug_log': self.semantic_debug_checkbox.isChecked(),
        }

    def _file_links_values(self):
        """The file and program links' setting, as a GlobalConfig field ({}
        when the page was not built)."""
        if not hasattr(self, 'file_links_reach_spin'):
            return {}
        return {'file_links_prefetch_run_reach_minutes': self.file_links_reach_spin.value()}

    def save_settings(self):
        """Save settings and close dialog."""
        try:
            # Update global config
            self.case_history_manager.update_global_config(
                default_case_directory=self.default_dir_input.text(),
                recent_cases_display_count=self.recent_count_spin.value(),
                max_history_size=self.max_history_spin.value(),
                identity_semantic_phase_enabled=self.identity_semantic_phase_checkbox.isChecked(),
                wings_semantic_mapping_enabled=self.wings_semantic_mapping_checkbox.isChecked(),
                cascade_tree_expansion_enabled=self.cascade_expansion_checkbox.isChecked(),
                parser_allow_snapshot_creation=self.snapshot_creation_checkbox.isChecked(),
                auto_parse_after_collection=self.auto_parse_checkbox.isChecked(),
                **self._semantic_engine_values(),
                **self._file_links_values(),
                **self._ntfs_integrity_values()
            )

            # A setting GlobalConfig does not model: written on its own, so no
            # later save of the manager can put an older value back.
            if hasattr(self, "ai_copy_versions_checkbox"):
                from config.case_history_manager import write_global_setting
                write_global_setting("ai_agents_copy_file_versions",
                                     self.ai_copy_versions_checkbox.isChecked())
            if hasattr(self, "process_command_lines_combo"):
                from config.case_history_manager import write_global_setting
                write_global_setting("processes_command_lines",
                                     self.process_command_lines_combo.currentData() or "redacted")

            # Settings -> User Behavior: only the switches flipped on that page,
            # applied onto uba_disabled_rules as it is now (rule_switches).
            if getattr(self, "user_behavior_panel", None) is not None:
                if not self.user_behavior_panel.apply():
                    print("[Settings] The User Behavior rule switches were not saved")

            # Persist Eye AI settings to configs/eye_config.json
            if write_eye_ai_settings is not None:
                write_eye_ai_settings({
                    "store_full_payload": self.eye_store_full_payload_checkbox.isChecked(),
                    "sealed_payload_recent_uncompressed": self.eye_recent_uncompressed_spin.value(),
                    "confidence_threshold": self.eye_confidence_spin.value(),
                    "max_total_tokens": self.eye_max_tokens_spin.value(),
                    "lock_max_total_tokens": self.eye_lock_tokens_checkbox.isChecked(),
                    "max_tool_output_chars": self.eye_tool_output_spin.value(),
                    "enable_decomposition": self.eye_enable_decomposition_checkbox.isChecked(),
                    "max_sub_questions": self.eye_max_subq_spin.value(),
                    "enable_hierarchy": self.eye_enable_hierarchy_checkbox.isChecked(),
                    "max_narratives": self.eye_max_narratives_spin.value(),
                    "max_sub_narratives": self.eye_max_sub_narratives_spin.value(),
                    "max_iterations": self.eye_max_iterations_spin.value(),
                    "enable_premise_verification": self.eye_enable_premise_checkbox.isChecked(),
                    "enable_question_memory": self.eye_enable_question_memory_checkbox.isChecked(),
                    "prior_findings_count": self.eye_prior_findings_spin.value(),
                    "model_retry_max_attempts": self.eye_model_retry_spin.value(),
                    "auto_segment_question": self.eye_auto_segment_checkbox.isChecked(),
                    "enable_auto_map_reduce": self.eye_auto_mapreduce_checkbox.isChecked(),
                    "auto_map_reduce_row_threshold": self.eye_auto_mapreduce_rows_spin.value(),
                    "enable_reasoning_trace": self.eye_reasoning_trace_checkbox.isChecked(),
                    "answer_temperature": self.eye_answer_temp_spin.value(),
                    "planning_temperature": self.eye_planning_temp_spin.value(),
                    "rag_top_k": self.eye_rag_topk_spin.value(),
                    "rag_subquestion_aware": self.eye_rag_subq_checkbox.isChecked(),
                    "history_window_turns": self.eye_history_window_spin.value(),
                    "enable_summary_buffer": self.eye_summary_buffer_checkbox.isChecked(),
                    "enable_conversation_recall": self.eye_conversation_recall_checkbox.isChecked(),
                    "conversation_recall_top_k": self.eye_conversation_recall_topk_spin.value(),
                    "embedding_enabled": self.eye_embedding_enabled_checkbox.isChecked(),
                    "embedding_model": self.eye_embedding_model_input.text(),
                    "embedding_endpoint": self.eye_embedding_endpoint_input.text(),
                    "embedding_index_evidence": self.eye_embedding_index_evidence_checkbox.isChecked(),
                })

            # Save semantic mappings if manager is available
            if self.semantic_manager:
                home_dir = Path.home()
                crow_eye_dir = home_dir / ".crow_eye"
                mappings_file = crow_eye_dir / "semantic_mappings.json"
                
                # Create directory if it doesn't exist
                crow_eye_dir.mkdir(exist_ok=True)
                
                # Save mappings to file
                try:
                    self.semantic_manager.save_to_file(mappings_file, scope='global',
                                                       only_changes=True)
                except Exception as e:
                    print(f"Error saving semantic mappings: {e}")
            
            # Create styled success message box
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Settings Saved")
            msg_box.setText("Settings have been saved successfully.")
            msg_box.setIcon(QMessageBox.Information)
            msg_box.setStandardButtons(QMessageBox.Ok)
            apply_theme(msg_box)
            msg_box.exec_()
            
            self.accept()
            
        except Exception as e:
            # Create styled error message box
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Error")
            msg_box.setText(f"Failed to save settings:\n{str(e)}")
            msg_box.setIcon(QMessageBox.Critical)
            msg_box.setStandardButtons(QMessageBox.Ok)
            apply_theme(msg_box)
            msg_box.exec_()
    
    def apply_styles(self):
        """The site's look (ui/app_theme.py), as the loading dialog has."""
        apply_theme(self, extra=_SETTINGS_OUTLINES)
    
    def _format_datetime(self, dt):
        """Format datetime for display."""
        if isinstance(dt, str):
            try:
                dt = datetime.fromisoformat(dt)
            except:
                return dt
        
        if isinstance(dt, datetime):
            return dt.strftime("%Y-%m-%d %H:%M")
        return str(dt)


class SimpleSemanticMappingDialog(QtWidgets.QDialog):
    """Simple dialog for adding/editing semantic mappings (fallback when advanced dialog not available)."""
    
    def __init__(self, parent=None, mapping=None):
        """
        Initialize the dialog.
        
        Args:
            parent: Parent widget
            mapping: Existing SemanticMapping to edit (None for new mapping)
        """
        super().__init__(parent)
        self.mapping = mapping
        begin_theme(self)
        self.setup_ui()
        apply_theme(self)

        if mapping:
            self.load_mapping(mapping)
    
    def setup_ui(self):
        """Set up the dialog UI."""
        self.setWindowTitle("Add Semantic Mapping" if not self.mapping else "Edit Semantic Mapping")
        self.setMinimumWidth(500)
        self.setModal(True)
        
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(15)
        layout.setContentsMargins(20, 20, 20, 20)
        
        # Form layout
        form_layout = QtWidgets.QFormLayout()
        form_layout.setSpacing(15)
        form_layout.setLabelAlignment(Qt.AlignRight)
        
        label_style = """
            QLabel {
                color: #E2E8F0;
                font-size: 13px;
                font-weight: 600;
                padding-right: 10px;
            }
        """
        
        input_style = CrowEyeStyles.INPUT_FIELD + """
            QLineEdit, QComboBox {
                min-height: 35px;
                font-size: 13px;
                padding: 8px 12px;
            }
        """
        
        # Source
        source_label = QtWidgets.QLabel("Source:")
        source_label.setStyleSheet(label_style)
        self.source_combo = QtWidgets.QComboBox()
        self.source_combo.addItems([
            "SecurityLogs",
            "SystemLogs",
            "ApplicationLogs",
            "Registry",
            "Prefetch",
            "AmCache",
            "ShimCache",
            "SRUM",
            "Other"
        ])
        self.source_combo.setEditable(True)
        self.source_combo.setStyleSheet(input_style)
        form_layout.addRow(source_label, self.source_combo)
        
        # Field
        field_label = QtWidgets.QLabel("Field:")
        field_label.setStyleSheet(label_style)
        self.field_combo = QtWidgets.QComboBox()
        self.field_combo.addItems([
            "EventID",
            "Status",
            "Code",
            "Type",
            "Value"
        ])
        self.field_combo.setEditable(True)
        self.field_combo.setStyleSheet(input_style)
        form_layout.addRow(field_label, self.field_combo)
        
        # Technical Value
        tech_label = QtWidgets.QLabel("Technical Value:")
        tech_label.setStyleSheet(label_style)
        self.tech_value_input = QtWidgets.QLineEdit()
        self.tech_value_input.setPlaceholderText("e.g., 4624")
        self.tech_value_input.setStyleSheet(input_style)
        form_layout.addRow(tech_label, self.tech_value_input)
        
        # Semantic Value
        semantic_label = QtWidgets.QLabel("Semantic Value:")
        semantic_label.setStyleSheet(label_style)
        self.semantic_value_input = QtWidgets.QLineEdit()
        self.semantic_value_input.setPlaceholderText("e.g., User Login")
        self.semantic_value_input.setStyleSheet(input_style)
        form_layout.addRow(semantic_label, self.semantic_value_input)
        
        # Description (optional)
        desc_label = QtWidgets.QLabel("Description:")
        desc_label.setStyleSheet(label_style)
        self.description_input = QtWidgets.QLineEdit()
        self.description_input.setPlaceholderText("Optional description")
        self.description_input.setStyleSheet(input_style)
        form_layout.addRow(desc_label, self.description_input)
        
        layout.addLayout(form_layout)
        
        # Buttons
        button_layout = QtWidgets.QHBoxLayout()
        button_layout.setSpacing(15)
        
        save_btn = QtWidgets.QPushButton("SAVE")
        save_btn.setFixedHeight(40)
        save_btn.setMinimumWidth(120)
        save_btn.clicked.connect(self.accept)
        save_btn.setStyleSheet(CrowEyeStyles.GREEN_BUTTON + """
            QPushButton {
                font-size: 12px;
                font-weight: 700;
                padding: 10px 20px;
            }
        """)
        
        cancel_btn = QtWidgets.QPushButton("CANCEL")
        cancel_btn.setFixedHeight(40)
        cancel_btn.setMinimumWidth(120)
        cancel_btn.clicked.connect(self.reject)
        cancel_btn.setStyleSheet(CrowEyeStyles.CLEAR_BUTTON_STYLE + """
            QPushButton {
                font-size: 12px;
                font-weight: 700;
                padding: 10px 20px;
            }
        """)
        
        button_layout.addStretch()
        button_layout.addWidget(save_btn)
        button_layout.addWidget(cancel_btn)
        
        layout.addLayout(button_layout)
        set_variant(save_btn, "primary")
        set_variant(cancel_btn, "ghost")
    
    def load_mapping(self, mapping):
        """Load existing mapping into form."""
        self.source_combo.setCurrentText(mapping.source)
        self.field_combo.setCurrentText(mapping.field)
        self.tech_value_input.setText(mapping.technical_value)
        self.semantic_value_input.setText(mapping.semantic_value)
        self.description_input.setText(mapping.description or "")
    
    def get_mapping_data(self):
        """Get mapping data from form."""
        return {
            'source': self.source_combo.currentText(),
            'field': self.field_combo.currentText(),
            'technical_value': self.tech_value_input.text(),
            'semantic_value': self.semantic_value_input.text(),
            'description': self.description_input.text()
        }


# Open, non-modal Settings windows (kept so they are not garbage-collected, and
# so a second request reuses the one already open).
_OPEN_SETTINGS = []


def show_settings_dialog(case_history_manager, current_case_path=None, parent=None,
                         clone_case_callback=None, app_version=None, start_panel=None):
    """
    Show the settings dialog.

    Args:
        case_history_manager: CaseHistoryManager instance
        current_case_path: Path to currently active case (optional)
        parent: Parent widget
        clone_case_callback: Optional callable run after the dialog closes when the
            user chose "Import Case Data from Another Case…" in the Case Management panel.

    Returns:
        True if settings were saved, False if cancelled
    """
    # Non-modal, so the rest of the app stays usable while Settings is open
    # (it was modal, which froze everything for the life of the window). One
    # window at a time: a second request raises the open one.
    for w in list(_OPEN_SETTINGS):
        try:
            if w.isVisible():
                if start_panel == "logs":
                    w.switch_panel(w.content_stack.indexOf(w.logs_panel))
                w.showNormal()
                w.raise_()
                w.activateWindow()
                return w
        except RuntimeError:                 # its C++ object is gone
            try:
                _OPEN_SETTINGS.remove(w)
            except ValueError:
                pass

    dialog = SettingsDialog(case_history_manager, current_case_path, parent,
                            clone_case_callback=clone_case_callback,
                            app_version=app_version)
    dialog.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
    if start_panel == "logs":
        # Ctrl+L: the Logs page, which had no way in but through Settings' sidebar.
        dialog.switch_panel(dialog.content_stack.indexOf(dialog.logs_panel))
    _OPEN_SETTINGS.append(dialog)

    def _on_finished(_result, _d=dialog, _cb=clone_case_callback):
        try:
            _OPEN_SETTINGS.remove(_d)
        except ValueError:
            pass
        # Run the clone flow AFTER Settings has closed so its file pickers /
        # loading dialog don't stack on top of it.
        if getattr(_d, '_clone_requested', False) and _cb:
            try:
                _cb()
            except Exception as e:
                print(f"[Settings] Clone-case callback failed: {e}")

    dialog.finished.connect(_on_finished)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog


if __name__ == "__main__":
    # Test the dialog
    from config import CaseHistoryManager
    
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    
    # Create test case history manager
    manager = CaseHistoryManager()
    
    result = show_settings_dialog(manager)
    print(f"Settings saved: {result}")
    
    sys.exit(0)
