"""Checks that a signal (Ctrl+C in a terminal, or a plain kill) closes the window the normal way.

Usage: python3 tools/ui_signal_check.py <source dir> <output dir> <INT|TERM>
inside the Flatpak, on a private X server, like tools/ui_smoke.py (see docs/development.md).
Once the server list is in the window, the script resizes the window (the size is saved only
when the window closes) and sends the signal to its own process. A good run exits with 0,
prints no traceback and leaves settings.json in <output dir>/config with width 1111.
"""
import os
import signal
import sys

sys.path.insert(0, sys.argv[1])
OUT, SIG = sys.argv[2], getattr(signal, "SIG" + sys.argv[3])
from daylauncherz import core  # noqa: E402

core.CACHE_TTL = 10 ** 9
core.SETTINGS_FILE = os.path.join(OUT, "config", "settings.json")
core.Profile.__init__.__defaults__ = (os.path.join(OUT, "data", "profile.json"),)
core.load_servers.__defaults__ = (False, os.path.join(OUT, "cache", "daylauncherz", "servers.json"),
                                  core.SERVERS_API)
from daylauncherz import app as A  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402

app = A.App()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
if hasattr(A, "install_signal_handlers"):
    A.install_signal_handlers(app)


def ready():
    win = app.get_active_window()
    if win is None or not win.items:
        return True
    win.set_default_size(1111, 777)
    GLib.timeout_add(500, lambda: os.kill(os.getpid(), SIG) and False)
    return False


GLib.timeout_add(200, ready)
code = app.run([])
print("exit code from run:", code, file=sys.stderr)
sys.exit(code)
