"""
Shared test guards.

The tool-capability probe persists its verdicts to ``configs/eye_tool_capability.json``
so a model is probed once and never again. That is right for the app and wrong for a
test run: constructing a ModelRouter in a unit test was silently writing entries into
the developer's real config directory (a bogus ``anthropic::mock`` verdict showed up
there). Redirect the cache for the whole session so no test can touch real state,
whether or not it remembers to inject a path.
"""

import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True, scope="session")
def _isolate_tool_capability_cache():
    from eye.services.tool_capability import ToolCapabilityProbe

    original = ToolCapabilityProbe._default_cache_path
    with tempfile.TemporaryDirectory() as tmp:
        ToolCapabilityProbe._default_cache_path = staticmethod(
            lambda: Path(tmp) / "eye_tool_capability.json")
        try:
            yield
        finally:
            ToolCapabilityProbe._default_cache_path = original


@pytest.fixture(autouse=True, scope="module")
def _isolate_user_config_dir():
    """The investigator's own settings live in %APPDATA%/CrowEye/config. No test may
    read or write the real one (and the first-run copy from the old location must
    not run against the developer's machine).

    Per module, never per session: a session-wide patch outlived the Eye suite,
    so a later module in the same run (the correlation engine's behaviour steps
    editor, whose own fixture points APPDATA at its temp folder) read its user
    rules from this fixture's folder instead and failed (round UA's re-review,
    R5; uba/tests/test_ua_rereview.py holds it)."""
    from config import case_history_manager

    original = case_history_manager.default_config_dir
    with tempfile.TemporaryDirectory() as tmp:
        case_history_manager.default_config_dir = lambda: tmp
        try:
            yield
        finally:
            case_history_manager.default_config_dir = original
