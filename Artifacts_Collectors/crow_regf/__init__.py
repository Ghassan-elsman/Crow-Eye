r"""crow_regf: Crow-Eye's own registry hive reader (round LIC, release 0.2.47).

Built because the reader Crow-Eye had was not reliable enough to put evidence
on. Standard library only; see hive.py for how it reads and
why, and Artifacts_Collectors/tests/REGF-TEST-CONTRACT.md for what is pinned.

    with crow_regf.open_hive(path) as hive:          # replay=True by default
        key = hive.key("Microsoft\\Windows\\CurrentVersion\\Run")
        for value in key.values():
            value.name, value.type, value.data

`crow_regf.Registry` keeps python-registry's method shapes for callers moving
off it.
"""

from .hive import (  # noqa: F401
    BIG_DATA_SEGMENT,
    BIG_DATA_THRESHOLD,
    Cell,
    HBin,
    Hive,
    HiveError,
    Key,
    KeyNotFound,
    REG_BINARY,
    REG_DWORD,
    REG_DWORD_BIG_ENDIAN,
    REG_EXPAND_SZ,
    REG_FULL_RESOURCE_DESCRIPTOR,
    REG_LINK,
    REG_MULTI_SZ,
    REG_NONE,
    REG_QWORD,
    REG_RESOURCE_LIST,
    REG_RESOURCE_REQUIREMENTS_LIST,
    REG_SZ,
    Value,
    ValueNotFound,
    decode_data,
    filetime_to_utc,
    fold,
    open_hive,
    remove_tree,
    safe_text,
)

__all__ = [
    "open_hive", "remove_tree", "Hive", "Key", "Value", "HBin", "Cell",
    "HiveError", "KeyNotFound", "ValueNotFound",
    "decode_data", "filetime_to_utc", "fold", "safe_text",
    "BIG_DATA_SEGMENT", "BIG_DATA_THRESHOLD",
    "REG_NONE", "REG_SZ", "REG_EXPAND_SZ", "REG_BINARY", "REG_DWORD", "REG_DWORD_BIG_ENDIAN",
    "REG_LINK", "REG_MULTI_SZ", "REG_RESOURCE_LIST", "REG_FULL_RESOURCE_DESCRIPTOR",
    "REG_RESOURCE_REQUIREMENTS_LIST", "REG_QWORD",
]
