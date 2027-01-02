"""Tray icon using the StatusNotifierItem and DBusMenu protocols (GTK 4 has no tray API)."""
import os

from gi.repository import Gio, GLib

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_PATH, MENU_PATH = "/StatusNotifierItem", "/MenuBar"

XML = """<node>
<interface name="org.kde.StatusNotifierItem">
  <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
  <property name="IconName" type="s" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
  <property name="IconThemePath" type="s" access="read"/>
  <property name="Menu" type="o" access="read"/>
</interface>
<interface name="com.canonical.dbusmenu">
  <method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/>
    <arg type="as" direction="in"/><arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>
  <method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/>
    <arg type="a(ia{sv})" direction="out"/></method>
  <method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/>
    <arg type="v" direction="out"/></method>
  <method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/>
    <arg type="v" direction="in"/><arg type="u" direction="in"/></method>
  <method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
  <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
  <method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/>
    <arg type="ai" direction="out"/></method>
  <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
  <property name="Version" type="u" access="read"/><property name="Status" type="s" access="read"/>
  <property name="TextDirection" type="s" access="read"/>
</interface></node>"""


class Tray:
    """items is a list of (label, callback); a label of None is a separator."""

    def __init__(self, app_id, title, on_activate):
        self.on_activate = on_activate
        self.items = []
        self.revision = 1
        self.registered = False
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.props = {
            "Category": GLib.Variant("s", "ApplicationStatus"), "Id": GLib.Variant("s", app_id),
            "Title": GLib.Variant("s", title), "IconName": GLib.Variant("s", app_id),
            "IconThemePath": GLib.Variant("s", ""), "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU_PATH), "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
        }
        item, menu = Gio.DBusNodeInfo.new_for_xml(XML).interfaces
        self.objects = [
            self.bus.register_object(ITEM_PATH, item, self._item_call, self._get_prop, None),
            self.bus.register_object(MENU_PATH, menu, self._menu_call, self._get_prop, None)]
        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self.owner = Gio.bus_own_name_on_connection(self.bus, self.name,
                                                    Gio.BusNameOwnerFlags.NONE, None, None)
        # Watching also re-registers the icon when the desktop panel restarts.
        self.watch = Gio.bus_watch_name_on_connection(
            self.bus, WATCHER, Gio.BusNameWatcherFlags.NONE, self._watcher_up, self._watcher_down)

    def close(self):
        Gio.bus_unwatch_name(self.watch)
        Gio.bus_unown_name(self.owner)
        for i in self.objects:
            self.bus.unregister_object(i)
        self.registered = False

    def visible(self):
        """Whether a desktop panel is really showing the icon."""
        if not self.registered:
            return False
        try:
            return self.bus.call_sync(
                WATCHER, "/StatusNotifierWatcher", "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (WATCHER, "IsStatusNotifierHostRegistered")),
                None, Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
        except GLib.Error:
            return False

    def set_items(self, items):
        changed = [i[0] for i in items] != [i[0] for i in self.items]
        self.items = items
        if changed:
            self.revision += 1
            self.bus.emit_signal(None, MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated",
                                 GLib.Variant("(ui)", (self.revision, 0)))

    def _watcher_up(self, *_):
        def done(bus, result):
            try:
                bus.call_finish(result)
                self.registered = True
            except GLib.Error:
                self.registered = False

        self.bus.call(WATCHER, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem",
                      GLib.Variant("(s)", (self.name,)), None, Gio.DBusCallFlags.NONE, -1, None, done)

    def _watcher_down(self, *_):
        self.registered = False

    def _get_prop(self, _bus, _sender, path, _iface, prop):
        if prop == "Status":
            return GLib.Variant("s", "Active" if path == ITEM_PATH else "normal")
        return self.props.get(prop)

    def _item_call(self, _bus, _sender, _path, _iface, _method, _args, invocation):
        invocation.return_value(None)
        self.on_activate()

    def _item_props(self, n):
        if n == 0:
            return {"children-display": GLib.Variant("s", "submenu")}
        label, callback = self.items[n - 1]
        if label is None:
            return {"type": GLib.Variant("s", "separator")}
        properties = {"label": GLib.Variant("s", label.replace("_", "__"))}
        if callback is None:  # a reading, not something to do
            properties["enabled"] = GLib.Variant("b", False)
        return properties

    def _click(self, n, event):
        if event == "clicked" and 0 < n <= len(self.items) and self.items[n - 1][1]:
            self.items[n - 1][1]()

    def _menu_call(self, _bus, _sender, _path, _iface, method, args, invocation):
        args = args.unpack()
        ids = range(len(self.items) + 1)
        reply = None
        if method == "GetLayout":
            children = []
            if args[0] == 0 and args[1] != 0:
                children = [GLib.Variant("(ia{sv}av)", (n, self._item_props(n), [])) for n in ids[1:]]
            node = args[0] if args[0] in ids else 0
            reply = GLib.Variant("(u(ia{sv}av))",
                                 (self.revision, (node, self._item_props(node), children)))
        elif method == "GetGroupProperties":
            reply = GLib.Variant("(a(ia{sv}))", (
                [(n, self._item_props(n)) for n in (args[0] or ids) if n in ids],))
        elif method == "GetProperty":
            value = self._item_props(args[0]).get(args[1]) if args[0] in ids else None
            reply = GLib.Variant("(v)", (value or GLib.Variant("s", ""),))
        elif method == "AboutToShow":
            reply = GLib.Variant("(b)", (False,))
        elif method == "AboutToShowGroup":
            reply = GLib.Variant("(aiai)", ([], []))
        elif method == "EventGroup":
            reply = GLib.Variant("(ai)", ([],))
        invocation.return_value(reply)
        if method == "Event":
            self._click(args[0], args[1])
        elif method == "EventGroup":
            for n, event, _data, _time in args[0]:
                self._click(n, event)
