"""Which User Behavior this copy of Crow-Eye runs: the full one or the slim one.

The full User Behavior (who did each activity, and why) is Crow-Eye
Sentinel's. The desktop EXE and the public repository ship without those
modules (uba/private_modules.py strips them), and the same engine then runs
the slim edition:

  - each user session's story: sign-ins, sign-outs, locks and unlocks, and
    the session's facts with their times;
  - the full AI agent activity: sessions, turns, commands, files and the
    programs run;
  - time in front per app, active against left open idle, games included;
  - Replay the day and the Workday with two lanes: AI agent and Other.

The edition is decided once, by whether Sentinel's engine modules import.
"""

import functools
import importlib
import importlib.util
import logging
import sys

FULL, SLIM = "full", "slim"

# The note the slim window shows (and getEdition answers)
SENTINEL_NOTE = ("This edition shows each session's story and the AI agent activity; "
                 "the full User Behavior analysis is in Crow-Eye Sentinel.")

AI, OTHER = "ai", "other"
# The slim edition's lanes, in their order
SLIM_LANES = ({"key": AI, "label": "AI agent"}, {"key": OTHER, "label": "Other"})
# A row is the AI agent's exactly when its rule is one of the agent's own
# records (ai_agents.db: ai_agent_session, ai_agent_turn and their kin)
AI_RULE_PREFIX = "ai_agent"


# The engine modules whose presence makes the full edition
FULL_MODULES = ("uba.engine.computer_own", "uba.engine.who_drove")

# The built-in rules whose evidence only the full edition's modules read: the
# slim edition neither lists nor runs them (no switch, no picker entry, no
# coverage card), since a rule it cannot read would only ever say "found
# nothing".
FULL_ONLY_RULES = ("windows_maintained_file",)

log = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def edition() -> str:
    """"full" when Crow-Eye Sentinel's engine modules import, else "slim".

    A copy without them (the desktop's) is slim, and says nothing of it. A
    copy that holds them but cannot import one (a dependency missing from a
    build) is slim too, and logs a warning naming the module: that flip is
    never silent."""
    for name in FULL_MODULES:
        try:
            present = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            present = False
        if not present:
            return SLIM
    for name in FULL_MODULES:
        try:
            importlib.import_module(name)
        except ImportError as e:
            log.warning("User Behavior runs as the slim edition: %s is present but does not import (%s)",
                        name, e)
            return SLIM
    return FULL


_ABSENT = {}


def private_module(name: str):
    """One of Crow-Eye Sentinel's engine modules (FULL_MODULES, by its name
    in uba.engine), or None where it is absent or does not import: what
    ``try: from uba.engine import <name> / except ImportError`` answers.

    Python keeps a module that imported (sys.modules), never one that did
    not: in the slim edition every such try asked the import system again,
    some 70 us each, once or more per event (D152-PERF). An absence is kept
    here, beside the import path and the finders it was found with, so a
    change to either asks again. Only an absence is kept: the module itself
    (or uba / uba.engine) not found. A module that is there but fails to
    import - a missing dependency of its own, any other ImportError - answers
    None and is asked again next time, as the try/except did."""
    full = "uba.engine." + name
    mod = sys.modules.get(full)
    if mod is not None:
        return mod
    # The path as a list compared item by item (each item first by
    # identity) and the finders by their ids, both made in C: a tuple of the
    # path and a generator over the finders' ids, made on every call, were
    # 2.3 s of the slim edition's first open (D152-PERF2, 950,000 calls).
    kept = _ABSENT.get(full)
    if kept is not None and kept[0] == sys.path and kept[1] == list(map(id, sys.meta_path)):
        return None
    where = (list(sys.path), list(map(id, sys.meta_path)))
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as e:
        if e.name in (full, "uba.engine", "uba"):
            _ABSENT[full] = where
        return None
    except ImportError:
        return None


def is_slim() -> bool:
    return edition() == SLIM


def slim_lanes() -> list:
    return [dict(x) for x in SLIM_LANES]


def rules_of_this_edition(rules) -> list:
    """The built-in rules this edition lists and runs: every one in the full
    edition; in the slim one, all but FULL_ONLY_RULES."""
    if not is_slim():
        return list(rules)
    return [r for r in rules if r.get("id") not in FULL_ONLY_RULES]


def lane_of(row) -> str:
    """A row's slim lane: "ai" for the AI agent's own records, "other" for
    everything else."""
    rule = str((row or {}).get("rule_id") or "")
    return AI if rule.startswith(AI_RULE_PREFIX) else OTHER


def describe() -> dict:
    """What getEdition answers: {"edition", "note", "lanes"}. The full
    edition's lanes are the window's own (null)."""
    if is_slim():
        return {"edition": SLIM, "note": SENTINEL_NOTE, "lanes": slim_lanes()}
    return {"edition": FULL, "note": "", "lanes": None}
