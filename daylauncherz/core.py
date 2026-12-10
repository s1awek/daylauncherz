"""Everything that is not UI: server list, Steam paths, mods, ping, launching, storage.

Kept free of GTK so it can be tested and reused from a terminal.
"""
import collections
import json
import os
import re
import select
import shlex
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

APP_ID = "online.wellmade.DayLauncherZ"
APP_NAME = "DayLauncherZ"
VERSION = "0.2.1"
USER_AGENT = f"{APP_NAME}/{VERSION} (+https://github.com/s1awek/daylauncherz)"

DAYZ_APPID = "221100"
SERVERS_API = "https://dayzsalauncher.com/api/v1/launcher/servers/dayz"
WORKSHOP_API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
CACHE_TTL = 600  # seconds a downloaded server list is reused
IN_FLATPAK = os.path.exists("/.flatpak-info")
FLATPAK_STEAM = "com.valvesoftware.Steam"


# ---------------------------------------------------------------- storage

def _xdg(var, default):
    return os.environ.get(var) or os.path.expanduser(default)


CONFIG_DIR = os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "daylauncherz")
DATA_DIR = os.path.join(_xdg("XDG_DATA_HOME", "~/.local/share"), "daylauncherz")
CACHE_DIR = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "daylauncherz")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
PROFILE_FILE = os.path.join(DATA_DIR, "profile.json")
SERVERS_CACHE = os.path.join(CACHE_DIR, "servers.json")


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


class Profile:
    """Player name, favourites, join history and blocklist, keyed by (ip, query port)."""

    HISTORY_LIMIT = 50

    def __init__(self, path=PROFILE_FILE):
        self.path = path
        self.data = read_json(path, None)
        self.is_new = self.data is None
        if not isinstance(self.data, dict):
            self.data = {}
        for k in ("favorites", "join_history", "blacklist"):
            self.data.setdefault(k, [])
        self.data.setdefault("player", "")

    def save(self):
        write_json(self.path, self.data)

    @property
    def player(self):
        return self.data.get("player") or ""

    @player.setter
    def player(self, name):
        self.data["player"] = name.strip()
        self.save()

    def _keys(self, name):
        return {(e.get("ip"), e.get("port")) for e in self.data[name]}

    def favourites(self):
        return self._keys("favorites")

    def blocked(self):
        return self._keys("blacklist")

    def played(self):
        return {(h.get("ip"), h.get("port")): h.get("played", 0) for h in self.data["join_history"]}

    def _toggle(self, name, s):
        k = key(s)
        lst = self.data[name]
        if k in self._keys(name):
            self.data[name] = [e for e in lst if (e.get("ip"), e.get("port")) != k]
            on = False
        else:
            lst.append({"name": s.get("name", ""), "ip": k[0], "port": k[1]})
            on = True
        self.save()
        return on

    def toggle_favourite(self, s):
        return self._toggle("favorites", s)

    def toggle_blocked(self, s):
        return self._toggle("blacklist", s)

    def remember_join(self, s, when=None):
        k = key(s)
        hist = [h for h in self.data["join_history"] if (h.get("ip"), h.get("port")) != k]
        hist.insert(0, {"name": s.get("name", ""), "ip": k[0], "port": k[1],
                        "played": int(when or time.time())})
        self.data["join_history"] = hist[:self.HISTORY_LIMIT]
        self.save()

    def add_favourites(self, entries):
        """Add (name, ip, query port) entries; returns how many were new."""
        have = self.favourites()
        added = 0
        for name, ip, port in entries:
            if (ip, port) not in have:
                self.data["favorites"].append({"name": name, "ip": ip, "port": port})
                have.add((ip, port))
                added += 1
        if added:
            self.save()
        return added


# ---------------------------------------------------------------- servers

# map codes in server data -> names players know
MAP_NAMES = {
    "chernarusplus": "Chernarus", "enoch": "Livonia", "sakhal": "Sakhal", "nasdara": "Nasdara",
    "deerisle": "Deer Isle", "namalsk": "Namalsk", "banov": "Banov", "banovfrost": "Banov Frost",
    "nhchernobyl": "Chernobyl", "pripyat": "Pripyat", "takistanplus": "Takistan",
    "chernarus2035": "Chernarus 2035", "exclusionzone": "Exclusion Zone",
    "exclusionzoneplus": "Exclusion Zone+", "isolationzone": "Isolation Zone",
    "greencounty": "Green County", "swansisland": "Swans Island", "stuartisland": "Stuart Island",
    "dz_map": "DZ Map", "pnw": "PNW", "thezone": "The Zone", "newyork": "New York",
    "sanfranciscobayarea": "San Francisco Bay", "melkart_v2": "Melkart", "badg_nyheim": "Nyheim",
}


def map_name(s):
    code = (s.get("map") or "").strip()
    if code.lower() in MAP_NAMES:
        return MAP_NAMES[code.lower()]
    words = code.replace("_", " ").split()  # community maps: "deadcity_revolution" -> "Deadcity Revolution"
    return " ".join(w[:1].upper() + w[1:] for w in words)


def key(s):
    """Identity of a server: IP and query port (what favourites and history store)."""
    return (s["endpoint"]["ip"], s["endpoint"]["port"])


def address(s):
    return f"{s['endpoint']['ip']}:{s['gamePort']}"


def is_official(s):
    return s.get("shard") == "public"  # dayzsalauncher marks Bohemia's own servers this way


def is_full(s):
    return s.get("players", 0) >= s.get("maxPlayers", 0) > 0


def mod_ids(s):
    out = []
    for m in s.get("mods") or []:
        mid = str(m.get("steamWorkshopId", ""))
        if mid.isdigit():
            out.append((mid, m.get("name") or mid))
    return out


def load_servers(force=False, cache=SERVERS_CACHE, url=SERVERS_API):
    """Server list (list of dicts) and the age of the data in seconds."""
    fresh = not force and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < CACHE_TTL
    if not fresh:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=40) as r:
            data = r.read()
        parsed = json.loads(data)  # refuse to cache garbage
        if not isinstance(parsed, (dict, list)):
            raise ValueError("unexpected server list format")
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache + ".tmp", "wb") as f:
            f.write(data)
        os.replace(cache + ".tmp", cache)
    with open(cache) as f:
        d = json.load(f)
    servers = d.get("result", []) if isinstance(d, dict) else d
    servers = [s for s in servers if isinstance(s, dict) and s.get("endpoint") and s.get("gamePort")]
    return servers, time.time() - os.path.getmtime(cache)


def matches(s, text):
    """Search: ip:port, or a piece of the name, map (code or readable name) or IP."""
    t = text.strip().lower()
    if not t:
        return True
    if re.fullmatch(r"[\d.]+:\d+", t):
        ip, port = t.split(":")
        return s["endpoint"]["ip"] == ip and int(port) in (s["gamePort"], s["endpoint"]["port"])
    return (t in s.get("name", "").lower() or t in (s.get("map") or "").lower()
            or t in map_name(s).lower() or t in s["endpoint"]["ip"])


# ---------------------------------------------------------------- Steam

def parse_vdf(text):
    """Minimal Valve KeyValues parser (enough for libraryfolders.vdf and appmanifest files)."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    stack = [{}]
    pending = None
    for quoted, brace in tokens:
        if brace == "{":
            new = {}
            stack[-1][pending] = new
            stack.append(new)
            pending = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
        elif pending is None:
            pending = quoted.replace("\\\\", "\\")
        else:
            stack[-1][pending] = quoted.replace("\\\\", "\\")
            pending = None
    return stack[0]


STEAM_ROOTS = [
    "~/.steam/root", "~/.steam/steam", "~/.local/share/Steam", "~/.steam/debian-installation",
    f"~/.var/app/{FLATPAK_STEAM}/.local/share/Steam", f"~/.var/app/{FLATPAK_STEAM}/data/Steam",
    "~/snap/steam/common/.local/share/Steam",
]


class Steam:
    """Where Steam and DayZ live, and how to start Steam on this system."""

    def __init__(self, override=None, roots=None):
        self.root = None  # Steam installation folder
        self.library = None  # library folder that holds DayZ
        self.flatpak_steam = False
        cands = [override] if override else []
        cands += [os.path.expanduser(r) for r in (roots or STEAM_ROOTS)]
        seen = set()
        libraries = []
        for c in cands:
            if not c or not os.path.isdir(os.path.join(c, "steamapps")):
                continue
            real = os.path.realpath(c)
            if real in seen:
                continue
            seen.add(real)
            c = real  # show and store real paths, not the ~/.steam/root link
            if self.root is None:
                self.root = c
                self.flatpak_steam = f"/.var/app/{FLATPAK_STEAM}/" in real + "/"
            libraries.append(c)
            vdf = os.path.join(c, "steamapps", "libraryfolders.vdf")
            try:
                with open(vdf, encoding="utf-8", errors="replace") as f:
                    lf = parse_vdf(f.read()).get("libraryfolders", {})
                for v in lf.values():
                    if isinstance(v, dict) and v.get("path"):
                        libraries.append(v["path"])
            except OSError:
                pass
        for lib in libraries:
            if os.path.isfile(os.path.join(lib, "steamapps", f"appmanifest_{DAYZ_APPID}.acf")) \
                    or os.path.isdir(os.path.join(lib, "steamapps", "common", "DayZ")):
                self.library = lib
                break
        self.libraries = libraries

    @property
    def found(self):
        return self.library is not None

    @property
    def game_dir(self):
        return os.path.join(self.library, "steamapps", "common", "DayZ")

    @property
    def workshop_dir(self):
        return os.path.join(self.library, "steamapps", "workshop", "content", DAYZ_APPID)

    @property
    def downloads_dir(self):
        return os.path.join(self.library, "steamapps", "workshop", "downloads", DAYZ_APPID)

    @property
    def official_launcher_favourites(self):
        return os.path.join(self.library, "steamapps", "compatdata", DAYZ_APPID, "pfx", "drive_c",
                            "users", "steamuser", "AppData", "Local", "DayZ Launcher",
                            "FavouriteServers.xml")

    def steam_command(self):
        if self.flatpak_steam:
            return ["flatpak", "run", FLATPAK_STEAM]
        return ["steam"]

    def has_mod(self, mid):
        return os.path.isdir(os.path.join(self.workshop_dir, mid))

    def installed_mods(self):
        """Workshop ids already downloaded (one directory listing instead of a stat per mod)."""
        if not self.found:
            return set()
        try:
            return {e.name for e in os.scandir(self.workshop_dir) if e.is_dir()}
        except OSError:
            return set()

    def missing(self, s):
        return [(i, n) for i, n in mod_ids(s) if not self.has_mod(i)]

    def mod_state(self, mid):
        """'done', 'downloading' with bytes so far, or 'none'."""
        if self.has_mod(mid):
            return "done", 0
        dl = os.path.join(self.downloads_dir, mid)
        if os.path.isdir(dl):
            return "downloading", dir_size(dl)
        return "none", 0


def dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def launch_args(s, player="", password=None, folders=None):
    """DayZ command line arguments for joining a server (passed to steam -applaunch).
    folders maps a Workshop id to its folder in the game directory (from link_mods)."""
    ids = [i for i, _ in mod_ids(s)]
    folders = folders or {}
    args = ["-nolauncher", "-nosplash", "-skipintro",
            f"-connect={s['endpoint']['ip']}", f"-port={s['gamePort']}"]
    if player:
        args.append(f"-name={player}")
    if ids:
        args.append("-mod=" + ";".join(folders.get(i, f"@{i}") for i in ids))
    if s.get("password") and password:
        args.append(f"-password={password}")
    return args


META_NAME = re.compile(r'^\s*name\s*=\s*"([^"]*)"', re.M)


def mod_title(steam, mid, fallback=""):
    """The mod's name from its meta.cpp, the one the Workshop and the official launcher show."""
    try:
        with open(os.path.join(steam.workshop_dir, mid, "meta.cpp"), encoding="utf-8",
                  errors="replace") as f:
            m = META_NAME.search(f.read(65536))
    except OSError:
        m = None
    return m.group(1) if m else fallback


def folder_name(title):
    """A mod name made safe as a folder name and inside -mod=: letters, digits, dot, dash and
    underscore only (no ; or spaces), no leading dot, at most 48 characters; "" if nothing is left."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", title).strip("-._")
    return s[:48].rstrip("-._")


def link_mods(steam, s):
    """Links in the game folder pointing at the Workshop items, which -mod= refers to. They are
    named after the mods (@CF, @Winter-Chernarus-V2), so Steam's confirmation window, shown when
    the Flatpak joins through steam://run, lists readable names instead of bare Workshop numbers.
    A name taken by another mod or by the player's own folder falls back to @<name>-<id>, then
    @<id>; nothing that is not a link to this mod is changed. Returns {id: folder}."""
    folders, used = {}, set()
    for i, name in mod_ids(s):
        item = os.path.join(steam.workshop_dir, i)
        target = os.path.relpath(item, steam.game_dir)
        base = folder_name(mod_title(steam, i, "" if name == i else name))
        names = ([f"@{base}", f"@{base}-{i}"] if base else []) + [f"@{i}"]
        for cand in names:
            if cand in used:
                continue
            link = os.path.join(steam.game_dir, cand)
            if os.path.islink(link) and not os.path.exists(link):
                os.unlink(link)  # dangling link from a moved library
            if not os.path.lexists(link):
                os.symlink(target, link)
                break
            if os.path.islink(link) and os.path.realpath(link) == os.path.realpath(item):
                break
            if cand == f"@{i}":
                break  # the player's own @<id> folder: used as it is, like before named links
        used.add(cand)
        folders[i] = cand
    return folders


def run_uri(args):
    """steam://run URI that starts DayZ with these arguments (used inside the Flatpak sandbox,
    where the desktop portal hands the URI to the Steam installed on the host)."""
    parts = [f'"{a}"' if " " in a else a for a in args]
    return f"steam://run/{DAYZ_APPID}//" + urllib.parse.quote(" ".join(parts), safe="") + "/"


def launch(steam, s, player="", password=None):
    """Start DayZ on the server. Returns the command that was run, or, inside the Flatpak
    sandbox, the steam:// URI the caller has to open through the desktop portal."""
    args = launch_args(s, player, password, link_mods(steam, s))
    if IN_FLATPAK:
        return run_uri(args)
    cmd = steam.steam_command() + ["-applaunch", DAYZ_APPID] + args
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return cmd


# ---------------------------------------------------------------- running game / launcher

def parse_ps(text):
    """Running DayZ pieces from `ps -eww -o pid=,comm=,args=` output."""
    found = {"launcher": [], "game": [], "reaper": []}
    for line in text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid, comm = int(parts[0]), parts[1]
        args = parts[2] if len(parts) > 2 else ""
        argv0 = args.split(" ")[0]
        if comm.startswith("DayZLauncher") or argv0.endswith("DayZLauncher.exe"):
            found["launcher"].append(pid)
        elif comm in ("DayZ_x64.exe", "DayZ_BE.exe") or argv0.endswith(("DayZ_x64.exe", "DayZ_BE.exe")):
            found["game"].append(pid)
        elif comm == "reaper" and f"AppId={DAYZ_APPID}" in args:
            found["reaper"].append(pid)
    return found


def dayz_processes():
    try:
        out = subprocess.run(["ps", "-eww", "-o", "pid=,comm=,args="], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {"launcher": [], "game": [], "reaper": []}
    return parse_ps(out)


GAME_PROCESS = re.compile(r'Game process (added|updated|removed)\s*: AppID ' + DAYZ_APPID +
                          r' "(.*)", ProcID (\d+)')


def parse_console_log(text):
    """What of DayZ runs according to Steam's logs/console_log.txt: "game", "launcher" or None.
    Steam logs every process it starts and stops; DayZ always starts DayZLauncher.exe, and only
    the -nolauncher argument makes it go straight into the game."""
    state = None
    for line in text.splitlines():
        m = GAME_PROCESS.search(line)
        if not m:
            continue
        if m.group(1) == "removed":
            state = None
        else:
            state = "game" if "-nolauncher" in m.group(2) else "launcher"
    return state


def dayz_running(steam):
    """"game", "launcher" or None. Native: from the process list. Flatpak: the sandbox cannot
    see host processes, so from the Steam log (which can be stale if Steam itself crashed)."""
    if IN_FLATPAK:
        if not steam.root:
            return None
        path = os.path.join(steam.root, "logs", "console_log.txt")
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 2_000_000))
                return parse_console_log(f.read().decode("utf-8", "replace"))
        except OSError:
            return None
    p = dayz_processes()
    if p["game"]:
        return "game"
    if p["launcher"] or p["reaper"]:
        return "launcher"
    return None


def close_launcher(timeout=30):
    """Stop the official launcher so Steam can start the game; True once nothing of DayZ runs."""
    pids = dayz_processes()["launcher"]
    if pids:
        subprocess.run(["kill", "-TERM"] + [str(p) for p in pids],
                       capture_output=True, timeout=10)
    end = time.time() + timeout
    while time.time() < end:
        if not any(dayz_processes().values()):
            return True
        time.sleep(1)
    return False


# ---------------------------------------------------------------- network helpers

A2S_INFO = b"\xff\xff\xff\xffTSource Engine Query\x00"
SO_TIMESTAMPNS = getattr(socket, "SO_TIMESTAMPNS", 35)  # Linux value; also the cmsg type


def ping(ip, port, timeout=1.5):
    """Round trip of one A2S_INFO query in ms (any reply counts), None when silent."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        t0 = time.monotonic()
        s.sendto(A2S_INFO, (ip, port))
        s.recvfrom(4096)
        return max(1, int((time.monotonic() - t0) * 1000))
    except OSError:
        return None
    finally:
        s.close()


class Pinger:
    """Pings many servers from one UDP socket, paced, with a second, longer try for silent ones.

    One thread and one socket instead of a thread per query: a silent server only costs its
    timeout window, not a blocked worker, so hundreds of dead servers do not hold up the live
    ones. Replies are timed by the kernel's receive timestamp where available, so a busy UI
    thread holding the interpreter does not add to the measured ping.
    `on_result(key, ms_or_None)` is called from the pinger thread.
    """

    def __init__(self, on_result, rate=50, timeouts=(1.5, 3.0)):
        self.on_result = on_result
        self.interval = 1.0 / rate
        self.timeouts = timeouts
        self.lock = threading.Lock()
        self.queue = collections.deque()  # (key, attempt)
        self.waiting = set()  # keys queued or in flight
        self.inflight = {}  # key -> (sent at, attempt)
        self.wake = threading.Event()
        self.stopped = False
        self.thread = None

    def __contains__(self, key):
        with self.lock:
            return key in self.waiting

    def pending(self):
        with self.lock:
            return len(self.waiting)

    def request(self, key, urgent=False):
        """Queue a ping; urgent ones (a row on screen, a refresh) jump the queue."""
        with self.lock:
            if key in self.waiting:
                return False
            self.waiting.add(key)
            (self.queue.appendleft if urgent else self.queue.append)((key, 0))
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        self.wake.set()
        return True

    def clear(self):
        """Forget everything not answered yet (a new server list replaces the old one)."""
        with self.lock:
            self.queue.clear()
            self.inflight.clear()
            self.waiting.clear()

    def stop(self):
        self.stopped = True
        self.wake.set()

    def _finish(self, key, ms):
        with self.lock:
            if key not in self.waiting:
                return  # cleared meanwhile
            self.waiting.discard(key)
        self.on_result(key, ms)

    def _run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        except OSError:
            pass
        stamps = False
        try:
            sock.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
            stamps = True
        except OSError:
            pass
        sock.setblocking(False)
        next_send = time.monotonic()
        try:
            while not self.stopped:
                now = time.monotonic()
                while now >= next_send:
                    with self.lock:
                        job = self.queue.popleft() if self.queue else None
                    if job is None:
                        break
                    key, attempt = job
                    try:
                        sent_wall = time.time()
                        sock.sendto(A2S_INFO, key)
                    except (OSError, TypeError, ValueError):
                        self._finish(key, None)
                        continue
                    with self.lock:
                        self.inflight[key] = (now, attempt, sent_wall)
                    next_send = max(next_send + self.interval, now - self.interval)
                retry, silent = [], []
                with self.lock:
                    for key, (sent, attempt, _wall) in list(self.inflight.items()):
                        if now - sent > self.timeouts[attempt]:
                            del self.inflight[key]
                            if attempt + 1 < len(self.timeouts):
                                retry.append((key, attempt + 1))
                            else:
                                silent.append(key)
                    self.queue.extendleft(reversed(retry))
                    busy = bool(self.queue) or bool(self.inflight)
                    deadlines = [s + self.timeouts[a] for s, a, _w in self.inflight.values()]
                for key in silent:
                    self._finish(key, None)
                if not busy:
                    self.wake.wait(1.0)
                    self.wake.clear()
                    next_send = time.monotonic()
                    continue
                wait = 0.2
                if self.queue:
                    wait = min(wait, max(0.0, next_send - now))
                if deadlines:
                    wait = min(wait, max(0.0, min(deadlines) - now))
                ready, _, _ = select.select([sock], [], [], wait)
                if not ready:
                    continue
                while True:
                    try:
                        _data, anc, _flags, addr = sock.recvmsg(4096, 64)
                    except (BlockingIOError, InterruptedError):
                        break
                    except OSError:
                        break
                    got = time.time()
                    for level, kind, raw in anc if stamps else ():
                        if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS and len(raw) >= 16:
                            sec, nsec = struct.unpack("ll", raw[:16])
                            got = sec + nsec / 1e9
                    key = (addr[0], addr[1])
                    with self.lock:
                        entry = self.inflight.pop(key, None)
                    if entry is not None:
                        self._finish(key, max(1, int((got - entry[2]) * 1000)))
        finally:
            sock.close()


SERVER_QUERY_API = "https://dayzsalauncher.com/api/v1/query/{ip}/{port}"


def parse_server_query(data):
    """One server's current details from the DZSA query answer; ValueError when unusable."""
    d = json.loads(data)
    if not isinstance(d, dict) or d.get("status") not in (0, None):
        raise ValueError("the server did not answer")
    s = d.get("result")
    if not isinstance(s, dict) or not s.get("endpoint") or not s.get("gamePort"):
        raise ValueError("the server did not answer")
    return s


def query_server(ip, port, timeout=15):
    """Fresh details of one server (players, map, mods...), same shape as a server list entry."""
    url = SERVER_QUERY_API.format(ip=urllib.parse.quote(str(ip)), port=int(port))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return parse_server_query(r.read())


def workshop_sizes(ids):
    """Size in bytes of each Workshop item, from the public Steam Web API (no key needed)."""
    form = {"itemcount": str(len(ids))}
    for n, i in enumerate(ids):
        form[f"publishedfileids[{n}]"] = i
    req = urllib.request.Request(WORKSHOP_API, data=urllib.parse.urlencode(form).encode(),
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    return {x["publishedfileid"]: int(x.get("file_size") or 0)
            for x in d.get("response", {}).get("publishedfiledetails", []) if "publishedfileid" in x}


def human_size(b):
    return f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{max(b, 0) / 1e6:.0f} MB"


def workshop_uri(mid):
    return f"steam://url/CommunityFilePage/{mid}"


# ---------------------------------------------------------------- imports

def official_launcher_favourites(path):
    """(name, ip, query port) of every favourite in the official launcher's FavouriteServers.xml."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    out = []
    for el in root.iter("Server"):
        q = el.get("QueryEndPoint") or ""
        ip, _, port = q.rpartition(":")
        if ip and port.isdigit():
            out.append((el.get("Name") or "", ip, int(port)))
    return out


def command_line(cmd):
    return " ".join(shlex.quote(c) for c in cmd)
