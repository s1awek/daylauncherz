# Development notes

## Tests

```sh
python3 -m unittest discover -s tests
```

The ping tests start small UDP servers on 127.0.0.1. One of them runs in a separate process and
answers while the test process is busy, which checks that pings are timed by the kernel's receive
timestamp and not by when Python got around to reading the reply.

## Headless check of the GTK window

`tools/ui_smoke.py` opens the real window on a private X server, sorts by ping, logs the progress
line, checks the sort order while answers arrive, refreshes one server and logs the mod links.

```sh
OUT=$(mktemp -d)
mkdir -p "$OUT/cache/daylauncherz" "$OUT/config" "$OUT/data"
cp ~/.var/app/online.wellmade.DayLauncherZ/cache/daylauncherz/servers.json "$OUT/cache/daylauncherz/"
Xvfb :99 -screen 0 1400x900x24 -nolisten tcp &
env -u WAYLAND_DISPLAY DISPLAY=:99 flatpak run --nosocket=wayland --socket=x11 \
  --filesystem="$PWD":ro --filesystem="$OUT" --env=GDK_BACKEND=x11 --env=GSK_RENDERER=cairo \
  --command=python3 online.wellmade.DayLauncherZ tools/ui_smoke.py "$PWD" "$OUT"
cat "$OUT/driver.log"
```

`tools/ui_signal_check.py <source dir> <output dir> INT|TERM`, run the same way, sends Ctrl+C
(INT) or a plain kill (TERM) to the app once the list is loaded. A good run exits with 0, prints no
traceback and saves the window size it set (width 1111) to `<output dir>/config/settings.json`.
Before 2026-12-04 Ctrl+C printed a KeyboardInterrupt traceback and a kill skipped saving.

`tools/ui_steam_confirm_check.py <source dir> <output dir> [ip:gameport]` checks the heads-up the
Flatpak shows before Steam's "Launch Game with custom arguments" window. It runs the window as if
it were the Flatpak, but on the host Python (GTK 4 and libadwaita installed), against a fake Steam
folder in the output folder, with pings off and the `steam://run` link written to `uris.txt`
instead of opened, so no game starts and no server is contacted:

```sh
mkdir -p "$OUT/cache/daylauncherz" "$OUT/config" "$OUT/data"
cp ~/.var/app/online.wellmade.DayLauncherZ/cache/daylauncherz/servers.json "$OUT/cache/daylauncherz/"
Xvfb :97 -screen 0 1400x900x24 -nolisten tcp &
env -u WAYLAND_DISPLAY DISPLAY=:97 GDK_BACKEND=x11 python3 tools/ui_steam_confirm_check.py "$PWD" "$OUT"
cat "$OUT/result.json"
```

A good run: the heads-up on the first join, nothing handed to Steam after Cancel, one link after
Continue, no heads-up on the next join, and `args` with the mods by name. Steam itself asks only for
`steam://run` links with options: in Steam's `logs/console_log.txt` the task `ShowGameArgs`
appears after `ExecuteSteamURL: "steam://run/221100//..."` (2026-12-03, 2026-12-10) and never after
`steam -applaunch 221100 ...` (four joins on 2026-12-01).

Two traps, both met while writing the first two scripts:

- The app is a single-instance GApplication. A second copy started while you have the app open only
  raises your open window and exits. The script sets `NON_UNIQUE`.
- `flatpak run --env=XDG_CONFIG_HOME=...` does not take effect: Flatpak sets the XDG directories
  itself. The script therefore points the settings, profile and cache files at the output folder in
  code; without that a test run overwrites your real settings.

## Scope

- Linux only. A Windows version is not planned (decided 2026-12-04): the Steam paths, mod links
  and process handling in `core.py` are Linux-specific, and joining a server could not be tested
  on Windows here.
- The Classic (Tk) window keeps the older thread-pool ping. The paced pinger, the progress line,
  the single server refresh and the mod links are in the GTK window only (decided 2026-12-04).

## Releasing

1. Bump `VERSION` in `daylauncherz/core.py` and add a `<release>` with its notes at the top of
   `<releases>` in `data/online.wellmade.DayLauncherZ.metainfo.xml`; check it with
   `appstreamcli validate --no-net data/online.wellmade.DayLauncherZ.metainfo.xml`.
2. Run the tests, commit, tag `vX.Y.Z` and push `main` and the tag.
3. `tools/publish-flatpak-repo.sh` builds and signs into the `gh-pages` worktree
   (`.workspace/pages`); `--push` publishes it. The manifest builds from the working tree, so
   publish from a clean checkout of the tagged commit.
4. When GitHub Pages has built, `flatpak update --user --appstream daylauncherz` followed by
   `flatpak remote-info --user daylauncherz online.wellmade.DayLauncherZ` shows the new version;
   installed copies get it as a normal update (Discover or `flatpak update`).
5. GitHub release with a single-file bundle (the README sends people to the releases page for it):
   `flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo .workspace/pages/repo
   DayLauncherZ.flatpak online.wellmade.DayLauncherZ stable`, then `gh release create vX.Y.Z --latest
   --notes-file NOTES.md DayLauncherZ.flatpak`. Skipped for 0.2.0 and 0.2.1, so until 10.12.2026 the releases page
   still offered 0.1.0 while the Flatpak repository had 0.2.2.
