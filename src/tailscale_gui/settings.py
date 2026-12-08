"""App settings (~/.config/tailscale-gui/settings.json) and the autostart entry."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys

from gi.repository import GLib

from . import APP_ID, APP_NAME

DEFAULTS = {
    "receive_files": True,   # save incoming Taildrop files into Downloads
    "notifications": True,
    "tray_hint_shown": False,  # told the user the app keeps running in the tray
}


def config_dir():
    return os.path.join(GLib.get_user_config_dir(), "tailscale-gui")


def autostart_path():
    return os.path.join(GLib.get_user_config_dir(), "autostart", f"{APP_ID}.desktop")


def downloads_dir():
    path = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    return path or os.path.join(GLib.get_home_dir(), "Downloads")


def exec_quote(arg):
    """Quote one argument for a .desktop Exec= line."""
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", arg):
        return arg
    return '"' + re.sub(r'([\\"`$])', r"\\\1", arg) + '"'


def launcher_command():
    """How to start this app again (used for the autostart entry)."""
    launcher = os.environ.get("TAILSCALE_GUI_LAUNCHER")
    if launcher and os.path.isfile(launcher):
        return exec_quote(launcher)
    found = shutil.which("tailscale-gui")
    if found:
        return exec_quote(found)
    src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return " ".join(exec_quote(a) for a in
                    ("env", f"PYTHONPATH={src}", sys.executable, "-m", "tailscale_gui"))


class Settings:
    def __init__(self):
        self.path = os.path.join(config_dir(), "settings.json")
        self.values = dict(DEFAULTS)
        try:
            with open(self.path, encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                self.values.update({k: v for k, v in stored.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass

    def __getitem__(self, key):
        if key == "autostart":
            return os.path.exists(autostart_path())
        return self.values[key]

    def __setitem__(self, key, value):
        if key == "autostart":
            set_autostart(bool(value))
            return
        self.values[key] = value
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.values, f, indent=2)
            os.replace(tmp, self.path)
        except OSError as e:   # keep working with the in-memory value
            sys.stderr.write(f"tailscale-gui: couldn't save {self.path}: {e}\n")


def set_autostart(enabled):
    path = autostart_path()
    if not enabled:
        if os.path.exists(path):
            os.remove(path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_NAME}\n"
            "Comment=Tailscale in the system tray\n"
            f"Exec={launcher_command()} --background\n"
            f"Icon={APP_ID}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
            "X-GNOME-Autostart-Delay=3\n"
        )
