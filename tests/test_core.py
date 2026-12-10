"""Tests for the non-UI logic: python3 -m unittest discover -s tests"""
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from daylauncherz import core  # noqa: E402


def server(ip="1.2.3.4", qport=27016, gport=2302, **kw):
    s = {"name": "Test server", "endpoint": {"ip": ip, "port": qport}, "gamePort": gport,
         "players": 10, "maxPlayers": 60, "map": "enoch", "mods": [], "shard": "private"}
    s.update(kw)
    return s


LIBRARY_VDF = '''"libraryfolders"
{
\t"0"
\t{
\t\t"path"\t\t"%s"
\t\t"apps"
\t\t{
\t\t\t"221100"\t\t"33335084220"
\t\t}
\t}
\t"1"
\t{
\t\t"path"\t\t"%s"
\t}
}
'''


class SteamDetection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "Steam")
        self.other = os.path.join(self.tmp.name, "Games", "SteamLibrary")
        os.makedirs(os.path.join(self.root, "steamapps"))
        os.makedirs(os.path.join(self.other, "steamapps", "common", "DayZ"))
        with open(os.path.join(self.root, "steamapps", "libraryfolders.vdf"), "w") as f:
            f.write(LIBRARY_VDF % (self.root, self.other))

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_dayz_in_second_library(self):
        st = core.Steam(roots=[self.root])
        self.assertTrue(st.found)
        self.assertEqual(st.library, self.other)
        self.assertTrue(st.workshop_dir.endswith("steamapps/workshop/content/221100"))
        self.assertEqual(st.steam_command()[-1], "steam")

    def test_not_found(self):
        st = core.Steam(roots=[os.path.join(self.tmp.name, "nothing")])
        self.assertFalse(st.found)
        self.assertEqual(st.installed_mods(), set())

    def test_flatpak_steam_command(self):
        fp = os.path.join(self.tmp.name, ".var", "app", core.FLATPAK_STEAM, "data", "Steam")
        os.makedirs(os.path.join(fp, "steamapps", "common", "DayZ"))
        st = core.Steam(roots=[fp])
        self.assertTrue(st.flatpak_steam)
        self.assertEqual(st.steam_command()[-3:], ["flatpak", "run", core.FLATPAK_STEAM])

    def test_mods_missing_and_links(self):
        st = core.Steam(roots=[self.root])
        os.makedirs(os.path.join(st.workshop_dir, "111"))
        s = server(mods=[{"name": "CF", "steamWorkshopId": 111}, {"name": "X", "steamWorkshopId": "222"},
                         {"name": "bad", "steamWorkshopId": "../etc"}])
        self.assertEqual(st.installed_mods(), {"111"})
        self.assertEqual(st.missing(s), [("222", "X")])
        self.assertEqual(core.link_mods(st, s), {"111": "@CF", "222": "@X"})
        link = os.path.join(st.game_dir, "@CF")
        self.assertTrue(os.path.islink(link))
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertTrue(os.path.isdir(link))
        self.assertFalse(os.path.lexists(os.path.join(st.game_dir, "@../etc")))
        self.assertEqual(st.mod_state("111")[0], "done")
        os.makedirs(os.path.join(st.downloads_dir, "222"))
        with open(os.path.join(st.downloads_dir, "222", "part"), "wb") as f:
            f.write(b"x" * 100)
        self.assertEqual(st.mod_state("222"), ("downloading", 100))
        self.assertEqual(st.mod_state("333"), ("none", 0))

    def workshop_item(self, st, mid, meta_name=None):
        os.makedirs(os.path.join(st.workshop_dir, mid), exist_ok=True)
        if meta_name is not None:
            with open(os.path.join(st.workshop_dir, mid, "meta.cpp"), "w") as f:
                f.write(f'protocol = 1;\npublishedid = {mid};\nname = "{meta_name}";\n')

    def test_named_mod_folders(self):
        """Steam's confirmation window lists -mod=, so the links carry the mods' names."""
        st = core.Steam(roots=[self.root])
        self.workshop_item(st, "111", "Winter Chernarus V2")   # meta.cpp wins over the API name
        self.workshop_item(st, "222", "Mounts & Sights")
        self.workshop_item(st, "333")                           # no meta.cpp: the API name
        self.workshop_item(st, "444", "...")                    # nothing usable: the number
        self.workshop_item(st, "555", "Mounts  Sights")         # same folder name as 222
        mods = [{"name": "api name", "steamWorkshopId": "111"}, {"name": "M", "steamWorkshopId": "222"},
                {"name": "Code Lock", "steamWorkshopId": "333"}, {"steamWorkshopId": "444"},
                {"name": "M2", "steamWorkshopId": "555"}]
        folders = core.link_mods(st, server(mods=mods))
        self.assertEqual(folders, {"111": "@Winter-Chernarus-V2", "222": "@Mounts-Sights",
                                   "333": "@Code-Lock", "444": "@444", "555": "@Mounts-Sights-555"})
        for mid, f in folders.items():
            self.assertEqual(os.path.realpath(os.path.join(st.game_dir, f)),
                             os.path.realpath(os.path.join(st.workshop_dir, mid)), f)
        a = core.launch_args(server(mods=mods), "P", None, folders)
        self.assertIn("-mod=@Winter-Chernarus-V2;@Mounts-Sights;@Code-Lock;@444;@Mounts-Sights-555", a)
        # a second join (another server with 555 only) reuses the links, in any order
        self.assertEqual(core.link_mods(st, server(mods=[mods[4], mods[1]])),
                         {"555": "@Mounts-Sights-555", "222": "@Mounts-Sights"})
        # two mods of one name, neither downloaded yet (their links dangle): still two folders
        same = [{"name": "Same", "steamWorkshopId": "666"}, {"name": "Same", "steamWorkshopId": "777"}]
        self.assertEqual(core.link_mods(st, server(mods=same)), {"666": "@Same", "777": "@Same-777"})

    def test_named_mod_folders_leave_players_own_alone(self):
        st = core.Steam(roots=[self.root])
        self.workshop_item(st, "111", "CF")
        own = os.path.join(st.game_dir, "@CF")
        os.makedirs(own)                                        # the player's own folder
        with open(os.path.join(own, "mine"), "w") as f:
            f.write("keep")
        stale = os.path.join(st.game_dir, "@CF-111")
        os.symlink("/nonexistent/old/library/111", stale)       # dangling link: replaced
        folders = core.link_mods(st, server(mods=[{"name": "CF", "steamWorkshopId": "111"}]))
        self.assertEqual(folders, {"111": "@CF-111"})
        self.assertFalse(os.path.islink(own))
        self.assertEqual(os.listdir(own), ["mine"])
        self.assertEqual(os.path.realpath(stale), os.path.realpath(os.path.join(st.workshop_dir, "111")))

    def test_folder_name(self):
        self.assertEqual(core.folder_name("DayZ-Expansion-Core"), "DayZ-Expansion-Core")
        self.assertEqual(core.folder_name("[CF] Community; Framework"), "CF-Community-Framework")
        self.assertEqual(core.folder_name("../../etc"), "etc")
        self.assertEqual(core.folder_name(".hidden"), "hidden")
        self.assertEqual(core.folder_name("Żółć"), "")
        self.assertEqual(len(core.folder_name("x" * 100)), 48)


class Servers(unittest.TestCase):
    def test_map_names(self):
        self.assertEqual(core.map_name(server(map="enoch")), "Livonia")
        self.assertEqual(core.map_name(server(map="chernarusplus")), "Chernarus")
        self.assertEqual(core.map_name(server(map="deadcity_revolution")), "Deadcity Revolution")

    def test_search(self):
        s = server(name="MOFOs Vanilla", map="enoch")
        for q in ("livonia", "LIVONIA", "enoch", "mofos", "1.2.3", "1.2.3.4:2302", "1.2.3.4:27016", ""):
            self.assertTrue(core.matches(s, q), q)
        for q in ("chernarus", "1.2.3.4:9999", "5.6.7.8:2302"):
            self.assertFalse(core.matches(s, q), q)

    def test_launch_args(self):
        s = server(mods=[{"steamWorkshopId": "1"}, {"steamWorkshopId": "2"}], password=True)
        a = core.launch_args(s, "Player", "secret")
        self.assertIn("-connect=1.2.3.4", a)
        self.assertIn("-port=2302", a)
        self.assertIn("-name=Player", a)
        self.assertIn("-mod=@1;@2", a)
        self.assertIn("-password=secret", a)
        self.assertNotIn("-name=", " ".join(core.launch_args(server(), "", None)))

    def test_cache_refuses_garbage(self):
        with tempfile.TemporaryDirectory() as d:
            cache = os.path.join(d, "servers.json")
            bad = os.path.join(d, "bad.json")
            with open(bad, "w") as f:
                f.write("<html>error</html>")
            with self.assertRaises(ValueError):
                core.load_servers(force=True, cache=cache, url="file://" + bad)
            self.assertFalse(os.path.exists(cache))
            good = os.path.join(d, "good.json")
            with open(good, "w") as f:
                json.dump({"result": [server(), {"broken": 1}]}, f)
            servers, age = core.load_servers(force=True, cache=cache, url="file://" + good)
            self.assertEqual(len(servers), 1)
            self.assertLess(age, 5)


class Processes(unittest.TestCase):
    PS = """  101 DayZLauncher.ex Z:\\home\\u\\Steam\\steamapps\\common\\DayZ\\DayZLauncher.exe
  102 reaper          /home/u/Steam/ubuntu12_32/reaper SteamLaunch AppId=221100 -- proton waitforexitandrun DayZLauncher.exe
  103 reaper          /home/u/Steam/ubuntu12_32/reaper SteamLaunch AppId=440 -- hl2
  104 DayZ_x64.exe    C:\\Program Files (x86)\\Steam\\steamapps\\common\\DayZ\\DayZ_x64.exe -connect=1.2.3.4
  105 bash            bash -c echo DayZLauncher.exe
"""

    def test_parse_ps(self):
        found = core.parse_ps(self.PS)
        self.assertEqual(found, {"launcher": [101], "game": [104], "reaper": [102]})


class ProfileStore(unittest.TestCase):
    def test_profile_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "p", "profile.json")
            p = core.Profile(path)
            self.assertTrue(p.is_new)
            s = server()
            self.assertTrue(p.toggle_favourite(s))
            self.assertTrue(p.toggle_blocked(s))
            p.remember_join(s, when=1000)
            p.remember_join(s, when=2000)
            q = core.Profile(path)
            self.assertFalse(q.is_new)
            self.assertEqual(q.favourites(), {("1.2.3.4", 27016)})
            self.assertEqual(q.blocked(), {("1.2.3.4", 27016)})
            self.assertEqual(q.played(), {("1.2.3.4", 27016): 2000})
            self.assertFalse(q.toggle_favourite(s))
            self.assertEqual(core.Profile(path).favourites(), set())

    def test_official_launcher_import(self):
        xml = ('<?xml version="1.0" encoding="utf-8"?><FavoriteServers>'
               '<Server QueryEndPoint="193.25.252.55:27016" Name="A" />'
               '<Server QueryEndPoint="broken" Name="B" /></FavoriteServers>')
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "FavouriteServers.xml")
            with open(f, "w") as fh:
                fh.write(xml)
            favs = core.official_launcher_favourites(f)
            self.assertEqual(favs, [("A", "193.25.252.55", 27016)])
            p = core.Profile(os.path.join(d, "profile.json"))
            self.assertEqual(p.add_favourites(favs), 1)
            self.assertEqual(p.add_favourites(favs), 0)
            self.assertEqual(core.official_launcher_favourites(os.path.join(d, "none.xml")), [])


class VdfParser(unittest.TestCase):
    def test_escapes_and_nesting(self):
        d = core.parse_vdf('"a" { "path" "C:\\\\Games\\\\Steam" "b" { "c" "1" } }')
        self.assertEqual(d["a"]["path"], "C:\\Games\\Steam")
        self.assertEqual(d["a"]["b"]["c"], "1")


class SteamLog(unittest.TestCase):
    GAME = ("'/x/DayZ/DayZLauncher.exe' '-nolauncher' '-nosplash' '-connect=1.2.3.4' '-port=2302'")
    LAUNCHER = "'/x/DayZ/DayZLauncher.exe'"

    def line(self, what, args, pid):
        sep = ": " if what == "removed" else " : "
        return (f'[2026-12-01 18:10:45] Game process {what}{sep}AppID 221100 "MANGOHUD=1 '
                f'/x/reaper SteamLaunch AppId=221100 -- proton waitforexitandrun  {args}", '
                f'ProcID {pid}, IP 0.0.0.0:0')

    def test_console_log_states(self):
        log = "\n".join([self.line("added", self.GAME, 1), self.line("updated", self.GAME, 2)])
        self.assertEqual(core.parse_console_log(log), "game")
        log += "\n" + self.line("removed", self.GAME, 2)
        self.assertIsNone(core.parse_console_log(log))
        log += "\n" + self.line("added", self.LAUNCHER, 3)
        self.assertEqual(core.parse_console_log(log), "launcher")
        other = self.line("added", self.LAUNCHER, 4).replace("AppID 221100", "AppID 440")
        self.assertEqual(core.parse_console_log(log + "\n" + other), "launcher")
        self.assertIsNone(core.parse_console_log("nothing here"))

    def test_run_uri(self):
        u = core.run_uri(["-connect=1.2.3.4", "-mod=@1;@2", "-name=Two Words"])
        self.assertTrue(u.startswith("steam://run/221100//"))
        self.assertTrue(u.endswith("/"))
        body = u[len("steam://run/221100//"):-1]
        self.assertNotIn(" ", body)
        self.assertNotIn(";", body)
        self.assertNotIn("/", body)
        self.assertEqual(urllib.parse.unquote(body), '-connect=1.2.3.4 -mod=@1;@2 "-name=Two Words"')


class FakeServer:
    """UDP server on localhost: answers A2S queries, or ignores the first `skip` of them."""

    def __init__(self, skip=0, silent=False, delay=0.0):
        import socket
        import threading
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.key = self.sock.getsockname()
        self.skip, self.silent, self.delay = skip, silent, delay
        self.got = 0
        self.stop = False
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        import time
        while not self.stop:
            try:
                data, addr = self.sock.recvfrom(4096)
            except OSError:
                continue
            self.got += 1
            if self.silent or self.got <= self.skip:
                continue
            time.sleep(self.delay)
            self.sock.sendto(b"\xff\xff\xff\xffI" + b"x" * 40, addr)

    def close(self):
        self.stop = True
        self.t.join(1)
        self.sock.close()


class PingerTest(unittest.TestCase):
    def run_pinger(self, servers, rate=200, timeouts=(0.3, 0.6), wait=5.0):
        import threading
        import time
        results, times, done = {}, {}, threading.Event()
        t0 = time.monotonic()

        def on_result(key, ms):
            results[key] = ms
            times[key] = time.monotonic() - t0
            if len(results) == len(servers):
                done.set()
        p = core.Pinger(on_result, rate=rate, timeouts=timeouts)
        for f in servers:
            p.request(f.key)
        done.wait(wait)
        p.stop()
        for f in servers:
            f.close()
        return results, times, p

    def test_answer_silence_and_second_try(self):
        live, dead, late = FakeServer(), FakeServer(silent=True), FakeServer(skip=1)
        res, _, p = self.run_pinger([live, dead, late])
        self.assertIsInstance(res[live.key], int)
        self.assertIsNone(res[dead.key])
        self.assertEqual(dead.got, 2, "a silent server gets exactly two queries")
        self.assertIsInstance(res[late.key], int, "answer to the second query counts")
        self.assertEqual(live.got, 1)
        self.assertEqual(p.pending(), 0)

    def test_silent_servers_do_not_hold_up_live_ones(self):
        dead = [FakeServer(silent=True) for _ in range(30)]
        live = FakeServer()
        res, times, _ = self.run_pinger(dead + [live], rate=400, timeouts=(0.5, 0.8))
        self.assertIsInstance(res[live.key], int)
        self.assertLess(times[live.key], 0.4, "the live server answers before any timeout")
        self.assertTrue(all(res[d.key] is None for d in dead))

    def test_round_trip_is_measured(self):
        slow = FakeServer(delay=0.15)
        res, _, _ = self.run_pinger([slow], timeouts=(0.5, 0.5))
        self.assertGreaterEqual(res[slow.key], 140)
        self.assertLess(res[slow.key], 400)

    def test_busy_interpreter_does_not_inflate_ping(self):
        import subprocess
        import threading
        import time
        # the fake server runs in its own process, so it answers while this one is busy
        code = ("import socket,time\n"
                "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.bind(('127.0.0.1',0))\n"
                "print(s.getsockname()[1],flush=True)\n"
                "d,a=s.recvfrom(4096);time.sleep(0.05);s.sendto(b'\\xff\\xff\\xff\\xffIx',a)\n")
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        try:
            key = ("127.0.0.1", int(proc.stdout.readline()))
            got, done = {}, threading.Event()
            p = core.Pinger(lambda k, ms: (got.update({k: ms}), done.set()), timeouts=(2.0, 2.0))
            p.request(key)
            time.sleep(0.01)
            t0 = time.monotonic()
            sum(range(80_000_000))  # one long C call: holds the interpreter lock, like a big re-sort
            held = time.monotonic() - t0
            done.wait(3)
            p.stop()
        finally:
            proc.kill()
            proc.wait()
        self.assertGreater(held, 0.2, "the busy spell must outlast the reply")
        self.assertGreaterEqual(got[key], 45)
        self.assertLess(got[key], 150, "ping is timed by the kernel, not by when Python got to it")

    def test_duplicate_and_clear(self):
        p = core.Pinger(lambda *_: None)
        self.assertTrue(p.request(("127.0.0.1", 9)))
        self.assertFalse(p.request(("127.0.0.1", 9)), "a queued server is not queued twice")
        self.assertIn(("127.0.0.1", 9), p)
        p.clear()
        self.assertEqual(p.pending(), 0)
        p.stop()


class ServerQuery(unittest.TestCase):
    def test_parse(self):
        good = json.dumps({"status": 0, "result": server(players=33)}).encode()
        self.assertEqual(core.parse_server_query(good)["players"], 33)
        stale = json.dumps({"status": 1, "result": server()}).encode()
        for bad in (b'{"status": 1, "error": "Timeout has occurred"}', stale, b'{"status": 0}',
                    b'{"status": 0, "result": {"name": "x"}}', b"[]", b"<html>"):
            with self.assertRaises(ValueError, msg=bad):
                core.parse_server_query(bad)


if __name__ == "__main__":
    unittest.main()
