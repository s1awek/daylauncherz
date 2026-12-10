# DayLauncherZ

A fast server browser for **DayZ on Linux**. Find a server and join it in one click, mods included,
without the official DayZ Launcher.

![Server list](data/screenshots/main.png)

## Why

On Linux the official DayZ Launcher runs through Proton, and its server list can take minutes to
fill. DayLauncherZ lists every public server in a few seconds, measures your ping to each one, tells
you which mods a server needs and how much you still have to download, and starts the game through
Steam with the right mods.

## Features

- Every public server in seconds, with search by name, map or address
- Readable map names (Livonia instead of `enoch`, Chernarus instead of `chernarusplus`)
- Filters: official or community servers, free slots, first person only, maximum ping
- Ping measured from your machine, with a progress line while it runs; click any column header to
  sort, and a ping sort keeps itself in order as the answers come in
- Refresh one server (Shift+F5) to see its current players, map and mods and ping it again
- Mods: how many a server needs, how many you are missing, and the total download size; each
  missing mod links to its Steam Workshop page, so you can see what it does
- Missing mods: a progress window while Steam downloads them, and the game starts by itself when
  everything is in
- Favourites, recently played servers and a blocklist; imports favourites from the official
  DayZ Launcher on first start
- If the official DayZ Launcher is open (Steam then refuses to start the game), DayLauncherZ offers
  to close it (Flatpak: waits until you close it, then joins)
- Your Steam launch options for DayZ keep working (MangoHud, FSR, wrappers)

![Waiting for mods](data/screenshots/mods.png)

## Install

### Flatpak (recommended)

Open [this install link](https://s1awek.github.io/daylauncherz/online.wellmade.DayLauncherZ.flatpakref)
with Discover or GNOME Software, or run:

```sh
flatpak install --user https://s1awek.github.io/daylauncherz/online.wellmade.DayLauncherZ.flatpakref
```

Updates then arrive through your software centre. The GNOME runtime comes from Flathub.

### Flatpak bundle

Download `DayLauncherZ.flatpak` from the [releases page](https://github.com/s1awek/daylauncherz/releases)
and open it with Discover or GNOME Software, or run:

```sh
flatpak install --user DayLauncherZ.flatpak
```

### Build the Flatpak yourself

```sh
flatpak install --user flathub org.gnome.Sdk//51 org.gnome.Platform//51
flatpak-builder --user --install --force-clean build-dir online.wellmade.DayLauncherZ.yml
flatpak run online.wellmade.DayLauncherZ
```

### Run from source

Needs Python 3.10+, GTK 4 and libadwaita 1.5+ with their GObject bindings
(Debian/Ubuntu: `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`).

```sh
git clone https://github.com/s1awek/daylauncherz.git
cd daylauncherz
python3 -m daylauncherz
```

### DayLauncherZ Classic

A second, plain Tk window with the same list, filters, mods and join flow, for desktops without
GTK 4 or for people who prefer a compact table. It shares favourites, history and the blocklist
with the main app. Needs only Python 3.10+ with Tk (Debian/Ubuntu: `sudo apt install python3-tk`):

```sh
python3 -m daylauncherz.classic
```

![DayLauncherZ Classic](data/screenshots/classic.png)

## How it works

- **Server list**: the public server list of the [DZSA Launcher](https://dayzsalauncher.com) API,
  cached for 10 minutes.
- **Ping**: one Steam A2S_INFO query per server from a single socket, about 50 a second, only for
  servers you can see (or the 500 most populated ones when you filter or sort by ping). A server
  that stays silent gets a second, longer try before it shows "no reply". The reply is timed by the
  kernel's receive timestamp, so a busy window does not add to the ping.
- **Refreshing one server**: the server's current details come from the DZSA Launcher API's query
  for that one server, and its ping is measured again.
- **Mod sizes**: the public Steam Web API (`GetPublishedFileDetails`, no key needed).
- **Joining**: DayLauncherZ links each Workshop mod into the DayZ folder under the mod's name
  (`@CF`, `@Winter-Chernarus-V2`; the Workshop number when a name is taken or unusable) and starts
  DayZ with `-connect=<ip> -port=<port> -mod=@CF;...`, much like
  [dayz-ctl](https://github.com/WoozyMasta/dayz-ctl) does. Run from source, it calls
  `steam -applaunch 221100 ...`. The Flatpak cannot run programs outside its sandbox, so it opens a
  `steam://run/221100//...` link instead, and Steam asks you to confirm the launch options (see
  below).
- **Is DayZ running?** Run from source, DayLauncherZ looks at the process list and can close the
  official launcher for you. The Flatpak reads Steam's own log (`logs/console_log.txt`) instead,
  asks you to close the official launcher, and joins as soon as it is gone.
- **Steam folders**: found automatically in `~/.local/share/Steam`, `~/.steam` (including the
  Debian/Ubuntu `debian-installation`), Flatpak Steam and Snap Steam, and in every extra library
  listed in `libraryfolders.vdf`. You can point it at another Steam folder in Preferences.

### Flatpak permissions

| Permission | Why |
|---|---|
| Network | server list, ping, mod sizes |
| `~/.steam`, `~/.local/share/Steam`, Flatpak Steam data | read installed mods, create the `@<mod name>` links in the DayZ folder, read Steam's log to see whether DayZ is running |

A Steam library on another drive (for example `/mnt/games`) needs one more permission:
`flatpak override --user --filesystem=/mnt/games online.wellmade.DayLauncherZ`.

### Steam asks: "Launch Game with custom arguments"

When the Flatpak joins a server, Steam shows a window titled "Launch Game with custom arguments",
lists some options and suggests Cancel if you did not ask for them. Steam shows it every time a
game is started from a `steam://run` link that carries options. The options are the ones
DayLauncherZ passes to DayZ:

| Option | Meaning |
|---|---|
| `-connect=<ip>`, `-port=<port>` | the server you chose |
| `-name=<name>` | your player name |
| `-mod=@CF;@...` | the mods the server needs, by name |
| `-password=...` | the server password, only if you typed one |
| `-nolauncher`, `-nosplash`, `-skipintro` | start straight into the game, without the official DayZ Launcher and the intro |

Press Continue to play. DayLauncherZ explains this once before the first join. Run from source,
DayLauncherZ calls `steam -applaunch` directly and Steam does not ask.

## Your data

Settings, favourites, history and the blocklist stay on your computer
(`~/.config/daylauncherz`, `~/.local/share/daylauncherz`, `~/.cache/daylauncherz`, or under
`~/.var/app/online.wellmade.DayLauncherZ` for the Flatpak). Nothing is sent anywhere except the
requests listed above.

## Credits

- [dayz-ctl](https://github.com/WoozyMasta/dayz-ctl) by WoozyMasta showed the way: server list
  source and the mod link approach.
- [DZSA Launcher](https://dayzsalauncher.com) for the public server list.

## Legal

DayLauncherZ is an independent project and is not affiliated with or endorsed by Bohemia
Interactive. DayZ is a trademark of Bohemia Interactive a.s.

Released under the [MIT licence](LICENSE). The code was written with the help of AI.

---

Made by [Wellmade.online](https://wellmade.online).
