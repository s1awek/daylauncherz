"""DayLauncherZ Classic: a plain Tk window with the same job as the GTK app.

Browse DayZ servers, see missing mods, join with one click. All data and Steam logic comes
from daylauncherz.core; the profile (favourites, history, blocklist) is shared with the GTK app.
"""
import os
import subprocess
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import messagebox, simpledialog, ttk

from . import core

SETTINGS_PATH = os.path.join(core.CONFIG_DIR, "classic.json")
ICON_SIZES = (32, 64, 128, 256)
VIEWS = ("All", "Favourites", "Recently played", "Blocked")
KINDS = ("All", "Official", "Community")
PING_LIMITS = ("No limit", "40", "60", "80", "100", "150")


def icon_paths(size):
    here = os.path.dirname(os.path.abspath(__file__))
    return [
        os.path.join(here, "..", "data", "icons", f"daylauncherz-{size}.png"),
        f"/app/share/daylauncherz/icons/daylauncherz-{size}.png",
        f"/usr/share/icons/hicolor/{size}x{size}/apps/{core.APP_ID}.png",
    ]


def open_uri(target):
    try:
        subprocess.Popen(["xdg-open", target], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


class App:
    def __init__(self, root):
        self.root = root
        self.profile = core.Profile()
        self.settings = core.read_json(SETTINGS_PATH, {})
        if not isinstance(self.settings, dict):
            self.settings = {}
        self.steam = core.Steam(self.settings.get("steam_override") or None)
        self.servers = []
        self.shown = []
        self.played = {}
        self.waiting = None  # ModWait for the server whose mods we are waiting for
        self.ping = {}  # (ip, query port) -> ms, or None when silent
        self.pending = set()
        self.installed = set()
        self.mod_sizes = {}  # Workshop id -> bytes, cached for the session
        # 8 parallel queries only, to stay gentle on the network
        self.pool = ThreadPoolExecutor(max_workers=8)
        root.title("DayLauncherZ Classic")
        root.geometry("1250x700")
        style = ttk.Style()
        style.configure("Treeview", rowheight=26, font=("Sans", 11))
        style.configure("Treeview.Heading", font=("Sans", 11, "bold"))

        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        ttk.Button(top, text="Refresh list", command=lambda: self.reload(True)).pack(side="right")
        ttk.Label(top, text="Search:").pack(side="left")
        self.q = tk.StringVar()
        e = ttk.Entry(top, textvariable=self.q, width=28)
        e.pack(side="left", padx=6)
        e.bind("<KeyRelease>", lambda _: self.refresh_view())
        ttk.Label(top, text="List:").pack(side="left", padx=(6, 2))
        self.view = tk.StringVar(value=VIEWS[0])
        self.combo(top, self.view, VIEWS, 15)
        self.only_free = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="With free slots", variable=self.only_free,
                        command=self.refresh_view).pack(side="left", padx=6)
        self.only_1pp = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="First person only", variable=self.only_1pp,
                        command=self.refresh_view).pack(side="left", padx=6)
        ttk.Label(top, text="Servers:").pack(side="left", padx=(12, 2))
        self.kind = tk.StringVar(value=KINDS[0])
        self.combo(top, self.kind, KINDS, 12)
        ttk.Label(top, text="Max ping:").pack(side="left", padx=(12, 2))
        self.max_ping = tk.StringVar(value=PING_LIMITS[0])
        self.combo(top, self.max_ping, PING_LIMITS, 9)

        cols = ("fav", "ping", "players", "map", "kind", "view", "mods", "addr", "name")
        heads = ("Fav", "Ping", "Players", "Map", "Type", "View", "Mods", "Address", "Name")
        widths = (40, 95, 105, 120, 100, 60, 150, 170, 600)
        frame = ttk.Frame(root)
        frame.pack(fill="both", expand=True, padx=8)
        self.tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        self.heads = dict(zip(cols, heads))
        self.sort_col, self.sort_rev = "players", True
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h, command=lambda c=c: self.sort_by(c))
            self.tree.column(c, width=w, anchor="w", stretch=(c == "name"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.draw_headings()
        self.tree.tag_configure("ok", foreground="#1b7a1b")
        self.tree.tag_configure("miss", foreground="#a05a00")
        self.tree.tag_configure("full", background="#efe3e3")
        self.tree.bind("<Double-1>", lambda _: self.join())
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.show_details())

        bottom = ttk.Frame(root, padding=8)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Play", command=self.join).pack(side="left")
        ttk.Button(bottom, text="Favourite +/-", command=self.toggle_fav).pack(side="left", padx=6)
        ttk.Button(bottom, text="Block +/-", command=self.toggle_black).pack(side="left", padx=6)
        ttk.Button(bottom, text="Open missing mods in Steam",
                   command=self.open_missing).pack(side="left", padx=6)
        self.status = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status, font=("Sans", 11)).pack(side="left", padx=12)
        self.dl_info = tk.StringVar(value="")
        ttk.Label(root, textvariable=self.dl_info, padding=(8, 0, 8, 2),
                  font=("Sans", 12, "bold")).pack(fill="x")
        self.details = tk.StringVar(value="")
        ttk.Label(root, textvariable=self.details, padding=(8, 0, 8, 8), wraplength=1200,
                  justify="left").pack(fill="x")

        self.load_settings()
        root.protocol("WM_DELETE_WINDOW", self.close)
        if not self.steam.found:
            self.status.set("DayZ was not found. Install it through Steam, then restart.")
        self.reload()

    def combo(self, parent, var, values, width):
        cb = ttk.Combobox(parent, textvariable=var, width=width, state="readonly", values=values)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _: self.refresh_view())
        return cb

    # ------------------------------------------------------------ settings

    def setting_vars(self):
        return {"search": self.q, "view": self.view, "only_free": self.only_free,
                "only_1pp": self.only_1pp, "kind": self.kind, "max_ping": self.max_ping}

    def load_settings(self):
        st = self.settings
        for k, var in self.setting_vars().items():
            if k in st:
                try:
                    var.set(st[k])
                except tk.TclError:
                    pass
        if self.view.get() not in VIEWS:
            self.view.set(VIEWS[0])
        if self.kind.get() not in KINDS:
            self.kind.set(KINDS[0])
        if self.max_ping.get() not in PING_LIMITS:
            self.max_ping.set(PING_LIMITS[0])
        if st.get("sort_col") in self.heads:
            self.sort_col, self.sort_rev = st["sort_col"], bool(st.get("sort_rev"))
            self.draw_headings()
        if st.get("geometry"):
            try:
                self.root.geometry(st["geometry"])
            except tk.TclError:
                pass

    def save_settings(self):
        st = dict(self.settings)
        st.update({k: v.get() for k, v in self.setting_vars().items()})
        st.update(sort_col=self.sort_col, sort_rev=self.sort_rev)
        if self.root.winfo_width() > 200:  # skip the 1x1 size before the window is mapped
            st["geometry"] = self.root.geometry()
        self.settings = st
        try:
            core.write_json(SETTINGS_PATH, st)
        except OSError:
            pass

    def close(self):
        self.save_settings()
        # drop queued pings, otherwise the process lingers after the window closes
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    # ------------------------------------------------------------ data

    def reload(self, force=False):
        self.status.set("Downloading the server list...")

        def work():
            try:
                servers, age = core.load_servers(force)
                self.root.after(0, self.loaded, servers, age, None)
            except Exception as ex:  # network, JSON
                self.root.after(0, self.loaded, None, 0, ex)
        threading.Thread(target=work, daemon=True).start()

    def loaded(self, servers, age, err):
        if err:
            self.status.set(f"Could not download the list: {err}")
            return
        self.servers = servers
        self.ping.clear()
        self.status.set(f"{len(servers)} servers, list is {int(age) // 60} min old")
        self.refresh_view()

    def missing(self, s):
        return [(i, n) for i, n in core.mod_ids(s) if i not in self.installed]

    def refresh_view(self):
        self.installed = self.steam.installed_mods()
        favs = self.profile.favourites()
        black = self.profile.blocked()
        played = self.played = self.profile.played()
        q = self.q.get().strip()
        view = self.view.get()
        lst = [s for s in self.servers if core.matches(s, q)] if q else list(self.servers)
        if view == "Favourites":
            lst = [s for s in lst if core.key(s) in favs]
        elif view == "Recently played":
            lst = [s for s in lst if core.key(s) in played]
        elif view == "Blocked":
            lst = [s for s in lst if core.key(s) in black]
        else:
            lst = [s for s in lst if core.key(s) not in black]
        if self.only_free.get():
            lst = [s for s in lst if s.get("players", 0) < s.get("maxPlayers", 0)]
        if self.kind.get() == "Official":
            lst = [s for s in lst if core.is_official(s)]
        elif self.kind.get() == "Community":
            lst = [s for s in lst if not core.is_official(s)]
        if self.only_1pp.get():
            lst = [s for s in lst if s.get("firstPersonOnly")]
        lst = sorted(lst, key=lambda s: -s.get("players", 0))[:300]
        mp = self.max_ping.get()
        if mp.isdigit():
            # unmeasured rows stay until their answer comes back
            lst = [s for s in lst if core.key(s) not in self.ping
                   or (self.ping[core.key(s)] is not None and self.ping[core.key(s)] <= int(mp))]
        lst.sort(key=self.sort_key, reverse=self.sort_rev)
        if view == "Recently played":
            lst.sort(key=lambda s: -played.get(core.key(s), 0))
        self.shown = lst
        self.save_settings()
        self.tree.delete(*self.tree.get_children())
        for n, s in enumerate(lst):
            miss = len(self.missing(s))
            mods = len(core.mod_ids(s))
            if miss:
                mtxt = f"{mods}, {miss} missing"
            else:
                mtxt = f"{mods}, all installed" if mods else "no mods"
            pw = " (password)" if s.get("password") else ""
            full = core.is_full(s)
            tags = ("miss" if miss else "ok",) + (("full",) if full else ())
            k = core.key(s)
            self.tree.insert("", "end", iid=str(n), tags=tags, values=(
                "X" if k in black else ("★" if k in favs else ""),
                self.ping_text(s),
                f"{s.get('players', 0)}/{s.get('maxPlayers', 0)}" + (" full" if full else ""),
                core.map_name(s),
                "Official" if core.is_official(s) else "Community",
                "1PP" if s.get("firstPersonOnly") else "3PP", mtxt, core.address(s),
                s.get("name", "") + pw))
        self.measure(lst)

    def sort_by(self, col):
        if self.sort_col == col:
            self.sort_rev = not self.sort_rev
        else:
            self.sort_col, self.sort_rev = col, col in ("players", "fav")
        self.draw_headings()
        self.refresh_view()

    def draw_headings(self):
        for c, h in self.heads.items():
            arrow = (" ▼" if self.sort_rev else " ▲") if c == self.sort_col else ""
            self.tree.heading(c, text=h + arrow)

    def sort_key(self, s):
        c = self.sort_col
        if c == "ping":
            p = self.ping.get(core.key(s))
            # unmeasured and silent servers always at the bottom
            return (p is None) != self.sort_rev, p or 0
        if c == "players":
            return s.get("players", 0), s.get("maxPlayers", 0)
        if c == "mods":
            return len(self.missing(s)), len(core.mod_ids(s))
        if c == "fav":
            return core.key(s) in self.profile.favourites()
        if c == "kind":
            return core.is_official(s)
        if c == "view":
            return bool(s.get("firstPersonOnly"))
        if c == "addr":
            return tuple(int(x) if x.isdigit() else 0 for x in s["endpoint"]["ip"].split(".")), s["gamePort"]
        if c == "map":
            return core.map_name(s).lower()
        return str(s.get(c, "")).lower()

    def ping_text(self, s):
        k = core.key(s)
        if k not in self.ping:
            return "..."
        ms = self.ping[k]
        if ms is None:
            return "no reply"
        dot = "\U0001f7e2" if ms <= 60 else ("\U0001f7e1" if ms <= 100 else "\U0001f534")
        return f"{dot} {ms} ms"  # the number stays the meaning

    def measure(self, lst):
        for s in lst:
            k = core.key(s)
            if k not in self.ping and k not in self.pending:
                self.pending.add(k)
                try:
                    self.pool.submit(self.measure_one, k)
                except RuntimeError:  # pool already shut down
                    self.pending.discard(k)
                    return

    def measure_one(self, k):
        ms = core.ping(*k)
        try:
            self.root.after(0, self.got_ping, k, ms)
        except (RuntimeError, tk.TclError):  # window closed meanwhile
            pass

    def got_ping(self, k, ms):
        self.pending.discard(k)
        self.ping[k] = ms
        for n, s in enumerate(self.shown):
            if core.key(s) == k and self.tree.exists(str(n)):
                self.tree.set(str(n), "ping", self.ping_text(s))
        # re-apply the ping filter or sort once the batch is done
        if not self.pending and (self.max_ping.get().isdigit() or self.sort_col == "ping"):
            self.refresh_view()

    def selected(self):
        sel = self.tree.selection()
        return self.shown[int(sel[0])] if sel else None

    def show_details(self):
        s = self.selected()
        if not s:
            return
        miss = self.missing(s)
        self.show_download_size(s)
        last = self.played.get(core.key(s))
        txt = (f"You last played here on {time.strftime('%d.%m %H:%M', time.localtime(last))}. "
               if last else "")
        txt += f"Server time {s.get('time', '?')}, version {s.get('version', '?')}. "
        txt += ("Missing mods: " + ", ".join(n for _, n in miss)) if miss else "You have all the mods."
        self.details.set(txt)

    def show_download_size(self, s):
        miss = [i for i, _ in self.missing(s)]
        if not miss:
            self.dl_info.set("You have all the mods, ready to play." if core.mod_ids(s) else "")
            return
        unknown = [i for i in miss if i not in self.mod_sizes]
        if unknown:
            self.dl_info.set(f"{len(miss)} mods to download, checking the size...")

            def work():
                try:
                    sizes = core.workshop_sizes(unknown)
                except Exception:
                    sizes = {}
                self.root.after(0, self.got_sizes, s, sizes)
            threading.Thread(target=work, daemon=True).start()
            return
        need = sum(self.mod_sizes[i] for i in miss)
        have_n = len(core.mod_ids(s)) - len(miss)
        self.dl_info.set(f"To download: {core.human_size(need)} ({len(miss)} of {len(core.mod_ids(s))} mods)"
                         + (f"; you already have {have_n}" if have_n else ""))

    def got_sizes(self, s, sizes):
        self.mod_sizes.update(sizes)
        for i, _ in self.missing(s):
            self.mod_sizes.setdefault(i, 0)  # unknown item: do not ask again
        if self.selected() is s:
            self.show_download_size(s)

    # ------------------------------------------------------------ actions

    def toggle_fav(self):
        s = self.selected()
        if not s:
            return
        self.profile.toggle_favourite(s)
        self.refresh_view()

    def toggle_black(self):
        s = self.selected()
        if not s:
            return
        if self.profile.toggle_blocked(s):
            self.status.set("Blocked: it disappears from the All list")
        else:
            self.status.set("Removed from the blocked list")
        self.refresh_view()

    def open_missing(self):
        s = self.selected()
        if not s:
            return
        self.installed = self.steam.installed_mods()
        for i, _ in self.missing(s):
            open_uri(core.workshop_uri(i))

    def join(self):
        s = self.selected()
        if not s:
            self.status.set("Select a server first")
            return
        if not self.steam.found:
            self.status.set("DayZ was not found. Install it through Steam, then restart.")
            return
        password = None
        if s.get("password"):
            password = simpledialog.askstring("Server password", s.get("name", "")[:80] + "\n\nPassword:",
                                              show="*", parent=self.root)
            if password is None:
                return
        self.installed = self.steam.installed_mods()
        if self.missing(s):
            if self.waiting:
                self.waiting.cancel()
            self.waiting = ModWait(self, s, password)
            return
        self.start(s, password)

    def start(self, s, password):
        self.waiting = None
        running = core.dayz_running(self.steam)
        if running == "game":
            self.status.set("DayZ is already running. Quit it before joining another server.")
            return
        if running == "launcher":
            # Steam treats the open official launcher as the running game and only focuses it
            if not messagebox.askyesno("DayZ Launcher is open",
                                       "Steam will not start the game while the official DayZ "
                                       "Launcher is open.\nClose it and join the server?",
                                       parent=self.root):
                return
            self.status.set("Closing the DayZ Launcher...")

            def work():
                ok = core.close_launcher()
                self.root.after(0, self.after_close, s, password, ok)
            threading.Thread(target=work, daemon=True).start()
            return
        self.do_launch(s, password)

    def after_close(self, s, password, ok):
        if not ok:
            self.status.set("The DayZ Launcher did not close. Close it yourself and press Play.")
            return
        self.root.after(2000, self.do_launch, s, password)

    def do_launch(self, s, password):
        try:
            target = core.launch(self.steam, s, self.profile.player, password)
        except OSError as ex:
            self.status.set(f"Could not start the game: {ex}")
            return
        if isinstance(target, str):
            open_uri(target)
        self.profile.remember_join(s)
        self.status.set(f"Starting DayZ: {s.get('name', '')[:60]}")
        self.refresh_view()


class ModWait:
    """Window shown while Steam downloads the server's missing mods; joins when all are in."""

    def __init__(self, app, server, password):
        self.app, self.s, self.password = app, server, password
        self.ids = [i for i, _ in app.missing(server)]
        self.names = dict(core.mod_ids(server))
        self.sizes = {}
        self.cancelled = False
        w = self.win = tk.Toplevel(app.root)
        w.title("Missing mods")
        w.geometry("760x520")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        ttk.Label(w, text=f"{len(self.ids)} mods missing", font=("Sans", 16, "bold"),
                  padding=(12, 12, 12, 2)).pack(anchor="w")
        ttk.Label(w, text=server.get("name", ""), padding=(12, 0, 12, 8)).pack(anchor="w")
        self.bar = ttk.Progressbar(w, mode="determinate", maximum=1000)
        self.bar.pack(fill="x", padx=12)
        self.summary = tk.StringVar(value="Checking mod sizes...")
        ttk.Label(w, textvariable=self.summary, font=("Sans", 12),
                  padding=(12, 6)).pack(anchor="w")
        self.tree = ttk.Treeview(w, columns=("name", "size", "state"), show="headings")
        for c, h, wd in (("name", "Mod", 380), ("size", "Size", 100), ("state", "State", 220)):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=wd, anchor="w", stretch=(c == "name"))
        self.tree.tag_configure("done", foreground="#1b7a1b")
        self.tree.tag_configure("dl", foreground="#1f5fbf")
        self.tree.tag_configure("none", foreground="#a05a00")
        for i in self.ids:
            self.tree.insert("", "end", iid=i, values=(self.names.get(i, i), "", ""))
        self.tree.pack(fill="both", expand=True, padx=12, pady=6)
        b = ttk.Frame(w, padding=12)
        b.pack(fill="x")
        ttk.Button(b, text="Subscribe to missing mods in Steam",
                   command=self.open_missing).pack(side="left")
        ttk.Button(b, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Label(b, text="The game starts by itself when everything is downloaded.").pack(
            side="left", padx=12)
        threading.Thread(target=self.fetch_sizes, daemon=True).start()
        self.tick()

    def fetch_sizes(self):
        try:
            sizes = core.workshop_sizes(self.ids)
        except Exception:  # sizes are only for the progress bar
            sizes = {}
        try:
            self.app.root.after(0, self.set_sizes, sizes)
        except (RuntimeError, tk.TclError):
            pass

    def set_sizes(self, sizes):
        self.sizes = sizes

    def open_missing(self):
        # only items Steam is not downloading yet; each opens its Workshop page in Steam
        for i in self.ids:
            if core.Steam.mod_state(self.app.steam, i)[0] == "none":
                open_uri(core.workshop_uri(i))

    def tick(self):
        if self.cancelled:
            return
        steam = self.app.steam
        done_n, have, total, waiting = 0, 0, 0, 0
        for i in self.ids:
            size = self.sizes.get(i, 0)
            total += size
            st, got = steam.mod_state(i)
            if st == "done":
                done_n += 1
                have += size
                state, tag = "downloaded", "done"
            elif st == "downloading":
                have += min(got, size) if size else got
                pct = f" {got * 100 // size}%" if size else ""
                state, tag = f"downloading{pct}", "dl"
            else:
                waiting += 1
                state, tag = "not downloading (subscribe)", "none"
            self.tree.item(i, values=(self.names.get(i, i),
                                      core.human_size(size) if size else "?", state), tags=(tag,))
        frac = (have / total) if total else (done_n / max(1, len(self.ids)))
        self.bar["value"] = int(frac * 1000)
        txt = f"Downloaded {done_n} of {len(self.ids)} mods"
        if total:
            txt += f", {core.human_size(have)} of {core.human_size(total)}"
        if waiting:
            txt += f". {waiting} not subscribed or queued in Steam"
        self.summary.set(txt)
        self.app.status.set(f"Mods: {done_n}/{len(self.ids)}")
        if done_n == len(self.ids):
            self.summary.set("All mods downloaded, starting the game...")
            self.app.root.after(5000, self.finish)
            return
        self.app.root.after(3000, self.tick)

    def finish(self):
        if self.cancelled:
            return
        self.win.destroy()
        self.app.waiting = None
        self.app.installed = self.app.steam.installed_mods()
        self.app.start(self.s, self.password)

    def cancel(self):
        self.cancelled = True
        self.app.waiting = None
        self.app.status.set("Stopped waiting for mods")
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def set_icons(root):
    icons = []
    for size in ICON_SIZES:
        for f in icon_paths(size):
            if os.path.isfile(f):
                try:
                    icons.append(tk.PhotoImage(file=f))
                    break
                except tk.TclError:
                    pass
    if icons:
        try:
            root.iconphoto(True, *icons)
        except tk.TclError:
            pass
    root._icons = icons  # keep references alive


def main():
    root = tk.Tk(className="daylauncherz-classic")  # WM_CLASS matches the .desktop file
    set_icons(root)
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
