"""
Round DM, round 7 - the child process of test_dm7_concurrency.py (locked with it).

    python dm7_child.py <service.py> <case_dir> <tag> <n> <barrier_dir> <mode>

Loads narrative_map_service.py by its path (the eye package's __init__ pulls in Qt,
which a bare child does not need), opens the case, says it is ready, waits for the
parent's "go", then:

  mode "commit"  commits n investigator narratives <tag>0..<tag>n-1, stopping at the
                 first refusal; prints {"sealed": [...], "refused": [errors]} as JSON
  mode "hang"    starts one commit and hangs INSIDE it: at the append to the audit log
                 or at the replace of narrative_map.json, whichever comes first, after
                 writing <barrier_dir>/inside_<tag>; the parent then kills it
"""

import builtins
import importlib.util
import io
import json
import logging
import os
import sys
import time

logging.disable(logging.CRITICAL)
svc_path, case, tag, n, barrier, mode = sys.argv[1:7]
n = int(n)
spec = importlib.util.spec_from_file_location("dm7_nms", svc_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

s = mod.NarrativeMapService(case, model_name="g")
s.load_graph()
open(os.path.join(barrier, f"ready_{tag}"), "w").close()
deadline = time.time() + 60
while not os.path.exists(os.path.join(barrier, "go")):
    if time.time() > deadline:
        print(json.dumps({"sealed": [], "refused": ["no go from the parent"]}))
        sys.exit(2)

if mode == "hang":
    def hang():
        open(os.path.join(barrier, f"inside_{tag}"), "w").close()
        time.sleep(600)

    real_open, real_io_open, real_replace = builtins.open, io.open, os.replace

    def mk(real):
        def _open(file, m="r", *a, **k):
            if "a" in m and str(file).endswith("narrative_map_audit.jsonl"):
                hang()
            return real(file, m, *a, **k)
        return _open

    def _replace(src, dst, *a, **k):
        if str(dst).endswith("narrative_map.json"):
            hang()
        return real_replace(src, dst, *a, **k)

    builtins.open, io.open, os.replace = mk(real_open), mk(real_io_open), _replace
    s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": f"{tag}0", "reason": "r",
              "object": {"id": f"{tag}0", "title": f"{tag}0", "state": "needs"}})
    sys.exit(0)

sealed, refused = [], []
for i in range(n):
    nid = f"{tag}{i}"
    r = s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
                  "object": {"id": nid, "title": nid, "state": "needs"}})
    if r.get("ok"):
        sealed.append(nid)
    else:
        refused.append(r.get("error") or "")
        break
print(json.dumps({"sealed": sealed, "refused": refused}))
