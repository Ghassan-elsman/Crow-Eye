"""
Round DM, round 8 - the child process of test_dm8_round8.py (locked with it).

    python dm8_child.py <service.py> <case_dir> <mode> <marker_dir>

Loads narrative_map_service.py by its path (no Qt), then:

  crash_before_append   opens the case and starts a commit; when the commit opens the
                        audit log to append, the process ends at once (os._exit),
                        leaving whatever it wrote before the seal
  startup_hang          starts opening the case and hangs while startup reads the
                        audit log (holding the case lock), after writing
                        <marker_dir>/inside; the parent kills it
"""

import builtins
import importlib.util
import io
import logging
import os
import sys
import time

logging.disable(logging.CRITICAL)
svc_path, case, mode, marker = sys.argv[1:5]
spec = importlib.util.spec_from_file_location("dm8_nms", svc_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
AUDIT = "narrative_map_audit.jsonl"
real_open, real_io_open = builtins.open, io.open

if mode == "crash_before_append":
    s = mod.NarrativeMapService(case, model_name="g")
    s.load_graph()

    def mk(real):
        def _open(file, m="r", *a, **k):
            if "a" in m and str(file).endswith(AUDIT):
                os._exit(3)
            return real(file, m, *a, **k)
        return _open

    builtins.open, io.open = mk(real_open), mk(real_io_open)
    nid = "crash_" + os.urandom(3).hex()
    s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
              "object": {"id": nid, "title": nid, "state": "needs"}})
    os._exit(4)

if mode == "startup_hang":
    def mk(real):
        def _open(file, m="r", *a, **k):
            if "a" not in m and "w" not in m and str(file).endswith(AUDIT):
                open(os.path.join(marker, "inside"), "w").close()
                time.sleep(600)
            return real(file, m, *a, **k)
        return _open

    builtins.open, io.open = mk(real_open), mk(real_io_open)
    mod.NarrativeMapService(case, model_name="g")
    os._exit(5)
