"""
EYE (Enhanced Yield Engine) - AI-Powered Forensic Investigation Assistant

EYE bridges natural language interaction with Crow-eye's SQLite forensic databases,
enabling investigators to query databases conversationally, create semantic rules,
and receive forensic guidance while maintaining strict security controls.
"""

# No __version__ of its own: the Eye ships inside Crow-Eye and is the
# app's version (Crow Eye.py __version__). Its own "0.12.6" was stale.
__author__ = "Crow-eye Forensics"

# Package initialization
from pathlib import Path

# Define package directories
PACKAGE_ROOT = Path(__file__).parent
SERVICES_DIR = PACKAGE_ROOT / "services"
UI_DIR = PACKAGE_ROOT / "ui"
BRIDGE_DIR = PACKAGE_ROOT / "bridge"
MODELS_DIR = PACKAGE_ROOT / "models"
TESTS_DIR = PACKAGE_ROOT / "tests"

__all__ = [
    "__author__",
    "PACKAGE_ROOT",
    "SERVICES_DIR",
    "UI_DIR",
    "BRIDGE_DIR",
    "MODELS_DIR",
    "TESTS_DIR",
]
