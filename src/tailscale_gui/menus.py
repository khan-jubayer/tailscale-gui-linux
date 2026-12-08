"""The system tray menu, laid out like the Tailscale tray menu on Windows.

`tray_menu()` is pure: it turns a Snapshot into MenuItem objects whose
`action` is a tuple such as ("copy", "100.64.0.1"). The app dispatches those.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import tsclient as ts


@dataclass
class MenuItem:
    label: str = ""
    action: tuple | None = None
    enabled: bool = True
    toggle: str = ""          # "", "checkmark" or "radio"
    checked: bool = False
    children: list = field(default_factory=list)
    separator: bool = False

    def find(self, label):
        """Depth-first search by label (used by tests)."""
        for child in self.children:
            if child.label == label:
                return child
            found = child.find(label)
            if found:
                return found
        return None


def sep():
    return MenuItem(separator=True)


def info(label):
    return MenuItem(label, enabled=False)


def check(label, action, checked, enabled=True):
    return MenuItem(label, action, enabled=enabled, toggle="checkmark", checked=checked)


def radio(label, action, checked, enabled=True):
    return MenuItem(label, action, enabled=enabled, toggle="radio", checked=checked)


def submenu(label, children, enabled=True):
    return MenuItem(label, enabled=enabled and bool(children), children=children)


def _device_item(dev):
    label = f"{dev.name}  {dev.ipv4}" if dev.ipv4 else dev.name
    if not dev.online:
        label += "  (offline)"
    return MenuItem(label, ("copy", dev.ipv4))


def _devices_menu(snap):
    mine = [_device_item(d) for d in snap.my_devices]
    other = [_device_item(d) for d in snap.other_devices]
    if mine and other:
        return [submenu("My devices", mine), submenu("Other devices", other)]
    return mine or other or [info("No other devices")]


def _exit_menu(snap):
    current = snap.current_exit
    items = [radio("None", ("exit-node", ""), current is None)]
    own, located = [], {}
    for node in snap.exit_nodes:
        item = radio(node.exit_label if not node.country else f"{node.city or node.name}",
                     ("exit-node", node.ipv4), node.is_exit,
                     enabled=node.online or node.is_exit)
        if node.country:
            located.setdefault(node.country, []).append(item)
        else:
            own.append(item)
    items += own
    for country, cities in sorted(located.items()):
        items.append(submenu(country, cities))
    if own or located:
        items.append(MenuItem("Use recommended exit node", ("exit-suggested",)))
    else:
        items.append(info("No exit nodes available"))
    items += [
        sep(),
        check(ts.ALLOW_LAN[3], ("pref", ts.ALLOW_LAN[0]), snap.switch_state(ts.ALLOW_LAN)),
        sep(),
        check(ts.RUN_EXIT[3], ("pref", ts.RUN_EXIT[0]), snap.switch_state(ts.RUN_EXIT)),
    ]
    return items


def _account_menu(snap):
    items = [radio(p.label, ("switch-account", p.id), p.selected) for p in snap.profiles]
    if items:
        items.append(sep())
    items.append(MenuItem("Add another account…", ("add-account",)))
    if snap.uses_tailscale_control:
        items.append(MenuItem("Admin console…", ("admin",)))
    items.append(MenuItem("Log out…", ("logout",)))
    return items


def _preferences_menu(snap, autostart, receive_files, can_autostart=True):
    items = [check(entry[3], ("pref", entry[0]), snap.switch_state(entry))
             for entry in ts.PREFERENCES]
    items += [
        sep(),
        check("Receive files into Downloads", ("setting", "receive_files"), receive_files),
        check("Launch at login", ("setting", "autostart"), autostart, enabled=can_autostart),
    ]
    return items


def tray_menu(snap, *, autostart=False, receive_files=True, can_autostart=True):
    items = []
    if snap.state == ts.NOT_INSTALLED:
        items += [info(snap.title), MenuItem("How to install Tailscale…", ("install-guide",))]
    elif snap.state == ts.NO_SERVICE:
        items += [info(snap.title), MenuItem("Start Tailscale service", ("start-service",))]
    elif snap.state == ts.NEEDS_LOGIN:
        items += [info(snap.title), MenuItem("Log in…", ("login",))]
    elif snap.state == ts.NEEDS_APPROVAL:
        items += [info("Waiting for an admin to approve this device"),
                  MenuItem("Admin console…", ("admin",)), MenuItem("Log out…", ("logout",))]
    else:
        items += [
            info(snap.title),
            MenuItem("Disconnect" if snap.state != ts.STOPPED else "Connect",
                     ("connect", snap.state == ts.STOPPED)),
            sep(),
            submenu(snap.user or "Account", _account_menu(snap)),
        ]
        if snap.me:
            items.append(MenuItem(f"This device: {snap.me.name} ({snap.me.ipv4})",
                                  ("copy", snap.me.ipv4)))
        items += [
            submenu("Network devices", _devices_menu(snap), enabled=snap.running),
            sep(),
            submenu("Exit nodes", _exit_menu(snap)),
            sep(),
            submenu("Preferences", _preferences_menu(snap, autostart, receive_files,
                                                     can_autostart)),
            MenuItem("Send files…", ("send-files",),
                     enabled=snap.running and bool(snap.taildrop_targets)),
        ]
    if snap.needs_operator and snap.state not in (ts.NOT_INSTALLED, ts.NO_SERVICE):
        items += [sep(), MenuItem("Allow this app to change settings…", ("fix-perms",))]
    items += [
        sep(),
        MenuItem("Open Tailscale GUI", ("show",)),
        MenuItem("About", ("about",)),
        MenuItem("Quit", ("quit",)),
    ]
    return items
