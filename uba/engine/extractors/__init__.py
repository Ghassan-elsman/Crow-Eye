"""Extractor registry — maps the 'extractor' field of behavior_rules.json
onto the Python implementations."""

from uba.engine.extractors import logs as _logs
from uba.engine.extractors import artifacts as _artifacts
from uba.engine.extractors import files as _files
from uba.engine.extractors import browser as _browser
from uba.engine.extractors import story_rules as _story
from uba.engine.extractors import ai_agents as _ai
from uba.engine.extractors import data_rules as _data
from uba.engine.extractors import signals as _signals

# name -> callable(ctx, rules) -> list[BehaviorEvent]
# 'rules' is the list of rule dicts sharing that extractor (most extractors
# have exactly one; usn_file_activity serves five file-operation rules).
EXTRACTORS = {
    # 2026-11-03: printing, outbound Remote Desktop, cloud sync, USB copies and
    # files gathered into one folder (story_rules.py).
    "printer_added": _story.printer_added,
    "rdp_outbound": _story.rdp_outbound,
    "cloud_sync_client": _story.cloud_sync_client,
    "usb_file_copy": _story.usb_file_copy,
    "files_collected": _story.files_collected,
    "input_activity": _story.input_activity,
    # Built-in rules written as data: the "data" block of the rule in
    # behavior_rules.json says what to read (extractors/data_rules.py).
    "data_rule": _data.data_rule,
    # AI agent sessions (ai_agents.db): the session, and each request's commands.
    "ai_agent_sessions": _ai.ai_agent_sessions,
    "ai_agent_turns": _ai.ai_agent_turns,
    "sessions_logon": _logs.sessions_logon,
    "sessions_logoff": _logs.sessions_logoff,
    "sessions_unlock": _logs.sessions_unlock,
    "failed_logon": _logs.failed_logon,
    # One extractor, two rules (sign-in / sign-out) - the scheduled_tasks shape.
    "winlogon_session_notification": _logs.winlogon_session_notification,
    "process_creation_4688": _logs.process_creation_4688,
    "service_installed": _logs.service_installed,
    "boot_shutdown": _logs.boot_shutdown,
    "time_changed": _logs.time_changed,
    "log_cleared": _logs.log_cleared,
    "privileged_logon": _logs.privileged_logon,
    "explicit_credentials": _logs.explicit_credentials,
    "account_enumeration": _logs.account_enumeration,
    "account_management": _logs.account_management,
    "app_error": _logs.app_error,
    "service_state_changed": _logs.service_state_changed,
    "windows_update": _logs.windows_update,
    "userassist_launch": _artifacts.userassist_launch,
    "prefetch_execution": _artifacts.prefetch_execution,
    "shimcache_presence": _artifacts.shimcache_presence,
    "amcache_file_presence": _artifacts.amcache_file_presence,
    "srum_network_sessions": _artifacts.srum_network_sessions,
    "device_present": _artifacts.device_present,
    "app_install": _artifacts.app_install,
    "shellbags_browsing": _artifacts.shellbags_browsing,
    "network_share_access": _artifacts.network_share_access,
    "file_open_artifacts": _artifacts.file_open_artifacts,
    "usb_devices": _artifacts.usb_devices,
    "browser_history": _artifacts.browser_history,
    "local_search": _artifacts.local_search,
    "srum_foreground": _artifacts.srum_foreground,
    "srum_network": _artifacts.srum_network,
    "network_profiles": _artifacts.network_profiles,
    "driver_binaries": _artifacts.driver_binaries,
    "autostart_programs": _artifacts.autostart_programs,
    "autostart_service": _artifacts.autostart_service,
    # Behaviours the parsers collect that had no rule. scheduled_tasks
    # serves two rules, the way usn_file_activity serves five.
    "scheduled_tasks": _artifacts.scheduled_tasks,
    "defender_exclusion": _artifacts.defender_exclusion,
    "security_posture_changed": _artifacts.security_posture_changed,
    "file_association_choice": _artifacts.file_association_choice,
    "com_inprocserver": _artifacts.com_inprocserver,
    "feature_usage": _artifacts.feature_usage,
    "compat_assistant_execution": _artifacts.compat_assistant_execution,
    "file_dialog_history": _artifacts.file_dialog_history,
    "connected_device": _artifacts.connected_device,
    "mounted_volume": _artifacts.mounted_volume,
    "office_document": _artifacts.office_document,
    "taskbar_pinned": _artifacts.taskbar_pinned,
    "usn_file_activity": _files.usn_file_activity,
    "file_copy_inferred": _files.file_copy_inferred,
    # Browser databases (browser_analysis.db). web_browsing is re-pointed off
    # the registry stub; the rest are new.
    "browser_web_history": _browser.web_history,
    # One extractor, two rules: an ordinary download and one the browser
    # flagged or could not finish.
    "browser_downloads": _browser.web_downloads,
    # One extractor, three rules, all reading browser_preferences.
    "browser_profile_state": _browser.browser_profile_state,
    "browser_extensions": _browser.browser_extensions,
    "browser_stored_secrets": _browser.browser_stored_secrets,
    "browser_history_gap": _browser.browser_history_gap,
    # Round 11 - curated site categories (uba/config/site_categories.json).
    # browser_site_visits serves seven rules, one per category; the downloads
    # extractor above now serves five (flagged / risky / executable / plain,
    # plus opened).
    "browser_web_search": _browser.browser_web_search,
    "browser_site_visits": _browser.browser_site_visits,
    "browser_upload_inferred": _browser.browser_upload_inferred,
    "browser_comm_apps": _browser.browser_comm_apps,
    "browser_crypto_wallet": _browser.browser_crypto_wallet,
    "browser_open_tabs": _browser.browser_open_tabs,
    "browser_media_playback": _browser.browser_media_playback,
    # 2026-11-12 audit: user-activity tables no rule read.
    "browser_bookmarks": _browser.browser_bookmarks,
    "file_dialog_program": _artifacts.file_dialog_program,
    "usb_storage_connection": _artifacts.usb_storage_connection,
    # Round CE48-2 (Signal over noise step 2): one extractor, two signal
    # rules - program_first_seen and persistence_first_seen (signals.py).
    "first_seen_signals": _signals.first_seen,
}
