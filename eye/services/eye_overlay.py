"""Eye's texts for the edition this copy runs.

configs/llm_config.json and the tools' notes speak of what the desktop shows.
A copy that holds the full User Behavior edition also holds
the JSON files of configs/private/ (a folder named in uba/PRIVATE_MODULES.txt,
so the EXE and the public repository never carry it), whose texts replace them:
a tool description that speaks of the lanes that edition stores, and the
notes its tools return with their answers. Where the file is not there,
or cannot be read, Eye keeps the public texts.

    apply_tools(config)          the loaded llm_config.json with the file's
                                 tool fields laid over it (in place)
    note(key, default)           one of the file's notes, else default
"""

import functools
import json
import logging
import os

log = logging.getLogger(__name__)

OVERLAY_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "configs", "private")


@functools.lru_cache(maxsize=1)
def _load() -> dict:
    """The folder's files merged, in name order: {"tools": {...}, "notes": {...}}."""
    merged = {"tools": {}, "notes": {}}
    if not os.path.isdir(OVERLAY_DIR):
        return merged
    for name in sorted(os.listdir(OVERLAY_DIR)):
        path = os.path.join(OVERLAY_DIR, name)
        if not name.lower().endswith(".json") or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as e:
            # A broken file must not take Eye down: the public texts stay
            log.warning("Eye: %s could not be read (%s); the public texts are used",
                        path, type(e).__name__)
            continue
        for key in ("tools", "notes"):
            part = data.get(key) if isinstance(data, dict) else None
            if isinstance(part, dict):
                merged[key].update(part)
    return merged


def apply_tools(config):
    """Lay the file's per-tool fields over the config's tools of that name."""
    fields = _load().get("tools") or {}
    if not isinstance(config, dict) or not isinstance(fields, dict) or not fields:
        return config
    for tool in config.get("tools") or []:
        if isinstance(tool, dict) and isinstance(fields.get(tool.get("name")), dict):
            tool.update(fields[tool.get("name")])
    return config


def note(key: str, default: str = "") -> str:
    """The file's note under key, or default where there is none."""
    notes = _load().get("notes") or {}
    text = notes.get(key) if isinstance(notes, dict) else None
    return text if isinstance(text, str) and text else default
