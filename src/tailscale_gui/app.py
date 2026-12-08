"""Application: polls tailscale, drives the tray icon, window, notifications and Taildrop."""
from __future__ import annotations

import getpass
import os
import re
import shutil
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, VERSION, WEBSITE  # noqa: E402
from . import menus, proc  # noqa: E402
from . import tsclient as ts  # noqa: E402
from .localapi import BusWatcher, LocalAPI, LocalAPIError  # noqa: E402
from .settings import Settings, downloads_dir  # noqa: E402
from .tray import Tray, pixmaps_from_file  # noqa: E402
from .window import MainWindow  # noqa: E402

# Seconds between status refreshes. tailscaled pushes changes over the IPN bus, so
# these are only a safety net (and keep "last seen" fresh). Without the bus, poll fast.
POLL_VISIBLE, POLL_HIDDEN = 15, 60
POLL_VISIBLE_NO_BUS, POLL_HIDDEN_NO_BUS = 3, 6
LOGIN_TIMEOUT = 600   # give up on an unfinished browser login after 10 minutes
SUGGEST_RE = re.compile(r"Suggested exit node:\s*(\S+)")


def icons_dir():
    """The hicolor icon dir next to the installed package, or data/icons in a checkout."""
    pkg = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(pkg, "..", "..", "data", "icons"),
                      os.path.join(pkg, "..", "..", "icons")):
        if os.path.isdir(os.path.join(candidate, "hicolor")):
            return os.path.abspath(candidate)
    return ""


class TailscaleApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        GLib.set_application_name(APP_NAME)
        self.add_main_option("background", ord("b"), GLib.OptionFlags.NONE,
                             GLib.OptionArg.NONE, "Start hidden in the system tray", None)
        self.add_main_option("version", ord("v"), GLib.OptionFlags.NONE,
                             GLib.OptionArg.NONE, "Print the version and exit", None)
        self.settings = Settings()
        self.snapshot = ts.Snapshot(state="")
        self.window = None
        self.tray = None
        self.tray_available = False
        self.permission_needed = False   # a command was refused for lack of permission
        self._loaded = False
        self._polling = False
        self._poll_again = False
        self._ticks = 0
        self._tray_hold = False
        self._quiet_until = 0.0
        self._warned_expiry = False
        self._icons = icons_dir()
        self._pixmaps = {}
        self._login_proc = None
        self._login_url = ""
        self._receiving = False          # a one-shot `tailscale file get` is running
        self._receiver_blocked = False   # tailscaled refused us the Taildrop inbox
        self._refresh_queued = False
        self.api = LocalAPI()
        self.bus = None
        self.bus_connected = False
        self.demo = bool(os.environ.get("TAILSCALE_GUI_DEMO"))

    def _demo_block(self):
        """In demo mode nothing is sent to tailscaled. True means: stop here."""
        if self.demo:
            self.toast("Demo mode: nothing was changed")
        return self.demo

    # ---------- GApplication ----------

    def do_handle_local_options(self, options):
        if options.contains("version"):
            print(f"{APP_NAME} {VERSION}")
            return 0
        return -1

    def do_startup(self):
        Adw.Application.do_startup(self)
        if self._icons:
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
                os.path.join(self._icons))
        self._add_actions()
        self.tray = Tray(APP_ID, "Tailscale", self.toggle_window, self.dispatch,
                         self._on_tray_available, icon_theme_path=self._icons)
        self.tray.start()
        if not self.demo:
            self.bus = BusWatcher(
                self.api,
                on_notify=lambda summary: GLib.idle_add(self._on_notify, summary),
                on_connected=lambda up: GLib.idle_add(self._on_bus_connected, up))
            self.bus.start()
        self.refresh()
        GLib.timeout_add_seconds(1, self._tick)

    def do_command_line(self, cmdline):
        options = cmdline.get_options_dict().end().unpack()
        files = [cmdline.create_file_for_arg(arg).get_path()
                 for arg in cmdline.get_arguments()[1:]]
        files = [f for f in files if f]
        if files:
            self.show_window()
            self.send_files(files)
        elif options.get("background"):
            if not cmdline.get_is_remote():
                # Stay alive for a while so the tray can appear (panels may start after us).
                self.hold()
                GLib.timeout_add_seconds(30, self._release_background_hold)
        else:
            self.show_window()
        return 0

    def do_shutdown(self):
        if self.bus:
            self.bus.stop()
        if self._login_proc:
            self._login_proc.force_exit()
        if self.tray:
            self.tray.stop()
        Adw.Application.do_shutdown(self)

    def _release_background_hold(self):
        self.release()
        return GLib.SOURCE_REMOVE

    def _add_actions(self):
        simple = {
            "show": self.show_window,
            "quit": self.quit,
            "about": self.show_about,
            "admin": lambda: self.open_url(ts.ADMIN_URL),
            "install-guide": lambda: self.open_url(ts.INSTALL_URL),
            "login": self.login,
            "logout": self.confirm_logout,
            "add-account": self.add_account,
            "send-files": self.send_files,
            "fix-perms": self.fix_permissions,
            "start-service": self.start_service,
        }
        for name, func in simple.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, f=func: f())
            self.add_action(action)
        with_arg = {
            "copy": self.copy,
            "send-to": lambda ip: self.send_files(target_ip=ip),
            "open-uri": self.open_url,
        }
        for name, func in with_arg.items():
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _a, p, f=func: f(p.get_string()))
            self.add_action(action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    # ---------- window & tray ----------

    def show_window(self):
        if self.window is None:
            self.window = MainWindow(self)
            self.window.update_settings(self.settings)
            if self._loaded:
                self.window.update(self.snapshot, self.permission_needed)
        self.window.present()
        self.refresh()

    def toggle_window(self):
        if self.window and self.window.get_visible() and self.window.is_active():
            self.window.set_visible(False)
        else:
            self.show_window()

    def on_window_close(self):
        """Called by the window's close-request. True keeps the window alive (hidden)."""
        if self.tray_available:
            self.window.set_visible(False)
            if not self.settings["tray_hint_shown"]:
                self.settings["tray_hint_shown"] = True
                self.notify("tray-hint", "Tailscale GUI is still running",
                            "Find it in the system tray. Use Quit in its menu to close it.")
            return True
        self.quit()
        return True

    def _on_tray_available(self, available):
        self.tray_available = available
        if available:
            if not self._tray_hold:
                self._tray_hold = True
                self.hold()
            self._update_tray()
        elif self._tray_hold:
            GLib.timeout_add_seconds(10, self._tray_gone)

    def _tray_gone(self):
        # The panel may just be restarting; only give up if it's still gone.
        if not self.tray_available and self._tray_hold:
            self._tray_hold = False
            if self.window and not self.window.get_visible():
                self.window.present()
            self.release()
        return GLib.SOURCE_REMOVE

    def _tray_icon(self, suffix):
        """(icon name, pixmaps). The name is only sent when the icon is installed where
        every panel can find it; otherwise panels draw the pixmaps."""
        name = f"{APP_ID}-{suffix}"
        if suffix not in self._pixmaps:
            path = os.path.join(self._icons, "hicolor", "scalable", "apps", f"{name}.svg")
            self._pixmaps[suffix] = pixmaps_from_file(path) if os.path.exists(path) else []
        dirs = [GLib.get_user_data_dir(), *GLib.get_system_data_dirs()]
        installed = any(os.path.exists(os.path.join(d, "icons", "hicolor", "scalable", "apps",
                                                    f"{name}.svg")) for d in dirs)
        return (name if installed else ""), self._pixmaps[suffix]

    def _update_tray(self):
        if not self.tray or not self._loaded:
            return
        snap = self.snapshot
        if snap.running:
            suffix = "exit" if snap.current_exit else "online"
        else:
            suffix = "offline"
        self.tray.set_icon(*self._tray_icon(suffix))
        tip = [snap.title]
        if snap.running and snap.me:
            tip.append(f"{snap.me.name} · {snap.me.ipv4}")
        if snap.current_exit:
            tip.append(f"Exit node: {snap.current_exit.name}")
        self.tray.set_tooltip("\n".join(tip))
        self.tray.set_menu(menus.tray_menu(
            snap, autostart=self.settings["autostart"],
            receive_files=self.settings["receive_files"]))

    def dispatch(self, action):
        """Run a tray menu action tuple, e.g. ("copy", "100.64.0.1")."""
        name, *args = action
        handlers = {
            "connect": self.set_connected,
            "copy": self.copy,
            "exit-node": self.set_exit_node,
            "exit-suggested": self.use_suggested_exit,
            "pref": self._toggle_pref,
            "setting": lambda key: self.set_setting(key, not self.settings[key]),
            "switch-account": self.switch_account,
            "add-account": self.add_account,
            "login": self.login,
            "logout": self.confirm_logout,
            "admin": lambda: self.open_url(ts.ADMIN_URL),
            "install-guide": lambda: self.open_url(ts.INSTALL_URL),
            "send-files": self.send_files,
            "fix-perms": self.fix_permissions,
            "start-service": self.start_service,
            "show": self.show_window,
            "about": self.show_about,
            "quit": self.quit,
        }
        handler = handlers.get(name)
        if handler:
            handler(*args)

    # ---------- polling ----------

    def _tick(self):
        self._ticks += 1
        visible = self.window is not None and self.window.get_visible()
        if self.bus_connected:
            interval = POLL_VISIBLE if visible else POLL_HIDDEN
        else:
            interval = POLL_VISIBLE_NO_BUS if visible else POLL_HIDDEN_NO_BUS
        if self._ticks >= interval:
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def _on_bus_connected(self, connected):
        self.bus_connected = connected
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _on_notify(self, summary):
        """tailscaled reported a change: refresh soon (coalescing bursts)."""
        if summary["error"] and self.window and self.window.get_visible():
            self.toast(summary["error"])
        if not self._refresh_queued:
            self._refresh_queued = True

            def run():
                self._refresh_queued = False
                self.refresh()
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(250, run)
        return GLib.SOURCE_REMOVE

    def refresh(self):
        """Read status, prefs and profiles from tailscaled on a worker thread."""
        if self._polling:
            self._poll_again = True
            return
        self._ticks = 0
        user = getpass.getuser()
        if self.demo:
            from . import demo
            self._apply(ts.parse(demo.status_json(), demo.prefs_json(user),
                                 demo.profiles_json(), user))
            return
        if not proc.tailscale_path() and not self.api.available():
            self._apply(ts.Snapshot(state=ts.NOT_INSTALLED))
            return
        self._polling = True
        check_files = self._want_receive()
        threading.Thread(target=self._read_state, args=(user, check_files),
                         name="refresh", daemon=True).start()

    def _read_state(self, user, check_files):
        """Worker thread: never touch GTK here, only hand results back."""
        files = None
        try:
            status = self.api.status()
        except FileNotFoundError:
            snap = ts.parse(None, username=user, error="The tailscaled service is stopped.")
        except ConnectionRefusedError:
            snap = ts.parse(None, username=user, error="The tailscaled service isn't responding.")
        except (OSError, LocalAPIError) as e:
            snap = ts.parse(None, username=user, error=str(e))
        else:
            try:
                prefs = self.api.prefs()
            except (OSError, LocalAPIError):
                prefs = {}
            try:
                profiles = ts.profiles_from_api(*self.api.profiles())
            except (OSError, LocalAPIError):
                profiles = []
            snap = ts.parse(status, prefs, profiles, user)
            if check_files and snap.running:
                try:
                    files = self.api.waiting_files()
                except LocalAPIError as e:
                    files = e        # most likely 403: not allowed to read the inbox
                except OSError:
                    files = None
        GLib.idle_add(self._finish, snap, files)

    def _finish(self, snap, files=None):
        self._polling = False
        self._apply(snap)
        if isinstance(files, LocalAPIError):
            if ts.is_denied(str(files)) or files.status == 403:
                self._receiver_blocked = True
        elif files:
            self._receive_files()
        if self._poll_again:
            self._poll_again = False
            self.refresh()
        return GLib.SOURCE_REMOVE

    def _apply(self, snap):
        old = self.snapshot
        self.snapshot = snap
        if snap.prefs and not snap.needs_operator:
            self.permission_needed = False
        first = not self._loaded
        self._loaded = True
        if self.window:
            self.window.update(snap, self.permission_needed)
        self._update_tray()
        if not first:
            self._notify_changes(old, snap)
        self._check_expiry(snap)

    def _notify_changes(self, old, new):
        quiet = time.monotonic() < self._quiet_until
        if old.state == ts.RUNNING and new.state != ts.RUNNING and not quiet:
            self.notify("state", f"Tailscale: {new.title}",
                        "This computer is no longer connected to your tailnet.")
        elif new.state == ts.NEEDS_APPROVAL and old.state != ts.NEEDS_APPROVAL:
            self.notify("state", "Waiting for approval",
                        "An admin of your tailnet needs to approve this device.")
        elif old.state == ts.NEEDS_LOGIN and new.state == ts.RUNNING:
            self.notify("state", "Connected to Tailscale",
                        f"Signed in as {new.user}" if new.user else "")

    def _check_expiry(self, snap):
        expiry = snap.me.key_expiry if snap.me else None
        if self._warned_expiry or not expiry or not snap.has_tailnet:
            return
        if (expiry - _now()).days < 7:
            self._warned_expiry = True
            self.notify("expiry", f"Tailscale key expires {ts.until(expiry)}",
                        "Log in again from the admin console to keep this device connected.",
                        ("Admin console", "app.open-uri", ts.ADMIN_URL))

    # ---------- actions ----------

    def change(self, args, success=None, quiet=False):
        if self._demo_block():
            return
        if quiet:
            self._quiet_until = time.monotonic() + 15

        def done(ok, out, err):
            text = (err or "") + (out or "")
            if ok:
                warning = next((line for line in text.splitlines()
                                if "warning" in line.lower()), "")
                if warning:
                    self.toast(warning.strip())
                elif success:
                    self.toast(success)
            else:
                self.report_error(text)
            self.refresh()

        proc.tailscale(args, done)

    def report_error(self, text):
        if ts.is_denied(text):
            self.permission_needed = True
            if self.window:
                self.window.update(self.snapshot, True)
            self.toast("Tailscale needs your permission first. Click Allow at the top.")
            if not (self.window and self.window.get_visible()):
                self.show_window()
        else:
            self.toast(ts.first_line(text) or "Command failed")

    def set_connected(self, on):
        if on:
            self.login()
        else:
            self.change(["down"], "Disconnected", quiet=True)

    def set_pref(self, entry, on):
        message = None
        if entry is ts.RUN_EXIT and on:
            message = "Offering this computer as an exit node. Approve it in the admin console."
        self.change(ts.set_args(entry, on), message)

    def _toggle_pref(self, key):
        for entry in (*ts.PREFERENCES, ts.ALLOW_LAN, ts.RUN_EXIT):
            if entry[0] == key:
                self.set_pref(entry, not self.snapshot.switch_state(entry))
                return

    def set_setting(self, key, value):
        if self._demo_block():
            if self.window:
                self.window.update_settings(self.settings)
            return
        try:
            self.settings[key] = value
        except OSError as e:
            self.toast(f"Couldn't save setting: {e.strerror}")
        if key == "receive_files":
            self._receiver_blocked = False
            self.refresh()
        if self.window:
            self.window.update_settings(self.settings)
        self._update_tray()

    def set_exit_node(self, ip):
        current = self.snapshot.current_exit
        if (current.ipv4 if current else "") == ip:
            return
        name = next((n.name for n in self.snapshot.exit_nodes if n.ipv4 == ip), ip)
        self.change(["set", f"--exit-node={ip}"],
                    f"Using exit node {name}" if ip else "Exit node turned off")

    def use_suggested_exit(self):
        if self._demo_block():
            return

        def done(_ok, out, err):
            match = SUGGEST_RE.search(out or "")
            if not match:
                self.toast(ts.first_line(err or out) or "No exit node suggestion is available")
                return
            name = match.group(1).rstrip(".")
            self.change(["set", f"--exit-node={name}"],
                        f"Using recommended exit node {name.split('.')[0]}")

        proc.tailscale(["exit-node", "suggest"], done)

    def switch_account(self, profile_id):
        current = next((p.id for p in self.snapshot.profiles if p.selected), None)
        if profile_id != current:
            self.change(["switch", profile_id], "Switched account", quiet=True)

    def add_account(self):
        self.login(new_profile=True)

    def login(self, new_profile=False):
        """`tailscale up` (or `login` for a new account) and open the auth URL it prints."""
        if self._demo_block():
            return
        if self._login_proc:
            if self._login_url:
                self.open_url(self._login_url)
            else:
                self.toast("Already connecting…")
            return
        if self.snapshot.needs_operator:
            self.fix_permissions(then=lambda: self.login(new_profile))
            return
        exe = proc.tailscale_path()
        if not exe:
            self.refresh()
            return
        output = []
        self._login_url = ""
        self._quiet_until = time.monotonic() + 15

        def on_line(line):
            output.append(line)
            url = ts.find_url(line)
            if url and not self._login_url:
                self._login_url = url
                self.open_url(url)
                self.toast("Finish logging in in your web browser")
                self.notify("login", "Log in to Tailscale",
                            "A login page opened in your web browser.",
                            ("Open login page", "app.open-uri", url))

        def on_exit(ok):
            self._login_proc = None
            self._login_url = ""
            self.withdraw_notification("login")
            text = "\n".join(output)
            if ok:
                if not new_profile:
                    self.toast("Connected")
            elif ts.is_denied(text) and not self.snapshot.needs_operator:
                self.fix_permissions(then=lambda: self.login(new_profile))
            else:
                self.toast(ts.first_line(text) or "Login didn't finish")
            self.refresh()

        argv = [exe, "login"] if new_profile else [exe, "up"]
        self._login_proc = proc.stream(argv, on_line, on_exit)
        login_proc = self._login_proc

        def give_up():
            if self._login_proc is login_proc and login_proc is not None:
                login_proc.force_exit()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add_seconds(LOGIN_TIMEOUT, give_up)

    def confirm_logout(self):
        self.show_window()
        dialog = Adw.AlertDialog(
            heading="Log out of Tailscale?",
            body="This computer will leave your tailnet until you log in again.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("logout", "Log out")
        dialog.set_response_appearance("logout", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, r: r == "logout" and self.change(
            ["logout"], "Logged out", quiet=True))
        dialog.present(self.window)

    def fix_permissions(self, then=None):
        """Make the current user a Tailscale operator (one password prompt via polkit)."""
        if self._demo_block():
            return
        exe = proc.tailscale_path() or "/usr/bin/tailscale"
        user = getpass.getuser()
        if not shutil.which("pkexec"):
            self._show_command_dialog(
                "Allow this app to change settings",
                "Run this once in a terminal, then try again:",
                f"sudo tailscale set --operator={user}")
            return

        def done(ok, out, err):
            if ok:
                self.permission_needed = False
                self._receiver_blocked = False
                self.toast("Done. You can now control Tailscale without a password.")
                if then:
                    GLib.timeout_add(500, lambda: (then(), GLib.SOURCE_REMOVE)[1])
            else:
                self.toast(ts.first_line(err or out) or "Permission change was cancelled")
            self.refresh()

        proc.run(["pkexec", exe, "set", f"--operator={user}"], done)

    def start_service(self):
        if self._demo_block():
            return
        if not shutil.which("systemctl"):
            self._show_command_dialog(
                "Start Tailscale", "Start the tailscaled service with your init system, e.g.:",
                "sudo rc-service tailscale start")
            return

        def done(ok, out, err):
            if not ok:
                self.toast(ts.first_line(err or out) or "Couldn't start the service")
            self.refresh()

        proc.run(["pkexec", "systemctl", "enable", "--now", "tailscaled"], done)

    # ---------- Taildrop ----------

    def send_files(self, files=None, target_ip=None):
        """Send files with Taildrop. Asks for whatever (files, device) wasn't given."""
        self.show_window()
        if not files:
            self.window.choose_files(lambda paths: self.send_files(paths, target_ip))
            return
        targets = self.snapshot.taildrop_targets
        target = next((d for d in targets if d.ipv4 == target_ip), None)
        if target is None:
            if not targets:
                self.toast("None of your devices can receive files right now")
                return
            self.window.pick_device(targets, lambda dev: self.send_files(files, dev.ipv4))
            return

        if self._demo_block():
            return
        count = f"{len(files)} files" if len(files) > 1 else os.path.basename(files[0])
        self.toast(f"Sending {count} to {target.name}…")

        def done(ok, out, err):
            if ok:
                self.notify("sent", f"Sent {count} to {target.name}")
                self.toast(f"Sent {count} to {target.name}")
            else:
                self.report_error(err or out)

        proc.tailscale(["file", "cp", *files, f"{target.ipv4}:"], done)

    def _want_receive(self):
        return (not self.demo and self.settings["receive_files"] and self.snapshot.running
                and not self.snapshot.needs_operator and not self._receiver_blocked)

    def _receive_files(self):
        """Move waiting Taildrop files into Downloads with a one-shot `tailscale file get`."""
        exe = proc.tailscale_path()
        if self._receiving or not exe or not self._want_receive():
            return
        folder = downloads_dir()
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            self.toast(f"Couldn't create {folder}: {e.strerror}")
            return
        self._receiving = True
        errors = []

        def on_line(line):
            match = ts.RECEIVED_RE.match(line.strip())
            if not match:
                errors.append(line)
                return
            path = match.group("path")
            self.notify(f"file-{path}", f"Received {os.path.basename(path)}",
                        f"Saved to {folder}",
                        ("Open folder", "app.open-uri", Gio.File.new_for_path(folder).get_uri()))

        def on_exit(_ok):
            self._receiving = False
            if ts.is_denied("\n".join(errors)):
                self._receiver_blocked = True

        proc.stream([exe, "file", "get", "--verbose", "--conflict=rename", folder],
                    on_line, on_exit)

    # ---------- small helpers ----------

    def copy(self, text):
        if not text:
            return
        focused = self.window is not None and self.window.is_active()
        if not focused and os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
            # Wayland only lets the focused app set the clipboard; tray clicks aren't focused.
            proc.run(["wl-copy", "--", text])
        else:
            Gdk.Display.get_default().get_clipboard().set_content(
                Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8",
                                                  GLib.Bytes.new(text.encode())))
        if focused:
            self.toast(f"Copied {text}")
        else:
            self.notify("copied", f"Copied {text}")

    def open_url(self, url):
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except GLib.Error as e:
            self.toast(e.message)

    def toast(self, text):
        if self.window and self.window.get_visible():
            self.window.toast(text)

    def notify(self, notification_id, title, body="", button=None):
        if not self.settings["notifications"]:
            return
        notification = Gio.Notification.new(title)
        if body:
            notification.set_body(body)
        notification.set_icon(Gio.ThemedIcon.new(APP_ID))
        notification.set_default_action("app.show")
        if button:
            label, action, target = button
            notification.add_button_with_target(label, action, GLib.Variant("s", target))
        self.send_notification(notification_id, notification)

    def _show_command_dialog(self, heading, body, command):
        self.show_window()
        dialog = Adw.AlertDialog(heading=heading, body=body)
        label = Gtk.Label(label=command, selectable=True, wrap=True,
                          css_classes=["monospace", "card"], margin_top=6)
        dialog.set_extra_child(label)
        dialog.add_response("copy", "Copy command")
        dialog.add_response("close", "Close")
        dialog.connect("response", lambda _d, r: r == "copy" and self.copy(command))
        dialog.present(self.window)

    def show_about(self):
        self.show_window()
        about = Adw.AboutDialog(
            application_name=APP_NAME, application_icon=APP_ID, version=VERSION,
            developer_name="Khan Jubayer",
            comments="A system tray and desktop window for Tailscale on Linux.\n\n"
                     "Not affiliated with Tailscale Inc. Tailscale is a trademark of "
                     "Tailscale Inc.",
            website=WEBSITE, issue_url=f"{WEBSITE}/issues",
            license_type=Gtk.License.MIT_X11)
        if self.snapshot.version:
            about.set_debug_info(f"tailscale {self.snapshot.version}")
        about.present(self.window)


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def check_versions():
    """Exit with a helpful message when GTK/libadwaita are too old."""
    if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 5):
        sys.stderr.write(
            f"{APP_NAME} needs libadwaita 1.5 or newer (found "
            f"{Adw.get_major_version()}.{Adw.get_minor_version()}).\n")
        sys.exit(1)


def main(argv=None):
    check_versions()
    return TailscaleApp().run(argv if argv is not None else sys.argv)
