"""The main window: status, this device, accounts, exit nodes, devices and settings."""
from __future__ import annotations

from gi.repository import Adw, Gio, GLib, Gtk

from . import APP_ID
from . import tsclient as ts

CENTER = Gtk.Align.CENTER


def esc(text):
    return GLib.markup_escape_text(text or "")


def _target_item(label, action, value):
    item = Gio.MenuItem.new(label, None)
    item.set_action_and_target_value(action, GLib.Variant("s", value))
    return item


MESSAGES = {
    ts.NOT_INSTALLED: ("Install the Tailscale package for your Linux distribution, "
                       "then come back here.", "How to install", "app.install-guide"),
    ts.NO_SERVICE: (None, "Start Tailscale", "app.start-service"),
    ts.NEEDS_LOGIN: ("Log in to connect this computer to your tailnet.", "Log in", "app.login"),
    ts.NEEDS_APPROVAL: ("An admin of your tailnet needs to approve this device.",
                        "Open admin console", "app.admin"),
}


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Tailscale", default_width=480,
                         default_height=800, icon_name=APP_ID)
        self.app = app
        self._updating = False
        self._devices_key = None
        self._exit_ids, self._exit_labels = [], []
        self._profile_ids, self._profile_labels = [], []
        self.pref_rows = []
        self._build()
        self.connect("close-request", self._on_close)

    # ---------- construction ----------

    def _build(self):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self.conn_switch = Gtk.Switch(valign=CENTER, tooltip_text="Connect or disconnect")
        self.conn_switch.connect("notify::active", self._on_connect_toggled)
        header.pack_start(self.conn_switch)

        menu = Gio.Menu()
        for entries in (
            [("Send files…", "app.send-files"), ("Admin console", "app.admin")],
            [("Add another account…", "app.add-account"), ("Log out…", "app.logout")],
            [("Allow this app to change settings…", "app.fix-perms"),
             ("About Tailscale GUI", "app.about"), ("Quit", "app.quit")],
        ):
            section = Gio.Menu()
            for label, action in entries:
                section.append(label, action)
            menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main menu", primary=True))
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh")
        refresh.connect("clicked", lambda *_: self.app.refresh())
        header.pack_end(refresh)
        view.add_top_bar(header)

        self.perm_banner = Adw.Banner(
            title="Tailscale needs your permission before this app can change settings",
            button_label="Allow", action_name="app.fix-perms")
        view.add_top_bar(self.perm_banner)
        self.health_banner = Adw.Banner()
        view.add_top_bar(self.health_banner)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32,
                              halign=CENTER, valign=CENTER)
        self.stack.add_named(spinner, "loading")
        self.stack.add_named(self._build_message_page(), "message")
        self.stack.add_named(self._build_main_page(), "main")
        self.stack.set_visible_child_name("loading")
        self.toasts = Adw.ToastOverlay(child=self.stack)
        view.set_content(self.toasts)
        self.set_content(view)

    def _build_message_page(self):
        self.msg_page = Adw.StatusPage(icon_name=APP_ID)
        self.msg_button = Gtk.Button(halign=CENTER, css_classes=["pill", "suggested-action"])
        self.msg_page.set_child(self.msg_button)
        return self.msg_page

    def _build_main_page(self):
        page = Adw.PreferencesPage()

        # status
        group = Adw.PreferencesGroup()
        self.state_row = Adw.ActionRow()
        self.state_icon = Gtk.Image(pixel_size=32)
        self.state_row.add_prefix(self.state_icon)
        group.add(self.state_row)
        page.add(group)

        # this device
        group = Adw.PreferencesGroup(title="This device")
        self.me_row = Adw.ActionRow()
        self.me_suffix = Gtk.Box(spacing=6)
        self.me_row.add_suffix(self.me_suffix)
        group.add(self.me_row)
        self.expiry_row = Adw.ActionRow(title="Key expiry")
        group.add(self.expiry_row)
        page.add(group)

        # account
        group = Adw.PreferencesGroup(title="Account")
        self.profile_model = Gtk.StringList()
        self.account_row = Adw.ComboRow(title="Signed in as", model=self.profile_model)
        self.account_row.connect("notify::selected", self._on_profile_selected)
        group.add(self.account_row)
        add_row = Adw.ActionRow(title="Add another account", activatable=True)
        add_row.add_suffix(Gtk.Image(icon_name="list-add-symbolic"))
        add_row.connect("activated", lambda *_: self.app.add_account())
        group.add(add_row)
        page.add(group)

        # exit node
        group = Adw.PreferencesGroup(
            title="Exit node", description="Send all your internet traffic through another device")
        self.exit_model = Gtk.StringList()
        self.exit_row = Adw.ComboRow(title="Use exit node", model=self.exit_model)
        if hasattr(self.exit_row.props, "enable_search"):
            self.exit_row.set_expression(
                Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
            self.exit_row.set_enable_search(True)
        self.exit_row.connect("notify::selected", self._on_exit_selected)
        suggest = Gtk.Button(icon_name="starred-symbolic", valign=CENTER, css_classes=["flat"],
                             tooltip_text="Use the recommended exit node")
        suggest.connect("clicked", lambda *_: self.app.use_suggested_exit())
        self.exit_row.add_suffix(suggest)
        group.add(self.exit_row)
        self._pref_row(group, ts.ALLOW_LAN)
        self._pref_row(group, ts.RUN_EXIT)
        page.add(group)

        # devices
        self.dev_group = Adw.PreferencesGroup(title="Network devices")
        self.search = Gtk.SearchEntry(placeholder_text="Search devices", valign=CENTER)
        self.search.connect("search-changed", lambda *_: self.dev_list.invalidate_filter())
        self.dev_group.set_header_suffix(self.search)
        self.dev_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                    css_classes=["boxed-list"])
        self.dev_list.set_filter_func(self._filter_device)
        self.dev_list.set_placeholder(Gtk.Label(label="No other devices", margin_top=12,
                                                margin_bottom=12, css_classes=["dim-label"]))
        self.dev_group.add(self.dev_list)
        page.add(self.dev_group)

        # tailscale preferences
        group = Adw.PreferencesGroup(title="Preferences")
        for entry in ts.PREFERENCES:
            self._pref_row(group, entry)
        page.add(group)

        # app settings
        group = Adw.PreferencesGroup(title="This app")
        self.app_rows = {}
        for key, title, subtitle in (
            ("autostart", "Launch at login", "Start in the system tray when you log in"),
            ("receive_files", "Receive files into Downloads",
             "Save files sent to this computer with Taildrop"),
            ("notifications", "Show notifications",
             "Disconnects, received files and key expiry"),
        ):
            row = Adw.SwitchRow(title=title, subtitle=subtitle)
            row.connect("notify::active", self._on_setting_toggled, key)
            group.add(row)
            self.app_rows[key] = row
        page.add(group)
        return page

    def _pref_row(self, group, entry):
        _key, _flag, _inv, title, subtitle = entry
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.connect("notify::active", self._on_pref_toggled, entry)
        group.add(row)
        self.pref_rows.append((entry, row))

    def _device_buttons(self, box, dev, send=True):
        child = box.get_first_child()
        while child:
            box.remove(child)
            child = box.get_first_child()
        if send and dev.taildrop:
            button = Gtk.Button(icon_name="document-send-symbolic", valign=CENTER,
                                tooltip_text="Send files", css_classes=["flat"],
                                action_name="app.send-to",
                                action_target=GLib.Variant("s", dev.ipv4))
            box.append(button)
        if dev.ipv4:
            box.append(Gtk.Button(icon_name="edit-copy-symbolic", valign=CENTER,
                                  tooltip_text="Copy IP address", css_classes=["flat"],
                                  action_name="app.copy",
                                  action_target=GLib.Variant("s", dev.ipv4)))
        menu = Gio.Menu()
        for label, value in (("Copy IPv4 address", dev.ipv4), ("Copy IPv6 address", dev.ipv6),
                             ("Copy MagicDNS name", dev.dns_name)):
            if value:
                menu.append_item(_target_item(label, "app.copy", value))
        box.append(Gtk.MenuButton(icon_name="view-more-symbolic", valign=CENTER,
                                  menu_model=menu, tooltip_text="More",
                                  css_classes=["flat"]))

    def _device_row(self, dev):
        bits = [dev.ipv4, dev.os]
        if not dev.mine and dev.owner:
            bits.append(dev.owner)
        if not dev.online:
            seen = ts.ago(dev.last_seen)
            bits.append(f"last seen {seen}" if seen else "offline")
        row = Adw.ActionRow(title=esc(dev.name), subtitle=esc(" · ".join(b for b in bits if b)))
        row.add_prefix(Gtk.Label(label="●", css_classes=["success" if dev.online
                                                          else "dim-label"]))
        if dev.is_exit:
            row.add_suffix(Gtk.Label(label="Exit node", valign=CENTER,
                                     css_classes=["caption", "accent"]))
        box = Gtk.Box(spacing=2)
        self._device_buttons(box, dev)
        row.add_suffix(box)
        row.search_text = " ".join([dev.name, dev.host_name, *dev.ips, dev.os,
                                    dev.owner]).lower()
        return row

    def _filter_device(self, row):
        query = self.search.get_text().strip().lower()
        return not query or query in getattr(row, "search_text", "")

    # ---------- updates ----------

    def update(self, snap, permission_needed=False):
        show_perm = (snap.needs_operator or permission_needed) and snap.state not in (
            ts.NOT_INSTALLED, ts.NO_SERVICE)
        self.perm_banner.set_revealed(show_perm)
        health = snap.health[0] if snap.health and snap.has_tailnet else ""
        self.health_banner.set_title(esc(health))
        self.health_banner.set_revealed(bool(health) and not show_perm)

        self._updating = True
        try:
            self.conn_switch.set_sensitive(snap.has_tailnet)
            self.conn_switch.set_active(snap.has_tailnet and snap.state != ts.STOPPED)
            if not snap.has_tailnet:
                self._show_message(snap)
                return
            self.stack.set_visible_child_name("main")
            self._update_main(snap)
        finally:
            self._updating = False

    def update_settings(self, settings):
        self._updating = True
        try:
            for key, row in self.app_rows.items():
                row.set_active(bool(settings[key]))
        finally:
            self._updating = False

    def _show_message(self, snap):
        body, label, action = MESSAGES.get(snap.state, (snap.message, None, None))
        self.msg_page.set_title(snap.title)
        self.msg_page.set_description(esc(body if body is not None else snap.message))
        self.msg_button.set_visible(bool(label))
        self.msg_button.set_label(label or "")
        self.msg_button.set_action_name(action)
        self.stack.set_visible_child_name("message")

    def _update_main(self, snap):
        self.state_row.set_title(snap.title)
        self.state_row.set_subtitle(esc(" · ".join(x for x in (snap.user, snap.tailnet) if x)))
        self.state_icon.set_from_icon_name(
            f"{APP_ID}-{'exit' if snap.current_exit else 'online'}" if snap.running
            else f"{APP_ID}-offline")
        self.state_row.set_tooltip_text("\n".join(snap.health) or None)

        me = snap.me or ts.Device()
        self.me_row.set_title(esc(me.name))
        self.me_row.set_subtitle(esc(" · ".join(me.ips)))
        self.me_row.set_tooltip_text(me.dns_name or None)
        if getattr(self, "_me_key", None) != (me.ipv4, me.ipv6, me.dns_name):
            self._me_key = (me.ipv4, me.ipv6, me.dns_name)
            self._device_buttons(self.me_suffix, me, send=False)
        if me.key_expiry:
            left = ts.until(me.key_expiry)
            self.expiry_row.set_subtitle(
                f"{left} ({me.key_expiry.astimezone().strftime('%d %b %Y')})")
            soon = left == "expired" or (me.key_expiry - _now()).days < 14
            self.expiry_row.set_css_classes(["warning"] if soon else [])
        else:
            self.expiry_row.set_subtitle("Never expires")
            self.expiry_row.set_css_classes([])

        labels = [p.label for p in snap.profiles] or [snap.user or "Current account"]
        ids = [p.id for p in snap.profiles] or [""]
        if labels != self._profile_labels or ids != self._profile_ids:
            self.profile_model.splice(0, self.profile_model.get_n_items(), labels)
            self._profile_labels, self._profile_ids = labels, ids
        current = next((i for i, p in enumerate(snap.profiles) if p.selected), 0)
        self.account_row.set_selected(current)

        nodes = snap.exit_nodes
        labels = ["None"] + [n.exit_label for n in nodes]
        ids = [""] + [n.ipv4 for n in nodes]
        if labels != self._exit_labels or ids != self._exit_ids:
            self.exit_model.splice(0, self.exit_model.get_n_items(), labels)
            self._exit_labels, self._exit_ids = labels, ids
        current = snap.current_exit
        self.exit_row.set_selected(ids.index(current.ipv4) if current and current.ipv4 in ids
                                   else 0)
        self.exit_row.set_subtitle("" if nodes else "No exit nodes on your tailnet yet")

        for entry, row in self.pref_rows:
            row.set_active(snap.switch_state(entry))

        peers = snap.sorted_peers
        key = tuple((p.id, p.name, p.ipv4, p.online, p.os, p.is_exit, p.taildrop,
                     ts.ago(p.last_seen)) for p in peers)
        if key != self._devices_key:
            self._devices_key = key
            self.dev_list.remove_all()
            for peer in peers:
                self.dev_list.append(self._device_row(peer))
        online = sum(1 for p in peers if p.online)
        self.dev_group.set_description(f"{online} of {len(peers)} online")

    # ---------- signal handlers ----------

    def _on_connect_toggled(self, switch, _pspec):
        if not self._updating:
            self.app.set_connected(switch.get_active())

    def _on_pref_toggled(self, row, _pspec, entry):
        if not self._updating:
            self.app.set_pref(entry, row.get_active())

    def _on_setting_toggled(self, row, _pspec, key):
        if not self._updating:
            self.app.set_setting(key, row.get_active())

    def _on_exit_selected(self, row, _pspec):
        index = row.get_selected()
        if not self._updating and index < len(self._exit_ids):
            self.app.set_exit_node(self._exit_ids[index])

    def _on_profile_selected(self, row, _pspec):
        index = row.get_selected()
        if not self._updating and index < len(self._profile_ids) and self._profile_ids[index]:
            self.app.switch_account(self._profile_ids[index])

    def _on_close(self, *_):
        return self.app.on_window_close()

    # ---------- helpers used by the app ----------

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=esc(text), timeout=3))

    def pick_device(self, devices, callback):
        dialog = Adw.Dialog(title="Send files to", content_width=380)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(description="Only your online devices can receive files")
        for dev in devices:
            row = Adw.ActionRow(title=esc(dev.name), subtitle=esc(f"{dev.ipv4} · {dev.os}"),
                                activatable=True)
            row.add_prefix(Gtk.Image(icon_name="computer-symbolic"))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _r, d=dev: (dialog.close(), callback(d)))
            group.add(row)
        page.add(group)
        view.set_content(page)
        dialog.set_child(view)
        dialog.present(self)

    def choose_files(self, callback):
        dialog = Gtk.FileDialog(title="Choose files to send", modal=True)

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            paths = [files.get_item(i).get_path() for i in range(files.get_n_items())]
            paths = [p for p in paths if p]
            if paths:
                callback(paths)

        dialog.open_multiple(self, None, done)


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)
