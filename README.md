# Tailscale GUI for Linux

A system tray icon and desktop window for [Tailscale](https://tailscale.com) on Linux:
connect, switch accounts, pick exit nodes, copy device IPs and send files with a click,
the way the Windows client works.

<p align="center">
  <img src="docs/window.png" width="380" alt="Main window, light theme">
  <img src="docs/window-dark.png" width="380" alt="Device list and preferences, dark theme">
</p>

> Unofficial project, not affiliated with Tailscale Inc. "Tailscale" is a trademark of
> Tailscale Inc. This app is a front-end for the official `tailscale` command, which you
> install from Tailscale.

## Features

**Tray menu**, laid out like the Tailscale menu on Windows:

```
Connected
Disconnect
──────────────
you@example.com            ▸  accounts (switch) · Add another account… · Admin console… · Log out…
This device: laptop (100.101.12.7)      ← click to copy the IP
Network devices            ▸  My devices ▸ / Other devices ▸   ← click to copy an IP
──────────────
Exit nodes                 ▸  None · your exit nodes · Mullvad by country · Use recommended
                              Allow local network access · Run as exit node
──────────────
Preferences                ▸  Use Tailscale DNS · Use Tailscale subnets · Allow incoming connections
                              Run Tailscale SSH server · Receive files into Downloads · Launch at login
Send files…
──────────────
Open Tailscale GUI · About · Quit
```

**Window** with everything else:

- Connection switch, account and tailnet, key expiry, health warnings
- Every device with online status, OS, owner and "last seen"; search; copy IPv4, IPv6 or
  MagicDNS name; send files to it
- Exit node picker (searchable, works with Mullvad), allow LAN access, run as exit node
- Switch between accounts or add another one
- Tailscale DNS, subnet routes, incoming connections (shields up) and Tailscale SSH

**Background behaviour like on Windows**

- Closing the window keeps the app in the tray; **Quit** in the menu stops it
- Optional **launch at login**, starting hidden in the tray
- **Taildrop**: files sent to this computer are saved into `~/Downloads` automatically,
  with a notification
- Notifications when Tailscale disconnects, needs approval, or the key is about to expire
- One password prompt (polkit) the first time, so you never need `sudo` afterwards

## Requirements

| | |
|---|---|
| Tailscale | installed and `tailscaled` running ([install guide](https://tailscale.com/download/linux)) |
| Python | 3.10 or newer with PyGObject |
| GTK / libadwaita | GTK 4.10+ and libadwaita 1.5+ |
| Optional | `wl-clipboard` (copying from the tray on Wayland), `pkexec` (polkit) |

Works on Fedora 40+, Ubuntu 24.04+ (and Linux Mint 22, Pop!_OS 24.04, Zorin 18),
Debian 13, Arch / Manjaro / EndeavourOS, openSUSE Tumbleweed and other current distros.
Ubuntu 22.04 and Debian 12 ship a libadwaita that is too old.

Install the dependencies:

```bash
# Fedora
sudo dnf install python3-gobject gtk4 libadwaita wl-clipboard
```

```bash
# Ubuntu, Debian, Mint, Pop!_OS
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 wl-clipboard
```

```bash
# Arch, Manjaro, EndeavourOS
sudo pacman -S --needed python-gobject gtk4 libadwaita wl-clipboard
```

```bash
# openSUSE
sudo zypper install python3-gobject-Gdk typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 wl-clipboard
```

### System tray support

| Desktop | Tray icon |
|---|---|
| KDE Plasma, COSMIC, Cinnamon, XFCE, MATE, Budgie, LXQt | works out of the box |
| GNOME (Fedora, Debian, Arch…) | install the [AppIndicator and KStatusNotifierItem Support](https://extensions.gnome.org/extension/615/appindicator-support/) extension |
| Ubuntu's GNOME | works out of the box (the extension is preinstalled) |
| sway, Hyprland, niri… | needs a bar with a tray, e.g. waybar's `tray` module |

Without a tray the app still works as a normal window; closing it quits the app.

## Install

Install the [dependencies](#requirements) first, then pick one of these:

**Option 1: download a release** (no git needed). Check the
[Releases page](https://github.com/khan-jubayer/tailscale-gui-linux/releases/latest) for the
newest version number.

```bash
VERSION=1.0.0
curl -LO https://github.com/khan-jubayer/tailscale-gui-linux/releases/download/v$VERSION/tailscale-gui-linux-$VERSION.tar.gz
tar xzf tailscale-gui-linux-$VERSION.tar.gz
cd tailscale-gui-linux-$VERSION
./install.sh
```

Each release also has a `.sha256` file to check the download with `sha256sum -c`.

**Option 2: clone with git** (easiest to update later):

```bash
git clone https://github.com/khan-jubayer/tailscale-gui-linux.git
cd tailscale-gui-linux
./install.sh
```

Either way this installs for your user into `~/.local` (no root needed). Open
**Tailscale GUI** from your app menu. Use `./install.sh --system` to install for all users into
`/usr/local` instead.

### Updating

- **Release download:** download the new version as above and run its `./install.sh`. It
  replaces the old files and keeps your settings.
- **Git clone:** in the cloned folder, run `git pull && ./install.sh`.

### First run: one password prompt

`tailscaled` only lets root, or a user named as the Tailscale **operator**, change settings.
The first time you change something, the app shows **Allow** at the top of the window. Click it
and enter your password once; this runs `tailscale set --operator=$USER` through polkit.
From then on the app (and the `tailscale` command) work without `sudo`.

To do it from a terminal instead:

```bash
sudo tailscale set --operator=$USER
```

## Usage

- **Left-click** the tray icon to show or hide the window, **right-click** for the menu
  (on some panels either click opens the menu).
- Closing the window keeps Tailscale GUI running in the tray. Use **Quit** to stop it.
- Turn on **Launch at login** in Preferences to start it in the tray when you log in.

Command line:

```bash
tailscale-gui                 # open the window (or bring the running one to the front)
tailscale-gui --background    # start hidden in the tray
tailscale-gui FILE...         # send files with Taildrop (asks which device)
tailscale-gui --version
```

## Uninstall

```bash
./install.sh --uninstall           # or: ./install.sh --uninstall --system
```

Your settings in `~/.config/tailscale-gui` are left in place.

## How it works

- **Reading state** uses tailscaled's local API, the unix socket the `tailscale` command
  itself talks to (`/run/tailscale/tailscaled.sock`). The app subscribes to tailscaled's
  event stream, so the tray and window update the moment something changes, without
  polling. A slow safety-net refresh runs every 15 s with the window open and every 60 s
  in the tray. If the event stream isn't available it falls back to refreshing every 3–6 s.
- **Changing things** (connect, exit node, preferences, accounts, sending files) goes
  through the official `tailscale` command, which validates the change.
- **Receiving files**: when tailscaled reports files waiting, the app runs
  `tailscale file get --conflict=rename ~/Downloads` once to move them.
- The app runs as your user and never needs root; `tailscaled` decides what you may change.
- The tray icon speaks the StatusNotifierItem and `com.canonical.dbusmenu` D-Bus
  protocols directly with Gio (GTK 4 has no tray API), so there are no extra dependencies.
- Idle in the tray it uses about 45 MB of memory (most of it the GTK libraries) and
  practically no CPU.

## Troubleshooting

**"Tailscale needs your permission"** – click **Allow** (see [First run](#first-run-one-password-prompt)).
If you have no polkit agent, run `sudo tailscale set --operator=$USER`.

**No tray icon** – your desktop needs StatusNotifierItem support, see
[System tray support](#system-tray-support).

**Copying an IP from the tray does nothing on Wayland** – install `wl-clipboard`.
Wayland only lets the focused window set the clipboard; `wl-copy` works around that.

**Using this computer as an exit node** – Linux needs IP forwarding turned on, and the
node must be approved in the admin console. See
[Tailscale's exit node guide](https://tailscale.com/kb/1103/exit-nodes).

**Tailscale service isn't running** – click **Start Tailscale** (runs
`systemctl enable --now tailscaled` through polkit), or start it with your init system.

## Development

```bash
make run        # run from the checkout
make demo       # run against a made-up tailnet; nothing is changed
make check      # syntax check, unit tests, desktop/AppStream validation
```

| Path | What it is |
|---|---|
| `src/tailscale_gui/localapi.py` | tailscaled local API client and event-stream watcher (standard library only, unit-tested against a fake socket) |
| `src/tailscale_gui/tsclient.py` | turns tailscaled's JSON into Python objects (pure Python, unit-tested) |
| `src/tailscale_gui/menus.py` | builds the tray menu from a status snapshot (pure Python, unit-tested) |
| `src/tailscale_gui/tray.py` | StatusNotifierItem + dbusmenu over D-Bus |
| `src/tailscale_gui/window.py` | the libadwaita window |
| `src/tailscale_gui/app.py` | polling, actions, notifications, Taildrop, autostart |
| `bin/tailscale-gui` | launcher (works from a checkout or an install prefix) |
| `tools/screenshot.py` | renders the window with demo data for this README |

### Packaging

```bash
make install PREFIX=/usr DESTDIR="$pkgdir"
```

Runtime dependencies: `python3`, PyGObject, GTK 4, libadwaita ≥ 1.5, `tailscale`;
optional `wl-clipboard` and polkit (`pkexec`).

## License

[MIT](LICENSE)
