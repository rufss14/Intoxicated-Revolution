#!/usr/bin/env python3
"""Desktop app for Intoxicated. Instance logic lives in intoxicated.py and roblox_data.py."""
import os
import datetime
import shutil
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

try:
    from gi.repository.GioUnix import DesktopAppInfo
except ImportError:  # GLib before 2.80
    DesktopAppInfo = Gio.DesktopAppInfo

import desktop
import intoxicated as core
import macro_data
import report
import nightcap
import roblox_data
import sober
import studio
import theme
import tuck
from theme import COLOURS
from tray import Tray

APP_ID = "org.intoxicated.Intoxicated"
APP_NAME = "Intoxicated Revolution"
LINK_TYPES = ("x-scheme-handler/roblox", "x-scheme-handler/roblox-player")
NAME_HELP = "Use letters, digits, - or _ (32 at most), starting with a letter or digit."
NORMAL_USE = 10  # seconds after the user's last input in which a stop is no surprise
STILL = 60  # seconds without any change before a picture counts as frozen


# mode -> (name, one line about it, icon)
MODES = {
    "window": ("Normal Window", "Opens on your screen, like any game", "crop_square"),
    "tuck": ("Tucked Away", "Hidden, and as smooth as a window", "move_to_inbox"),
    "desktop": ("Hidden Desktop", "Its own mouse and keyboard, out of your way",
                "desktop_windows"),
    "macro": ("With Revolution Macro", "A hidden desktop, with the macro on it", "smart_toy"),
}


SORT_NAMES = {"name": "By Name", "recent": "Last Played First", "running": "Running First"}


def duration(seconds):
    minutes = int(seconds) // 60
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def size(count):
    return GLib.format_size(count)


def set_colour(dot, colour):
    for name in COLOURS:
        dot.remove_css_class(f"c-{name}")
    dot.set_visible(colour in COLOURS)
    if colour in COLOURS:
        dot.add_css_class(f"c-{colour}")


def install_hint(package):
    for tool, command in (("pacman", "sudo pacman -S"), ("apt", "sudo apt install"),
                          ("dnf", "sudo dnf install"), ("zypper", "sudo zypper install")):
        if shutil.which(tool):
            return f"{command} {package}"
    return f"Install the package {package}"


def desktop_hint():
    """How to install what separate desktops still need, or "" if everything is there."""
    tools = desktop.TOOLS | {"vncviewer": "tigervnc"}
    missing = [tool for tool in tools if not shutil.which(tool)]
    if missing and shutil.which("pacman"):
        return install_hint(" ".join(tools[tool] for tool in missing))
    # Other distributions name these packages differently, so name the programs instead.
    return f"Install {', '.join(missing)}" if missing else ""


class Data:
    """One instance's state as shown on screen."""

    accounts = {}  # file -> (mtime, account); the file is large and rarely changes

    def __init__(self, inst, busy, previous):
        self.inst, self.name, self.busy = inst, inst.name, busy
        self.pid, self.ready, self.meta = inst.pid, inst.ready, inst.meta
        self.runtime = inst.runtime
        self.desktop = desktop.running(inst)
        self.macro_open = self.desktop and core.macro_running(inst)
        self.playing = self.desktop and desktop.lock_active(inst)  # Revolution Macro is playing
        self.macro_text = ""  # what the macro did in this session
        self.still = 0  # seconds since the picture last changed
        self.account = self.read_account(inst)
        self.usage = roblox_data.usage(self.pid) if self.pid else None
        self.time = time.monotonic()
        self.cpu = None
        if self.usage and previous and previous.usage and previous.pid == self.pid:
            elapsed = max(self.time - previous.time, 0.1)
            self.cpu = max(0, self.usage[0] - previous.usage[0]) / elapsed / os.cpu_count() * 100

    @classmethod
    def read_account(cls, inst):
        path = inst.app_data / "LocalStorage/appStorage.json"
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            return None
        if cls.accounts.get(path, (None,))[0] != mtime:
            cls.accounts[path] = mtime, roblox_data.account(inst.app_data)
        return cls.accounts[path][1]

    @property
    def account_names(self):
        """(main name, second name or "")"""
        if not self.account:
            return "Not logged in", ""
        display, username = self.account["display"], self.account["username"]
        return (f"@{username}", "") if display == username else (display, f"@{username}")

    @property
    def account_text(self):
        name, second = self.account_names
        return f"{name} ({second})" if second else name

    @property
    def desktop_left_open(self):
        return self.desktop and not self.pid and not self.busy

    @property
    def status(self):
        """(text, style class)"""
        if self.busy:
            return self.busy, "accent"
        if self.playing and self.pid and self.still >= STILL:
            return f"Picture frozen for {duration(self.still)}", "warning"
        if self.pid:
            return "Macro playing" if self.playing else "Running", "success"
        if self.meta["unexpected"]:
            return "Closed unexpectedly", "error"
        if not self.ready:
            return "Needs setup", "warning"
        return "Ready", "dim-label"

    @property
    def usage_text(self):
        if not self.pid:
            return ""
        parts = []
        if self.cpu is not None:
            parts.append(f"{self.cpu:.0f}% CPU")
        if self.usage:
            parts.append(size(self.usage[1]))
        if self.meta["session_open"]:
            parts.append(duration(time.time() - self.meta["last_started"]))
        return " · ".join(parts)


class Avatars:
    """Loads avatar pictures one at a time in the background."""

    def __init__(self, on_loaded):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.textures, self.retry, self.on_loaded = {}, {}, on_loaded

    def get(self, account, enabled):
        if not enabled or not account:
            return None
        user_id = account["id"]
        if user_id not in self.textures and time.monotonic() >= self.retry.get(user_id, 0):
            self.retry[user_id] = time.monotonic() + 600
            self.pool.submit(self.load, user_id)
        return self.textures.get(user_id)

    def load(self, user_id):
        path = roblox_data.avatar_file(user_id)
        try:
            if not roblox_data.avatar_is_fresh(path):
                roblox_data.fetch_avatar(user_id)
        except Exception as e:  # offline or refused: an old picture or initials will do
            print(f"intoxicated: avatar not updated: {type(e).__name__}", file=sys.stderr)
        try:
            texture = Gdk.Texture.new_from_filename(str(path))
        except GLib.Error:
            return
        GLib.idle_add(self.loaded, user_id, texture)

    def loaded(self, user_id, texture):
        self.textures[user_id] = texture
        self.on_loaded()


class Previews:
    """Fetches live pictures of hidden desktops, one background thread for each."""

    def __init__(self, on_loaded):
        self.on_loaded = on_loaded
        self.wanted = {}  # name -> (times to halve the size, seconds between pictures)
        self.threads, self.unshown = {}, set()
        self.textures, self.seen, self.told = {}, {}, set()
        self.hidden = set()  # watched for freezing, without showing the picture

    def update(self, data, wanted, show=True):
        """Set how to fetch pictures, or None to stop. Sets data.still from the ones so far."""
        name = data.name
        if show:
            self.hidden.discard(name)
        else:
            self.hidden.add(name)
            self.textures.pop(name, None)
        if not data.desktop or not wanted:
            for kept in (self.wanted, self.textures, self.seen):
                kept.pop(name, None)
        else:
            self.wanted[name] = wanted
            thread = self.threads.get(name)
            if not thread or not thread.is_alive():
                self.threads[name] = thread = threading.Thread(target=self.fetch, args=(data.inst,),
                                                               daemon=True)
                thread.start()
        if not data.pid:
            self.seen.pop(name, None)
        elif name in self.seen:
            _, changed, last = self.seen[name]
            data.still = last - changed

    def fetch(self, inst):
        name, source = inst.name, None
        while wanted := self.wanted.get(name):
            halvings, interval = wanted
            started = time.monotonic()
            try:
                source = source or desktop.Preview(inst)
                picture = source.read(halvings)
            except OSError:  # starting, closing, or opened by an older version
                if source:
                    source.close()
                source, interval = None, 1
            else:
                if name not in self.unshown:  # else the app is busy: skip this one
                    self.unshown.add(name)
                    GLib.idle_add(self.loaded, name, picture, zlib.crc32(picture[3]))
            # In short steps, so opening a page speeds it up at once.
            while (self.wanted.get(name) == wanted
                   and (left := started + interval - time.monotonic()) > 0):
                time.sleep(min(left, 0.2))
        if source:
            source.close()

    def loaded(self, name, picture, mark):
        self.unshown.discard(name)
        if name not in self.wanted:
            return
        width, height, stride, pixels = picture
        now, before = time.monotonic(), self.seen.get(name)
        same = before and before[0] == mark
        self.seen[name] = mark, before[1] if same else now, now
        if name in self.hidden:
            return
        if same and name in self.textures:
            return
        self.textures[name] = Gdk.MemoryTexture.new(
            width, height, Gdk.MemoryFormat.B8G8R8X8, GLib.Bytes.new(pixels), stride)
        self.on_loaded(name)


def preview_button(window, name, width, height):
    """Return (button, picture): a live picture that opens the desktop when clicked."""
    picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, width_request=width,
                          height_request=height, can_shrink=True,
                          alternative_text=f"Live picture of {name}'s desktop")
    # A picture asks for its full size, which would make its card as wide as the window.
    child = Adw.Clamp(child=picture, maximum_size=width) if width > 0 else picture
    button = Gtk.Button(child=child, css_classes=["flat", "preview"],
                        overflow=Gtk.Overflow.HIDDEN, tooltip_text="Show Bigger")
    button.connect("clicked", lambda *_: window.enlarge(name))
    return button, picture


class PlayButton(Adw.Bin):
    """Play or Stop, with the other ways to start and control an instance behind the arrow."""

    def __init__(self, window, **kwargs):
        super().__init__(**kwargs)
        self.window, self.data = window, None
        self.content = Adw.ButtonContent()
        self.button = Adw.SplitButton(child=self.content, dropdown_tooltip="More Ways to Play")
        self.set_child(self.button)
        self.button.connect("clicked", lambda *_: window.toggle(self.data.name))
        self.group, menu = Gio.SimpleActionGroup(), Gio.Menu()

        def work(label, func, *args):
            return lambda: window.work(self.data.name, label, func, *args)
        for section in (
                (("normal", "Play in a Normal Window",
                  work("Starting…", core.play, "window")),
                 ("tucked", "Play Tucked Away", work("Starting…", core.play, "tuck")),
                 ("separate", "Play on a Hidden Desktop",
                  work("Starting…", core.play, "desktop")),
                 ("with-macro", "Play with Revolution Macro",
                  work("Starting…", core.play, "macro")),
                 ("link", "Join with a Link…", lambda: window.ask_link(self.data.name))),
                (("view", "View Desktop", lambda: window.view_desktop(self.data.name)),
                 ("view-macro", "View Macro", work("Opening macro…", core.view_desktop, "side")),
                 ("macro", "Start Revolution Macro", work("Starting macro…", core.start_macro)),
                 ("window", "Show or Hide the Window", lambda: window.toggle_window(self.data.name))),
                (("mute", "Mute Game", lambda: window.set_muted(self.data.name, True)),
                 ("unmute", "Unmute Game", lambda: window.set_muted(self.data.name, False))),
                (("restart", "Restart Game", work("Restarting…", core.restart)),
                 ("stop-all", "Stop Game and Desktop…",
                  lambda: window.ask_stop_desktops([self.data.name])))):
            part = Gio.Menu()
            for key, label, callback in section:
                action = Gio.SimpleAction(name=key)
                action.connect("activate", lambda *_, c=callback: c())
                self.group.add_action(action)
                item = Gio.MenuItem.new(label, f"play.{key}")
                item.set_attribute_value("hidden-when", GLib.Variant("s", "action-disabled"))
                part.append_item(item)
            menu.append_section(None, part)
        join = Gio.SimpleAction(name="join", parameter_type=GLib.VariantType("s"))
        join.connect("activate", lambda _, title: window.join(
            self.data.name, self.data.meta["links"].get(title.get_string(), "")))
        self.group.add_action(join)
        self.links_menu, self.shown_links = Gio.Menu(), []
        menu.insert_section(1, "Saved Links", self.links_menu)
        self.insert_action_group("play", self.group)
        self.button.set_menu_model(menu)

    def update_menu(self, data):
        idle, running = not data.pid and not data.busy, bool(data.pid) and not data.busy
        able, macro = not self.window.hint, core.macro_installed()
        links = sorted(data.meta["links"])
        if links != self.shown_links:
            self.shown_links = links
            self.links_menu.remove_all()
            for title in links:
                item = Gio.MenuItem.new(title.replace("_", "__"), None)  # _ marks a shortcut key
                item.set_action_and_target_value("play.join", GLib.Variant("s", title))
                self.links_menu.append_item(item)
        self.group.lookup_action("join").set_enabled(not data.busy)
        for key, enabled in (
                ("normal", idle and not data.desktop), ("separate", idle and able),
                ("with-macro", idle and able and macro),
                ("tucked", idle and not data.desktop and tuck.available()),
                ("window", running and core.mode(data.meta) == "tuck" and tuck.available()),
                ("link", not data.busy),
                ("view", data.desktop and not data.busy),
                ("view-macro", data.desktop and not data.busy and data.macro_open),
                ("macro", running and data.desktop and macro and not data.macro_open),
                ("mute", running and not data.meta["muted"]),
                ("unmute", running and data.meta["muted"]),
                ("restart", running), ("stop-all", data.desktop and not data.busy)):
            self.group.lookup_action(key).set_enabled(bool(enabled))

    def update(self, data):
        self.data = data
        running = bool(data.pid)
        self.content.set_label("Stop" if running else "Play")
        self.content.set_icon_name("media-playback-stop-symbolic" if running
                                   else "media-playback-start-symbolic")
        how = "" if running else f" · {MODES[core.mode(data.meta)][0]}"
        self.button.set_tooltip_text(f"{'Stop' if running else 'Start'} {data.name}{how}")
        self.update_menu(data)
        self.set_sensitive(not data.busy)
        (self.button.remove_css_class if running else self.button.add_css_class)("suggested-action")


# title -> (icon, name, what it does, what it is for, what to watch out for)
HELP = (
    ("Ways to Play", (
        ("crop_square", "Normal Window", "The game opens on your screen.",
         "Use it for the account you are playing yourself.",
         "It takes your mouse and keyboard, like any game."),
        ("move_to_inbox", "Tucked Away", "The same window, sent to a hidden Hyprland workspace. "
         "The button on the card brings it back.",
         "Use it for other accounts that should stay logged in and run smoothly.",
         "Hyprland only. It shares your mouse and keyboard when shown. The first start stays on "
         "screen, so that you can log in."),
        ("desktop_windows", "Hidden Desktop", "The game gets a screen, pointer and keyboard of "
         "its own. View shows it in a window.",
         "Use it when nothing the game does may reach your own desktop.",
         "View is a remote picture: less smooth than a window, and turning the camera is awkward. "
         "F8 in View has full screen. A higher frame rate limit also makes View smoother."),
        ("smart_toy", "With Revolution Macro", "A hidden desktop with the macro on it. Press Start "
         "in the macro's window, and it opens the game itself.",
         "Use it to let the macro play while you use your computer.",
         "Your input to the game is blocked while it plays; F1 to F3 still work. Roblox may "
         "moderate accounts that use macros."),
        ("add_link", "Join with a Link", "Starts straight into a game or private server.",
         "Save a link under a name, and it appears behind the arrow beside Play.",
         "Anyone with a private server link can join, so keep it to yourself."),
        ("play_arrow", "Start All", "Starts every instance shown, one after another.",
         "Choose a group first to start only its instances.",
         "Preferences sets the wait between starts. Only one Sober can run at a time."),
    )),
    ("Nightcap or Sober", (
        ("sports_esports", "Nightcap", "Runs any number of games at once.",
         "Use it unless you have a reason not to.", "Each program keeps a login of its own."),
        ("science", "Sober", "Runs one game at a time.",
         "For an account whose login is already in Sober.",
         "Unstable here: with two, one crashes after a few minutes."),
    )),
)
SHORTCUTS = (("Ctrl+N", "New instance"), ("Ctrl+F", "Search"), ("Ctrl+A", "Select all shown"),
             ("Escape", "Clear the search, or leave selection"), ("Ctrl+,", "Preferences"),
             ("F1", "This page"), ("Ctrl+Q", "Quit"))
PROBLEMS = (
    ("Missing textures or slow loading", "Clear Cache, on the instance's page."),
    ("Roblox is broken in one instance", "Re-copy Roblox Files. The login is kept."),
    ("Stuck at 60 FPS", "Raise the frame rate limit, then check the processor limit."),
    ("Settings are greyed out", "Stop the instance, and its hidden desktop if it has one."),
    ("Something else", "Report Problem saves the logs in one file. Nothing is sent."),
)


class HelpPage(Adw.NavigationPage):
    def __init__(self):
        super().__init__(title="Help", tag="help")
        page = studio.Page(width=780)
        for title, entries in HELP:
            cards = []
            for symbol, name, does, use, watch in entries:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                               css_classes=["field-tile"])
                head = Gtk.Box(spacing=10)
                badge = studio.Badge(symbol)
                badge.set_on(True)
                head.append(badge)
                head.append(studio.label(name, "readout", wrap=True))
                card.append(head)
                card.append(studio.label(does, "strong", wrap=True))
                card.append(studio.label(use, wrap=True))
                card.append(studio.label(watch, "dim", "caption", wrap=True))
                cards.append(card)
            page.append(studio.Group(title, studio.tiles(*cards, min_tile=300, max_columns=2)))
        for title, rows in (("Keyboard", SHORTCUTS), ("When Something Goes Wrong", PROBLEMS)):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                           css_classes=["field-tile"])
            for first, second in rows:
                row = Adw.WrapBox(child_spacing=12, line_spacing=2)
                row.append(studio.label(first, "strong", wrap=True))
                row.append(studio.label(second, "dim", wrap=True))
                tile.append(row)
            page.append(studio.Group(title, tile))
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)


class PreferencesPage(Adw.NavigationPage):
    def __init__(self, window):
        super().__init__(title="Preferences")
        self.window = window
        prefs = window.prefs
        page = studio.Page()
        delay = studio.SliderTile(
            "Delay between launches", prefs["launch_delay"], 60, 1,
            lambda v: f"{v} s", lambda v: window.set_prefs(launch_delay=v), symbol="timer")
        switches = []
        for key, title, subtitle, symbol in (
                ("tray", "Tray icon", "Closing the window keeps Intoxicated in the tray",
                 "dock_to_bottom"),
                ("notifications", "Notifications", "Tell me when an instance or macro stops unexpectedly",
                 "notifications"),
                ("previews", "Live previews", "Show a small picture of each hidden desktop",
                 "visibility"),
                ("avatars", "Avatar pictures",
                 "Sends each account's user ID to Roblox to download its picture", "face")):
            tile = studio.SwitchTile(title, subtitle, symbol, prefs[key])
            tile.connect("notify::active",
                         lambda r, _, k=key: window.set_prefs(**{k: r.get_active()}))
            switches.append(tile)
        links = studio.SwitchTile("Open Roblox links",
                                  "Choose an instance when you press Play on the Roblox website",
                                  "link", links_enabled())

        def toggle_links(row, _):
            if row.get_active() == links_enabled():
                return
            try:
                enable_links() if row.get_active() else restore_links()
            except (core.Error, GLib.Error) as e:
                row.set_active(links_enabled())
                window.show_error(getattr(e, "message", None) or e)

        links.connect("notify::active", toggle_links)
        switches.append(links)
        page.append(studio.Group("General", studio.tiles(*switches, min_tile=240, max_columns=2),
                                 delay))
        self.groups = page.append(studio.Group(
            "Groups", description="To make one, select instances and press Save as Group."))
        self.group_tiles = studio.tiles(min_tile=320, max_columns=2)
        self.groups.append(self.group_tiles)
        self.build_groups()
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

    def build_groups(self):
        while child := self.group_tiles.get_first_child():
            self.group_tiles.remove(child)
        saved = self.window.prefs["groups"]
        self.groups.set_visible(bool(saved))
        for name, members in sorted(saved.items()):
            card = studio.FieldTile("Group name", name,
                                    lambda new, old=name: self.rename(old, new), max_length=40)
            chips = Adw.WrapBox(child_spacing=6, line_spacing=6)
            for instance in self.window.data:
                chip = Gtk.ToggleButton(label=instance, css_classes=["chip"],
                                        active=instance in members)
                chip.connect("toggled",
                             lambda b, g=name, i=instance: self.member(g, i, b.get_active()))
                chips.append(chip)
            card.append(chips)
            card.append(studio.ActionTile(
                "Remove Group", "The instances are kept", "delete",
                lambda g=name: self.remove_group(g), confirm=True, danger=True, arrow=False))
            self.group_tiles.append(card)

    def save(self, groups):
        self.window.set_prefs(groups=groups)

    def rename(self, old, new):
        groups = self.window.prefs["groups"]
        if new and new not in groups and old in groups:
            self.save({new if g == old else g: m for g, m in groups.items()})
        # Also when refused, to show the name it still has.
        GLib.idle_add(self.build_groups)

    def member(self, group, instance, on):
        groups = self.window.prefs["groups"]
        members = [m for m in groups.get(group, []) if m != instance]
        self.save(groups | {group: sorted([*members, instance]) if on else members})

    def remove_group(self, name):
        self.save({g: m for g, m in self.window.prefs["groups"].items() if g != name})
        self.build_groups()


def when(timestamp):
    return GLib.DateTime.new_from_unix_local(timestamp).format("%x") if timestamp else ""


def pill(text, callback, *classes):
    button = Gtk.Button(label=text, css_classes=["pill", *classes])
    button.connect("clicked", lambda *_: callback())
    return button


def field(title, child):
    """Any control on a card of its own."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["field-tile"])
    box.append(studio.label(title, "strong"))
    box.append(child)
    return box


def dependency_tile(name, command):
    """A program that is installed, or the command that installs it. Pressing copies that."""
    tile = studio.ActionTile(name, command or "Installed", "warning" if command else "check",
                             arrow=False)
    if command.startswith(("sudo ", "flatpak ", "yay ")):
        tile.row.append(studio.icon("content_copy"))
        tile.set_tooltip_text("Copy Command")
        tile.callback = lambda: tile.get_clipboard().set(command)
    else:
        tile.set_can_target(False)
        tile.set_focusable(False)
    return tile


class Card(Gtk.Box):
    def __init__(self, window, name):
        super().__init__(css_classes=["instance-card"], focusable=True,
                         accessible_role=Gtk.AccessibleRole.GROUP)
        self.name, self.shown_state, self.pinned = name, None, False
        click = Gtk.GestureClick()  # the card's own buttons take their clicks first
        click.connect("released", lambda gesture, n, x, y: window.card_activated(self)
                      if self.contains(x, y) else None)
        self.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.pressed, window)
        self.add_controller(keys)
        self.update_property([Gtk.AccessibleProperty.LABEL], [name])
        self.avatar = studio.Avatar(72)
        self.preview, self.picture = preview_button(window, name, 200, 112)
        self.image = Gtk.Stack(margin_bottom=6, vhomogeneous=False, hhomogeneous=False,
                               transition_type=Gtk.StackTransitionType.CROSSFADE,
                                   transition_duration=400)
        self.preview.set_halign(Gtk.Align.CENTER)
        self.image.add_child(self.avatar)
        self.image.add_child(self.preview)
        self.title = studio.label(name, "heading-black", max_width_chars=16)
        self.dot = Gtk.Box(css_classes=["dot"], valign=Gtk.Align.CENTER)
        heading = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        heading.append(self.dot)
        heading.append(self.title)
        self.mode, self.shown_mode = Gtk.Box(), None
        heading.append(self.mode)
        self.account = Gtk.Label(css_classes=["dim"], ellipsize=Pango.EllipsizeMode.END)
        self.status = Gtk.Label()
        self.usage = Gtk.Label(css_classes=["caption", "dim", "numeric"],
                               ellipsize=Pango.EllipsizeMode.END)
        self.button = PlayButton(window)
        self.view = Gtk.Button(child=studio.icon("desktop_windows"), css_classes=["circular"],
                               valign=Gtk.Align.CENTER, tooltip_text=f"View {name}'s Desktop")
        self.view.connect("clicked", lambda *_: window.view_desktop(name))
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, margin_top=10)
        buttons.append(self.button)
        buttons.append(self.view)
        self.unhide = Gtk.Button(child=studio.icon("move_to_inbox"), css_classes=["circular"],
                                 valign=Gtk.Align.CENTER,
                                 tooltip_text=f"Show or Hide {name}'s Window")
        self.unhide.connect("clicked", lambda *_: window.toggle_window(name))
        buttons.append(self.unhide)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for w in (self.image, heading, self.account, self.status, self.usage, buttons):
            box.append(w)
        self.check = Gtk.CheckButton(halign=Gtk.Align.END, valign=Gtk.Align.START, visible=False,
                                     tooltip_text=f"Select {name}")
        self.check.connect("toggled", lambda *_: window.selection_changed())
        self.pin = Gtk.ToggleButton(child=studio.icon("keep"), css_classes=["flat", "circular", "pin"],
                                    halign=Gtk.Align.START, valign=Gtk.Align.START,
                                    tooltip_text=f"Keep {name} at the Top")
        self.pin.connect("toggled", lambda b: window.set_pinned(name, b.get_active()))
        overlay = Gtk.Overlay(child=box, css_classes=["tile", "instance"], width_request=220,
                              hexpand=True)
        overlay.add_overlay(self.check)
        overlay.add_overlay(self.pin)
        self.frame = overlay
        self.append(overlay)

    def pressed(self, _keys, key, _code, _state, window):
        # Only for the card itself, not for a button inside it that has the focus.
        if self.is_focus() and key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            window.card_activated(self)
            return True
        return False

    def update(self, data, texture):
        window = self.button.window
        last = data.meta["last_started"]
        note = (data.usage_text or ("Desktop still open" if data.desktop_left_open else "")
                or data.meta["notes"] or (f"Last played {when(last)}" if last else " "))
        # Most refreshes change nothing, and setting the same again still costs.
        state = (data.status, data.account_text, note, bool(data.pid), data.busy, data.desktop,
                 data.meta, texture, window.hint)
        preview = window.previews.textures.get(self.name)
        self.pinned = data.meta["pinned"]
        self.pin.set_active(self.pinned)
        self.show_preview(preview)
        self.button.data = data
        if state == self.shown_state:
            return
        self.shown_state = state
        running = bool(data.pid)
        studio.set_class(self.frame, "on", running)
        self.avatar.update(data.account["display"] if data.account else data.name, texture, running)
        self.account.set_label(data.account_text)
        text, style = data.status
        if self.status.get_label() != "● " + text:
            self.status.set_label("● " + text)
            studio.fade_in(self.status)
        self.status.set_css_classes(["status", style])
        self.usage.set_label(note)
        self.button.update(data)
        self.view.set_visible(data.desktop)
        self.view.set_sensitive(not data.busy)
        mode = core.mode(data.meta)
        self.unhide.set_visible(running and mode == "tuck" and tuck.available())
        if mode != self.shown_mode:
            self.shown_mode = mode
            while child := self.mode.get_first_child():
                self.mode.remove(child)
            symbol = studio.icon(MODES[mode][2], "small")
            symbol.set_tooltip_text(f"Play starts it: {MODES[mode][0]}")
            symbol.add_css_class("dim")
            if mode != "window":  # the usual one needs no mark
                self.mode.append(symbol)
        # Long names are cut off on the card, and usage figures take the place of notes.
        self.set_tooltip_text("\n".join(filter(None, (data.name, data.account_text,
                                                      data.meta["notes"]))))
        set_colour(self.dot, data.meta["colour"])

    def show_preview(self, texture):
        self.picture.set_paintable(texture)
        self.image.set_visible_child(self.preview if texture else self.avatar)


class ColourPicker(Gtk.Box):
    def __init__(self, colour, on_change=None):
        super().__init__(valign=Gtk.Align.CENTER)
        swatches = Adw.WrapBox(child_spacing=8, line_spacing=8, hexpand=True)  # narrow windows
        self.append(swatches)
        self.colour = colour
        first = None
        for name in ("", *COLOURS):
            button = Gtk.ToggleButton(css_classes=["swatch", f"c-{name}" if name else "none"],
                                      valign=Gtk.Align.CENTER, active=name == colour,
                                      tooltip_text=name.capitalize() or "No colour")
            first = first or button
            if button is not first:
                button.set_group(first)
            button.connect("toggled", self.toggled, name, on_change)
            swatches.append(button)

    def toggled(self, button, name, on_change):
        if button.get_active() and name != self.colour:
            self.colour = name
            if on_change:
                on_change(name)


class InstancePage(Adw.NavigationPage):
    def __init__(self, window, data):
        super().__init__(title=data.name)
        self.window, self.name, self.inst, self.data = window, data.name, data.inst, data
        self.problem_rows = []
        self.shown_problems = self.shown_links = None
        self.disk_text, self.was_busy = "…", False
        self.syncing = False  # True while a control is changed by the app, not the user

        actions = Gio.SimpleActionGroup()
        self.stopped_actions = []
        for key, needs_stop, callback in (
                ("rename", True, lambda *_: window.ask_name(
                    f"Rename {self.name}", "Rename", self.name,
                    lambda new: window.work(self.name, "Renaming…", core.rename, new, then=new))),
                ("duplicate", False, lambda *_: window.ask_name(
                    f"Duplicate {self.name}", "Duplicate", "",
                    lambda new: window.work(self.name, "Copying…", core.duplicate, new,
                                            message=f"{new} created. Start it to log in"),
                    "Settings are copied. The login is not.")),
                ("folder", False, lambda *_: window.open_path(self.inst.home)),
                ("report", False, lambda *_: window.ask_report(self.name)),
                ("copy-macro", False, lambda *_: window.choose_macro_target(self.name)),
                ("screenshot", False, lambda *_: window.save_shot(self.name)),
                ("delete", True, lambda *_: window.ask_delete(self.name))):
            action = Gio.SimpleAction(name=key)
            action.connect("activate", callback)
            actions.add_action(action)
            if needs_stop:
                self.stopped_actions.append(action)
            if key == "screenshot":
                self.shot_action = action
            elif key == "copy-macro":
                self.copy_action = action
        self.insert_action_group("page", actions)

        page = studio.Page()
        for widget in (self.build_overview(), self.build_problems(), self.build_desktop(data),
                       self.build_macro(data),
                       self.build_sound(data), self.build_settings(data),
                       self.build_performance(data), self.build_activity(), self.build_details(data),
                       self.build_repair()):
            page.append(widget)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.update(data)
        self.remeasure()

    def build_overview(self):
        self.avatar = studio.Avatar(56)
        self.stage = studio.Stage(self.avatar)
        self.button = PlayButton(self.window)
        self.stage.actions.append(self.button)
        return self.stage

    def build_problems(self):
        self.problems = studio.Group("Last Session")
        self.problems.set_visible(False)
        studio.fading(self.problems)
        self.problem_tiles = studio.tiles(min_tile=300, max_columns=1)
        self.problems.append(self.problem_tiles)
        return self.problems

    def build_desktop(self, data):
        self.desktop_group = group = studio.Group("Screen")
        self.preview, self.picture = preview_button(self.window, self.name, -1, 260)
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        hide = Gtk.Button(child=studio.icon("close"), tooltip_text="Hide Preview",
                          css_classes=["osd", "circular"], halign=Gtk.Align.END,
                          valign=Gtk.Align.START, margin_top=8, margin_end=8)
        hide.connect("clicked", lambda *_: self.save(preview=False))
        self.preview_row = Gtk.Overlay(child=self.preview, visible=False)
        self.preview_row.add_overlay(hide)
        studio.fading(self.preview_row)

        # Only what this computer has, and what is already chosen.
        have = {"tuck": tuck.available(), "macro": core.macro_installed()}
        self.modes = [m for m in core.MODES if have.get(m, True) or m == core.mode(data.meta)]
        self.how = studio.ChoiceDeck("How Play starts it", [MODES[m] for m in self.modes],
                                     self.modes.index(core.mode(data.meta)))
        # Greyed out on their own when programs are missing.
        self.hidden_ways = [b for m, b in zip(self.modes, self.how.buttons)
                            if m in ("desktop", "macro")]
        self.desktop = self.hidden_ways[0]
        self.how.connect("notify::selected", self.change_mode)
        self.tucked = studio.ActionTile("Show or Hide the Window", "It runs on a hidden workspace",
                                        "move_to_inbox",
                                        lambda: self.window.toggle_window(self.name), arrow=False)
        self.view_button = studio.ActionTile("View", "", "visibility",
                                             lambda: self.window.view_desktop(self.name))
        self.stop_button = studio.ActionTile(
            "Stop Desktop", "Closes everything on it", "stop",
            lambda: self.window.ask_stop_desktops([self.name]), danger=True, arrow=False)
        self.show_button = studio.ActionTile("Show Preview", "A live picture of it", "visibility",
                                             lambda: self.save(preview=True), arrow=False)
        self.desktop_row = studio.tiles(self.view_button, self.stop_button, self.show_button,
                                        self.tucked)
        self.needed_row, self.shown_hint = None, ""
        for part in (self.desktop_row, self.tucked):
            studio.fading(part)

        self.runtime = studio.ChoiceDeck(
            "Run with", [(p.NAME, "Any number at once" if p is nightcap else "Unstable, one at once",
                          "sports_esports" if p is nightcap else "science")
                         for p in core.RUNTIMES.values()], [*core.RUNTIMES].index(data.runtime))
        self.runtime.connect("notify::selected", self.change_runtime)
        self.size = studio.ChoiceDeck(
            "Desktop size", [(s.replace("x", " × "), "Sharpest" if n == 0 else "Lighter", "monitor")
                             for n, s in enumerate(desktop.MAIN_SIZES)],
            desktop.MAIN_SIZES[1:].count(data.meta["desktop_size"]),
            subtitle="The macro may not recognise the game on the smaller one")
        self.size.connect("notify::selected", lambda r, _: self.save(
            desktop_size=desktop.MAIN_SIZES[r.get_selected()]))
        for widget in (self.preview_row, self.how, self.desktop_row, self.runtime, self.size):
            group.append(widget)
        return group

    def build_macro(self, data):
        self.macro_mode = studio.SwitchTile(
            "Macro performance mode", "Lowest graphics and 30 FPS, the most the macro looks at. "
            "Turn it off if the macro misses things", "speed", data.meta["macro_mode"])
        self.macro_mode.connect("notify::active", self.toggle_macro_mode)
        self.session = studio.ActionTile("Macro session", "", "description", arrow=False)
        self.session.set_can_target(False)
        self.session.set_focusable(False)
        self.macro_button = studio.ActionTile(
            "View Macro", "Opens the macro's window", "visibility",
            lambda: self.window.work(self.name, "Opening macro…", core.view_desktop, "side"))
        self.copy_tile = studio.ActionTile("Copy Macro Settings To…", "Another instance",
                                           "content_copy")
        self.copy_tile.set_action_name("page.copy-macro")
        self.macro_group = studio.Group(
            "Revolution Macro", self.session,
            studio.tiles(self.macro_button, self.copy_tile, min_tile=240, max_columns=2),
            self.macro_mode, description="While it plays, your input to the game is blocked. "
            "Roblox may moderate accounts that use macros.")
        return self.macro_group

    def build_sound(self, data):
        self.volume = studio.SliderTile(
            "Game volume", data.meta["volume"], 100, 5, lambda v: f"{v}%",
            lambda v: self.window.set_volume(self.name, v), symbol="volume_up")
        self.mute = studio.SwitchTile("Mute", "Silence only this game", "volume_off",
                                      data.meta["muted"])
        self.mute.connect("notify::active", self.toggle_mute)
        return studio.Group("Sound", studio.tiles(self.volume, self.mute, min_tile=260,
                                                  max_columns=2))

    def build_settings(self, data):
        self.apply_all = Gtk.Button(
            label="Apply to All…", valign=Gtk.Align.CENTER, css_classes=["flat"],
            tooltip_text="Copy these settings to every other instance")
        self.apply_all.connect("clicked", lambda *_: self.ask_apply_all())
        self.settings_group = group = studio.Group("Graphics", suffix=self.apply_all)
        self.fps_values = sorted({*roblox_data.FPS_CHOICES, self.inst.fps})  # keep a custom value
        self.fps_row = studio.ChoiceDeck(
            "Frame rate limit",
            [(f"{60 if v == -1 else v} FPS", "Default" if v == -1 else "", "speed")
             for v in self.fps_values], self.fps_values.index(self.inst.fps), chips=True,
            subtitle="Roblox's own setting, also in its in-game menu")
        self.fps_row.connect("notify::selected", self.change_fps)
        group.append(self.fps_row)
        quality = self.inst.quality
        self.quality = studio.SliderTile(
            "Graphics quality", quality or 0, max(10, quality or 0), 1,
            lambda v: "Automatic" if v == 0 else f"Level {v}",
            lambda v: self.window.attempt(lambda: self.inst.apply_quality(v)), symbol="hd")
        self.quality.set_visible(quality is not None)
        group.append(self.quality)
        self.sober_rows, self.graphics_row, self.config_error = [], None, ""
        if data.runtime == "sober":  # Nightcap has a settings window of its own
            self.build_sober_settings(group)
        return group

    def build_sober_settings(self, group):
        try:
            config = sober.read_config(self.inst.home / sober.CONFIG)
        except sober.ConfigError as e:
            config, self.config_error = {}, str(e)
        switches = []
        for key, title, subtitle, default, choices in sober.SETTINGS:
            value = config.get(key, default)
            if choices:
                values = [c[0] for c in choices]
                row = studio.ChoiceDeck(title, [(c[1], "", "tune") for c in choices],
                                        values.index(value) if value in values else 0,
                                        chips=True, subtitle=subtitle)
                row.connect("notify::selected",
                            lambda r, _, k=key, v=values: self.set_option(k, v[r.get_selected()]))
                group.append(row)
            else:
                row = studio.SwitchTile(title, subtitle, "tune", value is True)
                row.connect("notify::active", lambda r, _, k=key: self.set_option(k, r.get_active()))
                switches.append(row)
            if key == "graphics_optimization_mode":
                self.graphics_row = row
            self.sober_rows.append(row)
        group.append(studio.tiles(*switches, min_tile=220, max_columns=3))

    def build_performance(self, data):
        self.performance_group = group = studio.Group(
            "Limits", description="Apply the next time this instance starts.")
        self.low = studio.SwitchTile("Low-resource mode",
                                     "Performance graphics, for instances in the background",
                                     "eco", data.meta["low_resource"])
        self.low.set_visible(data.runtime == "sober")
        self.low.connect("notify::active", self.toggle_low)
        group.append(self.low)
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**30
        sliders = [studio.SliderTile(
            title, data.meta[key], top, 1, lambda v, unit=unit: f"{v} {unit}" if v else "No limit",
            lambda v, k=key: self.save(**{k: v}), symbol=symbol)
            for key, title, top, unit, symbol in (
                ("cpu_limit", "Processor threads", os.cpu_count(), "threads", "speed"),
                ("memory_limit", "Memory", max(total, 1), "GiB", "memory"))]
        group.append(studio.tiles(*sliders, min_tile=260, max_columns=2))
        group.append(studio.label("Below 2 GiB the game may stutter.", "dim", "caption",
                                  wrap=True, margin_start=4))
        return group

    def build_details(self, data):
        group = studio.Group("This Instance")
        colour = field("Colour", ColourPicker(data.meta["colour"], lambda c: self.save(colour=c)))
        notes = studio.FieldTile("Notes", data.meta["notes"], lambda text: self.save(notes=text),
                                 "What is this account for?", max_length=200)
        group.append(studio.tiles(colour, notes, min_tile=300, max_columns=2))
        self.pinned = studio.SwitchTile("Keep at the Top", "Its card comes first", "keep",
                                        data.meta["pinned"])
        self.pinned.connect("notify::active",
                            lambda r, _: self.window.set_pinned(self.name, r.get_active()))
        group.append(self.pinned)
        self.links = studio.tiles(min_tile=220, max_columns=3)
        group.append(self.links)
        tools = []
        for key, title, subtitle, symbol in (
                ("rename", "Rename…", "While stopped", "edit"),
                ("duplicate", "Duplicate…", "Settings, not the login", "content_copy"),
                ("folder", "Open Folder", "This instance's files", "folder_open"),
                ("screenshot", "Save Screenshot", "Of its desktop", "photo_camera")):
            tile = studio.ActionTile(title, subtitle, symbol, arrow=False)
            tile.set_action_name(f"page.{key}")
            tools.append(tile)
        group.append(studio.tiles(*tools))
        return group

    def build_repair(self):
        self.cache_row = studio.ActionTile(
            "Clear Cache", "Fixes missing textures and frees space", "cleaning_services",
            lambda: self.window.work(self.name, "Clearing cache…", core.clear_cache,
                                     message="Cache cleared"), confirm=True)
        self.copy_row = studio.ActionTile(
            "Re-copy Roblox Files", "Fixes a broken install. Keeps your login", "restart_alt",
            lambda: self.window.work(self.name, "Copying Roblox files…", core.recopy_files,
                                     message="Roblox files replaced"), confirm=True)
        log = studio.ActionTile("View Log", "Login details are hidden", "description",
                                lambda: self.window.show_log(self.name))
        report_tile = studio.ActionTile("Report Problem…", "Saves logs in one file", "bug_report")
        report_tile.set_action_name("page.report")
        delete = studio.ActionTile("Delete…", "Its login and data, for good", "delete",
                                   danger=True)
        delete.set_action_name("page.delete")
        return studio.Group("Logs and Repair", studio.tiles(
            log, report_tile, self.cache_row, self.copy_row, delete, min_tile=240, max_columns=2))

    def remeasure(self):
        threading.Thread(target=self.measure, daemon=True).start()

    def measure(self):
        try:
            out = subprocess.run(["du", "-sb", "--", self.inst.dir], capture_output=True, text=True)
            text = size(int(out.stdout.split()[0]))
        except (OSError, ValueError, IndexError):
            text = "Unknown"
        GLib.idle_add(self.measured, text)

    def measured(self, text):
        self.disk_text = text
        self.show_activity()

    def show_stage(self):
        data = self.data
        text, _ = data.status
        line = data.usage_text or ("Desktop still open" if data.desktop_left_open
                                   else data.meta["notes"])
        self.stage.say(data.account_text, text, line, on=bool(data.pid))

    def build_activity(self):
        self.chart = studio.Bars()
        self.totals = studio.label("", "caption", "dim", wrap=True)
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["field-tile"])
        tile.append(studio.label("Hours played, last 14 days", "strong"))
        tile.append(self.chart)
        tile.append(self.totals)
        return studio.Group("Activity", tile)

    def show_activity(self):
        data = self.data
        days, total, last = data.meta["days"], data.meta["playtime"], data.meta["last_started"]
        if data.meta["session_open"]:
            days = core.add_days(days, last, time.time())
            total += time.time() - last
        today = datetime.date.today()
        recent = [today - datetime.timedelta(n) for n in range(13, -1, -1)]
        self.chart.set_values([(f"{day:%a} {day.day} {day:%b}", days.get(day.isoformat(), 0))
                               for day in recent], duration)
        self.totals.set_label(" · ".join((
            f"{duration(total)} in all" if last else "Not played yet",
            f"last played {when(last)}" if last else "never started",
            f"{self.disk_text} on disk")))

    def update(self, data):
        self.data = data
        idle = not data.pid and not data.busy
        self.avatar.update(data.account["display"] if data.account else data.name,
                           self.window.texture(data), bool(data.pid))
        self.show_stage()
        self.show_activity()
        self.button.update(data)
        self.pinned.set_active(data.meta["pinned"])

        for action in self.stopped_actions:
            action.set_enabled(idle and not data.desktop)
        self.update_desktop(data)
        easy = data.meta["macro_mode"]  # it sets the frame rate and graphics itself
        self.mute.set_active(data.meta["muted"])
        self.volume.set_value(data.meta["volume"])
        self.fps_row.set_sensitive(idle and not easy)
        self.quality.set_sensitive(idle and not easy)
        if idle and self.inst.fps in self.fps_values:  # it may have changed elsewhere
            self.fps_row.set_selected(self.fps_values.index(self.inst.fps))
        editable = idle and not self.config_error
        for row in self.sober_rows:
            row.set_sensitive(editable and not (row is self.graphics_row and self.low.get_active()))
        self.low.set_sensitive(editable and not easy)
        self.apply_all.set_sensitive(not self.config_error)
        self.apply_all.set_visible(len(self.window.data) > 1)
        self.macro_mode.set_visible(core.macro_installed() or easy)
        self.macro_mode.set_sensitive(idle and not data.desktop)
        self.settings_group.set_description(
            self.config_error or ("" if idle else "Stop this instance to change its settings."))
        self.cache_row.set_sensitive(idle)
        self.copy_row.set_sensitive(idle)
        self.update_links(data)
        if self.was_busy and not data.busy:
            self.remeasure()  # clearing the cache or copying changed it
        self.was_busy = bool(data.busy)

        # Reading the log is only worth it when the outcome may have changed.
        key = (data.pid, data.meta["last_ended"], data.meta["unexpected"])
        if key != self.shown_problems:
            self.shown_problems = key
            threading.Thread(target=self.find_problems, args=(key, data), daemon=True).start()

    def find_problems(self, key, data):
        found = [] if data.pid else roblox_data.problems(
            roblox_data.tail(self.inst.log), self.inst.program.PROBLEMS)
        if not found and data.meta["unexpected"]:
            found = [("Closed unexpectedly", "The log may say why. If it keeps happening, "
                                             "clear the cache or re-copy the Roblox files.")]
        GLib.idle_add(self.show_problems, key, found)

    def show_problems(self, key, found):
        if key != self.shown_problems:
            return  # a newer look is on its way
        while child := self.problem_tiles.get_first_child():
            self.problem_tiles.remove(child)
        self.problem_rows = [studio.ActionTile(t, a, "warning", danger=True, arrow=False)
                             for t, a in found]
        for row in self.problem_rows:
            row.set_can_target(False)
            self.problem_tiles.append(row)
        if found:
            self.problem_tiles.append(studio.tiles(
                studio.ActionTile("Play Again", "", "play_arrow",
                                  lambda: self.window.start_many([self.name])),
                studio.ActionTile("View Log", "", "description",
                                  lambda: self.window.show_log(self.name)),
                max_columns=2))
        self.problems.set_visible(bool(found))

    def update_links(self, data):
        links = (sorted(data.meta["links"]), bool(data.busy))
        if links == self.shown_links:
            return
        self.shown_links = links
        while child := self.links.get_first_child():
            self.links.remove(child)
        tiles = [studio.ActionTile(
            title, "Join saved link", "link",
            lambda t=title: self.window.join(self.name, self.inst.meta["links"].get(t, "")))
            for title in links[0]]
        tiles.append(studio.ActionTile("Join with a Link…", "A game or private server", "add_link",
                                       lambda: self.window.ask_link(self.name)))
        for tile in tiles:
            tile.set_sensitive(not data.busy)
            self.links.append(tile)

    def update_desktop(self, data):
        hint = self.window.hint
        if hint != self.shown_hint:
            self.shown_hint = hint
            if self.needed_row:
                self.desktop_group.remove(self.needed_row)
            self.needed_row = dependency_tile("More programs needed", hint) if hint else None
            if self.needed_row:
                self.desktop_group.append(self.needed_row)
        self.show_preview(self.window.previews.textures.get(self.name))
        mode = core.mode(data.meta)
        on = mode in ("desktop", "macro")
        tucked = mode == "tuck" and bool(data.pid) and tuck.available()
        locked = data.pid or data.busy or data.desktop
        why = ("Stop the desktop to change this" if data.desktop
               else "Stop this instance to change this" if data.pid else "")
        if not data.busy:  # as below
            self.runtime.set_selected([*core.RUNTIMES].index(data.runtime))
        self.runtime.set_sensitive(not locked)
        self.runtime.set_subtitle(why or ("Unstable. Only one Sober can run at a time"
                                          if data.runtime == "sober"
                                          else "Any number can run together"))
        if not data.busy:
            self.how.set_selected(self.modes.index(mode))  # undoes what could not be saved
        self.how.set_sensitive(not locked)
        self.how.set_subtitle(why or {
            "window": "Best for the game you are playing yourself",
            "tuck": "For games in the background. Bring the window back at any time",
            "desktop": "For a game that must not touch your mouse or keyboard. View is less smooth",
            "macro": "The macro plays on its own desktop, while you use yours",
        }[mode])
        for button in self.hidden_ways:
            button.set_sensitive(on or not hint)
        self.size.set_visible(on)
        self.size.set_sensitive(not locked)
        self.size.set_subtitle("The macro may not recognise the game on the smaller one")
        self.tucked.set_visible(tucked)
        self.update_macro(data, on)
        self.desktop_row.set_visible(data.desktop or on or tucked)
        self.view_button.set_visible(data.desktop or on)
        self.view_button.set_subtitle("Desktop open, using memory" if data.desktop
                                      else "Opens the desktop")
        self.view_button.set_sensitive(not data.busy)
        self.stop_button.set_visible(data.desktop)
        self.show_button.set_visible(data.desktop and self.window.prefs["previews"]
                                     and not data.meta["preview"])
        self.shot_action.set_enabled(data.desktop and not data.busy)
        self.stop_button.set_sensitive(not data.busy)

    def update_macro(self, data, on):
        installed = core.macro_installed()
        self.session.set_visible(bool(data.macro_text))
        self.session.set_subtitle(data.macro_text)
        self.macro_button.set_visible(data.desktop and data.meta["start_macro"])
        self.macro_button.set_sensitive(not data.busy)
        copyable = (data.inst.home / macro_data.SETTINGS).exists() and len(self.window.data) > 1
        self.copy_action.set_enabled(copyable)
        self.copy_tile.set_visible(copyable)
        self.macro_group.set_visible(installed or data.meta["macro_mode"] or bool(data.macro_text))

    def toggle_mute(self, row, _):
        if row.get_active() != self.inst.meta["muted"]:
            self.window.set_muted(self.name, row.get_active())

    def change_fps(self, row, _):
        fps = self.fps_values[row.get_selected()]
        if fps != self.inst.fps:
            self.window.attempt(lambda: self.inst.apply_fps(fps))

    def show_preview(self, texture):
        self.picture.set_paintable(texture)
        self.preview_row.set_visible(bool(texture))

    def save(self, **changes):
        self.window.attempt(lambda: self.inst.update(**changes))

    def change_mode(self, row, _):
        chosen = self.modes[row.get_selected()]
        if chosen != core.mode(self.inst.meta):
            # Not on the UI thread: it may wait for another desktop that is starting.
            self.window.work(self.name, "Saving…", core.set_mode, chosen)

    def set_option(self, key, value):
        if self.syncing:
            return

        def change():
            self.inst.require_stopped()
            sober.write_config(self.inst.home / sober.CONFIG, {key: value})
        self.window.attempt(change)

    def change_runtime(self, row, _):
        runtime = [*core.RUNTIMES][row.get_selected()]
        if runtime != self.inst.runtime:
            # Opens the page again, since its settings are different.
            self.window.work(self.name, "Saving…", core.set_runtime, runtime, then=self.name)

    def toggle_low(self, row, _):
        self.window.attempt(lambda: core.set_low_resource(self.name, row.get_active()))
        key, _, _, default, choices = sober.SETTINGS[0]
        values = [c[0] for c in choices]
        value = sober.read_config(self.inst.home / sober.CONFIG).get(key, default)
        self.syncing = True
        self.graphics_row.set_selected(values.index(value) if value in values else 0)
        self.syncing = False

    def toggle_macro_mode(self, row, _):
        if row.get_active() != self.inst.meta["macro_mode"]:
            # Opens the page again, since this changes other settings on it.
            self.window.work(self.name, "Saving…", core.set_macro_mode, row.get_active(),
                             then=self.name)

    def ask_apply_all(self):
        uses_sober = self.inst.runtime == "sober"

        def apply():
            try:
                config = sober.read_config(self.inst.home / sober.CONFIG) if uses_sober else {}
            except sober.ConfigError as e:
                self.window.show_error(e)
                return
            skipped = []
            for inst in core.instances():
                if inst.name == self.name:
                    continue
                changes = {s[0]: config.get(s[0], s[3]) for s in sober.SETTINGS}
                if inst.meta["low_resource"]:
                    del changes["graphics_optimization_mode"]
                try:
                    inst.require_stopped()
                    if uses_sober and inst.runtime == "sober":
                        sober.write_config(inst.home / sober.CONFIG, changes)
                    inst.apply_fps(self.inst.fps)
                except (core.Error, sober.ConfigError, OSError):
                    skipped.append(inst.name)
            self.window.toast(f"Not changed: {', '.join(skipped)}. Stop them and try again" if skipped
                              else "Settings applied to all instances")
        self.window.confirm(
            "Apply to all instances?",
            f"Every other instance will use {self.name}'s frame rate limit"
            + (", and those with Sober its Sober settings too. Low-resource graphics are left alone."
               if uses_sober else ".") + " Running instances are not changed.", "Apply", apply)


class PreviewPage(Adw.NavigationPage):
    """A desktop's live picture, as large as the window."""

    def __init__(self, window, data):
        super().__init__(title=data.name)
        self.window, self.name = window, data.name
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                   alternative_text=f"Live picture of {data.name}'s desktop")
        open_button = Gtk.Button(icon_name="window-new-symbolic", tooltip_text="Open in a Window")
        open_button.connect("clicked", lambda *_: window.view_desktop(self.name))
        self.mute = Gtk.ToggleButton()
        self.mute.connect("clicked", lambda b: window.set_muted(self.name, b.get_active()))
        header = Adw.HeaderBar()
        header.pack_end(open_button)
        header.pack_end(self.mute)
        view = Adw.ToolbarView(content=self.picture)
        view.add_top_bar(header)
        self.set_child(view)
        self.update(data)
        self.show_preview(window.previews.textures.get(self.name))

    def update(self, data):
        muted = data.meta["muted"]
        self.mute.set_active(muted)
        self.mute.set_icon_name("audio-volume-muted-symbolic" if muted
                                else "audio-volume-high-symbolic")
        self.mute.set_tooltip_text("Unmute Game" if muted else "Mute Game")
        self.mute.set_sensitive(bool(data.pid) and not data.busy)

    def show_preview(self, texture):
        self.picture.set_paintable(texture)


class WallPage(Adw.NavigationPage):
    """Every open desktop's live picture, side by side."""

    def __init__(self, window):
        super().__init__(title="All Desktops")
        self.window, self.pictures = window, {}
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                valign=Gtk.Align.START, max_children_per_line=4, row_spacing=10,
                                column_spacing=10, margin_top=12, margin_bottom=12,
                                margin_start=12, margin_end=12, css_classes=["card-grid"])
        self.flow.set_sort_func(lambda a, b: (a.key > b.key) - (a.key < b.key))
        self.stack = Gtk.Stack()
        self.stack.add_named(Gtk.ScrolledWindow(child=self.flow,
                                                hscrollbar_policy=Gtk.PolicyType.NEVER), "wall")
        self.stack.add_named(Adw.StatusPage(
            icon_name="video-display-symbolic", title="No Desktops Open",
            description="Play on a hidden desktop to see it here."), "none")
        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.update()

    def update(self):
        shown = {n: d for n, d in self.window.data.items() if d.desktop and d.meta["preview"]}
        for name in set(self.pictures) - set(shown):
            self.flow.remove(self.pictures.pop(name)[0])
        for name, data in shown.items():
            if name not in self.pictures:
                self.add(name)
            child, _, text = self.pictures[name]
            text.set_label(f"{name} · {data.status[0]}")
            muted = data.meta["muted"]
            child.mute.set_child(studio.icon("volume_off" if muted else "volume_up"))
            child.mute.set_tooltip_text("Unmute Game" if muted else "Mute Game")
            child.mute.set_sensitive(bool(data.pid) and not data.busy)
            child.key = (not data.pid, name)
            studio.set_class(child.get_child(), "on", bool(data.pid))
        self.flow.invalidate_sort()
        self.stack.set_visible_child_name("wall" if shown else "none")

    def add(self, name):
        button, picture = preview_button(self.window, name, 320, 180)
        text = studio.label("", "strong", hexpand=True)
        mute = Gtk.Button(css_classes=["circular", "flat"])
        mute.connect("clicked", lambda *_: self.window.set_muted(
            name, not self.window.data[name].meta["muted"]))
        foot = Gtk.Box(spacing=8)
        foot.append(text)
        foot.append(mute)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                      css_classes=["tile", "instance"])
        box.append(button)
        box.append(foot)
        child = Gtk.FlowBoxChild(child=box, focusable=False)
        child.mute, child.key = mute, (True, name)
        self.flow.append(child)
        self.pictures[name] = child, picture, text
        self.show_preview(name, self.window.previews.textures.get(name))

    def show_preview(self, name, texture):
        if name in self.pictures:
            self.pictures[name][1].set_paintable(texture)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME, default_width=940, default_height=760,
                         width_request=360, height_request=400, css_classes=["studio"])
        self.busy, self.data, self.cards = {}, {}, {}
        self.visible = []  # names of the cards shown, in order
        self.prefs = core.settings()
        self.hint = desktop_hint()
        self.selecting = False
        self.cancelled = set()  # instances to stop, or not start, once their launch step ends
        self.launching = set()  # waiting or starting, so Stop can still cancel them
        self.avatars = Avatars(lambda: self.refresh())
        self.previews = Previews(self.show_preview)
        self.sound = ThreadPoolExecutor(max_workers=1)
        self.muting = None
        self.macro_logs, self.macro_reads, self.macro_texts = {}, {}, {}
        self.reader = ThreadPoolExecutor(max_workers=1)  # the macro's log can be many megabytes

        self.nav = Adw.NavigationView()
        self.nav.add(self.build_main())
        for signal in ("popped", "pushed"):
            self.nav.connect(signal, lambda *_: self.refresh())
        self.connect("notify::suspended", lambda *_: self.refresh())
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_content(self.toasts)
        # On a narrow window the title matters more than the words beside the plus.
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 420sp"))
        narrow.add_setter(self.new_button.get_child(), "label", "")
        self.add_breakpoint(narrow)

        self.refresh()
        self.timer = GLib.timeout_add(2000, self.refresh)
        self.connect("close-request", self.closing)
        if not self.prefs["welcomed"]:
            GLib.idle_add(self.show_welcome)

    # --- layout ---

    def build_main(self):
        header = Adw.HeaderBar()
        self.new_button = new = Gtk.Button(
            child=Adw.ButtonContent(icon_name="list-add-symbolic", label="New Instance"),
            tooltip_text="New Instance (Ctrl+N)")
        new.connect("clicked", lambda *_: self.ask_create())
        header.pack_start(new)
        menu = Gio.Menu()
        for text, action in (("Preferences", "app.preferences"), ("Help", "app.help"),
                             ("Welcome Guide", "app.welcome"),
                             (f"About {APP_NAME}", "app.about"), ("Quit", "app.quit")):
            menu.append(text, action)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main Menu", primary=True))
        header.pack_end(Gtk.Button(icon_name="help-about-symbolic", action_name="app.help",
                                   tooltip_text="Help (F1)"))
        self.select_button = Gtk.ToggleButton(icon_name="selection-mode-symbolic",
                                              tooltip_text="Select Instances")
        self.select_button.connect("toggled", lambda b: self.set_selecting(b.get_active()))
        header.pack_end(self.select_button)
        self.wall_button = Gtk.Button(icon_name="view-grid-symbolic", visible=False,
                                      tooltip_text="Show All Desktops")
        self.wall_button.connect("clicked", lambda *_: self.nav.push(WallPage(self)))
        header.pack_end(self.wall_button)

        page = studio.Page(width=1100)
        self.stage = page.append(studio.Stage(studio.Badge("sports_esports", size=44)))
        self.start_all = pill("Start All", lambda: self.start_together(self.shown()),
                              "suggested-action")
        self.stop_all = pill("Stop All", lambda: self.stop_many(self.shown()))
        self.stage.actions.append(self.start_all)
        self.stage.actions.append(self.stop_all)

        self.search = Gtk.SearchEntry(placeholder_text="Search instances",
                                      tooltip_text="Search (Ctrl+F)")
        self.search.connect("search-changed", lambda *_: self.filter_cards())
        self.search.connect("stop-search", lambda entry: entry.set_text(""))
        self.search.set_hexpand(True)
        order = Gio.Menu()
        for key, text in SORT_NAMES.items():
            order.append(text, f"win.sort::{key}")
        menu_button = Gtk.MenuButton(icon_name="view-sort-descending-symbolic", menu_model=order,
                                     tooltip_text="Sort Instances")
        self.sort = Gio.SimpleAction.new_stateful(
            "sort", GLib.VariantType("s"), GLib.Variant("s", self.prefs["sort"]))
        self.sort.connect("activate", self.change_sort)
        self.add_action(self.sort)
        bar = Gtk.Box(spacing=8)
        bar.append(self.search)
        bar.append(menu_button)
        page.append(bar)
        self.group_names = [None]
        self.group = page.append(studio.ChoiceDeck("", [("All instances", "", "")], chips=True))
        self.group.connect("notify::selected", lambda *_: self.filter_cards())

        self.flow = studio.CardGrid()
        self.results = Gtk.Stack(vhomogeneous=False,
                                 transition_type=Gtk.StackTransitionType.CROSSFADE,
                                     transition_duration=400)
        self.results.add_named(self.flow, "cards")
        self.results.add_named(Adw.StatusPage(
            icon_name="system-search-symbolic", title="No Results Found",
            description="Try another name, account or note."), "none")
        page.append(self.results)

        create = pill("Create Your First Instance", self.ask_create, "suggested-action")
        create.set_halign(Gtk.Align.CENTER)
        empty = studio.Page(width=520)
        empty.box.set_valign(Gtk.Align.CENTER)
        art = Path(__file__).with_name("hero.png")  # installed beside this file
        if not art.exists():
            art = art.parent / "data/hero.png"
        empty.append(Gtk.Picture(file=Gio.File.new_for_path(str(art)), height_request=190,
                                 content_fit=Gtk.ContentFit.SCALE_DOWN))
        for text, classes in (("No Instances Yet", ("numeral", "small")),
                              ("Each instance is a separate game with its own Roblox login, so you "
                               "can run several at once.", ("dim",))):
            line = studio.label(text, *classes, wrap=True, justify=Gtk.Justification.CENTER)
            line.set_xalign(0.5)
            empty.append(line)
        empty.append(create)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=400)
        self.stack.add_named(empty, "empty")
        self.stack.add_named(page, "grid")

        actions = Gtk.ActionBar()
        self.count = studio.label("", "strong")
        actions.pack_start(self.count)
        self.selection_buttons = []
        for text, callback in (
                ("Save as Group…", self.ask_group),
                ("Stop", lambda: self.finish_selection(self.stop_many)),
                ("Start", lambda: self.finish_selection(self.start_together))):
            button = Gtk.Button(label=text)
            button.connect("clicked", lambda _, c=callback: c())
            actions.pack_end(button)
            self.selection_buttons.append(button)
        self.selection_bar = Gtk.Revealer(child=actions, reveal_child=False, transition_duration=400)

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", lambda *_: self.ask_stop_desktops(
            [n for n, d in self.data.items() if d.desktop_left_open]))
        view.add_top_bar(self.banner)
        view.add_bottom_bar(self.selection_bar)
        keys = Gtk.ShortcutController()
        for trigger, action in (("Escape", self.escape), ("<Control>a", self.select_all)):
            keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(trigger),
                                               Gtk.CallbackAction.new(action)))
        view.add_controller(keys)
        self.main_page = Adw.NavigationPage(title=APP_NAME, tag="main", child=view)
        return self.main_page

    # --- state ---

    def refresh(self):
        self.hint = desktop_hint()
        instances = core.instances()
        for inst in instances:
            if inst.name in self.busy:
                continue  # the thread working on it records how the session ended
            try:
                if inst.settle() == "unexpected":
                    self.get_application().notify_closed(inst.name)
            except OSError as e:  # an error here, such as a full disk, would end the timer
                print(f"intoxicated: {inst.name}: {e}", file=sys.stderr)
        self.data = {i.name: Data(i, self.busy.get(i.name), self.data.get(i.name)) for i in instances}
        for data in self.data.values():
            self.previews.update(data, self.preview_need(data),
                                 self.prefs["previews"] and data.meta["preview"])
            self.warn_frozen(data)
            self.follow_macro(data)
        self.keep_sound()
        for name in set(self.cards) - set(self.data):
            self.flow.remove(self.cards.pop(name))
        for name in self.data:
            if name not in self.cards:
                self.cards[name] = card = Card(self, name)
                card.check.set_visible(self.selecting)
                self.flow.add(card)
            self.cards[name].update(self.data[name], self.texture(self.data[name]))
        self.stack.set_visible_child_name("grid" if self.data else "empty")
        self.select_button.set_sensitive(bool(self.data))
        self.wall_button.set_visible(self.prefs["previews"] and sum(
            d.desktop and d.meta["preview"] for d in self.data.values()) > 1)
        self.update_groups()
        self.filter_cards()
        self.update_banner()
        page = self.nav.get_visible_page()
        if isinstance(page, PreviewPage) and not (
                page.name in self.data and self.data[page.name].desktop):
            self.nav.pop()
        elif isinstance(page, WallPage):
            page.update()
        elif isinstance(page, (InstancePage, PreviewPage)):
            if page.name in self.data:
                page.update(self.data[page.name])
            else:
                self.nav.pop()
        self.get_application().update_tray(self)
        return GLib.SOURCE_CONTINUE

    def show_preview(self, name):
        texture = self.previews.textures.get(name)
        if name in self.cards:
            self.cards[name].show_preview(texture)
        page = self.nav.get_visible_page()
        if isinstance(page, (InstancePage, PreviewPage)) and page.name == name:
            page.show_preview(texture)
        elif isinstance(page, WallPage):
            page.show_preview(name, texture)

    def preview_need(self, data):
        """Return (times to halve the size, seconds between pictures), or None for no pictures."""
        shown = self.prefs["previews"] and data.meta["preview"]
        page = self.nav.get_visible_page()
        if shown and self.is_visible() and not self.is_suspended():
            slower = 3 if data.meta["macro_mode"] else 1
            # Small pictures need no more than a few a second: each costs a copy and an upload.
            if page is self.main_page:
                card = self.cards.get(data.name)
                return None if card and data.name not in self.visible else (2, slower / 5)
            if isinstance(page, WallPage):
                return 1, slower / 5
            if getattr(page, "name", None) == data.name:
                if isinstance(page, InstancePage):
                    return 1, slower / 15
                return int(self.get_width() * self.get_scale_factor() <= 1200), 1 / 30
        # Nobody sees it. Look now and then, to notice a game that froze.
        return (2, 5) if data.playing else None

    def enlarge(self, name):
        if name in self.data and self.data[name].desktop:
            self.nav.push(PreviewPage(self, self.data[name]))

    def set_muted(self, name, on):
        self.attempt(lambda: core.set_muted(name, on))

    def set_volume(self, name, volume):
        inst = self.data[name].inst
        self.attempt(lambda: inst.update(volume=volume))
        if self.data[name].pid:
            self.sound.submit(core.apply_sound, [inst])

    def keep_sound(self):
        """The game opens new sounds as it goes, and they start unmuted at full volume."""
        muted = [d.inst for d in self.data.values()
                 if d.pid and (d.meta["muted"] or d.meta["volume"] != 100)]
        if muted and (not self.muting or self.muting.done()):
            self.muting = self.sound.submit(core.apply_sound, muted)

    def warn_frozen(self, data):
        told = self.previews.told
        if data.still < STILL:
            told.discard(data.name)
        elif data.playing and data.name not in told:
            told.add(data.name)
            self.get_application().notify(f"frozen-{data.name}", f"{data.name} may have frozen",
                                          "Its picture has not changed for a minute while the macro "
                                          "plays. A report was saved in its folder.")
            # Now, as the logs and the picture say less once it was restarted.
            # A thread of its own: on the sound thread, muting would wait for it.
            threading.Thread(target=self.save_freeze, args=(data.inst,)).start()

    def save_freeze(self, inst):
        try:
            report.make(inst, inst.dir / "last-freeze.zip")
        except Exception as e:  # nobody asked for it, so nobody is waiting
            print(f"intoxicated: no freeze report: {type(e).__name__}", file=sys.stderr)

    def follow_macro(self, data):
        """Start reading what is new in the macro's log, and tell what the last read found."""
        name = data.name
        if not data.desktop:
            for kept in (self.macro_logs, self.macro_reads, self.macro_texts):
                kept.pop(name, None)
            return
        log = self.macro_logs.setdefault(name, macro_data.MacroLog(data.inst))
        reading = self.macro_reads.get(name)
        if not reading or reading.done():
            if reading:
                self.tell_macro(data, log, *reading.result())
            self.macro_reads[name] = self.reader.submit(
                lambda failed=log.failed_opens: (failed, log.poll()))
        data.macro_text = self.macro_texts.get(name, "")

    def tell_macro(self, data, log, failed, stopped):
        app = self.get_application()
        if stopped and log.ended - desktop.last_used(data.inst) > NORMAL_USE and data.pid:
            app.notify(f"macro-{data.name}", f"The macro stopped on {data.name}", log.error)
        if failed < 3 <= log.failed_opens:
            app.notify(f"macro-{data.name}", f"The macro can't open the game on {data.name}",
                       "It failed three times in a row.")
        if log.since:
            parts = [f"{'Playing' if log.playing else 'Played'} for "
                     f"{duration((time.time() if log.playing else log.ended) - log.since)}"]
            if log.hops:
                parts.append(f"{log.hops} server change{'s' if log.hops > 1 else ''}")
            if log.error:
                parts.append(f"last error at {time.strftime('%H:%M', time.localtime(log.error_at))}: "
                             f"{log.error}")
            self.macro_texts[data.name] = " · ".join(parts)

    def save_shot(self, name):
        folder = (GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
                  or GLib.get_home_dir())
        path = os.path.join(folder, f"{name} {time.strftime('%Y-%m-%d %H-%M-%S')}.png")

        def save(_):
            source = desktop.Preview(self.data[name].inst)
            try:
                width, height, stride, pixels = source.read()
            finally:
                source.close()
            texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.B8G8R8X8,
                                            GLib.Bytes.new(pixels), stride)
            if not texture.save_to_png(path):
                raise core.Error(f"Could not save {path}")
        self.work(name, "Saving picture…", save, message=f"Saved to {path}")

    def ask_link(self, name):
        def check(text):
            try:
                roblox_data.clean_link(text.strip())
                return ""
            except ValueError as e:
                return str(e) if text.strip() else " "

        def join(text):
            title = save.get_text().strip()[:40]
            if title:
                self.attempt(lambda: core.save_link(name, title, text.strip()))
            self.join(name, text.strip())

        def forget(title, row):
            self.attempt(lambda: core.save_link(name, title, None))
            row.set_visible(False)

        def paste():
            def done(clipboard, result):
                try:
                    text = clipboard.read_text_finish(result)
                except GLib.Error:
                    return
                dialog = self.get_visible_dialog()
                if text and dialog:
                    entry.set_text(text.strip())
            self.get_clipboard().read_text_async(None, done)

        save = Adw.EntryRow(title="Save as (optional)")
        rows = [save]
        for title in sorted(self.data[name].meta["links"]):
            row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle="Saved link")
            button = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["flat"],
                                valign=Gtk.Align.CENTER, tooltip_text=f"Forget {title}")
            button.connect("clicked", lambda _, t=title, r=row: forget(t, r))
            row.add_suffix(button)
            rows.append(row)
        entry = self.ask_text(
            f"Join with {name}", "Paste a Roblox game or private server link."
            + (" The game restarts to join it." if self.data[name].pid else ""),
            "Join", "", check, join, extra=rows, title="Link")
        button = Gtk.Button(icon_name="edit-paste-symbolic", css_classes=["flat"],
                            valign=Gtk.Align.CENTER, tooltip_text="Paste")
        button.connect("clicked", lambda *_: paste())
        entry.add_suffix(button)

    def join(self, name, link):
        running = self.data[name].pid
        self.work(name, "Restarting…" if running else "Starting…",
                  core.restart if running else core.run, link)

    def ask_report(self, name):
        folder = (GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
                  or GLib.get_home_dir())
        self.confirm("Save a report?", "This saves logs, settings and two pictures of the game in "
                     f"{folder}. Login details and names are taken out of the text, but the pictures "
                     "show what is on the game's screen. Nothing is sent.", "Save",
                     lambda: self.work(name, "Saving report…", core.make_report, folder,
                                       message=f"Report saved in {folder}"))

    def choose_macro_target(self, name):
        others = [n for n in self.data if n != name]
        target = Adw.ComboRow(title="Copy to", model=Gtk.StringList.new(others))
        group = Adw.PreferencesGroup()
        group.add(target)
        dialog = Adw.AlertDialog(
            heading="Copy macro settings?", extra_child=group,
            body="This replaces the other instance's macro settings and keeps the old ones in a "
                 "file beside them. Sign-ins, tokens and webhooks are not copied.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", "Copy")
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response::ok", lambda *_: self.work(
            name, "Copying…", core.copy_macro_settings, others[target.get_selected()],
            message="Macro settings copied"))
        dialog.present(self)

    def update_banner(self):
        left = [n for n, d in self.data.items() if d.desktop_left_open]
        if left:  # keep the text while the banner slides away
            one = len(left) == 1
            self.banner.set_title(f"{left[0]}'s desktop is open, but the game is not running" if one
                                  else f"{len(left)} desktops are open without a game running")
            self.banner.set_button_label("Stop Desktop" if one else "Stop Desktops")
        self.banner.set_revealed(bool(left))

    def texture(self, data):
        return self.avatars.get(data.account, self.prefs["avatars"])

    def set_prefs(self, **changes):
        core.update_settings(**changes)
        self.prefs = core.settings()
        self.refresh()

    def update_groups(self):
        names = [None, *sorted(self.prefs["groups"])]
        if names != self.group_names:
            index = self.group.get_selected()
            current = self.group_names[index] if index < len(self.group_names) else None
            self.group_names = names
            self.group.set_choices([(n or "All instances", "", "") for n in names],
                                   names.index(current) if current in names else 0)
        self.group.set_visible(len(names) > 1)

    def filter_cards(self):
        index = self.group.get_selected()
        group = self.group_names[index] if index < len(self.group_names) else None
        members = self.prefs["groups"].get(group)
        query = self.search.get_text().lower()

        def matches(name):
            data = self.data[name]
            text = f"{name} {data.account_text} {data.meta['notes']}".lower()
            return (members is None or name in members) and query in text

        def rank(name):
            data, order = self.data[name], self.prefs["sort"]
            return (not data.meta["pinned"],
                    -data.meta["last_started"] if order == "recent" else 0,
                    not data.pid if order == "running" else False, name.lower())

        self.visible = sorted((n for n in self.cards if n in self.data and matches(n)), key=rank)
        self.flow.arrange([self.cards[n] for n in self.visible])
        shown = [self.data[n] for n in self.shown()]
        self.results.set_visible_child_name("cards" if shown else "none")
        self.start_all.set_sensitive(any(not d.pid and not d.busy for d in shown))
        self.stop_all.set_sensitive(any(d.name in self.launching if d.busy else d.pid for d in shown))
        self.show_summary(group, shown)

    def shown(self):
        return [n for n in self.visible if n in self.data]

    def change_sort(self, action, value):
        action.set_state(value)
        self.set_prefs(sort=value.get_string())

    def set_pinned(self, name, on):
        data = self.data.get(name)
        if data and data.meta["pinned"] != on:
            self.attempt(lambda: core.Instance(name).update(pinned=on))

    def open_instance(self, name):
        if name in self.data:
            self.nav.pop_to_tag("main")
            self.nav.push(InstancePage(self, self.data[name]))

    def card_activated(self, card):
        if self.selecting:
            card.check.set_active(not card.check.get_active())
        else:
            self.open_instance(card.name)

    def find(self):
        if self.search.get_visible():
            self.nav.pop_to_tag("main")
            self.search.grab_focus()

    # --- selection ---

    def set_selecting(self, on):
        self.selecting = on
        for card in self.cards.values():
            card.check.set_visible(on)
            card.check.set_active(False)
        self.selection_bar.set_reveal_child(on)
        self.new_button.set_visible(not on)  # leaves room for the number selected
        self.select_button.set_active(on)
        self.selection_changed()

    def escape(self, *_):
        """Leave selection mode. Returns whether the key was used."""
        used = self.selecting
        if used:
            self.set_selecting(False)
        return used

    def selected(self):
        return [n for n in self.shown() if self.cards[n].check.get_active()]

    def selection_changed(self):
        count = len(self.selected())
        title = (APP_NAME if not self.selecting
                 else f"{count} Selected" if count else "Select Instances")
        self.main_page.set_title(title)
        self.count.set_label(f"{count} selected")
        for button in self.selection_buttons:
            button.set_sensitive(count > 0)

    def finish_selection(self, action):
        names = self.selected()
        self.set_selecting(False)
        action(names)

    def ask_group(self):
        names = self.selected()

        def save(group):
            self.set_prefs(groups=self.prefs["groups"] | {group: names})
            self.set_selecting(False)
            self.toast(f"Group {group} saved")

        self.ask_text("Save as Group", "Saving under an existing name replaces that group.", "Save", "",
                      lambda text: None if 0 < len(text.strip()) <= 40 else "Use 1 to 40 characters.",
                      lambda text: save(text.strip()))

    # --- actions ---

    def attempt(self, func):
        try:
            func()
        except (core.Error, sober.ConfigError, OSError) as e:
            self.show_error(e)
        self.refresh()

    def background(self, names, label, job, done):
        """Run job off the UI thread. The app stays alive until it has finished."""
        app = self.get_application()
        app.hold()
        for name in names:
            self.busy[name] = label

        def finish(error):
            for name in names:
                self.busy.pop(name, None)
            self.refresh()
            done(error)
            app.release()

        def thread():
            error = None
            try:
                job()
            except Exception as e:
                error = e
            GLib.idle_add(finish, error)

        threading.Thread(target=thread).start()
        self.refresh()

    def work(self, name, label, func, *args, then=None, message=None):
        if name in self.busy:
            return

        def done(error):
            if error:
                self.show_error(error)
                return
            if then:
                self.open_instance(then)
            if message:
                self.toast(message)

        self.background([name], label, lambda: func(name, *args), done)

    def toggle(self, name):
        data = self.data.get(name)
        if data and data.pid:
            self.work(name, "Stopping…", core.stop)
        elif data:
            self.start_many([name])

    def start_together(self, names):
        """Start as many of these as can run together, and tell which ones could not."""
        chosen, skipped = core.startable([n for n in names if n in self.data
                                          and not self.data[n].pid and n not in self.busy])
        if skipped:
            self.toast(f"Not started: {', '.join(skipped)}. Only one Sober can run at a time")
        self.start_many(chosen)

    def start_many(self, names):
        names = [n for n in names if n in self.data and not self.data[n].pid and n not in self.busy]
        if not names:
            return
        failed = {}

        def show(name, result):
            if result is not None:
                self.launching.discard(name)
            if name in self.cancelled and result is not None:
                self.cancelled.discard(name)
                self.busy.pop(name, None)
                self.refresh()
                if result is True:
                    self.work(name, "Stopping…", core.stop)
            elif result is None:
                self.busy[name] = "Starting…"
                self.refresh()
            else:
                self.busy.pop(name, None)
                if result is not True:
                    failed[name] = result
                self.refresh()

        def step(name, text):
            if name in self.launching:  # not one that is being cancelled
                self.busy[name] = text
                self.refresh()

        def done(error):
            self.launching.difference_update(names)
            if error or failed:
                self.show_error(error or "\n".join(f"{n}: {e}" for n, e in failed.items()))

        delay = self.prefs["launch_delay"]
        self.launching.update(names)
        self.background(names, "Waiting to start…", lambda: core.start_many(
            names, delay, lambda n, r: GLib.idle_add(show, n, r),
            lambda n: n in self.cancelled, lambda n, t: GLib.idle_add(step, n, t)), done)

    def stop_many(self, names):
        for name in names:
            if name in self.launching:
                self.launching.discard(name)
                self.cancelled.add(name)
                self.busy[name] = "Cancelling…"
            elif name in self.data and self.data[name].pid:
                self.work(name, "Stopping…", core.stop)
        self.refresh()

    def toggle_window(self, name):
        self.attempt(lambda: tuck.toggle(core.Instance(name)))

    def view_desktop(self, name):
        self.work(name, "Opening desktop…", core.view_desktop)

    def open_path(self, path):
        def finish(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as e:
                self.toast(e.message)
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self, None, finish)

    # --- dialogs ---

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, use_markup=False))

    def show_error(self, error):
        dialog = Adw.AlertDialog(heading="Something Went Wrong", body=str(error))
        dialog.add_response("close", "Close")
        dialog.present(self)

    def confirm(self, heading, body, label, callback, destructive=False):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", label)
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                       else Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response::ok", lambda *_: callback())
        dialog.present(self)

    def ask_text(self, heading, body, label, text, check, callback, extra=(), title="Name"):
        """Ask for one line of text. check returns a complaint, or None if the text is fine.

        Returns the field it is typed in.
        """
        entry = Adw.EntryRow(title=title, text=text, activates_default=True)
        group = Adw.PreferencesGroup()
        for row in (entry, *extra):
            group.add(row)
        dialog = Adw.AlertDialog(heading=heading, body=body, extra_child=group)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", label)
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")

        def changed(*_):
            problem = check(entry.get_text())
            dialog.set_body(problem if problem and entry.get_text() else body)
            dialog.set_response_enabled("ok", not problem)

        entry.connect("changed", changed)
        changed()
        dialog.connect("response::ok", lambda *_: callback(entry.get_text()))
        dialog.present(self)
        entry.grab_focus()
        return entry

    def check_name(self, name):
        if not core.NAME_RE.fullmatch(name):
            return NAME_HELP
        return "That name is already taken." if core.Instance(name).dir.exists() else None

    def ask_name(self, heading, label, text, callback, body="Pick a new name."):
        self.ask_text(heading, body, label, text, self.check_name, callback)

    def ask_create(self):
        names = list(self.data)
        program = core.RUNTIMES[core.default_runtime()].NAME
        choices = [(program, "Your own settings", "sports_esports"),
                   *((n, self.data[n].account_text, "content_copy") for n in names)]
        # Pictures while they fit in the dialog.
        source = studio.ChoiceDeck("Copy settings from", choices, chips=len(choices) > 4)
        source.set_margin_top(12)
        picker = ColourPicker("")

        def create(name):
            index = source.get_selected()

            def job():
                core.create(name, names[index - 1] if index else None)
                if picker.colour:
                    core.Instance(name).update(colour=picker.colour)

            def done(error):
                if error:
                    self.show_error(error)
                    return
                toast = Adw.Toast(title=f"{name} created. Start it to log in", use_markup=False,
                                  button_label="Play", timeout=10)
                toast.connect("button-clicked", lambda *_: self.toggle(name))
                self.toasts.add_toast(toast)

            self.background([name], "Copying Roblox files…", job, done)

        self.ask_text("New Instance", "Name it after the account you will use.", "Create", "",
                      self.check_name, create, (source, field("Colour", picker)))

    def ask_delete(self, name):
        self.confirm(f"Delete {name}?", "Its login, settings and data will be permanently deleted."
                     + (" Its old Android needs your password." if core.old_android(
                         core.Instance(name)).exists() else ""),
                     "Delete", lambda: self.work(name, "Deleting…", core.delete, True,
                                                 message=f"{name} deleted"), destructive=True)

    def ask_stop_desktops(self, names):
        def stop():
            for name in names:
                self.work(name, "Stopping desktop…", core.stop_desktop)

        one = len(names) == 1
        playing = any(self.data[n].pid and self.data[n].meta["separate_desktop"] for n in names)
        self.confirm(f"Stop {names[0]}'s desktop?" if one else f"Stop {len(names)} desktops?",
                     f"Every program on {'it' if one else 'them'} will close"
                     + (", including the game." if playing else "."), "Stop", stop, destructive=True)

    def show_log(self, name):
        text = Gtk.TextView(editable=False, monospace=True, cursor_visible=False, left_margin=12,
                            right_margin=12, top_margin=12, bottom_margin=12,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR, css_classes=["log"])
        scroller = Gtk.ScrolledWindow(child=text, vexpand=True)
        log = core.Instance(name).log
        seen = {"version": None, "loading": False}

        def contents():
            buffer = text.get_buffer()
            return buffer.get_text(*buffer.get_bounds(), False)

        def shown(lines):
            adjustment = scroller.get_vadjustment()
            follow = (seen.pop("jump", True) or adjustment.get_value()
                      >= adjustment.get_upper() - adjustment.get_page_size() - 40)
            buffer = text.get_buffer()
            buffer.set_text("\n".join(lines) or "No log yet. Start this instance first.")
            if follow:
                mark = buffer.create_mark(None, buffer.get_end_iter(), False)
                text.scroll_to_mark(mark, 0, True, 0, 1)
            seen["loading"] = False

        def read():
            lines = roblox_data.redact(roblox_data.tail(log)).splitlines()[-2000:]
            GLib.idle_add(shown, lines)

        def load():
            """Read it again if it changed, off the UI thread."""
            try:
                found = log.stat()
                version = found.st_mtime_ns, found.st_size
            except OSError:
                version = 0
            if version != seen["version"] and not seen["loading"]:
                seen.update(version=version, loading=True)
                threading.Thread(target=read, daemon=True).start()
            return GLib.SOURCE_CONTINUE

        def copy(*_):
            self.get_clipboard().set(contents())
            self.toast("Log copied, with login details hidden")

        def save(*_):
            folder = (GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
                      or GLib.get_home_dir())
            path = Path(folder) / f"intoxicated-log-{time.strftime('%Y%m%d-%H%M%S')}.txt"
            self.attempt(lambda: roblox_data.write_atomic(path, contents() + "\n"))
            self.toast(f"Saved to {path}")

        header = Adw.HeaderBar()
        for icon, tip, callback in (("edit-copy-symbolic", "Copy", copy),
                                    ("document-save-symbolic", "Save to Downloads", save)):
            button = Gtk.Button(icon_name=icon, tooltip_text=tip)
            button.connect("clicked", callback)
            header.pack_start(button)
        view = Adw.ToolbarView(content=scroller)
        view.add_top_bar(header)
        load()
        following = GLib.timeout_add(1000, load)
        dialog = Adw.Dialog(title=f"{name} Log", child=view, content_width=760, content_height=560)
        dialog.connect("closed", lambda *_: GLib.source_remove(following))
        dialog.present(self)

    def show_welcome(self):
        def info(symbol, title, subtitle):
            tile = studio.ActionTile(title, subtitle, symbol, arrow=False)
            tile.set_can_target(False)
            tile.set_focusable(False)
            return tile

        def programs():
            return studio.tiles(
                dependency_tile("Nightcap", "" if nightcap.installed() else "yay -S nightcap-bin"
                                if shutil.which("pacman")
                                else "Get it from github.com/CoderDayton/nightcap"),
                dependency_tile("Sober (optional, unstable)",
                                "" if sober.installed() else sober.INSTALL),
                dependency_tile("pasta", "" if shutil.which("pasta") else install_hint("passt")),
                dependency_tile("Hidden desktops (optional)", desktop_hint()),
                dependency_tile("Muting and volume (optional)",
                                "" if shutil.which("pactl") else "Install pactl"),
                dependency_tile("Revolution Macro (optional)", "" if core.macro_installed() else
                                "Get it from its own website if you want to use it"),
                min_tile=400, max_columns=1)

        page = studio.Page(width=460)
        page.append(studio.Group("How It Works", studio.tiles(
            info("add", "Create an instance", "One for each Roblox account"),
            info("play_arrow", "Press Play and log in",
                 "The login is remembered for that instance only"),
            info("grid_view", "Start the others", "They all run side by side"),
            min_tile=400, max_columns=1)))
        page.append(studio.Group(
            "Account Risk", description="Nightcap and Sober do not support multiple instances, "
            "because Roblox acts against them. Accounts used this way may be moderated. "
            f"{APP_NAME} is not affiliated with Nightcap, Sober or Roblox."))
        found = {"tiles": programs()}
        again = Gtk.Button(label="Check Again", css_classes=["flat"])
        needed = page.append(studio.Group("Needed Programs", found["tiles"], suffix=again))

        def check(*_):
            needed.remove(found["tiles"])
            found["tiles"] = programs()
            needed.append(found["tiles"])

        again.connect("clicked", check)
        dialog = Adw.Dialog(title=f"Welcome to {APP_NAME}", content_width=480, content_height=660)
        start = pill("Get Started", dialog.close, "suggested-action")
        start.set_halign(Gtk.Align.CENTER)
        start.set_margin_top(10)
        start.set_margin_bottom(14)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        view.add_bottom_bar(start)
        dialog.set_child(view)
        dialog.connect("closed", lambda *_: self.set_prefs(welcomed=True))
        dialog.present(self)
        return GLib.SOURCE_REMOVE

    def show_help(self):
        if not isinstance(self.nav.get_visible_page(), HelpPage):
            self.nav.pop_to_tag("main")
            self.nav.push(HelpPage())

    def show_preferences(self):
        if isinstance(self.nav.get_visible_page(), PreferencesPage):
            return
        self.nav.pop_to_tag("main")
        self.nav.push(PreferencesPage(self))

    def choose_instance(self, link):
        """Ask which instance should open a Roblox link."""
        try:
            link = roblox_data.clean_link(link)
        except ValueError as e:
            self.show_error(e)
            return
        if not self.data:
            self.show_error("Create an instance first, then open the link again.")
            return
        dialog = Adw.Dialog(title="Join With…", content_width=440)

        def picked(data):
            dialog.close()
            if data.pid:
                self.confirm(f"Restart {data.name}?",
                             "It is already running, so it has to restart to join. "
                             "It will leave its current game.", "Restart and Join",
                             lambda: self.work(data.name, "Restarting…", core.restart, link))
            else:
                self.join(data.name, link)

        tiles = []
        for data in self.data.values():
            tile = studio.ActionTile(data.name, f"{data.account_text} · {data.status[0]}",
                                     callback=lambda d=data: picked(d))
            avatar = studio.Avatar(40)
            avatar.update(data.account["display"] if data.account else data.name,
                          self.texture(data), bool(data.pid))
            tile.row.remove(tile.badge)
            tile.row.prepend(avatar)
            tile.set_sensitive(not data.busy)
            tiles.append(tile)
        rows = studio.tiles(*tiles, min_tile=360, max_columns=1)
        for side in ("top", "bottom", "start", "end"):
            rows.set_property(f"margin-{side}", 14)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=rows, propagate_natural_height=True, max_content_height=460,
            hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        dialog.present(self)

    def closing(self, *_):
        if self.get_application().hide_to_tray(self):
            return True
        GLib.source_remove(self.timer)
        return False

    def show_summary(self, group, shown):
        running = [d for d in shown if d.pid]
        parts = [f"{len(shown)} instance{'' if len(shown) == 1 else 's'}"]
        for text, count in (("needs setup", sum(not d.ready and not d.pid for d in shown)),
                            ("closed unexpectedly",
                             sum(d.meta["unexpected"] and not d.pid for d in shown))):
            if count:
                parts.append(f"{count} {text}")
        if memory := sum(d.usage[1] for d in running if d.usage):
            parts.insert(1, size(memory))
        if cpu := [d.cpu for d in running if d.cpu is not None]:
            parts.insert(2 if memory else 1, f"{sum(cpu):.0f}% CPU")
        self.stage.art.set_on(bool(running))
        self.stage.say(group or "", f"{len(running)} running" if running else "Nothing running",
                       " · ".join(parts), on=bool(running))

    def select_all(self, *_):
        """Select all that are shown. Returns whether the key was used."""
        if self.selecting:
            for name in self.shown():
                self.cards[name].check.set_active(True)
        return self.selecting


# --- Roblox link handling ---

def links_enabled():
    return bool(core.settings()["previous_handlers"])


def enable_links():
    info = DesktopAppInfo.new(f"{APP_ID}.desktop")
    if not info:
        raise core.Error("Run install.sh first, so your desktop knows about Intoxicated.")
    previous = {}
    for kind in LINK_TYPES:
        old = Gio.AppInfo.get_default_for_type(kind, False)
        previous[kind] = old.get_id() if old and old.get_id() != info.get_id() else ""
    core.update_settings(previous_handlers=previous)
    for kind in LINK_TYPES:
        info.set_as_default_for_type(kind)


def restore_links():
    info = DesktopAppInfo.new(f"{APP_ID}.desktop")
    for kind, old_id in core.settings()["previous_handlers"].items():
        if kind not in LINK_TYPES:
            continue
        current = Gio.AppInfo.get_default_for_type(kind, False)
        if info and current and current.get_id() == info.get_id():  # else the user changed it since
            old = DesktopAppInfo.new(old_id) if old_id else None
            if old:
                old.set_as_default_for_type(kind)
        if info:
            info.remove_supports_type(kind)
    core.update_settings(previous_handlers={})


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.tray = None
        self.told_about_tray = False
        for name, callback in (("about", self.show_about), ("quit", lambda *_: self.leave()),
                               ("preferences", lambda *_: self.window().show_preferences()),
                               ("welcome", lambda *_: self.window().show_welcome()),
                               ("help", lambda *_: self.shortcut(Window.show_help)),
                               ("new-instance", lambda *_: self.shortcut(Window.ask_create)),
                               ("find", lambda *_: self.shortcut(Window.find))):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", callback)
            self.add_action(action)
        log = Gio.SimpleAction(name="view-log", parameter_type=GLib.VariantType("s"))
        log.connect("activate", self.view_log)
        self.add_action(log)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.help", ["F1"])
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("app.new-instance", ["<Control>n"])
        self.set_accels_for_action("app.find", ["<Control>f"])

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.theme = theme.Theme()

    def window(self):
        windows = self.get_windows()
        return windows[0] if windows else Window(self)

    def shortcut(self, func):
        if not self.window().get_visible_dialog():  # it would act behind the dialog
            func(self.window())

    def do_activate(self):
        self.window().present()

    def do_command_line(self, command_line):
        # Not HANDLES_OPEN: GFile would rewrite unusual roblox-player: links.
        args = command_line.get_arguments()[1:]
        self.activate()
        if args:
            self.window().choose_instance(args[0])
        return 0

    def update_tray(self, window):
        wanted = window.prefs["tray"]
        if wanted and not self.tray:
            try:
                self.tray = Tray(APP_ID, APP_NAME, self.activate)
            except GLib.Error:
                return
            self.hold()  # keeps running while the window is hidden
        elif not wanted and self.tray:
            self.tray.close()
            self.tray = None
            self.release()
        if self.tray:
            running = sum(bool(d.pid) for d in window.data.values())
            items = [(f"Open {APP_NAME}", self.activate),
                     (f"{running} running" if running else "Nothing running", None),
                     (None, None)]
            for d in window.data.values():
                label = f"{d.name}: {d.busy}" if d.busy else f"{'Stop' if d.pid else 'Start'} {d.name}"
                items.append((label, lambda n=d.name: window.toggle(n)))
            playing = [d for d in window.data.values() if d.pid]
            if playing:
                items.append((None, None))
            for d in playing:
                on = not d.meta["muted"]
                items.append((f"{'Mute' if on else 'Unmute'} {d.name}",
                              lambda n=d.name, on=on: window.set_muted(n, on)))
            desktops = [d for d in window.data.values() if d.desktop]
            if desktops:
                items.append((None, None))
            for d in desktops:
                items.append((f"View {d.name}'s Desktop", lambda n=d.name: window.view_desktop(n)))
                if d.desktop_left_open:
                    items.append((f"Stop {d.name}'s Desktop…",
                                  lambda n=d.name: self.ask_stop_desktop(n)))
            if window.data:
                items += [(None, None), ("Start All", lambda: window.start_together(list(window.data))),
                          ("Stop All", lambda: window.stop_many(list(window.data)))]
            self.tray.set_items(items + [(None, None), ("Quit", self.leave)])

    def ask_stop_desktop(self, name):
        self.activate()  # the question needs the window
        self.window().ask_stop_desktops([name])

    def hide_to_tray(self, window):
        if not self.tray:
            return False
        if not self.tray.visible():
            # Without a visible icon there would be no way back in, so really quit.
            self.leave()
            return True
        window.set_visible(False)
        if not self.told_about_tray and window.prefs["notifications"]:
            self.told_about_tray = True
            note = Gio.Notification.new(f"{APP_NAME} is still running")
            note.set_body("Open it from the tray. You can turn this off in Preferences.")
            self.send_notification("tray", note)
        return True

    def leave(self):
        """Quit. Instances keep running; unfinished work completes first."""
        self.quit()

    def notify(self, key, title, body):
        if self.window().prefs["notifications"]:
            note = Gio.Notification.new(title)
            note.set_body(body)
            self.send_notification(key, note)

    def notify_closed(self, name):
        if not core.settings()["notifications"]:
            return
        note = Gio.Notification.new(f"{name} closed unexpectedly")
        note.set_body("Its log may say why.")
        note.add_button_with_target("View Log", "app.view-log", GLib.Variant("s", name))
        self.send_notification(f"closed-{name}", note)

    def view_log(self, _action, name):
        window = self.window()
        window.present()
        if name.get_string() in window.data:
            window.show_log(name.get_string())

    def show_about(self, *_):
        Adw.AboutDialog(
            application_name=APP_NAME, application_icon=APP_ID,
            comments="Runs several Roblox instances side by side, also with Revolution Macro. "
                     "A fork of Intoxicated.\n\nNot affiliated with Nightcap, Sober, Revolution "
                     "Macro or Roblox. Accounts used this way may be moderated.").present(self.window())


if __name__ == "__main__":
    if sys.argv[1:] == ["--restore-links"]:
        if links_enabled():
            restore_links()
        sys.exit()
    GLib.set_prgname(APP_ID)
    sys.exit(App().run(sys.argv))
