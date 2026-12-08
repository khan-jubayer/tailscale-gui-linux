#!/usr/bin/env python3
"""Render the main window with demo data to a PNG (for the README).

    python3 tools/screenshot.py docs/window.png [--dark] [--scroll PX] [--live]

Run it on a spare display so no window flashes up, e.g.:
    gtk4-broadwayd :7 &  GDK_BACKEND=broadway BROADWAY_DISPLAY=:7 python3 tools/screenshot.py ...
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
if "--live" not in sys.argv:          # --live: use your real tailnet (don't publish that!)
    os.environ["TAILSCALE_GUI_DEMO"] = "1"

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gio, GLib, Graphene, Gtk  # noqa: E402

from tailscale_gui.app import TailscaleApp  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("output")
parser.add_argument("--dark", action="store_true")
parser.add_argument("--width", type=int, default=480)
parser.add_argument("--height", type=int, default=1180)
parser.add_argument("--live", action="store_true", help="real data instead of demo data")
parser.add_argument("--scroll", type=float, default=0, help="scroll the page down by N px")
args = parser.parse_args()


class ShotApp(TailscaleApp):
    def __init__(self):
        super().__init__()
        self.set_flags(self.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)

    def do_command_line(self, cmdline):
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.FORCE_DARK if args.dark else Adw.ColorScheme.FORCE_LIGHT)
        self.show_window()
        self.window.set_default_size(args.width, args.height)
        GLib.timeout_add(3000, self._shoot)
        return 0

    def _shoot(self):
        win = self.window
        if args.scroll:
            page = _find(win, Adw.PreferencesPage)
            scroller = _find(page, Gtk.ScrolledWindow) if page else None
            if scroller:
                scroller.get_vadjustment().set_value(args.scroll)
                GLib.timeout_add(500, self._render)
                return GLib.SOURCE_REMOVE
        return self._render()

    def _render(self):
        win = self.window
        width, height = win.get_width(), win.get_height()
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(win).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        rect = Graphene.Rect().init(0, 0, width, height)
        win.get_renderer().render_texture(node, rect).save_to_png(args.output)
        print(f"wrote {args.output} ({width}x{height})")
        self.quit()
        return GLib.SOURCE_REMOVE


def _find(widget, cls):
    if isinstance(widget, cls):
        return widget
    child = widget.get_first_child()
    while child:
        found = _find(child, cls)
        if found:
            return found
        child = child.get_next_sibling()
    return None


sys.exit(ShotApp().run([sys.argv[0]]))
