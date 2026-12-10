"""Checks the heads-up shown before Steam's "Launch Game with custom arguments" window.

Usage: python3 tools/ui_steam_confirm_check.py <source dir> <output dir> [ip:gameport]
on a private X server (see docs/development.md). Runs the real window as if it were the Flatpak,
against a fake Steam folder in <output dir>, with pings switched off and the steam://run link
written to <output dir>/uris.txt instead of being opened, so no game starts and no server is
contacted. <output dir>/cache/daylauncherz/servers.json must hold a server list (copy the app's
cache). Mod names come from the real Workshop folder when it exists (meta.cpp files only).

Expected: Cancel starts nothing and the heads-up comes back; Continue hands one link to Steam and
remembers the choice; the next join hands the link over without the heads-up; the link lists the
mods by name. Results in <output dir>/result.json, screenshots heads-up.png and toast.png.
"""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, sys.argv[1])
OUT = sys.argv[2]
WANT = sys.argv[3] if len(sys.argv) > 3 else "193.25.252.55:2302"
from daylauncherz import core  # noqa: E402

core.CACHE_TTL = 10 ** 9
core.IN_FLATPAK = True
core.SETTINGS_FILE = os.path.join(OUT, "config", "settings.json")
core.Profile.__init__.__defaults__ = (os.path.join(OUT, "data", "profile.json"),)
core.load_servers.__defaults__ = (False, os.path.join(OUT, "cache", "daylauncherz", "servers.json"),
                                  core.SERVERS_API)


class NoPings:
    """No UDP traffic to thousands of servers for a dialog check."""
    def __init__(self, *a, **k):
        pass

    def pending(self):
        return 0

    def request(self, key, urgent=False):
        return False

    def clear(self):
        pass

    def stop(self):
        pass


core.Pinger = NoPings

# fake Steam: one library with DayZ and the target server's mods (meta.cpp copied from the real one)
STEAM = os.path.join(OUT, "Steam")
os.makedirs(os.path.join(STEAM, "steamapps", "common", "DayZ"), exist_ok=True)
with open(os.path.join(STEAM, "steamapps", "libraryfolders.vdf"), "w") as f:
    f.write('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % STEAM)
_real = core.Steam()
REAL_WS = _real.workshop_dir if _real.found else ""
core.Steam.__init__.__defaults__ = (None, [STEAM])

servers = core.read_json(os.path.join(OUT, "cache", "daylauncherz", "servers.json"), {})
servers = servers.get("result", servers) if isinstance(servers, dict) else servers
target = next((s for s in servers if f"{s['endpoint']['ip']}:{s['gamePort']}" == WANT), None) \
    or next(s for s in servers if len(s.get("mods") or []) > 5 and not s.get("password"))
for mid, _ in core.mod_ids(target):
    d = os.path.join(STEAM, "steamapps", "workshop", "content", core.DAYZ_APPID, mid)
    os.makedirs(d, exist_ok=True)
    real = os.path.join(REAL_WS, mid, "meta.cpp")
    if os.path.isfile(real):
        shutil.copyfile(real, os.path.join(d, "meta.cpp"))

from daylauncherz import app as A  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402

URIS = os.path.join(OUT, "uris.txt")
A.Window.open_uri = lambda self, uri: open(URIS, "a").write(uri + "\n")
result = {"server": f"{target['endpoint']['ip']}:{target['gamePort']}", "mods": len(core.mod_ids(target))}


def uris():
    return open(URIS).read().split() if os.path.exists(URIS) else []


def shot(name):
    subprocess.run(["import", "-window", "root", os.path.join(OUT, name)], timeout=20)


app = A.App()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
steps = []


def later(ms, fn):
    GLib.timeout_add(ms, lambda: fn() and False)


def item_of(win):
    return next(i for i in win.items if i.s is target or core.key(i.s) == core.key(target))


def begin():
    win = app.get_active_window()
    if win is None or not win.items:
        return True
    win.set_default_size(1200, 820)
    item = item_of(win)
    win.start(item, None)                                            # 1. join -> heads-up
    later(1500, lambda: cancel(win, item))
    return False


def dialog(win):
    return win.get_visible_dialog()


def cancel(win, item):
    d = dialog(win)
    result["heads_up_shown_first"] = d is not None
    if d is not None:
        result["heads_up_heading"] = d.get_heading()
        result["heads_up_body"] = d.get_body()
        shot("heads-up.png")
        d.emit("response", "cancel")                                 # 2. cancel
        d.force_close()
    later(1000, lambda: after_cancel(win, item))


def after_cancel(win, item):
    result["uris_after_cancel"] = len(uris())
    result["remembered_after_cancel"] = bool(core.read_json(core.SETTINGS_FILE, {}).get("steam_confirm_explained"))
    win.start(item, None)                                            # 3. join again -> heads-up again
    later(1500, lambda: go(win, item))


def go(win, item):
    d = dialog(win)
    result["heads_up_again_after_cancel"] = d is not None
    if d is not None:
        d.emit("response", "go")                                     # 4. continue
        d.force_close()
    later(1500, lambda: after_go(win, item))


def after_go(win, item):
    result["uris_after_continue"] = len(uris())
    result["remembered_after_continue"] = bool(core.read_json(core.SETTINGS_FILE, {}).get("steam_confirm_explained"))
    shot("toast.png")
    win.start(item, None)                                            # 5. third join -> no heads-up
    later(1500, lambda: finish(win))


def finish(win):
    result["heads_up_on_third_join"] = dialog(win) is not None
    result["uris_after_third_join"] = len(uris())
    u = uris()
    if u:
        body = u[-1][len(f"steam://run/{core.DAYZ_APPID}//"):-1]
        import urllib.parse
        result["args"] = urllib.parse.unquote(body)
    with open(os.path.join(OUT, "result.json"), "w") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    win.close()
    app.quit()


GLib.timeout_add(300, begin)
app.run([])
