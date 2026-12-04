"""Drives the GTK window headless: ping sort, progress line, single refresh, mod links.

Usage (see docs/development.md): python3 tools/ui_smoke.py <source dir> <output dir>
inside the Flatpak, on a private X server. Writes driver.log and mark-* files to <output dir>;
<output dir>/cache/daylauncherz/servers.json must hold a server list (copy the app's cache).
"""
import os, sys, time, json
sys.path.insert(0, sys.argv[1])
OUT = sys.argv[2]
from daylauncherz import core
core.CACHE_TTL = 10 ** 9  # use the copied list, no download
# Flatpak overrides XDG_* given with --env, so point every file at the test folder by hand
core.SETTINGS_FILE = os.path.join(OUT, "config", "settings.json")
core.Profile.__init__.__defaults__ = (os.path.join(OUT, "data", "profile.json"),)
core.load_servers.__defaults__ = (False, os.path.join(OUT, "cache", "daylauncherz", "servers.json"), core.SERVERS_API)
from daylauncherz import app as A
from gi.repository import GLib, Gtk, Gio
log = open(os.path.join(OUT, "driver.log"), "w")
def P(*a):
    print(time.strftime("%H:%M:%S"), *a, file=log, flush=True)
t0 = time.monotonic()
state = {"phase": "start", "sorted_bad": 0, "checks": 0}

def rows(win, n=60):
    m = win.sorted
    return [m.get_item(i) for i in range(min(n, m.get_n_items()))]

def order_ok(win):
    r = rows(win, 400)
    meas = [it.ms for it in r if it.measured and it.ms is not None]
    # replied servers must come first, ascending; unmeasured/silent after
    seen_tail = False
    for it in r:
        good = it.measured and it.ms is not None
        if not good:
            seen_tail = True
        elif seen_tail:
            return False
    return meas == sorted(meas)

def step():
    win = app.get_active_window()
    if win is None:
        return True
    el = time.monotonic() - t0
    if state["phase"] == "start" and win.items:
        win.cv.sort_by_column(win.columns["ping"], Gtk.SortType.ASCENDING)
        state["phase"] = "pinging"; state["since"] = el
        P("sorted by ping; items", len(win.items))
        open(os.path.join(OUT, "mark-pinging"), "w").close()
        return True
    if state["phase"] == "pinging":
        meas = sum(1 for it in win.items if it.measured)
        rep = sum(1 for it in win.items if it.measured and it.ms is not None)
        ok = order_ok(win)
        # sample sort correctness right after a UI tick has had time to run
        state["checks"] += 1
        if not ok:
            state["sorted_bad"] += 1
        P(f"t={el-state['since']:5.1f}s status='{win.status.get_label()}' spinner={win.spinner.get_visible()} "
          f"pending={win.pinger.pending()} measured={meas} replied={rep} order_ok={ok}")
        if win.pinger.pending() == 0 and meas > 0:
            P("ping done in", round(el - state["since"], 1), "s; replied", rep, "of", meas,
              "; order checks bad", state["sorted_bad"], "of", state["checks"])
            open(os.path.join(OUT, "mark-done"), "w").close()
            state["phase"] = "refresh"; state["since"] = el
            # pick a populated replied server with mods, some missing if possible
            cands = [it for it in rows(win, 400) if it.ms is not None and it.mods]
            miss = [it for it in cands if win.missing(it)]
            target = (miss or cands)[0]
            for i in range(win.sorted.get_n_items()):
                if win.sorted.get_item(i) is target:
                    win.selection.set_selected(i); break
            state["target"] = target
            P("selected", target.s.get("name"), target.s.get("players"), "mods", len(target.mods), "missing", len(win.missing(target)))
            P("missing label markup:", win.d_missing.get_label()[:400])
            win.activate_action("win.refresh-server", None)
            P("after refresh click: button", win.refresh_btn.get_label(), win.refresh_btn.get_sensitive(), "row ping measured", target.measured)
        return True
    if state["phase"] == "refresh":
        t = state["target"]
        if t.k not in win.refreshing and t.measured:
            P("refresh done: players", t.s.get("players"), "refreshed", t.refreshed, "ms", t.ms)
            P("top rows:", [(it.s["endpoint"]["ip"], it.s["endpoint"]["port"], it.ms) for it in rows(win, 12)])
            P("details:", win.d_info.get_label())
            P("button:", win.refresh_btn.get_label(), win.refresh_btn.get_sensitive())
            open(os.path.join(OUT, "mark-refreshed"), "w").close()
            state["phase"] = "linger"; state["since"] = el
        elif el - state["since"] > 25:
            P("refresh timeout"); state["phase"] = "linger"; state["since"] = el
        return True
    if state["phase"] == "linger" and el - state["since"] > 3:
        P("quit"); win.close(); app.quit(); return False
    if el > 110:
        P("global timeout"); app.quit(); return False
    return True

app = A.App()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)  # never talk to the owner's running copy
GLib.timeout_add(500, step)
app.run([])
