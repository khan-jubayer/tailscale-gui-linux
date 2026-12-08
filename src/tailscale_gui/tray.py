"""System tray icon via the StatusNotifierItem + com.canonical.dbusmenu D-Bus specs.

GTK 4 has no tray API, so this speaks the protocol directly with Gio. It works on
KDE Plasma, COSMIC, XFCE, Cinnamon, MATE, Budgie, LXQt, waybar/sway/Hyprland and
GNOME with the "AppIndicator and KStatusNotifierItem Support" extension.
"""
from __future__ import annotations

import os

from gi.repository import Gio, GLib

WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

_ITEM_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
  </interface>
</node>
"""

_MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg type="i" name="id"/>
      <arg type="u" name="timestamp"/>
    </signal>
  </interface>
</node>
"""


def _register(conn, path, xml, method_call, get_property):
    info = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
    if hasattr(conn, "register_object_with_closures2"):      # GLib >= 2.84
        return conn.register_object_with_closures2(path, info, method_call, get_property, None)
    return conn.register_object(path, info, method_call, get_property, None)


def pixmaps_from_file(path, sizes=(16, 22, 24, 32, 48, 64)):
    """Render an image file to SNI ARGB32 (network byte order) pixmaps."""
    try:
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
    except (ImportError, ValueError):
        return []
    result = []
    for size in sizes:
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_size(path, size, size)
        except GLib.Error:
            return []
        if not pixbuf.get_has_alpha():
            pixbuf = pixbuf.add_alpha(False, 0, 0, 0)
        width, height, stride = pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_rowstride()
        data = pixbuf.get_pixels()
        out = bytearray(width * height * 4)
        o = 0
        for y in range(height):
            row = y * stride
            for x in range(row, row + width * 4, 4):
                r, g, b, a = data[x], data[x + 1], data[x + 2], data[x + 3]
                out[o:o + 4] = bytes((a, r, g, b))
                o += 4
        result.append((width, height, bytes(out)))
    return result


class _Node:
    __slots__ = ("id", "item", "children")

    def __init__(self, node_id, item, children):
        self.id, self.item, self.children = node_id, item, children

    def props(self):
        item = self.item
        if item is None:
            return {"children-display": GLib.Variant("s", "submenu")}
        if item.separator:
            return {"type": GLib.Variant("s", "separator")}
        props = {
            # dbusmenu uses "_" as the mnemonic marker
            "label": GLib.Variant("s", item.label.replace("_", "__")),
            "enabled": GLib.Variant("b", item.enabled),
        }
        if item.toggle:
            props["toggle-type"] = GLib.Variant("s", item.toggle)
            props["toggle-state"] = GLib.Variant("i", 1 if item.checked else 0)
        if self.children:
            props["children-display"] = GLib.Variant("s", "submenu")
        return props


class Tray:
    """A StatusNotifierItem with a dbusmenu menu.

    on_activate():          left click on the icon
    on_action(action):      a menu item with MenuItem.action was clicked
    on_available(bool):     the tray appeared / disappeared (e.g. panel restart)
    """

    def __init__(self, app_id, title, on_activate, on_action, on_available,
                 icon_theme_path=""):
        self.app_id = app_id
        self.title = title
        self.on_activate = on_activate
        self.on_action = on_action
        self.on_available = on_available
        self.icon_theme_path = icon_theme_path
        self.icon_name = ""
        self.icon_pixmaps = []
        self.tooltip = ""
        self.available = False
        self._revision = 1
        self._nodes = {0: _Node(0, None, [])}
        self._signature = None
        self._conn = None
        self._name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._own_id = 0
        self._watch_id = 0
        self._reg_ids = []

    # ----- lifecycle -----

    def start(self):
        try:
            self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            return
        self._reg_ids = [
            _register(self._conn, ITEM_PATH, _ITEM_XML, self._item_call, self._item_prop),
            _register(self._conn, MENU_PATH, _MENU_XML, self._menu_call, self._menu_prop),
        ]
        self._own_id = Gio.bus_own_name_on_connection(
            self._conn, self._name, Gio.BusNameOwnerFlags.NONE, None, None)
        self._watch_id = Gio.bus_watch_name_on_connection(
            self._conn, WATCHER_NAME, Gio.BusNameWatcherFlags.NONE,
            self._watcher_appeared, self._watcher_vanished)

    def stop(self):
        if not self._conn:
            return
        if self._watch_id:
            Gio.bus_unwatch_name(self._watch_id)
        if self._own_id:
            Gio.bus_unown_name(self._own_id)
        for reg in self._reg_ids:
            self._conn.unregister_object(reg)
        self._reg_ids = []
        self._conn = None
        self._set_available(False)

    def _watcher_appeared(self, conn, _name, _owner):
        conn.call(WATCHER_NAME, WATCHER_PATH, WATCHER_NAME, "RegisterStatusNotifierItem",
                  GLib.Variant("(s)", (self._name,)), None, Gio.DBusCallFlags.NONE, -1,
                  None, self._registered)

    def _registered(self, conn, result):
        try:
            conn.call_finish(result)
        except GLib.Error:
            self._set_available(False)
            return
        self._set_available(True)

    def _watcher_vanished(self, _conn, _name):
        self._set_available(False)

    def _set_available(self, value):
        if value != self.available:
            self.available = value
            self.on_available(value)

    # ----- public setters -----

    def set_icon(self, name, pixmaps=None):
        pixmaps = pixmaps or []
        if name == self.icon_name and pixmaps == self.icon_pixmaps:
            return
        self.icon_name = name
        self.icon_pixmaps = pixmaps
        self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)

    def set_tooltip(self, text):
        if text != self.tooltip:
            self.tooltip = text
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)

    def set_menu(self, items):
        """Replace the menu with a list of menus.MenuItem. No-op when unchanged."""
        signature = repr(items)
        if signature == self._signature:
            return
        self._signature = signature
        nodes = {}
        counter = [0]

        def build(item):
            counter[0] += 1
            node = _Node(counter[0], item, [])
            nodes[node.id] = node
            node.children = [build(child) for child in item.children]
            return node

        root = _Node(0, None, [build(item) for item in items])
        nodes[0] = root
        self._nodes = nodes
        self._revision += 1
        self._emit(MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated",
                   GLib.Variant("(ui)", (self._revision, 0)))

    def _emit(self, path, iface, signal, params):
        if self._conn:
            try:
                self._conn.emit_signal(None, path, iface, signal, params)
            except GLib.Error:
                pass

    # ----- StatusNotifierItem -----

    def _item_prop(self, _conn, _sender, _path, _iface, name):
        values = {
            "Category": ("s", "Communications"),
            "Id": ("s", self.app_id),
            "Title": ("s", self.title),
            "Status": ("s", "Active"),
            "WindowId": ("i", 0),
            "IconThemePath": ("s", self.icon_theme_path),
            "IconName": ("s", self.icon_name),
            "IconPixmap": ("a(iiay)", self.icon_pixmaps),
            "OverlayIconName": ("s", ""),
            "OverlayIconPixmap": ("a(iiay)", []),
            "AttentionIconName": ("s", ""),
            "AttentionIconPixmap": ("a(iiay)", []),
            "AttentionMovieName": ("s", ""),
            "ToolTip": ("(sa(iiay)ss)", (self.icon_name, [], self.title, self.tooltip)),
            "ItemIsMenu": ("b", False),
            "Menu": ("o", MENU_PATH),
        }
        if name not in values:
            return None
        sig, value = values[name]
        return GLib.Variant(sig, value)

    def _item_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        if method in ("Activate", "SecondaryActivate"):
            GLib.idle_add(self._idle, self.on_activate)
        invocation.return_value(None)

    # ----- com.canonical.dbusmenu -----

    def _menu_prop(self, _conn, _sender, _path, _iface, name):
        values = {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", [self.icon_theme_path] if self.icon_theme_path
                                          else []),
        }
        return values.get(name)

    def _layout(self, node, depth, names):
        props = node.props()
        if names:
            props = {k: v for k, v in props.items() if k in names}
        children = []
        if depth != 0:
            children = [GLib.Variant("(ia{sv}av)", self._layout(c, depth - 1, names))
                        for c in node.children]
        return (node.id, props, children)

    def _menu_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        args = params.unpack()
        if method == "GetLayout":
            parent, depth, names = args
            node = self._nodes.get(parent)
            if node is None:
                invocation.return_dbus_error("com.canonical.dbusmenu.Error.UnknownId",
                                             f"No menu item {parent}")
                return
            invocation.return_value(GLib.Variant(
                "(u(ia{sv}av))", (self._revision, self._layout(node, depth, set(names)))))
        elif method == "GetGroupProperties":
            ids, names = args
            wanted = ids or list(self._nodes)
            result = []
            for node_id in wanted:
                node = self._nodes.get(node_id)
                if node:
                    props = node.props()
                    if names:
                        props = {k: v for k, v in props.items() if k in names}
                    result.append((node_id, props))
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (result,)))
        elif method == "GetProperty":
            node_id, name = args
            node = self._nodes.get(node_id)
            value = node.props().get(name) if node else None
            if value is None:
                invocation.return_dbus_error("com.canonical.dbusmenu.Error.UnknownProperty",
                                             name)
            else:
                invocation.return_value(GLib.Variant("(v)", (value,)))
        elif method == "Event":
            node_id, event_id, _data, _ts = args
            self._event(node_id, event_id)
            invocation.return_value(None)
        elif method == "EventGroup":
            errors = []
            for node_id, event_id, _data, _ts in args[0]:
                if not self._event(node_id, event_id):
                    errors.append(node_id)
            invocation.return_value(GLib.Variant("(ai)", (errors,)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def _event(self, node_id, event_id):
        node = self._nodes.get(node_id)
        if node is None:
            return False
        if event_id == "clicked" and node.item and node.item.action and node.item.enabled:
            GLib.idle_add(self._idle, self.on_action, node.item.action)
        return True

    @staticmethod
    def _idle(func, *args):
        func(*args)
        return GLib.SOURCE_REMOVE
