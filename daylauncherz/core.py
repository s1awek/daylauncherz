"""Everything that is not UI: server list, Steam paths, mods, ping, launching, storage.

Kept free of GTK so it can be tested and reused from a terminal.
"""
import json
import os
import re
import shlex
import socket
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

APP_ID = "online.wellmade.DayLauncherZ"
APP_NAME = "DayLauncherZ"
VERSION = "0.1.0"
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


def launch_args(s, player="", password=None):
    """DayZ command line arguments for joining a server (passed to steam -applaunch)."""
    ids = [i for i, _ in mod_ids(s)]
    args = ["-nolauncher", "-nosplash", "-skipintro",
            f"-connect={s['endpoint']['ip']}", f"-port={s['gamePort']}"]
    if player:
        args.append(f"-name={player}")
    if ids:
        args.append("-mod=" + ";".join(f"@{i}" for i in ids))
    if s.get("password") and password:
        args.append(f"-password={password}")
    return args


def link_mods(steam, s):
    """@<id> links in the game folder pointing at the Workshop items (what -mod= refers to)."""
    for i, _ in mod_ids(s):
        link = os.path.join(steam.game_dir, f"@{i}")
        if os.path.islink(link) and not os.path.exists(link):
            os.unlink(link)  # dangling link from a moved library
        if not os.path.lexists(link):
            os.symlink(os.path.relpath(os.path.join(steam.workshop_dir, i), steam.game_dir), link)


def run_uri(args):
    """steam://run URI that starts DayZ with these arguments (used inside the Flatpak sandbox,
    where the desktop portal hands the URI to the Steam installed on the host)."""
    parts = [f'"{a}"' if " " in a else a for a in args]
    return f"steam://run/{DAYZ_APPID}//" + urllib.parse.quote(" ".join(parts), safe="") + "/"


def launch(steam, s, player="", password=None):
    """Start DayZ on the server. Returns the command that was run, or, inside the Flatpak
    sandbox, the steam:// URI the caller has to open through the desktop portal."""
    link_mods(steam, s)
    args = launch_args(s, player, password)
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
