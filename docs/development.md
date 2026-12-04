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

Two traps, both met while writing it:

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
