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

Two traps, both met while writing it:

- The app is a single-instance GApplication. A second copy started while you have the app open only
  raises your open window and exits. The script sets `NON_UNIQUE`.
- `flatpak run --env=XDG_CONFIG_HOME=...` does not take effect: Flatpak sets the XDG directories
  itself. The script therefore points the settings, profile and cache files at the output folder in
  code; without that a test run overwrites your real settings.
