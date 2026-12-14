"""Software rendering for the web views, on request.

QtWebEngine 5.15 draws the Timeline, the chart dashboards and Eye on the GPU.
On some machines - Intel integrated graphics, drivers reached through ANGLE,
virtual machines, Remote Desktop sessions - that path flickers or paints
nothing, and nothing a page does can fix it. Software rendering works
everywhere, a little slower, so it is a switch, off by default. Any one of
these turns it on:

* the setting ``"web_software_rendering": true`` in Crow-Eye's
  ``global_config.json`` (the per-user config folder,
  ``config.case_history_manager.default_config_dir()``: normally
  ``%APPDATA%\\CrowEye\\config``). This is the one that lasts, and the one
  for the installed app;
* ``CROW_EYE_WEB_SOFTWARE=1`` in the environment Crow-Eye starts in. The
  installed app relaunches itself elevated (UAC) and an elevated process
  does not get its parent's environment, so the relaunch carries it over as
  the ``--crow-eye-web-software`` argument (relaunch_args);
* that argument on the command line.

Chromium reads its flags once, when QtWebEngine starts, so Crow Eye.py applies
this before the QApplication exists - next to _prepare_linux_webengine - and a
change takes effect at the next start.
"""

import os

ENV_VAR = "CROW_EYE_WEB_SOFTWARE"
SETTING_KEY = "web_software_rendering"
ARG = "--crow-eye-web-software"
FLAGS_VAR = "QTWEBENGINE_CHROMIUM_FLAGS"
SOFTWARE_FLAGS = ("--disable-gpu", "--disable-gpu-compositing")
_YES = {"1", "true", "yes", "on"}


def _yes(value):
    if isinstance(value, bool):
        return value
    return str(value if value is not None else "").strip().lower() in _YES


def read_setting():
    """The persisted setting (global_config.json), False when it is not set or
    cannot be read."""
    try:
        from config.case_history_manager import read_global_setting
        return _yes(read_global_setting(SETTING_KEY, False))
    except Exception:
        return False


def software_rendering_requested(environ=None, argv=None, setting=None):
    """True when the environment, the command line or the setting asks for it.
    `setting` is the setting's value, or None to read it."""
    environ = os.environ if environ is None else environ
    if _yes(environ.get(ENV_VAR, "")):
        return True
    if ARG in (argv or ()):
        return True
    return _yes(read_setting() if setting is None else setting)


def relaunch_args(environ=None):
    """Arguments for the elevated relaunch that keep the switch: the elevated
    process does not inherit CROW_EYE_WEB_SOFTWARE."""
    environ = os.environ if environ is None else environ
    return [ARG] if _yes(environ.get(ENV_VAR, "")) else []


def apply_software_rendering(environ=None, argv=None, setting=None):
    """Add the software-rendering flags to QTWEBENGINE_CHROMIUM_FLAGS when it
    is asked for. Flags already set are kept and none is added twice; when it
    is not asked for, nothing changes. Returns whether it was asked for."""
    environ = os.environ if environ is None else environ
    if not software_rendering_requested(environ, argv, setting):
        return False
    current = environ.get(FLAGS_VAR, "")
    present = current.split()
    extra = [flag for flag in SOFTWARE_FLAGS if flag not in present]
    if extra:
        environ[FLAGS_VAR] = " ".join([current.strip()] + extra).strip()
    return True
