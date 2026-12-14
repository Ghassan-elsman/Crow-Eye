"""Round LIC registry part 2: the part-1 review's conditions for the move.

1. A replay that does not happen is never silent. The committed machine's
   SYSTEM is dirty with its logs beside it (regf2-machine.tar.gz). When a caller
   opens it with replay=True and the replay cannot run - no temporary folder can
   be made, or the logs do not apply - the caller
     * logs a WARNING (or worse) naming the hive (SYSTEM) and saying it is dirty
       / not replayed, and
     * where the engine records replays today (registry_transaction_log's
       RecoveryResult, which offline_RegClaw writes to registry_hive_state),
       the hive is recorded as dirty and not replayed, with a reason;
   and the parse still completes, reading the hive as collected. Checked for
   offline_RegClaw (warning and registry_hive_state row), offline_ShimCacheClaw
   and parse_status's SYSTEM values (warning), in the moved condition
   (python-registry refused).
2. crow_regf's Hive.__exit__ never replaces an exception raised in the
   with-body, even when closing fails (a view of the buffer still held).
3. registry_hive_walk._path_of's fallback (a record whose path cannot be built)
   goes through crow_regf.safe_text, so a lone surrogate never reaches a row.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf2_conditions.py
"""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402
import regf2_capture as cap  # noqa: E402

_WORK = None


def setUpModule():
    global _WORK
    _WORK = tempfile.mkdtemp(prefix="regf2_cond_")


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def machine(name, spoil_logs=False):
    case = cap.machine_case(os.path.join(_WORK, name))
    if spoil_logs:
        hives = os.path.join(case, "live_acquisition", "Registry_Hives")
        for log in ("SYSTEM.LOG1", "SYSTEM.LOG2"):
            path = os.path.join(hives, log)
            with open(path, "r+b") as handle:
                data = bytearray(handle.read())
                # The base block stays (the log is still SYSTEM's); every entry is gone.
                data[512:] = b"\x00" * (len(data) - 512)
                handle.seek(0)
                handle.write(data)
    return case


def run(case, family, flags=()):
    out = os.path.join(_WORK, "%s-%s-%s.json" % (os.path.basename(case), family, "-".join(f.strip("-") for f in flags)))
    cmd_flags = list(flags)
    import subprocess
    env = dict(os.environ, PYTHONIOENCODING="ascii:backslashreplace")
    subprocess.run([sys.executable, "-B", cap.RUNNER, "moved", family, case, out] + cmd_flags,
                   capture_output=True, text=True, cwd=fx.CROW_EYE, env=env, timeout=1800)
    with open(out, "r", encoding="ascii") as handle:
        return json.load(handle)


def warned_about_system(result):
    for level, _name, message in result.get("log", []):
        low = message.lower()
        if level in ("WARNING", "ERROR", "CRITICAL") and "system" in low \
                and ("not replayed" in low or "dirty" in low):
            return True
    return False


class ReplayThatDoesNotHappenIsNotSilent(unittest.TestCase):

    def check_regclaw(self, case, flags, label):
        fx.crow_regf()
        r = run(case, "regclaw", flags)
        self.assertEqual(r.get("registry_attempts"), [], "%s: python-registry asked for" % label)
        self.assertNotIn("error", r, "%s: the parse did not complete: %s" % (label, r.get("traceback")))
        rows = [json.loads(x) for x in r["tables"].get("registry_hive_state", [])]
        system = [x for x in rows if (x.get("hive_name") or "").upper() == "SYSTEM"]
        self.assertTrue(system, "%s: registry_hive_state has no row for SYSTEM: %s" % (label, rows))
        self.assertEqual([str(x.get("was_dirty")) for x in system], ["1"], "%s: %s" % (label, system))
        self.assertEqual([str(x.get("replayed")) for x in system], ["0"], "%s: %s" % (label, system))
        self.assertTrue(all((x.get("reason") or "").strip() for x in system), "%s: no reason recorded" % label)
        self.assertTrue(warned_about_system(r), "%s: no WARNING names SYSTEM as dirty / not replayed: %s"
                        % (label, r.get("log", [])[:10]))

    def test_regclaw_with_no_temporary_folder(self):
        self.check_regclaw(machine("notemp"), ["--no-temp"], "no temporary folder")

    def test_regclaw_when_the_logs_do_not_apply(self):
        self.check_regclaw(machine("spoiled", spoil_logs=True), [], "logs that do not apply")

    def check_warning(self, family, case, flags, label):
        fx.crow_regf()
        r = run(case, family, flags)
        self.assertEqual(r.get("registry_attempts"), [], "%s/%s: python-registry asked for" % (family, label))
        self.assertNotIn("error", r, "%s/%s: %s" % (family, label, r.get("traceback")))
        self.assertTrue(warned_about_system(r), "%s/%s: no WARNING names SYSTEM as dirty / not replayed: %s"
                        % (family, label, r.get("log", [])[:10]))

    def test_shimcache_and_system_values_warn(self):
        for family in ("shimcache", "system_values"):
            self.check_warning(family, machine("nt-" + family), ["--no-temp"], "no temporary folder")
            self.check_warning(family, machine("sp-" + family, spoil_logs=True), [], "logs that do not apply")


class ExitKeepsTheBodysException(unittest.TestCase):

    def test_a_failing_close_does_not_replace_the_error(self):
        rg = fx.crow_regf()
        work = os.path.join(_WORK, "exit")
        os.makedirs(work)
        files = fx.materialise(work)
        hive_path = files["types16.hve"]

        class BodyError(Exception):
            pass
        hive = rg.open_hive(hive_path, replay=False)
        view = None
        try:
            with self.assertRaises(BodyError):
                with hive:
                    view = memoryview(hive.buffer)
                    raise BodyError("raised in the with-body")
        finally:
            if view is not None:
                view.release()
            hive.close()

    def test_a_clean_close_keeps_it_too(self):
        rg = fx.crow_regf()
        work = os.path.join(_WORK, "exit2")
        os.makedirs(work)
        files = fx.materialise(work)
        with self.assertRaises(KeyError):
            with rg.open_hive(files["types16.hve"], replay=False):
                raise KeyError("body")


class PathFallbackIsStorable(unittest.TestCase):

    def test_path_of_fallback_goes_through_safe_text(self):
        rg = fx.crow_regf()
        from Artifacts_Collectors import registry_hive_walk as rhw

        class Orphan(object):
            name = "bad\ud800key"

            @property
            def path(self):
                raise RuntimeError("no parent chain")

        got = rhw._path_of(object(), Orphan())
        self.assertEqual(got, rg.safe_text("bad\ud800key"))
        self.assertEqual(got, "bad\ufffdkey")
        got.encode("utf-8")

        class Nameless(object):
            @property
            def name(self):
                raise RuntimeError("no name either")
        self.assertEqual(rhw._path_of(object(), Nameless()), "")


if __name__ == "__main__":
    unittest.main()
