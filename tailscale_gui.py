#!/usr/bin/env python3
"""Tailscale GUI - a small GTK4/libadwaita front-end for the tailscale CLI.

Gives Linux roughly what the Windows tray app offers: connect/disconnect,
log in/out, copy device IPs, pick an exit node and toggle the common settings.
"""
import getpass
import json
import re
import shutil
import sys
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "io.github.khanjubayer.TailscaleGui"
VERSION = "1.0"
REFRESH_SECONDS = 3
ADMIN_URL = "https://login.tailscale.com/admin/machines"
DENIED = re.compile(r"access denied|permission denied|requires root|use 'sudo|--operator", re.I)
LOGIN_URL = re.compile(r"https://login\.tailscale\.com/\S+")

ADVERTISE_EXIT = "_advertise_exit"
# (prefs key, `tailscale set` flag, title, subtitle)
SETTINGS = [
    ("CorpDNS", "--accept-dns", "Use Tailscale DNS",
     "MagicDNS names and DNS settings from the admin console"),
    ("RouteAll", "--accept-routes", "Use Tailscale subnets",
     "Reach subnets shared by other devices"),
    ("ShieldsUp", "--shields-up", "Block incoming connections",
     "Other devices can't connect to this laptop"),
    ("RunSSH", "--ssh", "Tailscale SSH server",
     "Allow SSH into this laptop over Tailscale"),
    (ADVERTISE_EXIT, "--advertise-exit-node", "Run as exit node",
     "Let other devices send internet traffic through this laptop"),
]


def run_cmd(argv, callback):
    """Run argv without blocking the UI; callback(ok, stdout, stderr)."""
    try:
        proc = Gio.Subprocess.new(
            argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
    except GLib.Error as e:
        callback(False, "", e.message)
        return

    def done(p, res):
        try:
            _, out, err = p.communicate_utf8_finish(res)
        except GLib.Error as e:
            callback(False, "", e.message)
            return
        callback(p.get_successful(), out or "", err or "")

    proc.communicate_utf8_async(None, None, done)


def run(args, callback):
    run_cmd(["tailscale", *args], callback)


def first_line(text):
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def device_name(peer):
    return (peer.get("DNSName") or "").split(".")[0] or peer.get("HostName") or "?"


def ipv4(peer):
    ips = peer.get("TailscaleIPs") or []
    return next((ip for ip in ips if "." in ip), ips[0] if ips else "")


def ago(timestamp):
    try:
        then = datetime.fromisoformat(timestamp)
    except (TypeError, ValueError):
        return ""
    if then.year < 2000:
        return ""
    minutes = int((datetime.now(timezone.utc) - then).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"


class TailscaleWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Tailscale",
                         default_width=480, default_height=760)
        self._updating = False   # True while the UI is being filled from status
        self._busy = False       # a status refresh is in flight
        self._devices_key = None
        self._exit_ids = []
        self._exit_labels = []
        self._msg_action = None
        self._login_proc = None
        self._build_ui()
        self.refresh()
        GLib.timeout_add_seconds(REFRESH_SECONDS, self._tick)

    # ---------- UI construction ----------

    def _build_ui(self):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self.conn_switch = Gtk.Switch(valign=Gtk.Align.CENTER,
                                      tooltip_text="Connect / disconnect")
        self.conn_switch.connect("notify::active", self._on_connect_toggled)
        header.pack_start(self.conn_switch)

        menu = Gio.Menu()
        menu.append("Admin console", "win.admin")
        menu.append("Fix permissions", "win.fix-perms")
        menu.append("Log out", "win.logout")
        menu.append("About", "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu))
        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh")
        refresh_btn.connect("clicked", lambda *_: self.refresh())
        header.pack_end(refresh_btn)
        view.add_top_bar(header)

        self.banner = Adw.Banner(
            title="Tailscale needs your permission before this app can change settings",
            button_label="Fix")
        self.banner.connect("button-clicked", lambda *_: self.fix_permissions())
        view.add_top_bar(self.banner)

        for name, handler in [("admin", lambda *_: self.open_url(ADMIN_URL)),
                              ("fix-perms", lambda *_: self.fix_permissions()),
                              ("logout", lambda *_: self.confirm_logout()),
                              ("about", lambda *_: self.show_about())]:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_message_page(), "message")
        self.stack.add_named(self._build_main_page(), "main")
        self.toasts = Adw.ToastOverlay(child=self.stack)
        view.set_content(self.toasts)
        self.set_content(view)

    def _build_message_page(self):
        self.msg_page = Adw.StatusPage(icon_name="network-vpn-symbolic")
        self.msg_button = Gtk.Button(halign=Gtk.Align.CENTER,
                                     css_classes=["pill", "suggested-action"])
        self.msg_button.connect("clicked", lambda *_: self._msg_action and self._msg_action())
        self.msg_page.set_child(self.msg_button)
        return self.msg_page

    def _build_main_page(self):
        page = Adw.PreferencesPage()

        group = Adw.PreferencesGroup()
        self.state_row = Adw.ActionRow()
        self.state_icon = Gtk.Image(icon_size=Gtk.IconSize.LARGE)
        self.state_row.add_prefix(self.state_icon)
        group.add(self.state_row)
        page.add(group)

        group = Adw.PreferencesGroup(title="This device")
        self.me_row = Adw.ActionRow()
        self.me_copy = self._copy_button()
        self.me_row.add_suffix(self.me_copy)
        group.add(self.me_row)
        page.add(group)

        self.pref_rows = {}
        group = Adw.PreferencesGroup(
            title="Exit node",
            description="Send all your internet traffic through another device")
        self.exit_model = Gtk.StringList()
        self.exit_row = Adw.ComboRow(title="Use exit node", model=self.exit_model)
        self.exit_row.connect("notify::selected", self._on_exit_selected)
        group.add(self.exit_row)
        self._switch_row(group, "ExitNodeAllowLANAccess", "--exit-node-allow-lan-access",
                         "Allow local network access",
                         "Keep reaching printers and devices on your home network")
        page.add(group)

        self.dev_group = Adw.PreferencesGroup(title="Network devices")
        self.search = Gtk.SearchEntry(placeholder_text="Search", valign=Gtk.Align.CENTER)
        self.search.connect("search-changed", lambda *_: self.dev_list.invalidate_filter())
        self.dev_group.set_header_suffix(self.search)
        self.dev_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                    css_classes=["boxed-list"])
        self.dev_list.set_filter_func(self._filter_device)
        self.dev_list.set_placeholder(Gtk.Label(label="No devices", margin_top=12,
                                                margin_bottom=12, css_classes=["dim-label"]))
        self.dev_group.add(self.dev_list)
        page.add(self.dev_group)

        group = Adw.PreferencesGroup(title="Settings")
        for key, flag, title, subtitle in SETTINGS:
            self._switch_row(group, key, flag, title, subtitle)
        page.add(group)
        return page

    def _switch_row(self, group, key, flag, title, subtitle):
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.connect("notify::active", self._on_pref_toggled, flag)
        group.add(row)
        self.pref_rows[key] = row

    def _copy_button(self, value=""):
        button = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text="Copy IP address", css_classes=["flat"])
        button.value = value
        button.connect("clicked", lambda b: self.copy(b.value))
        return button

    def _device_row(self, peer):
        online = peer.get("Online")
        ip = ipv4(peer)
        bits = [ip, peer.get("OS") or ""]
        if not online:
            bits.append(f"last seen {ago(peer.get('LastSeen'))}" if ago(peer.get("LastSeen"))
                        else "offline")
        row = Adw.ActionRow(title=GLib.markup_escape_text(device_name(peer)),
                            subtitle=GLib.markup_escape_text(" · ".join(b for b in bits if b)))
        row.add_prefix(Gtk.Label(label="●", css_classes=["success" if online else "dim-label"]))
        if peer.get("ExitNode"):
            row.add_suffix(Gtk.Label(label="Exit node", valign=Gtk.Align.CENTER,
                                     css_classes=["caption", "accent"]))
        row.add_suffix(self._copy_button(ip))
        row.search_text = " ".join([device_name(peer), ip, peer.get("OS") or ""]).lower()
        return row

    def _filter_device(self, row):
        query = self.search.get_text().strip().lower()
        return not query or query in getattr(row, "search_text", "")

    # ---------- refreshing ----------

    def _tick(self):
        if self.is_visible():
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh(self):
        if self._busy:
            return
        if not shutil.which("tailscale"):
            self._show_message("Tailscale isn't installed",
                               "Install it with: sudo dnf install tailscale", None, None)
            return
        self._busy = True

        def got_status(ok, out, err):
            try:
                status = json.loads(out)
            except ValueError:
                self._busy = False
                self._show_message("Tailscale service isn't running",
                                   first_line(err) or "The tailscaled service is stopped.",
                                   "Start service", self.start_service)
                return

            def got_prefs(ok2, out2, _err2):
                try:
                    prefs = json.loads(out2) if ok2 else {}
                except ValueError:
                    prefs = {}
                self._busy = False
                self._apply(status, prefs)

            run(["debug", "prefs"], got_prefs)

        run(["status", "--json"], got_status)

    def _apply(self, st, prefs):
        state = st.get("BackendState", "")
        if state == "NeedsLogin" or prefs.get("LoggedOut"):
            self._show_message("Not signed in",
                               "Log in to connect this laptop to your tailnet.",
                               "Log in", self.login)
            return
        if state == "NeedsMachineAuth":
            self._show_message("Waiting for approval",
                               "An admin of your tailnet must approve this device.",
                               "Open admin console", lambda: self.open_url(ADMIN_URL))
            return

        self.stack.set_visible_child_name("main")
        self.conn_switch.set_sensitive(True)
        me = st.get("Self") or {}
        peers = list((st.get("Peer") or {}).values())
        running = state == "Running"

        self._updating = True
        try:
            self.conn_switch.set_active(running)

            user = (st.get("User") or {}).get(str(me.get("UserID")), {})
            tailnet = (st.get("CurrentTailnet") or {}).get("Name", "")
            self.state_row.set_title("Connected" if running else
                                     "Disconnected" if state == "Stopped" else state)
            self.state_row.set_subtitle(GLib.markup_escape_text(
                " · ".join(x for x in [user.get("LoginName", ""), tailnet] if x)))
            self.state_icon.set_from_icon_name(
                "network-vpn-symbolic" if running else "network-vpn-disabled-symbolic")
            health = st.get("Health") or []
            self.state_row.set_tooltip_text("\n".join(health) or None)

            self.me_row.set_title(GLib.markup_escape_text(device_name(me)))
            self.me_row.set_subtitle(" · ".join(me.get("TailscaleIPs") or []))
            self.me_copy.value = ipv4(me)

            options = sorted((p for p in peers if p.get("ExitNodeOption")),
                             key=lambda p: device_name(p).lower())
            labels = ["None"] + [device_name(p) + ("" if p.get("Online") else " (offline)")
                                 for p in options]
            ids = [""] + [ipv4(p) for p in options]
            if labels != self._exit_labels or ids != self._exit_ids:
                self.exit_model.splice(0, self.exit_model.get_n_items(), labels)
                self._exit_labels, self._exit_ids = labels, ids
            current = next((ipv4(p) for p in peers if p.get("ExitNode")), "")
            self.exit_row.set_selected(ids.index(current) if current in ids else 0)

            routes = prefs.get("AdvertiseRoutes") or []
            values = dict(prefs, **{ADVERTISE_EXIT: "0.0.0.0/0" in routes or "::/0" in routes})
            for key, row in self.pref_rows.items():
                row.set_active(bool(values.get(key)))

            peers.sort(key=lambda p: (not p.get("Online"), device_name(p).lower()))
            key = tuple((p.get("ID"), device_name(p), ipv4(p), p.get("Online"),
                         p.get("OS"), p.get("ExitNode")) for p in peers)
            if key != self._devices_key:
                self._devices_key = key
                self.dev_list.remove_all()
                for peer in peers:
                    self.dev_list.append(self._device_row(peer))
            online = sum(1 for p in peers if p.get("Online"))
            self.dev_group.set_description(f"{online} of {len(peers)} online")
        finally:
            self._updating = False

    def _show_message(self, title, description, button_label, action):
        self.msg_page.set_title(title)
        self.msg_page.set_description(GLib.markup_escape_text(description))
        self.msg_button.set_visible(button_label is not None)
        self.msg_button.set_label(button_label or "")
        self._msg_action = action
        self.conn_switch.set_sensitive(False)
        self.stack.set_visible_child_name("message")

    # ---------- actions ----------

    def change(self, args, success_message=None):
        def done(ok, out, err):
            if ok:
                if success_message:
                    self.toast(success_message)
            else:
                self._handle_error(err or out)
            self.refresh()

        run(args, done)

    def _handle_error(self, text):
        if DENIED.search(text):
            self.banner.set_revealed(True)
            self.toast("Permission needed - click Fix at the top")
        else:
            self.toast(first_line(text) or "Command failed")

    def _on_connect_toggled(self, switch, _pspec):
        if self._updating:
            return
        if switch.get_active():
            self.change(["up"], "Connected")
        else:
            self.change(["down"], "Disconnected")

    def _on_pref_toggled(self, row, _pspec, flag):
        if self._updating:
            return
        self.change(["set", f"{flag}={'true' if row.get_active() else 'false'}"])

    def _on_exit_selected(self, row, _pspec):
        index = row.get_selected()
        if self._updating or index >= len(self._exit_ids):
            return
        ip = self._exit_ids[index]
        self.change(["set", f"--exit-node={ip}"],
                    f"Using exit node {self._exit_labels[index]}" if ip else "Exit node off")

    def login(self, as_root=False):
        # `tailscale up` keeps the current profile; `tailscale login` would start a new
        # one and drop the operator setting. If we aren't operator yet, retry through
        # pkexec once so the login also grants it.
        if self._login_proc and not as_root:
            return
        argv = ["tailscale", "up", f"--operator={getpass.getuser()}"]
        if as_root:
            argv = ["pkexec", shutil.which("tailscale") or "/usr/bin/tailscale", *argv[1:]]
        try:
            proc = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_PIPE
                                      | Gio.SubprocessFlags.STDERR_MERGE)
        except GLib.Error as e:
            self.toast(e.message)
            return
        self._login_proc = proc
        self.toast("Opening the login page in your browser…")
        stream = Gio.DataInputStream.new(proc.get_stdout_pipe())
        opened = False
        denied = False

        def on_line(source, res):
            nonlocal opened, denied
            try:
                line, _ = source.read_line_finish_utf8(res)
            except GLib.Error:
                line = None
            if line is None:
                proc.wait_async(None, finished)
                return
            if DENIED.search(line):
                denied = True
            match = LOGIN_URL.search(line)
            if match and not opened:
                opened = True
                self.open_url(match.group(0))
            source.read_line_async(GLib.PRIORITY_DEFAULT, None, on_line)

        def finished(p, res):
            p.wait_finish(res)
            self._login_proc = None
            if denied and not as_root:
                self.login(as_root=True)
            elif not p.get_successful():
                self.toast("Login didn't finish - try again")
            self.refresh()

        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, on_line)

    def confirm_logout(self):
        dialog = Adw.AlertDialog(heading="Log out of Tailscale?",
                                 body="This laptop will leave your tailnet until you log in again.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("logout", "Log out")
        dialog.set_response_appearance("logout", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, r: r == "logout" and self.change(["logout"], "Logged out"))
        dialog.present(self)

    def fix_permissions(self):
        """Make the current user a Tailscale operator so no sudo is needed (asks once)."""
        exe = shutil.which("tailscale") or "/usr/bin/tailscale"

        def done(ok, out, err):
            if ok:
                self.banner.set_revealed(False)
                self.toast("Done - you can now control Tailscale without a password")
            else:
                self.toast(first_line(err or out) or "Permission change was cancelled")
            self.refresh()

        run_cmd(["pkexec", exe, "set", f"--operator={getpass.getuser()}"], done)

    def start_service(self):
        def done(ok, out, err):
            if not ok:
                self.toast(first_line(err or out) or "Couldn't start the service")
            self.refresh()

        run_cmd(["pkexec", "systemctl", "enable", "--now", "tailscaled"], done)

    def show_about(self):
        Adw.AboutDialog(application_name="Tailscale GUI", application_icon="network-vpn",
                        version=VERSION, comments="A simple desktop front-end for Tailscale",
                        website="https://tailscale.com").present(self)

    def copy(self, text):
        if not text:
            return
        Gdk.Display.get_default().get_clipboard().set_content(
            Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8",
                                              GLib.Bytes.new(text.encode())))
        self.toast(f"Copied {text}")

    def open_url(self, url):
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except GLib.Error as e:
            self.toast(e.message)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=3))


class TailscaleApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_activate(self):
        (self.get_active_window() or TailscaleWindow(self)).present()


if __name__ == "__main__":
    sys.exit(TailscaleApp().run(sys.argv))
