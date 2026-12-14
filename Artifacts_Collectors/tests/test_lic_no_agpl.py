"""Round LIC part 3 (0.2.47): no AGPL module is reachable from the
engine Sentinel ships.

  * statically: no `import` / `from ... import` / importlib.import_module /
    __import__ of dissect.target, ntfs, volume, evidence, hypervisor, fat,
    extfs, regf, eventlog or flow.record anywhere in Crow-Eye/ (virtual
    environments, backups and scratch/ aside, and the golden's capture script,
    which reads the old stack on purpose), and none of them in the engine's own
    install lists (requirements.txt, Forensics_Image_parsing/requirements.txt,
    utils/forensic_deps_installer.py);
  * at run time: with the blocker on sys.meta_path, the image chain, partition
    detection, integrity, app_acquisition's sources and the agent's
    shadow-copy session never even ASK for one (a guarded `try: import
    dissect.target` is an attempt: the wheel is not there to be found).

The Apache-2.0 members of the family stay allowed: dissect.cstruct, .util,
.esedb, .database.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_no_agpl.py
"""
import ast
import json
import os
import re
import subprocess
import sys
import unittest
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

SKIP_DIRS = {"crow_eye_venv", "venv", ".venv", "env", "site-packages", "node_modules",
             "__pycache__", ".git", "dist", "build"}
# the one file that imports the old stack on purpose: it records the golden
CAPTURE = os.path.join(HERE, "lic_capture_golden.py")
AGPL_DISTS = {"dissect.target", "dissect.ntfs", "dissect.volume", "dissect.evidence",
              "dissect.hypervisor", "dissect.fat", "dissect.extfs", "dissect.regf",
              "dissect.eventlog", "flow.record"}


def _agpl(name):
    return any(name == n or name.startswith(n + ".") for n in fx.AGPL_MODULES)


def _skipped_dir(path, name):
    low = name.lower()
    if name in SKIP_DIRS or "backup" in low or low.startswith("engine-src"):
        return True
    return os.path.abspath(path) == os.path.join(fx.CROW_EYE, "scratch")


def engine_files():
    for top, dirs, files in os.walk(fx.CROW_EYE):
        dirs[:] = [d for d in dirs if not _skipped_dir(os.path.join(top, d), d)]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(top, name)
                if os.path.abspath(path) != CAPTURE:
                    yield path


def agpl_imports(path):
    """[(line, module)] of every AGPL import the file makes."""
    with open(path, "rb") as fh:
        src = fh.read()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # other files' escape sequences
            tree = ast.parse(src, filename=path)
    except (SyntaxError, ValueError):
        found = []
        pat = re.compile(r"^\s*(?:from|import)\s+((?:dissect|flow)\.[\w.]+)")
        for i, line in enumerate(src.decode("utf-8", "replace").splitlines(), 1):
            m = pat.match(line)
            if m and _agpl(m.group(1)):
                found.append((i, m.group(1)))
        return found
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _agpl(alias.name):
                    found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if _agpl(node.module):
                found.append((node.lineno, node.module))
            elif node.module in ("dissect", "flow"):
                for alias in node.names:
                    full = node.module + "." + alias.name
                    if _agpl(full):
                        found.append((node.lineno, full))
        elif isinstance(node, ast.Call) and node.args:
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            arg = node.args[0]
            if name in ("import_module", "__import__") and isinstance(arg, ast.Constant) \
                    and isinstance(arg.value, str) and _agpl(arg.value):
                found.append((node.lineno, arg.value))
    return found


class StaticallyNoAgplImport(unittest.TestCase):

    def test_no_agpl_import_anywhere_in_the_engine(self):
        hits = []
        for path in engine_files():
            for line, module in agpl_imports(path):
                hits.append("%s:%d imports %s" % (
                    os.path.relpath(path, fx.CROW_EYE).replace("\\", "/"), line, module))
        self.assertEqual([], hits, "AGPL imports left in Crow-Eye/:\n" + fx.say(hits))

    def test_the_scan_sees_what_it_must(self):
        """Harness control (passes by design): the scanner finds each form of
        import, and walks the folders the chain lives in."""
        import tempfile
        probe = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8")
        probe.write("import os\nimport dissect.ntfs\nfrom dissect.target.filesystem import open\n"
                    "from dissect import volume\nfrom flow.record import Record\n"
                    "import importlib\nimportlib.import_module('dissect.evidence.ewf')\n"
                    "__import__('dissect.hypervisor')\nimport dissect.cstruct\n"
                    "from dissect.util.stream import MultipartStream\nimport dissect.esedb\n")
        probe.close()
        try:
            got = sorted(m for _l, m in agpl_imports(probe.name))
        finally:
            os.remove(probe.name)
        self.assertEqual(sorted(["dissect.ntfs", "dissect.target.filesystem", "dissect.volume",
                                 "flow.record", "dissect.evidence.ewf", "dissect.hypervisor"]), got)
        seen = {os.path.relpath(p, fx.CROW_EYE).replace("\\", "/") for p in engine_files()}
        for must in ("Artifacts_Collectors/Forensics_Image_parsing/file_system_accessor.py",
                     "Artifacts_Collectors/Forensics_Image_parsing/partition_detector.py",
                     "Artifacts_Collectors/Forensics_Image_parsing/image_integrity.py",
                     "Artifacts_Collectors/Forensics_Image_parsing/image_collection_wrapper.py",
                     "Artifacts_Collectors/app_acquisition/sources.py",
                     "Artifacts_Collectors/shadow_copies.py"):
            self.assertIn(must, seen)
        self.assertNotIn("Artifacts_Collectors/tests/lic_capture_golden.py", seen)

    def test_the_engines_install_lists_name_no_agpl_package(self):
        """requirements.txt and the runtime installer would bring the AGPL
        wheels back with every install."""
        hits = []
        for rel in ("requirements.txt",
                    "Artifacts_Collectors/Forensics_Image_parsing/requirements.txt"):
            path = os.path.join(fx.CROW_EYE, rel)
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    spec = line.split("#", 1)[0].strip()
                    name = re.split(r"[<>=!~;\[ ]", spec, 1)[0].strip().lower().replace("-", ".").replace("_", ".")
                    if name in AGPL_DISTS:
                        hits.append("%s:%d %s" % (rel, i, spec))
        inst = os.path.join(fx.CROW_EYE, "utils", "forensic_deps_installer.py")
        if os.path.exists(inst):
            with open(inst, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(
                        getattr(t, "id", None) == "DEPENDENCIES" for t in node.targets) \
                        and isinstance(node.value, ast.Dict):
                    for k in node.value.keys:
                        if isinstance(k, ast.Constant) and str(k.value).lower().replace(
                                "-", ".") in AGPL_DISTS:
                            hits.append("utils/forensic_deps_installer.py:%d DEPENDENCIES[%r]"
                                        % (k.lineno, k.value))
        self.assertEqual([], hits, "AGPL packages in the engine's install lists:\n" + fx.say(hits))


class AtRunTimeNoAgplImport(unittest.TestCase):

    def test_the_blocker_refuses_agpl_and_lets_apache_through(self):
        """Harness control (passes by design)."""
        code = ("import sys; sys.path.insert(0, %r); import lic_fixture as fx\n"
                "b = fx.AgplBlocker().install()\n"
                "out = []\n"
                "for m in ('dissect.target.filesystem', 'dissect.ntfs', 'flow.record', "
                "'dissect.evidence.ewf', 'dissect.volume', 'dissect.hypervisor', 'dissect.fat', "
                "'dissect.extfs', 'dissect.regf', 'dissect.eventlog'):\n"
                "    try:\n        __import__(m); out.append('loaded ' + m)\n"
                "    except fx.AgplImportBlocked:\n        out.append('blocked ' + m)\n"
                "import dissect.cstruct, dissect.util.stream\n"
                "out.append('apache ok')\n"
                "print('|'.join(out)); print(len(b.attempts))\n") % HERE
        got = subprocess.run([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, timeout=120)
        text = got.stdout.decode("utf-8", "replace").strip().splitlines()
        self.assertEqual(0, got.returncode, "\n".join(text))
        self.assertTrue(all(x.startswith("blocked ") for x in text[-2].split("|")[:-1]), text[-2])
        self.assertTrue(text[-2].endswith("apache ok"), text[-2])
        self.assertEqual("10", text[-1])

    def test_no_blocked_run_asks_for_an_agpl_module(self):
        """Every blocked run of the round: the images, the sources and the
        shadow-copy session, and each damaged image."""
        _root, _images, cases = fx.session()
        runs = [["images"], ["sources"]] + [["robust:" + c] for c in sorted(cases)]
        asked = []
        for what in runs:
            got = fx.run(True, what)
            for name, where in got.get("agpl_attempts") or []:
                asked.append("%s: %s asked by %s" % (what[0], name, where))
            for name in got.get("agpl_loaded") or []:
                asked.append("%s: %s loaded" % (what[0], name))
            if got.get("crashed") or got.get("timed_out"):
                asked.append("%s: the run did not finish" % what[0])
        self.assertEqual([], sorted(set(asked)), "AGPL reached at run time:\n" + fx.say(sorted(set(asked))))


if __name__ == "__main__":
    unittest.main()
