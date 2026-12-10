"""GTK 4 / libadwaita window: browse servers, see missing mods, join with one click."""
import os
import signal
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from . import core  # noqa: E402

VIEWS = ["All servers", "Favourites", "Recently played", "Blocked"]
KINDS = ["Official and community", "Official only", "Community only"]
PINGS = [("Any ping", 0), ("Ping up to 40 ms", 40), ("Ping up to 60 ms", 60),
         ("Ping up to 80 ms", 80), ("Ping up to 100 ms", 100), ("Ping up to 150 ms", 150)]
STYLES = ["Follow system", "Light", "Dark"]
PING_BATCH = 500  # servers pinged up front when a ping filter or ping sort needs numbers
UI_TICK_MS = 1000  # how often answers re-sort the list and update the progress line
WORKSHOP_PAGE = "https://steamcommunity.com/sharedfiles/filedetails/?id={}"

CSS = b"""
.play-button { font-size: 1.25em; font-weight: bold; padding: 10px 40px; }
.server-title { font-size: 1.25em; font-weight: bold; }
.download-line { font-weight: bold; }
.fav-star { color: @accent_color; }
.mods-wait-header { font-size: 1.6em; font-weight: bold; }
columnview > listview > row { min-height: 30px; }
.filter-bar { padding: 6px 12px; }
.details { padding: 10px 14px 14px 14px; }
"""


def ordering(a, b):
    return Gtk.Ordering.SMALLER if a < b else (Gtk.Ordering.LARGER if a > b else Gtk.Ordering.EQUAL)


class ServerItem(GObject.Object):
    __gtype_name__ = "DayLauncherZServer"
    version = GObject.Property(type=int, default=0)

    def __init__(self, s):
        super().__init__()
        self.s = s
        self.k = core.key(s)
        self.mods = core.mod_ids(s)
        self.measured = False
        self.ms = None
        self.refreshed = None  # time of the last single-server refresh

    def update(self, s):
        self.s = s
        self.mods = core.mod_ids(s)

    def touch(self):
        self.version += 1


class ModWait(Adw.Dialog):
    """Shown while Steam downloads the server's missing mods; joins once all are in."""

    def __init__(self, app, item, password):
        super().__init__(title="Waiting for mods", content_width=640, content_height=560)
        self.app, self.item, self.password = app, item, password
        self.ids = [i for i, _ in app.missing(item)]
        self.names = dict(item.mods)
        self.sizes = {i: app.mod_sizes[i] for i in self.ids if i in app.mod_sizes}
        self.done = False
        self.timer = None

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                      margin_start=18, margin_end=18, margin_bottom=18)
        head = Gtk.Label(label=f"{len(self.ids)} mods missing", xalign=0)
        head.add_css_class("mods-wait-header")
        box.append(head)
        sub = Gtk.Label(label=item.s.get("name", ""), xalign=0, ellipsize=Pango.EllipsizeMode.END)
        sub.add_css_class("dim-label")
        box.append(sub)
        self.bar = Gtk.ProgressBar(margin_top=6)
        box.append(self.bar)
        self.summary = Gtk.Label(label="Checking mod sizes...", xalign=0, wrap=True)
        box.append(self.summary)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        self.rows = {}
        for i in self.ids:
            row = Adw.ActionRow(title=GLib.markup_escape_text(self.names.get(i, i)))
            state = Gtk.Label()
            row.add_suffix(state)
            self.list.append(row)
            self.rows[i] = (row, state)
        scroll = Gtk.ScrolledWindow(vexpand=True, child=self.list, margin_top=6)
        box.append(scroll)
        hint = Gtk.Label(label="The game starts by itself when every mod is downloaded.",
                         xalign=0, wrap=True)
        hint.add_css_class("dim-label")
        box.append(hint)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        subscribe = Gtk.Button(label="Subscribe to missing mods in Steam")
        subscribe.add_css_class("suggested-action")
        subscribe.connect("clicked", lambda *_: self.subscribe())
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        buttons.append(cancel)
        buttons.append(subscribe)
        box.append(buttons)
        view.set_content(box)
        self.set_child(view)
        self.connect("closed", self.on_closed)

        missing_sizes = [i for i in self.ids if i not in self.sizes]
        if missing_sizes:
            threading.Thread(target=self.fetch_sizes, args=(missing_sizes,), daemon=True).start()
        self.tick()
        self.timer = GLib.timeout_add_seconds(3, self.tick)

    def fetch_sizes(self, ids):
        try:
            sizes = core.workshop_sizes(ids)
        except Exception:  # sizes only feed the progress bar
            sizes = {}
        GLib.idle_add(self.got_sizes, sizes)

    def got_sizes(self, sizes):
        self.sizes.update(sizes)
        self.app.mod_sizes.update(sizes)
        return False

    def subscribe(self):
        # only items Steam is not downloading yet; each opens its Workshop page in Steam
        for i in self.ids:
            if self.app.steam.mod_state(i)[0] == "none":
                self.app.open_uri(core.workshop_uri(i))

    def tick(self):
        if self.done:
            return False
        done_n, have, total, waiting = 0, 0, 0, 0
        for i in self.ids:
            size = self.sizes.get(i, 0)
            total += size
            state, got = self.app.steam.mod_state(i)
            row, lbl = self.rows[i]
            row.set_subtitle(core.human_size(size) if size else "size unknown")
            if state == "done":
                done_n += 1
                have += size
                text, css = "Downloaded", "success"
            elif state == "downloading":
                have += min(got, size) if size else got
                text = f"Downloading {got * 100 // size}%" if size else "Downloading"
                css = "accent"
            else:
                waiting += 1
                text, css = "Not subscribed", "warning"
            lbl.set_label(text)
            lbl.set_css_classes([css])
        frac = (have / total) if total else (done_n / max(1, len(self.ids)))
        self.bar.set_fraction(min(1.0, frac))
        txt = f"Downloaded {done_n} of {len(self.ids)} mods"
        if total:
            txt += f", {core.human_size(have)} of {core.human_size(total)}"
        if waiting:
            txt += f". {waiting} not subscribed yet or still queued in Steam."
        self.summary.set_label(txt)
        if done_n == len(self.ids):
            self.done = True
            self.summary.set_label("All mods downloaded. Starting the game...")
            self.app.installed = self.app.steam.installed_mods()
            GLib.timeout_add_seconds(5, self.finish)
            return False
        return True

    def finish(self):
        self.app.waiting = None
        self.force_close()
        self.app.start(self.item, self.password)
        return False

    def on_closed(self, *_):
        if self.timer:
            GLib.source_remove(self.timer) if not self.done else None
            self.timer = None
        if not self.done:
            self.done = True
            self.app.waiting = None
            self.app.toast("Stopped waiting for mods")


class Window(Adw.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title=core.APP_NAME)
        self.settings = core.read_json(core.SETTINGS_FILE, {})
        if not isinstance(self.settings, dict):
            self.settings = {}
        self.profile = core.Profile()
        self.steam = core.Steam(self.settings.get("steam_override") or None)
        self.installed = self.steam.installed_mods()
        self.items = []
        self.mod_sizes = {}
        self.by_key = {}
        self.waiting = None
        self.list_age = None
        self.loading = False
        self.refreshing = set()
        self.pinger = core.Pinger(lambda k, ms: GLib.idle_add(self.got_ping, k, ms))
        self.ping_total = self.ping_done = 0
        self.ui_tick_id = 0
        self.cache_marks()
        self.apply_style()

        self.set_default_size(self.settings.get("width", 1280), self.settings.get("height", 760))
        if self.settings.get("maximized"):
            self.maximize()

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        header = Adw.HeaderBar()
        self.search = Gtk.SearchEntry(placeholder_text="Search name, map or address",
                                      hexpand=True, width_request=420)
        self.search.set_text(self.settings.get("search", ""))
        self.search.connect("search-changed", lambda *_: self.refilter())
        header.set_title_widget(self.search)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh list (F5)")
        refresh.connect("clicked", lambda *_: self.reload(True))
        header.pack_start(refresh)
        menu = Gio.Menu()
        menu.append("Import favourites from DayZ Launcher", "win.import-favourites")
        menu.append("Preferences", "win.preferences")
        menu.append("About DayLauncherZ", "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       primary=True, tooltip_text="Main menu"))
        view.add_top_bar(header)

        self.banner = Adw.Banner(title="DayZ was not found in your Steam libraries. "
                                       "You can browse servers, but Play needs the game.",
                                 button_label="Preferences")
        self.banner.connect("button-clicked", lambda *_: self.show_preferences())
        self.banner.set_revealed(not self.steam.found)
        view.add_top_bar(self.banner)
        view.add_top_bar(self.build_filter_bar())

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.build_list())
        body.append(Gtk.Separator())
        body.append(self.build_details())
        view.set_content(body)

        for name, cb in (("import-favourites", self.import_favourites),
                         ("preferences", self.show_preferences), ("about", self.show_about),
                         ("refresh", lambda: self.reload(True)),
                         ("refresh-server", self.refresh_server),
                         ("search", lambda: self.search.grab_focus())):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_a, cb=cb: cb())
            self.add_action(act)

        self.connect("close-request", self.on_close)
        self.first_run_import()
        self.reload()

    # ------------------------------------------------------------ layout

    def build_filter_bar(self):
        bar = Gtk.Box(spacing=8)
        bar.add_css_class("filter-bar")
        st = self.settings

        def dropdown(options, setting, tip):
            dd = Gtk.DropDown.new_from_strings(options)
            dd.set_tooltip_text(tip)
            sel = st.get(setting, 0)
            dd.set_selected(sel if isinstance(sel, int) and 0 <= sel < len(options) else 0)
            dd.connect("notify::selected", lambda *_: self.refilter())
            bar.append(dd)
            return dd

        self.view_dd = dropdown(VIEWS, "view", "Which servers to list")
        self.kind_dd = dropdown(KINDS, "kind", "Official servers are run by Bohemia Interactive")
        self.ping_dd = dropdown([p[0] for p in PINGS], "max_ping", "Hide servers with a higher ping")
        self.free_tb = Gtk.ToggleButton(label="Free slots", active=bool(st.get("only_free")),
                                        tooltip_text="Hide full servers")
        self.fpp_tb = Gtk.ToggleButton(label="First person only", active=bool(st.get("only_1pp")),
                                       tooltip_text="Hide servers that allow third person view")
        for tb in (self.free_tb, self.fpp_tb):
            tb.connect("toggled", lambda *_: self.refilter())
            bar.append(tb)
        self.status = Gtk.Label(xalign=1, hexpand=True, ellipsize=Pango.EllipsizeMode.START)
        self.status.add_css_class("dim-label")
        bar.append(self.status)
        self.spinner = Adw.Spinner() if hasattr(Adw, "Spinner") else Gtk.Spinner(spinning=True)
        self.spinner.set_visible(False)
        bar.append(self.spinner)
        return bar

    def build_list(self):
        self.store = Gio.ListStore(item_type=ServerItem)
        self.filter = Gtk.CustomFilter.new(self.filter_func)
        self.filtered = Gtk.FilterListModel(model=self.store, filter=self.filter)
        self.cv = Gtk.ColumnView(show_row_separators=False, reorderable=False)
        self.cv.add_css_class("data-table")
        self.sorted = Gtk.SortListModel(model=self.filtered, sorter=self.cv.get_sorter())
        self.selection = Gtk.SingleSelection(model=self.sorted, autoselect=False, can_unselect=True)
        self.selection.connect("notify::selected-item", lambda *_: self.show_details())
        self.cv.set_model(self.selection)
        self.cv.connect("activate", lambda *_: self.join())

        self.columns = {}
        cols = [
            ("fav", "", 36, self.cell_fav, self.cmp_fav),
            ("ping", "Ping", 100, self.cell_ping, self.cmp_ping),
            ("players", "Players", 110, self.cell_players, self.cmp_players),
            ("map", "Map", 140, self.cell_map, self.cmp_map),
            ("kind", "Type", 110, self.cell_kind, self.cmp_kind),
            ("view", "View", 70, self.cell_view, self.cmp_view),
            ("mods", "Mods", 150, self.cell_mods, self.cmp_mods),
            ("name", "Name", -1, self.cell_name, self.cmp_name),
            ("addr", "Address", 170, self.cell_addr, self.cmp_addr),
        ]
        for cid, title, width, cell, cmp in cols:
            col = Gtk.ColumnViewColumn(title=title, factory=self.factory(cell, cid == "ping"))
            col.set_resizable(True)
            if width > 0:
                col.set_fixed_width(width)
            else:
                col.set_expand(True)
            col.set_sorter(Gtk.CustomSorter.new(cmp))
            self.cv.append_column(col)
            self.columns[cid] = col
        sc = self.settings.get("sort_col", "players")
        if sc in self.columns:
            order = Gtk.SortType.DESCENDING if self.settings.get("sort_desc", True) else Gtk.SortType.ASCENDING
            self.cv.sort_by_column(self.columns[sc], order)
        self.cv.get_sorter().connect("changed", lambda *_: self.on_sort_changed())
        return Gtk.ScrolledWindow(child=self.cv, vexpand=True)

    def build_details(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.add_css_class("details")
        self.d_title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                 label="Select a server")
        self.d_title.add_css_class("server-title")
        self.d_info = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.d_info.add_css_class("dim-label")
        self.d_download = Gtk.Label(xalign=0, wrap=True)
        self.d_download.add_css_class("download-line")
        self.d_missing = Gtk.Label(xalign=0, wrap=True, lines=3, ellipsize=Pango.EllipsizeMode.END,
                                   use_markup=True)
        self.d_missing.connect("activate-link", lambda _l, uri: self.open_uri(uri) or True)
        for w in (self.d_title, self.d_info, self.d_download, self.d_missing):
            box.append(w)

        row = Gtk.Box(spacing=8, margin_top=6)
        self.play_btn = Gtk.Button(label="Play")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.add_css_class("pill")
        self.play_btn.add_css_class("play-button")
        self.play_btn.connect("clicked", lambda *_: self.join())
        self.fav_btn = Gtk.Button(label="Add to favourites")
        self.fav_btn.connect("clicked", lambda *_: self.toggle_fav())
        self.block_btn = Gtk.Button(label="Block")
        self.block_btn.connect("clicked", lambda *_: self.toggle_block())
        self.refresh_btn = Gtk.Button(label="Refresh server",
                                      tooltip_text="Fetch the current players, map and mods of this "
                                                   "server and ping it again (Shift+F5)")
        self.refresh_btn.connect("clicked", lambda *_: self.refresh_server())
        self.mods_btn = Gtk.Button(label="Open missing mods in Steam")
        self.mods_btn.connect("clicked", lambda *_: self.open_missing())
        for b in (self.play_btn, self.fav_btn, self.block_btn, self.refresh_btn, self.mods_btn):
            row.append(b)
        box.append(row)
        self.show_details()
        return box

    # ------------------------------------------------------------ cells

    def factory(self, update, is_ping=False):
        f = Gtk.SignalListItemFactory()

        def setup(_f, li):
            li.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))

        def bind(_f, li):
            item, lbl = li.get_item(), li.get_child()
            lbl.item = item
            lbl.handler = item.connect("notify::version", lambda *_: update(item, lbl))
            update(item, lbl)
            if is_ping and not item.measured:
                self.request_ping(item)

        def unbind(_f, li):
            lbl = li.get_child()
            if getattr(lbl, "item", None) is not None:
                lbl.item.disconnect(lbl.handler)
                lbl.item = None

        f.connect("setup", setup)
        f.connect("bind", bind)
        f.connect("unbind", unbind)
        return f

    def set_cell(self, lbl, text, css=(), item=None):
        lbl.set_label(text)
        classes = list(css)
        if item is not None and core.is_full(item.s):
            classes.append("dim-label")
        lbl.set_css_classes(classes)

    def cell_fav(self, item, lbl):
        if item.k in self.blocked:
            self.set_cell(lbl, "⛔")
            lbl.set_tooltip_text("Blocked")
        elif item.k in self.favs:
            self.set_cell(lbl, "★", ["fav-star"])
            lbl.set_tooltip_text("Favourite")
        else:
            self.set_cell(lbl, "")
            lbl.set_tooltip_text(None)

    def cell_ping(self, item, lbl):
        if not item.measured:
            self.set_cell(lbl, "…", ["dim-label"])
        elif item.ms is None:
            self.set_cell(lbl, "no reply", ["dim-label"])
        else:
            css = "success" if item.ms <= 60 else ("warning" if item.ms <= 100 else "error")
            self.set_cell(lbl, f"● {item.ms} ms", [css])  # the number carries the meaning

    def cell_players(self, item, lbl):
        s = item.s
        txt = f"{s.get('players', 0)}/{s.get('maxPlayers', 0)}"
        self.set_cell(lbl, txt + (" full" if core.is_full(s) else ""), item=item)

    def cell_map(self, item, lbl):
        self.set_cell(lbl, core.map_name(item.s), item=item)

    def cell_kind(self, item, lbl):
        self.set_cell(lbl, "Official" if core.is_official(item.s) else "Community", item=item)

    def cell_view(self, item, lbl):
        self.set_cell(lbl, "1PP" if item.s.get("firstPersonOnly") else "3PP", item=item)

    def cell_mods(self, item, lbl):
        n, miss = len(item.mods), len(self.missing(item))
        if not n:
            self.set_cell(lbl, "No mods", ["dim-label"])
        elif miss:
            self.set_cell(lbl, f"{n}, {miss} missing", ["warning"])
        else:
            self.set_cell(lbl, f"{n}, ready", ["success"])

    def cell_name(self, item, lbl):
        name = item.s.get("name", "")
        self.set_cell(lbl, name + ("  🔒" if item.s.get("password") else ""), item=item)
        lbl.set_tooltip_text(name)

    def cell_addr(self, item, lbl):
        self.set_cell(lbl, core.address(item.s), ["dim-label"])

    # ------------------------------------------------------------ sorting

    def is_desc(self, cid):
        sorter = self.cv.get_sorter()
        return (sorter.get_primary_sort_column() is self.columns.get(cid)
                and sorter.get_primary_sort_order() == Gtk.SortType.DESCENDING)

    def cmp_fav(self, a, b, *_):
        return ordering(a.k in self.favs, b.k in self.favs)

    def cmp_ping(self, a, b, *_):
        # unmeasured and silent servers stay at the bottom in both directions
        flip = self.is_desc("ping")
        ka = ((a.ms is None) != flip, a.ms or 0)
        kb = ((b.ms is None) != flip, b.ms or 0)
        return ordering(ka, kb)

    def cmp_players(self, a, b, *_):
        return ordering((a.s.get("players", 0), a.s.get("maxPlayers", 0)),
                        (b.s.get("players", 0), b.s.get("maxPlayers", 0)))

    def cmp_map(self, a, b, *_):
        return ordering(core.map_name(a.s).lower(), core.map_name(b.s).lower())

    def cmp_kind(self, a, b, *_):
        return ordering(core.is_official(a.s), core.is_official(b.s))

    def cmp_view(self, a, b, *_):
        return ordering(bool(a.s.get("firstPersonOnly")), bool(b.s.get("firstPersonOnly")))

    def cmp_mods(self, a, b, *_):
        return ordering((len(self.missing(a)), len(a.mods)), (len(self.missing(b)), len(b.mods)))

    def cmp_name(self, a, b, *_):
        return ordering(a.s.get("name", "").lower(), b.s.get("name", "").lower())

    def cmp_addr(self, a, b, *_):
        def k(it):
            try:
                return tuple(int(x) for x in it.k[0].split(".")), it.s["gamePort"]
            except ValueError:
                return (999,), 0
        return ordering(k(a), k(b))

    def on_sort_changed(self):
        # Re-sorting by new answers also emits "changed"; only a new column or direction counts,
        # otherwise every re-sort would queue another batch and rewrite the settings file.
        sorter = self.cv.get_sorter()
        now = (sorter.get_primary_sort_column(), sorter.get_primary_sort_order())
        if now == getattr(self, "last_sort", None):
            return
        self.last_sort = now
        self.save_settings()
        if self.sort_needs_ping():
            self.ping_batch()

    def sort_needs_ping(self):
        return self.cv.get_sorter().get_primary_sort_column() is self.columns["ping"]

    # ------------------------------------------------------------ filtering

    def cache_marks(self):
        self.favs = self.profile.favourites()
        self.blocked = self.profile.blocked()
        self.played = self.profile.played()

    def missing(self, item):
        return [(i, n) for i, n in item.mods if i not in self.installed]

    def max_ping(self):
        return PINGS[self.ping_dd.get_selected()][1]

    def filter_func(self, item, *_):
        s = item.s
        view = self.view_dd.get_selected()
        if view == 1 and item.k not in self.favs:
            return False
        if view == 2 and item.k not in self.played:
            return False
        if view == 3:
            if item.k not in self.blocked:
                return False
        elif view != 3 and item.k in self.blocked:
            return False
        kind = self.kind_dd.get_selected()
        if kind == 1 and not core.is_official(s) or kind == 2 and core.is_official(s):
            return False
        if self.free_tb.get_active() and core.is_full(s):
            return False
        if self.fpp_tb.get_active() and not s.get("firstPersonOnly"):
            return False
        mp = self.max_ping()
        if mp and item.measured and (item.ms is None or item.ms > mp):
            return False  # unmeasured rows stay until their answer comes back
        return core.matches(s, self.search.get_text())

    def refilter(self):
        if not hasattr(self, "store"):
            return
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self.update_status()
        self.save_settings()
        if self.max_ping() or self.sort_needs_ping():
            self.ping_batch()

    def update_status(self):
        n, total = self.filtered.get_n_items(), len(self.items)
        pinging = self.pinger.pending()
        self.spinner.set_visible(self.loading or bool(pinging))
        if self.loading:
            txt = "Downloading server list..."
        elif pinging:
            done = min(self.ping_done, self.ping_total)
            txt = f"Measuring ping: {done:,} of {max(self.ping_total, done + pinging):,}  ·  " \
                  f"{n:,} of {total:,} servers"
        elif not total:
            txt = ""
        else:
            age = int((self.list_age or 0) // 60)
            txt = f"{n:,} of {total:,} servers  ·  list from {age} min ago" if n != total else \
                f"{total:,} servers  ·  list from {age} min ago"
        self.status.set_label(txt)

    # ------------------------------------------------------------ ping

    def request_ping(self, item, urgent=True):
        if item.measured:
            return
        if self.pinger.request(item.k, urgent):
            self.ping_total += 1
            self.schedule_ui_tick()

    def got_ping(self, key, ms):
        self.ping_done += 1
        for item in self.by_key.get(key, ()):
            item.measured, item.ms = True, ms
            item.touch()
        self.schedule_ui_tick()
        return False

    def schedule_ui_tick(self):
        if not self.ui_tick_id:
            self.ui_tick_id = GLib.timeout_add(UI_TICK_MS, self.ui_tick)

    def ui_tick(self):
        """Re-sort and re-filter by the answers so far, at most a few times a second."""
        self.ui_tick_id = 0
        if self.max_ping() or self.sort_needs_ping():
            self.filter.changed(Gtk.FilterChange.DIFFERENT)
            self.columns["ping"].get_sorter().changed(Gtk.SorterChange.DIFFERENT)
        if not self.pinger.pending():
            self.ping_total = self.ping_done = 0
        else:
            self.schedule_ui_tick()
        self.update_status()
        return False

    def ping_batch(self):
        """Ping the most populated matching servers so a ping filter or sort has numbers."""
        cands = [self.filtered.get_item(i) for i in range(self.filtered.get_n_items())]
        cands = [c for c in cands if not c.measured]
        cands.sort(key=lambda it: -it.s.get("players", 0))
        for it in cands[:PING_BATCH]:
            self.request_ping(it, urgent=False)

    # ------------------------------------------------------------ data

    def reload(self, force=False):
        if self.loading:
            return
        self.loading = True
        self.update_status()

        def work():
            try:
                servers, age = core.load_servers(force)
                GLib.idle_add(self.loaded, servers, age, None)
            except Exception as ex:  # network, JSON
                GLib.idle_add(self.loaded, None, None, ex)
        threading.Thread(target=work, daemon=True).start()

    def loaded(self, servers, age, err):
        self.loading = False
        if err:
            self.update_status()
            self.toast(f"Could not download the server list: {err}")
            return False
        self.installed = self.steam.installed_mods()
        self.pinger.clear()
        self.ping_total = self.ping_done = 0
        self.items = [ServerItem(s) for s in servers]
        self.by_key = {}
        for it in self.items:
            self.by_key.setdefault(it.k, []).append(it)
        self.list_age = age
        self.store.splice(0, self.store.get_n_items(), self.items)
        self.update_status()
        if self.max_ping() or self.sort_needs_ping():
            self.ping_batch()
        return False

    def selected(self):
        return self.selection.get_selected_item()

    def show_details(self):
        item = self.selected()
        has = item is not None
        for b in (self.play_btn, self.fav_btn, self.block_btn):
            b.set_sensitive(has)
        self.refresh_btn.set_sensitive(has and item.k not in self.refreshing)
        self.refresh_btn.set_label("Refreshing..." if has and item.k in self.refreshing
                                   else "Refresh server")
        if not has:
            self.d_title.set_label("Select a server")
            self.d_info.set_label("Double-click a server or press Play to join.")
            self.d_download.set_label("")
            self.d_missing.set_label("")
            self.mods_btn.set_visible(False)
            return
        s = item.s
        self.d_title.set_label(s.get("name", ""))
        parts = [core.map_name(s), f"{s.get('players', 0)}/{s.get('maxPlayers', 0)} players",
                 "first person" if s.get("firstPersonOnly") else "third person allowed",
                 "official" if core.is_official(s) else "community", core.address(s)]
        if s.get("time"):
            parts.append(f"in-game time {s['time']}")
        if s.get("version"):
            parts.append(f"version {s['version']}")
        if s.get("password"):
            parts.append("password required")
        last = self.played.get(item.k)
        if last:
            parts.append("you last joined " + time.strftime("%d %b %H:%M", time.localtime(last)))
        if item.refreshed:
            parts.append("refreshed at " + time.strftime("%H:%M:%S", time.localtime(item.refreshed)))
        self.d_info.set_label("  ·  ".join(parts))
        self.fav_btn.set_label("Remove from favourites" if item.k in self.favs else "Add to favourites")
        self.block_btn.set_label("Unblock" if item.k in self.blocked else "Block")
        miss = self.missing(item)
        self.mods_btn.set_visible(bool(miss))
        links = ", ".join('<a href="{}">{}</a>'.format(WORKSHOP_PAGE.format(i), GLib.markup_escape_text(n))
                          for i, n in miss)
        self.d_missing.set_markup(("Missing (click a name to see the mod): " + links) if miss else "")
        self.show_download_size(item)

    def show_download_size(self, item):
        miss = [i for i, _ in self.missing(item)]
        if not miss:
            self.d_download.set_label("You have every mod. Ready to play." if item.mods
                                      else "No mods needed. Ready to play.")
            return
        unknown = [i for i in miss if i not in self.mod_sizes]
        if unknown:
            self.d_download.set_label(f"{len(miss)} mods to download, checking the size...")

            def work():
                try:
                    sizes = core.workshop_sizes(unknown)
                except Exception:
                    sizes = {}
                GLib.idle_add(self.got_sizes, item, unknown, sizes)
            threading.Thread(target=work, daemon=True).start()
            return
        need = sum(self.mod_sizes[i] for i in miss)
        have = len(item.mods) - len(miss)
        txt = f"Download needed: {core.human_size(need)} ({len(miss)} of {len(item.mods)} mods)"
        if have:
            txt += f", you already have {have}"
        self.d_download.set_label(txt)

    def got_sizes(self, item, ids, sizes):
        self.mod_sizes.update(sizes)
        for i in ids:
            self.mod_sizes.setdefault(i, 0)  # unknown item: do not ask again
        if self.selected() is item:
            self.show_download_size(item)
        return False

    def refresh_server(self):
        """Fresh details of the selected server from the server list service, and a new ping."""
        item = self.selected()
        if item is None or item.k in self.refreshing:
            return
        self.refreshing.add(item.k)
        for it in self.by_key.get(item.k, [item]):
            it.measured, it.ms = False, None
            it.touch()
        if self.pinger.request(item.k, urgent=True):
            self.ping_total += 1
        self.schedule_ui_tick()
        self.show_details()

        def work():
            try:
                s, err = core.query_server(*item.k), None
            except Exception as ex:  # network, JSON, offline server
                s, err = None, ex
            GLib.idle_add(self.got_server, item, s, err)
        threading.Thread(target=work, daemon=True).start()

    def got_server(self, item, s, err):
        self.refreshing.discard(item.k)
        if s is None:
            self.toast("Could not refresh this server: it did not answer. "
                       "It may be offline or restarting.")
        else:
            for it in self.by_key.get(item.k, [item]):
                it.update(s)
                it.refreshed = time.time()
                it.touch()
            self.filter.changed(Gtk.FilterChange.DIFFERENT)
            col = self.cv.get_sorter().get_primary_sort_column()
            if col is not None:
                col.get_sorter().changed(Gtk.SorterChange.DIFFERENT)
            self.toast(f"Refreshed: {s.get('players', 0)}/{s.get('maxPlayers', 0)} players, "
                       f"{core.map_name(s)}")
        if self.selected() is item:
            self.show_details()
        self.update_status()
        return False

    # ------------------------------------------------------------ actions

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def open_uri(self, uri):
        Gtk.UriLauncher.new(uri).launch(self, None, None, None)

    def changed_marks(self, item):
        self.cache_marks()
        item.touch()
        self.show_details()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self.update_status()

    def toggle_fav(self):
        item = self.selected()
        if item:
            on = self.profile.toggle_favourite(item.s)
            self.changed_marks(item)
            self.toast("Added to favourites" if on else "Removed from favourites")

    def toggle_block(self):
        item = self.selected()
        if item:
            on = self.profile.toggle_blocked(item.s)
            self.changed_marks(item)
            self.toast("Blocked: hidden from All servers" if on else "Unblocked")

    def open_missing(self):
        item = self.selected()
        if item:
            for i, _ in self.missing(item):
                self.open_uri(core.workshop_uri(i))

    def join(self):
        item = self.selected()
        if not item:
            self.toast("Select a server first")
            return
        if not self.steam.found:
            self.toast("DayZ was not found. Set the Steam folder in Preferences.")
            return
        if item.s.get("password"):
            self.ask_password(item)
        else:
            self.join_with(item, None)

    def ask_password(self, item):
        dlg = Adw.AlertDialog(heading="Server password",
                              body=GLib.markup_escape_text(item.s.get("name", "")))
        entry = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True)
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("join", "Join")
        dlg.set_response_appearance("join", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("join")
        dlg.set_close_response("cancel")

        def done(d, res):
            if d.choose_finish(res) == "join":
                self.join_with(item, entry.get_text())
        dlg.choose(self, None, done)

    def join_with(self, item, password):
        self.installed = self.steam.installed_mods()
        if self.missing(item):
            if self.waiting:
                self.waiting.force_close()
            self.waiting = ModWait(self, item, password)
            self.waiting.present(self)
            return
        self.start(item, password)

    def start(self, item, password):
        running = core.dayz_running(self.steam)
        if running == "game":
            self.toast("DayZ is already running. Quit it before joining another server.")
            return
        if running == "launcher":
            # Steam treats the open official launcher as the running game and only focuses it
            if core.IN_FLATPAK:
                body = ("Steam will not start the game while the official DayZ Launcher is open. "
                        "Close it, and DayLauncherZ joins the server as soon as it is gone.")
                go = "Join when it closes"
            else:
                body = ("Steam will not start the game while the official DayZ Launcher is open. "
                        "Close it and join the server?")
                go = "Close it and join"
            dlg = Adw.AlertDialog(heading="DayZ Launcher is open", body=body)
            dlg.add_response("cancel", "Cancel")
            if core.IN_FLATPAK:
                dlg.add_response("now", "Join now")
            dlg.add_response("close", go)
            dlg.set_response_appearance("close", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_close_response("cancel")

            def done(d, res):
                r = d.choose_finish(res)
                if r == "now":
                    self.do_launch(item, password)
                elif r == "close" and core.IN_FLATPAK:
                    self.toast("Waiting for the DayZ Launcher to close...")
                    self.wait_for_launcher(item, password, time.monotonic() + 180)
                elif r == "close":
                    self.toast("Closing the DayZ Launcher...")
                    threading.Thread(target=self.close_then_launch, args=(item, password),
                                     daemon=True).start()
            dlg.choose(self, None, done)
            return
        self.do_launch(item, password)

    def wait_for_launcher(self, item, password, deadline):
        """Flatpak: the sandbox cannot close host programs, so watch the Steam log instead."""
        def tick():
            state = core.dayz_running(self.steam)
            if state is None:
                GLib.timeout_add_seconds(2, lambda: self.do_launch(item, password) and False)
                return False
            if state == "game":
                self.toast("DayZ started from somewhere else, so DayLauncherZ did not join.")
                return False
            if time.monotonic() > deadline:
                self.toast("The DayZ Launcher is still open. Close it and press Play again.")
                return False
            return True
        GLib.timeout_add_seconds(1, tick)

    def close_then_launch(self, item, password):
        ok = core.close_launcher()

        def after():
            if not ok:
                self.toast("The DayZ Launcher did not close. Close it yourself and press Play.")
            else:
                GLib.timeout_add_seconds(2, lambda: self.do_launch(item, password) and False)
            return False
        GLib.idle_add(after)

    def do_launch(self, item, password):
        if core.IN_FLATPAK and not self.settings.get("steam_confirm_explained"):
            self.explain_steam_confirm(item, password)
            return False
        try:
            target = core.launch(self.steam, item.s, self.profile.player, password)
        except OSError as ex:
            self.toast(f"Could not start the game: {ex}")
            return False
        if isinstance(target, str):
            self.open_uri(target)  # Flatpak: the portal passes steam://run to the host Steam
        self.profile.remember_join(item.s)
        self.changed_marks(item)
        name = item.s.get("name", "")[:60]
        self.toast(("Confirm in Steam's window to start DayZ: " if core.IN_FLATPAK
                    else "Starting DayZ: ") + name)
        return False

    def explain_steam_confirm(self, item, password):
        """Flatpak only, once: a sandboxed app can start the game only through a steam://run link,
        and Steam then asks to confirm the options in a window that looks alarming to someone who
        does not expect it ("Launch Game with custom arguments"). Say beforehand what it will list."""
        s = item.s
        mods = len(core.mod_ids(s))
        lines = [f"-connect, -port: the server address, {s['endpoint']['ip']}:{s['gamePort']}"]
        if self.profile.player:
            lines.append("-name: your player name, " + self.profile.player)
        if mods:
            lines.append(f"-mod: the {mods} mod{'s' if mods > 1 else ''} this server needs, by name")
        if s.get("password") and password:
            lines.append("-password: the server password you typed")
        lines.append("-nolauncher, -nosplash, -skipintro: straight into the game, without the "
                     "official launcher and the intro")
        body = ("DayLauncherZ runs in a sandbox, so it asks Steam to start DayZ, and Steam asks you "
                "to confirm the start options in a window called “Launch Game with custom "
                "arguments”. It lists what DayLauncherZ passes to the game:\n\n"
                + "\n".join("• " + l for l in lines) +
                "\n\nThese are DayZ's normal options for joining a server. Press Continue in "
                "Steam's window to play.")
        dlg = Adw.AlertDialog(heading="Steam will ask you to confirm", body=body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("go", "Continue")
        dlg.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("go")
        dlg.set_close_response("cancel")

        def done(d, res):
            if d.choose_finish(res) == "go":
                self.settings["steam_confirm_explained"] = True
                self.save_settings()
                self.do_launch(item, password)
        dlg.choose(self, None, done)

    # ------------------------------------------------------------ imports, dialogs

    def first_run_import(self):
        if not self.profile.is_new:
            return
        notes = []
        # people moving over from dayz-ctl keep their favourites, history and name
        old = core.read_json(os.path.expanduser("~/.local/share/dayz-ctl/profile.json"), None)
        if isinstance(old, dict):
            for k in ("favorites", "join_history", "blacklist"):
                if isinstance(old.get(k), list):
                    self.profile.data[k] = old[k]
            if old.get("player"):
                self.profile.data["player"] = old["player"]
            notes.append("dayz-ctl")
        n = 0
        if self.steam.found:
            n = self.profile.add_favourites(
                core.official_launcher_favourites(self.steam.official_launcher_favourites))
            if n:
                notes.append("DayZ Launcher")
        self.profile.save()
        self.profile.is_new = False
        self.cache_marks()
        if notes:
            GLib.idle_add(lambda: self.toast("Imported favourites from " + " and ".join(notes)) and False)

    def import_favourites(self):
        if not self.steam.found:
            self.toast("DayZ was not found, so there is no DayZ Launcher data to import")
            return
        favs = core.official_launcher_favourites(self.steam.official_launcher_favourites)
        n = self.profile.add_favourites(favs)
        self.cache_marks()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        for it in self.items:
            if it.k in self.favs:
                it.touch()
        if not favs:
            self.toast("No favourites found in the DayZ Launcher")
        else:
            self.toast(f"Imported {n} new favourites ({len(favs)} in the DayZ Launcher)")

    def show_preferences(self):
        dlg = Adw.PreferencesDialog(title="Preferences")
        page = Adw.PreferencesPage()
        game = Adw.PreferencesGroup(title="Game",
                                    description="The name other players see. Leave it empty to "
                                                "use the name from your DayZ profile.")
        name = Adw.EntryRow(title="Player name", text=self.profile.player)
        name.connect("changed", lambda r: setattr(self.profile, "player", r.get_text()))
        game.add(name)
        page.add(game)

        steam = Adw.PreferencesGroup(title="Steam")
        found = Adw.ActionRow(title="DayZ library", subtitle=GLib.markup_escape_text(
            self.steam.library or "Not found"))
        found.set_subtitle_selectable(True)
        steam.add(found)
        override = Adw.EntryRow(title="Steam folder (leave empty to detect)",
                                text=self.settings.get("steam_override", ""),
                                show_apply_button=True)

        def apply(row):
            self.settings["steam_override"] = row.get_text().strip()
            self.save_settings()
            self.steam = core.Steam(self.settings["steam_override"] or None)
            self.installed = self.steam.installed_mods()
            self.banner.set_revealed(not self.steam.found)
            found.set_subtitle(GLib.markup_escape_text(self.steam.library or "Not found"))
            for it in self.items:
                it.touch()
            self.show_details()
        override.connect("apply", apply)
        steam.add(override)
        page.add(steam)

        look = Adw.PreferencesGroup(title="Appearance")
        style = Adw.ComboRow(title="Style", model=Gtk.StringList.new(STYLES))
        style.set_selected(self.settings.get("style", 2))

        def set_style(row, *_):
            self.settings["style"] = row.get_selected()
            self.apply_style()
            self.save_settings()
        style.connect("notify::selected", set_style)
        look.add(style)
        page.add(look)
        dlg.add(page)
        dlg.present(self)

    def apply_style(self):
        scheme = [Adw.ColorScheme.DEFAULT, Adw.ColorScheme.FORCE_LIGHT,
                  Adw.ColorScheme.FORCE_DARK][self.settings.get("style", 2) % 3]
        Adw.StyleManager.get_default().set_color_scheme(scheme)

    def show_about(self):
        about = Adw.AboutDialog(
            application_name=core.APP_NAME, application_icon=core.APP_ID, version=core.VERSION,
            developer_name="Wellmade.online", website="https://wellmade.online",
            issue_url="https://github.com/s1awek/daylauncherz/issues",
            license_type=Gtk.License.MIT_X11,
            comments="Find a DayZ server and join it in one click, mods included.",
            copyright="© 2026 Wellmade.online")
        about.add_credit_section("Server list", ["DZSA Launcher API https://dayzsalauncher.com"])
        about.add_credit_section("Inspired by", ["dayz-ctl by WoozyMasta https://github.com/WoozyMasta/dayz-ctl"])
        about.add_legal_section(
            "DayZ", "DayZ is a trademark of Bohemia Interactive a.s. DayLauncherZ is an independent "
                    "project and is not affiliated with or endorsed by Bohemia Interactive.",
            Gtk.License.CUSTOM, None)
        about.present(self)

    # ------------------------------------------------------------ settings

    def save_settings(self):
        if not hasattr(self, "fpp_tb"):
            return
        sorter = self.cv.get_sorter() if hasattr(self, "cv") else None
        st = self.settings
        st.update(search=self.search.get_text(), view=self.view_dd.get_selected(),
                  kind=self.kind_dd.get_selected(), max_ping=self.ping_dd.get_selected(),
                  only_free=self.free_tb.get_active(), only_1pp=self.fpp_tb.get_active())
        if sorter is not None:
            col = sorter.get_primary_sort_column()
            sc = next((k for k, c in self.columns.items() if c is col), None)
            if sc:
                st["sort_col"] = sc
                st["sort_desc"] = sorter.get_primary_sort_order() == Gtk.SortType.DESCENDING
        if not self.is_maximized():
            w, h = self.get_default_size()
            if w > 200:
                st["width"], st["height"] = w, h
        st["maximized"] = self.is_maximized()
        try:
            core.write_json(core.SETTINGS_FILE, st)
        except OSError:
            pass

    def on_close(self, *_):
        self.save_settings()
        self.pinger.stop()
        return False


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=core.APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        GLib.set_application_name(core.APP_NAME)

    def do_startup(self):
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS, -1)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.set_accels_for_action("win.refresh", ["F5", "<Control>r"])
        self.set_accels_for_action("win.refresh-server", ["<Shift>F5", "<Control><Shift>r"])
        self.set_accels_for_action("win.search", ["<Control>f"])
        self.set_accels_for_action("win.preferences", ["<Control>comma"])
        self.set_accels_for_action("window.close", ["<Control>w", "<Control>q"])

    def do_activate(self):
        win = self.get_active_window() or Window(self)
        win.present()


def install_signal_handlers(app):
    """Ctrl+C in a terminal, or a plain kill, closes the windows the normal way, so their settings
    are saved. Without this PyGObject quits without closing them and prints a KeyboardInterrupt
    traceback. A second signal quits at once."""
    # Any SIGINT handler other than Python's default turns PyGObject's own fallback off; GLib then
    # takes the signal over and delivers it inside the main loop.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    count = [0]

    def stop():
        count[0] += 1
        windows = app.get_windows()
        if count[0] > 1 or not windows:
            app.quit()
        for win in windows:
            win.close()
        return GLib.SOURCE_CONTINUE

    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, stop)


def main():
    app = App()
    install_signal_handlers(app)
    return app.run(sys.argv)
