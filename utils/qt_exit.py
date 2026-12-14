"""What a Qt object must let go of before Python shuts down.

A Python event filter on the whole application, a native event filter, or a
running timer with no Qt parent outlives the main window. When the
interpreter exits with them in place (sys.exit(app.exec_()), or a script or
test that builds the window and never enters the event loop), Qt sends the
teardown of every widget through the filter into a half-finalised Python, or
stops the timer on a dispatcher that is already gone, and the process ends in
an access violation on its way out (round D152, test_feature_gate).

on_quit(fn) runs fn once: when the application quits (aboutToQuit) or, for a
run that never enters the event loop, at interpreter exit (atexit), whichever
comes first. A bound method is held weakly, so registering never keeps its
object alive. stop_on_quit(timer) stops a timer the same way, holding the
timer weakly too.

The module functions use one process-wide ExitHooks. A test builds its own
ExitHooks (its own quit signal, no atexit) so it can run its registrations
without emitting the shared application's aboutToQuit, which would run every
other module's hooks too.
"""

import atexit
import logging
import weakref

logger = logging.getLogger(__name__)


def _app():
    try:
        from PyQt5 import QtCore
        return QtCore.QCoreApplication.instance()
    except Exception:
        return None


class ExitHooks:
    """A registry of what to let go of on quit.

    quit_signal: the signal that runs it; None means the application's
    aboutToQuit, connected once the application exists. at_exit: also run it
    at interpreter exit."""

    def __init__(self, quit_signal=None, at_exit=True):
        self._pending = []          # getters: each returns the callable to run, or None once its object is gone
        self._signal = quit_signal
        self._connected_to = None   # the application (weakly) or the signal it is connected to
        self._at_exit = at_exit
        self._atexit_hooked = False

    def run_pending(self):
        """Run every registered callable once."""
        todo = list(self._pending)
        del self._pending[:]
        for get in todo:
            fn = get()
            if fn is None:
                continue
            try:
                fn()
            except RuntimeError:
                pass                    # its Qt object is already deleted
            except Exception as e:      # an exit hook never stops the others
                logger.debug("exit hook %r: %s", fn, e)

    def pending(self):
        """The callables still to run (their objects alive)."""
        return [fn for fn in (get() for get in self._pending) if fn is not None]

    def _connect(self):
        if self._signal is not None:
            if self._connected_to is None:
                self._signal.connect(self.run_pending)
                self._connected_to = self._signal
            return
        app = _app()
        if app is not None and (self._connected_to is None or self._connected_to() is not app):
            app.aboutToQuit.connect(self.run_pending)
            self._connected_to = weakref.ref(app)

    def detach(self):
        """Disconnect from the quit signal (a test's own registry)."""
        target = self._connected_to
        self._connected_to = None
        if target is None:
            return
        signal = target if self._signal is not None else getattr(target(), "aboutToQuit", None)
        try:
            if signal is not None:
                signal.disconnect(self.run_pending)
        except (TypeError, RuntimeError):
            pass

    def _add(self, get):
        self._pending[:] = [g for g in self._pending if g() is not None]
        self._pending.append(get)
        if self._at_exit and not self._atexit_hooked:
            atexit.register(self.run_pending)
            self._atexit_hooked = True
        self._connect()

    def on_quit(self, fn):
        """Run fn once when the application quits or Python exits, whichever is first."""
        if getattr(fn, "__self__", None) is not None and hasattr(fn, "__func__"):
            self._add(weakref.WeakMethod(fn))
        else:
            self._add(lambda: fn)
        return fn

    def stop_on_quit(self, timer):
        """Stop a timer with no Qt parent when the application quits or Python exits."""
        ref = weakref.ref(timer)

        def get():
            t = ref()
            return None if t is None else t.stop
        self._add(get)
        return timer


HOOKS = ExitHooks()
on_quit = HOOKS.on_quit
stop_on_quit = HOOKS.stop_on_quit
run_pending = HOOKS.run_pending
pending = HOOKS.pending
