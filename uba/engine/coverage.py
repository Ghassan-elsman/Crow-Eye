"""
Coverage analysis — honest reporting of what the engine could and could not
detect for this case.

Statuses:
- active:               all required tables + log EIDs available
- degraded:             artifact tables available but the corroborating /
                        primary log EIDs are absent (auditing not enabled) —
                        detections run at reduced confidence
- unavailable:          required artifact tables missing from the case
- requires_collection:  master-matrix behaviors that need parsers/collections
                        Crow-Eye does not have yet (static list)
- off:                  turned off in Settings (rule_switches). Not run, so
                        no events - and that says nothing about the evidence.
                        Never reported as "unavailable" or "found nothing".
"""

import logging
from typing import Dict, List

logger = logging.getLogger(__name__)

# Map rule 'requires' log tables to the logical logs DB
_LOG_TABLES = ("SecurityLogs", "SystemLogs", "ApplicationLogs")

# Friendly artifact-source names for the "what artifacts are used" list.
_SOURCE_LABEL = {
    "ai_agent_sessions": "AI agent sessions (Claude Code, Gemini CLI, Codex)",
    "ai_agent_steps": "AI agent steps - prompts, commands, file changes",
    # Browser databases. Without these the Coverage panel prints the bare SQL
    # table name at the analyst.
    "browser_history": "Browser — history",
    "browser_gecko_history": "Browser — history (Firefox)",
    "browser_downloads": "Browser — downloads",
    "browser_preferences": "Browser — profile preferences",
    "browser_extensions": "Browser — extensions",
    "browser_credentials": "Browser — saved logins",
    "browser_gecko_credentials": "Browser — saved logins (Firefox)",
    "browser_payments": "Browser — payment data",
    "browser_addresses": "Browser — saved addresses",
    "browser_cookies": "Browser — cookies",
    "browser_dips": "Browser — site engagement",
    "browser_gecko_downloads": "Browser — downloads (Firefox)",
    "browser_gecko_cookies": "Browser — cookies (Firefox)",
    "browser_shortcuts": "Browser — address-bar entries",
    "browser_sessions": "Browser — session (open tabs)",
    "browser_gecko_sessions": "Browser — session (Firefox)",
    "browser_media_history": "Browser — media history",
    "browser_metadata": "Browser — collected profiles",
    "browser_files": "Browser — collected profile files",
    "browser_bookmarks": "Browser — bookmarks",
    "browser_gecko_bookmarks": "Browser — bookmarks (Firefox)",
    "browser_network_predictor": "Browser — typed address-bar text",
    "browser_top_sites": "Browser — most-visited sites",
    "browser_reading_list": "Browser — reading list",
    "app_permissions": "Registry — camera, microphone and location use",
    "cid_size_mru": "Registry — programs that used an Open/Save window",
    "partition_diagnostic": "Event Log — storage drives connected (Partition)",
    "SecurityLogs": "Event Log — Security", "SystemLogs": "Event Log — System",
    "ApplicationLogs": "Event Log — Application", "journal_events": "USN Journal",
    "mft_usn_correlated": "MFT + USN (correlated)", "UserAssist": "UserAssist",
    "BAM": "Background Activity (BAM)", "prefetch_data": "Prefetch",
    "shimcache_entries": "ShimCache", "Shellbags": "ShellBags",
    "LNK_Files": "LNK Files", "Automatic_JumpLists": "Jump Lists",
    "Custom_JumpLists": "Jump Lists (custom)", "recycle_bin_entries": "Recycle Bin",
    "srum_application_usage": "SRUM — app usage",
    "srum_network_data_usage": "SRUM — network", "srum_network_connectivity": "SRUM — connectivity",
    "InventoryApplication": "AmCache — applications", "InventoryApplicationFile": "AmCache — files",
    "InventoryApplicationShortcut": "AmCache — shortcuts", "InventoryDriverBinary": "AmCache — drivers",
    "InventoryDevicePnp": "AmCache — devices", "MUICache": "MUICache",
    "USBDevices": "Registry — USB", "USBStorageDevices": "Registry — USB storage",
    "printer_connections": "Registry — printers", "RDPClientMRU": "Registry — Remote Desktop history", "srum_app_timeline": "SRUM — keyboard, mouse and focus time",
    "InstalledSoftware": "Registry — installed software", "SystemServices": "Registry — services",
    "AutoStartPrograms": "Registry — autostart", "Network_list": "Registry — networks",
    "BrowserHistory": "Registry — browser history", "RecentDocs": "Registry — recent docs",
    "OpenSaveMRU": "Registry — open/save history", "LastSaveMRU": "Registry — save history",
    "TypedPaths": "Registry — typed paths", "WordWheelQuery": "Registry — search terms",
    # The artifacts the registry parsers collect that gained rules 2026-09-03.
    # Without a label here the panel shows the bare table name, which is the
    # database's vocabulary rather than the analyst's.
    "ScheduledTasks": "Registry — scheduled tasks (TaskCache)",
    "DefenderExclusions": "Registry — Defender exclusions",
    "SecurityPosture": "Registry — security settings",
    "file_exts": "Registry — file type handlers",
    "clsid_inprocserver32": "Registry — COM in-process servers",
    "FeatureUsage": "Registry — Explorer feature usage",
    "CompatibilityAssistant": "Registry — Compatibility Assistant",
    "ConnectedDevices": "Registry — connected devices",
    "MountPoints2": "Registry — volumes opened by a user",
    "OfficeDocuments": "Registry — Office document history",
    "system_configuration": "Registry — system configuration",
    "RunMRU": "Registry — Run history", "TimeZoneInfo": "Registry — time zone",
}

# Rules may name a provider rather than a table when several rules read the same
# log table for unrelated reasons; without this the panel would say only
# "Event Log - System" for Winlogon's sign-in records.
_PROVIDER_LABEL = {
    "winlogon_logon_notification": "Event Log — System (Winlogon sign-in)",
    "winlogon_logoff_notification": "Event Log — System (Winlogon sign-in)",
}


def _rule_how(rule: dict, artifacts: List[str]) -> str:
    """The rule's explicit `how`, or a sensible sentence generated from its
    sources so every rule explains its detection method."""
    if rule.get("how"):
        return rule["how"]
    joins = rule.get("log_join") or rule.get("requires", {}).get("optional_log_eids")
    if not artifacts:
        return "Derived from parsed forensic artifacts."
    if joins and len(artifacts) > 1:
        return "Correlates {} within a short time window.".format(
            " with ".join(artifacts[:3]))
    if len(artifacts) > 1:
        return "Combines {}.".format(", ".join(artifacts[:4]))
    return "Read directly from {}.".format(artifacts[0])


def _rule_artifacts(rule: dict) -> List[str]:
    """Derive the friendly artifact-source list a rule reads from, from its
    `requires` (tables / any_tables) plus any log EIDs it joins on. When a log
    source also has specific Event IDs, the EID-annotated form replaces the
    bare one (e.g. 'Event Log — Security (4688)' not both)."""
    requires = rule.get("requires", {})
    base = []                            # ordered friendly base labels
    for grp in (requires.get("tables"), requires.get("any_tables")):
        for tbls in (grp or {}).values():
            for t in tbls:
                base.append(_SOURCE_LABEL.get(t, t))
    eid_of = {}                          # base label -> "(4688)" annotation
    for log_map in (requires.get("log_eids"), requires.get("optional_log_eids"),
                    {rule.get("log_join", {}).get("table"): rule.get("log_join", {}).get("event_ids")}
                    if rule.get("log_join") else {}):
        for log_tbl, eids in (log_map or {}).items():
            if not log_tbl:
                continue
            label = _SOURCE_LABEL.get(log_tbl, log_tbl)
            if eids:
                eid_of.setdefault(label, []).extend(str(e) for e in eids)
            elif label not in base:
                base.append(label)
    out, seen = [], set()
    for label in base:
        full = label
        if label in eid_of:
            full = "{} ({})".format(label, ", ".join(dict.fromkeys(eid_of[label])))
        if full not in seen and label not in seen:
            seen.add(full); seen.add(label)
            out.append(full)
    # log sources that only appeared via EIDs (no table requirement)
    for label, eids in eid_of.items():
        if label not in seen and not any(o.startswith(label) for o in out):
            out.append("{} ({})".format(label, ", ".join(dict.fromkeys(eids))))
    return out


OFF_NOTE = ("Turned off in Settings. This behaviour was not looked for, so "
            "having no events for it says nothing about the evidence.")


class CoverageAnalyzer:
    def __init__(self, db_pool, rules_config: dict, disabled=None):
        self.db_pool = db_pool
        self.rules = rules_config["rules"]
        self.requires_collection = rules_config["requires_collection"]
        self.disabled = set(disabled or ())
        self._eid_presence_cache: Dict[str, bool] = {}

    # ------------------------------------------------------------------ #
    def _has_tables(self, table_map: Dict[str, List[str]], mode_all=True) -> bool:
        checks = []
        for db_name, tables in (table_map or {}).items():
            for table in tables:
                conn_ok = self.db_pool.has_table(db_name, table)
                checks.append(conn_ok)
        if not checks:
            return True
        return all(checks) if mode_all else any(checks)

    def _has_eid(self, log_table: str, eid: int) -> bool:
        key = "{}:{}".format(log_table, eid)
        if key in self._eid_presence_cache:
            return self._eid_presence_cache[key]
        present = False
        conn = self.db_pool.get("logs")
        if conn is not None and self.db_pool.has_table("logs", log_table):
            try:
                row = conn.execute(
                    'SELECT 1 FROM "{}" WHERE EventID = ? LIMIT 1'.format(log_table),
                    (eid,)).fetchone()
                present = row is not None
            except Exception as e:
                logger.debug("UBA coverage: EID probe failed %s/%s: %s",
                             log_table, eid, e)
        self._eid_presence_cache[key] = present
        return present

    def _eids_available(self, eid_map: Dict[str, List[int]], mode: str) -> bool:
        found = []
        for log_table, eids in (eid_map or {}).items():
            for eid in eids:
                found.append(self._has_eid(log_table, eid))
        if not found:
            return True
        return any(found) if mode == "any" else all(found)

    # ------------------------------------------------------------------ #
    def rule_status(self, rule: dict) -> dict:
        requires = rule.get("requires", {})
        entry = {
            "rule_id": rule["id"],
            "activity": rule["activity"],
            "title": rule["title"],
            "behavior_class": rule["behavior_class"],
            "status": "active",
            "note": rule.get("degrade_note", ""),
            "artifacts": _rule_artifacts(rule),
        }
        if rule.get("user_rule"):
            entry["user_rule"] = True
            entry["user_kind"] = rule.get("user_kind", "")
        provider = _PROVIDER_LABEL.get(rule["id"])
        if provider:
            entry["artifacts"] = [
                provider if a.startswith("Event Log — System") else a
                for a in entry["artifacts"]]
        entry["how"] = _rule_how(rule, entry["artifacts"])

        if rule["id"] in self.disabled:
            # Checked first: an off rule is off whatever data the case holds.
            entry["status"] = "off"
            entry["note"] = OFF_NOTE
            return entry

        if rule.get("invalid"):
            # An analyst's rule that fails validation is never run; say why
            # here rather than letting it read as "found nothing".
            entry["status"] = "unavailable"
            entry["note"] = ("This rule of yours is not valid, so it was not run: "
                             + " ".join(rule["invalid"]))
            return entry

        tables_ok = self._has_tables(requires.get("tables"))
        any_tables = requires.get("any_tables")
        any_ok = self._has_tables(any_tables, mode_all=False) if any_tables else True
        if not (tables_ok and any_ok):
            entry["status"] = "unavailable"
            entry["note"] = entry["note"] or "Required artifact data was not parsed for this case."
            return entry

        refusal = self._user_rule_refusal(rule)
        if refusal:
            entry["status"] = "unavailable"
            entry["note"] = refusal
            return entry

        mode = requires.get("log_eids_mode", "all")
        required_eids = requires.get("log_eids")
        if required_eids and not self._eids_available(required_eids, mode):
            entry["status"] = "degraded"
            entry["note"] = entry["note"] or (
                "The Windows log entries this detection relies on are not present "
                "(auditing may be disabled); nothing can be shown for it.")
            return entry

        optional_eids = requires.get("optional_log_eids")
        if optional_eids and not self._eids_available(optional_eids, "any"):
            entry["status"] = "degraded"
            entry["note"] = entry["note"] or (
                "Shown from disk artifacts only — the corroborating Windows log "
                "entries are not present (auditing is typically disabled by default).")
        return entry

    def _user_rule_refusal(self, rule: dict) -> str:
        """Why an analyst's rule cannot run on this case ('' = it can): a table
        rule naming a column the case's table lacks, or a derived rule naming
        a field no behaviour event has. Refused, never run half-blind."""
        if not rule.get("user_rule") or not rule.get("spec"):
            return ""
        from uba.engine.extractors import declarative
        spec = rule["spec"]
        if rule.get("user_kind") == "table":
            problems = declarative.check_table_rule(self.db_pool, spec)
        else:
            problems = declarative.check_derived_rule(spec)
        if not problems:
            return ""
        note = "Not run - " + " ".join(problems)
        logger.warning("UBA: your rule %s was not run: %s", rule.get("id"), " ".join(problems))
        return note

    def _derived_bases(self, statuses: List[dict]):
        """A derived rule whose base behaviours were all not run (off, or no
        data) had nothing to look at: unavailable, with the reason - never a
        quiet zero."""
        by_id = {s["rule_id"]: s for s in statuses}
        for rule in self.rules:
            if rule.get("user_kind") != "derived":
                continue
            entry = by_id.get(rule["id"])
            if entry is None or entry["status"] in ("off", "unavailable"):
                continue
            base = (rule.get("spec") or {}).get("base") or {}
            ids = [str(x) for x in base.get("rule_ids") or []]
            if base.get("activities"):
                continue            # activities span rules; checked by events
            dead = [i for i in ids if (by_id.get(i) or {}).get("status") in ("off", "unavailable")
                    or i not in by_id]
            if ids and len(dead) == len(ids):
                why = []
                for i in dead:
                    st = (by_id.get(i) or {}).get("status")
                    why.append("'%s' (%s)" % (i, "turned off in Settings" if st == "off"
                                              else "no data" if st else "no such rule"))
                entry["status"] = "unavailable"
                entry["note"] = ("Not run - its base behaviour %s was not looked for, so this "
                                 "rule had nothing to filter." % ", ".join(why))

    def report(self) -> dict:
        statuses = [self.rule_status(rule) for rule in self.rules]
        self._derived_bases(statuses)
        return {
            "rules": statuses,
            "requires_collection": self.requires_collection,
            "counts": {
                "active": sum(1 for s in statuses if s["status"] == "active"),
                "degraded": sum(1 for s in statuses if s["status"] == "degraded"),
                "unavailable": sum(1 for s in statuses if s["status"] == "unavailable"),
                "off": sum(1 for s in statuses if s["status"] == "off"),
                "requires_collection": len(self.requires_collection),
            },
        }
