#!/bin/sh
# Install (or uninstall) Tailscale GUI.
#
#   ./install.sh                     install for your user into ~/.local (no root needed)
#   ./install.sh --system            install for all users into /usr/local (uses sudo)
#   ./install.sh --uninstall         remove a per-user install (add --system for system-wide)
#   ./install.sh --prefix /usr --destdir "$pkgdir" --skip-checks    for packagers
set -eu

APP_ID=io.github.khan_jubayer.TailscaleGui
LEGACY_ID=io.github.khanjubayer.TailscaleGui   # the old single-file prototype
SRC=$(cd "$(dirname "$0")" && pwd)

PREFIX="$HOME/.local"
DESTDIR=""
MODE=install
CHECKS=1
SYSTEM=0

usage() {
    sed -n '2,9s/^# \{0,1\}//p' "$0"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --system) SYSTEM=1; PREFIX=/usr/local ;;
        --prefix) PREFIX=$2; shift ;;
        --prefix=*) PREFIX=${1#*=} ;;
        --destdir) DESTDIR=$2; shift ;;
        --destdir=*) DESTDIR=${1#*=} ;;
        --uninstall) MODE=uninstall ;;
        --skip-checks) CHECKS=0 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

SUDO=""
if [ "$SYSTEM" = 1 ] && [ "$(id -u)" != 0 ] && [ -z "$DESTDIR" ]; then
    SUDO=sudo
fi
run() {
    if [ -n "$SUDO" ]; then
        sudo "$@"
    else
        "$@"
    fi
}

SHARE="$DESTDIR$PREFIX/share"
BIN="$DESTDIR$PREFIX/bin"
LIB="$SHARE/tailscale-gui"
ICONS="$SHARE/icons/hicolor/scalable/apps"

say() { printf '%s\n' "$*"; }
warn() { printf 'Warning: %s\n' "$*" >&2; }

distro_hint() {
    ID="" ID_LIKE=""
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
    fi
    case " ${ID:-} ${ID_LIKE:-} " in
        *" fedora "*|*" rhel "*|*" centos "*)
            echo "sudo dnf install python3-gobject gtk4 libadwaita" ;;
        *" debian "*|*" ubuntu "*)
            echo "sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" ;;
        *" arch "*)
            echo "sudo pacman -S --needed python-gobject gtk4 libadwaita" ;;
        *" suse "*|*" opensuse "*)
            echo "sudo zypper install python3-gobject-Gdk typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1" ;;
        *" alpine "*)
            echo "sudo apk add py3-gobject3 gtk4.0 libadwaita" ;;
        *" void "*)
            echo "sudo xbps-install python3-gobject gtk4 libadwaita" ;;
        *) echo "" ;;
    esac
}

check_deps() {
    if ! command -v python3 >/dev/null 2>&1; then
        say "Python 3 is required."; return 1
    fi
    if ! python3 - <<'PY' 2>/dev/null
import sys
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
sys.exit(0 if (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 5) else 1)
PY
    then
        say "Tailscale GUI needs Python GObject, GTK 4 and libadwaita 1.5 or newer."
        hint=$(distro_hint)
        if [ -n "$hint" ]; then
            say "Install them with:"
            say "    $hint"
        fi
        say "(Debian 12 and Ubuntu 22.04 ship libadwaita versions that are too old.)"
        return 1
    fi
    if ! command -v tailscale >/dev/null 2>&1; then
        warn "the tailscale command isn't installed yet. See https://tailscale.com/download/linux"
    fi
    if [ -n "${WAYLAND_DISPLAY:-}" ] && ! command -v wl-copy >/dev/null 2>&1; then
        warn "install wl-clipboard so 'copy IP' works from the tray menu on Wayland"
    fi
    return 0
}

post_install() {
    if [ -n "$DESTDIR" ]; then
        return 0
    fi
    if command -v update-desktop-database >/dev/null 2>&1; then
        run update-desktop-database -q "$SHARE/applications" 2>/dev/null || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        run gtk-update-icon-cache -q -t -f "$SHARE/icons/hicolor" 2>/dev/null || true
    fi
}

is_user_install() {
    [ "$SYSTEM" = 0 ] && [ -z "$DESTDIR" ] && [ "$PREFIX" = "$HOME/.local" ]
}

remove_legacy() {
    # The original prototype installed a single file and a differently named launcher
    # into ~/.local. Only touch those when this is a real per-user ~/.local install.
    if ! is_user_install; then
        return 0
    fi
    rm -f "$HOME/.local/share/applications/$LEGACY_ID.desktop" \
          "$HOME/.local/share/tailscale-gui/tailscale_gui.py"
}

do_install() {
    if [ "$CHECKS" = 1 ]; then
        check_deps || exit 1
    fi
    say "Installing Tailscale GUI into $DESTDIR$PREFIX"
    run rm -rf "$LIB/tailscale_gui"
    run install -d "$BIN" "$LIB/tailscale_gui" "$SHARE/applications" "$SHARE/metainfo" "$ICONS"
    run install -m 644 "$SRC"/src/tailscale_gui/*.py "$LIB/tailscale_gui/"
    run install -m 755 "$SRC/bin/tailscale-gui" "$BIN/tailscale-gui"
    run install -m 644 "$SRC"/data/icons/hicolor/scalable/apps/*.svg "$ICONS/"
    run install -m 644 "$SRC/data/$APP_ID.metainfo.xml" "$SHARE/metainfo/$APP_ID.metainfo.xml"
    tmp=$(mktemp)
    sed "s|@BINDIR@|$PREFIX/bin|g" "$SRC/data/$APP_ID.desktop.in" > "$tmp"
    run install -m 644 "$tmp" "$SHARE/applications/$APP_ID.desktop"
    rm -f "$tmp"
    remove_legacy
    post_install
    say "Done. Open \"Tailscale GUI\" from your app menu, or run: $PREFIX/bin/tailscale-gui"
    if [ -z "$DESTDIR" ] && command -v tailscale >/dev/null 2>&1; then
        say ""
        say "Tip: the app will ask once for your password so it can change Tailscale"
        say "settings as $(id -un). To do it now instead, run:"
        say "    sudo tailscale set --operator=$(id -un)"
    fi
}

do_uninstall() {
    say "Removing Tailscale GUI from $DESTDIR$PREFIX"
    run rm -rf "$LIB"
    run rm -f "$BIN/tailscale-gui" \
              "$SHARE/applications/$APP_ID.desktop" \
              "$SHARE/metainfo/$APP_ID.metainfo.xml" \
              "$ICONS/$APP_ID.svg" "$ICONS/$APP_ID-online.svg" \
              "$ICONS/$APP_ID-offline.svg" "$ICONS/$APP_ID-exit.svg"
    if is_user_install; then
        rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$APP_ID.desktop"
        remove_legacy
    fi
    post_install
    say "Done. Your settings in ~/.config/tailscale-gui were left in place."
}

if [ "$MODE" = install ]; then
    do_install
else
    do_uninstall
fi
