#!/usr/bin/env python3
"""Desktop app for Intoxicated. Instance logic lives in intoxicated.py and roblox_data.py."""
import os
import shutil
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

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
from tray import Tray

APP_ID = "org.intoxicated.Intoxicated"
APP_NAME = "Intoxicated Revolution"
LINK_TYPES = ("x-scheme-handler/roblox", "x-scheme-handler/roblox-player")
NAME_HELP = "Use letters, digits, - or _ (32 at most), starting with a letter or digit."
NORMAL_USE = 10  # seconds after the user's last input in which a stop is no surprise
STILL = 60  # seconds without any change before a picture counts as frozen
LAUNCHING = ("Waiting to start…", "Starting…")
COLOURS = {"blue": "#3584e4", "teal": "#2190a4", "green": "#3a944a", "yellow": "#c88800",
           "orange": "#ed5b00", "red": "#e62d42", "pink": "#d56199", "purple": "#9141ac"}
CSS = """
.instance { padding: 18px 14px 14px 14px; border-top: 4px solid transparent; }
.preview { padding: 0; border-radius: 9px; }
.preview picture { border-radius: 9px; }
.swatch { min-width: 26px; min-height: 26px; padding: 0; border-radius: 999px; }
.swatch:checked { outline: 2px solid currentColor; outline-offset: 2px; }
.swatch.none { border: 2px dashed alpha(currentColor, .4); }
""" + "".join(f".instance.c-{n} {{ border-top-color: {c}; }}\n"
              f".swatch.c-{n} {{ background: {c}; }}\n" for n, c in COLOURS.items())


def duration(seconds):
    minutes = int(seconds) // 60
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def size(count):
    return GLib.format_size(count)


def set_colour(widget, colour):
    for name in COLOURS:
        widget.remove_css_class(f"c-{name}")
    if colour in COLOURS:
        widget.add_css_class(f"c-{colour}")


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

    def update(self, data, wanted):
        """Set how to fetch pictures, or None to stop. Sets data.still from the ones so far."""
        name = data.name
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
                  work("Starting…", core.play, False, False)),
                 ("separate", "Play on a Separate Desktop",
                  work("Starting…", core.play, True, False)),
                 ("with-macro", "Play with Revolution Macro",
                  work("Starting…", core.play, True, True)),
                 ("link", "Join with a Link…", lambda: window.ask_link(self.data.name))),
                (("view", "View Desktop", lambda: window.view_desktop(self.data.name)),
                 ("view-macro", "View Macro", work("Opening macro…", core.view_desktop, "side")),
                 ("macro", "Start Revolution Macro", work("Starting macro…", core.start_macro))),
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
        able, macro = not desktop_hint(), core.macro_installed()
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
                ("with-macro", idle and able and macro), ("link", not data.busy),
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
        how = ""
        if data.meta["separate_desktop"] and not running:
            how = " with Revolution Macro" if data.meta["start_macro"] else " on Its Desktop"
        self.button.set_tooltip_text(f"{'Stop' if running else 'Start'} {data.name}{how}")
        self.update_menu(data)
        self.set_sensitive(not data.busy)
        (self.button.remove_css_class if running else self.button.add_css_class)("suggested-action")


class Card(Gtk.FlowBoxChild):
    def __init__(self, window, name):
        super().__init__()
        self.name = name
        self.avatar = Adw.Avatar(size=72, text=name, show_initials=True)
        self.preview, self.picture = preview_button(window, name, 180, 101)
        self.image = Gtk.Stack(margin_bottom=6, vhomogeneous=False, hhomogeneous=False)
        self.avatar.set_valign(Gtk.Align.CENTER)
        self.preview.set_halign(Gtk.Align.CENTER)
        self.image.add_child(self.avatar)
        self.image.add_child(self.preview)
        self.title = Gtk.Label(label=name, css_classes=["title-3"],
                               ellipsize=Pango.EllipsizeMode.END)
        self.account = Gtk.Label(css_classes=["dim-label"], ellipsize=Pango.EllipsizeMode.END)
        self.status = Gtk.Label(css_classes=["caption-heading"])
        self.usage = Gtk.Label(css_classes=["caption", "dim-label", "numeric"],
                               ellipsize=Pango.EllipsizeMode.END)
        self.button = PlayButton(window)
        self.view = Gtk.Button(icon_name="video-display-symbolic", css_classes=["circular"],
                               valign=Gtk.Align.CENTER, tooltip_text=f"View {name}'s Desktop")
        self.view.connect("clicked", lambda *_: window.view_desktop(name))
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, margin_top=8)
        buttons.append(self.button)
        buttons.append(self.view)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for w in (self.image, self.title, self.account, self.status, self.usage, buttons):
            box.append(w)
        self.check = Gtk.CheckButton(halign=Gtk.Align.END, valign=Gtk.Align.START, visible=False,
                                     tooltip_text=f"Select {name}")
        self.check.connect("toggled", lambda *_: window.selection_changed())
        overlay = Gtk.Overlay(child=box, css_classes=["card", "instance", "activatable"],
                              width_request=210)
        overlay.add_overlay(self.check)
        self.frame = overlay
        self.set_child(overlay)

    def update(self, data, texture):
        self.avatar.set_text(data.account["display"] if data.account else data.name)
        self.avatar.set_custom_image(texture)
        self.account.set_label(data.account_text)
        self.show_preview(self.button.window.previews.textures.get(self.name))
        text, style = data.status
        self.status.set_label("● " + text)
        self.status.set_css_classes(["caption-heading", style])
        self.usage.set_label(data.usage_text or ("Desktop still open" if data.desktop_left_open else "")
                             or data.meta["notes"] or " ")
        self.button.update(data)
        self.view.set_visible(data.desktop)
        self.view.set_sensitive(not data.busy)
        # Long names are cut off on the card, and usage figures take the place of notes.
        tip = "\n".join(filter(None, (data.name, data.account_text, data.meta["notes"])))
        if tip != self.get_tooltip_text():
            self.set_tooltip_text(tip)
        set_colour(self.frame, data.meta["colour"])

    def show_preview(self, texture):
        self.picture.set_paintable(texture)
        self.image.set_visible_child(self.preview if texture else self.avatar)


class ColourPicker(Gtk.Box):
    def __init__(self, colour, on_change=None):
        super().__init__(spacing=8, valign=Gtk.Align.CENTER)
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
            self.append(button)

    def toggled(self, button, name, on_change):
        if button.get_active() and name != self.colour:
            self.colour = name
            if on_change:
                on_change(name)


def colour_row(picker):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10, margin_bottom=12,
                  margin_start=12, margin_end=12)
    box.append(Gtk.Label(label="Colour", xalign=0, css_classes=["caption", "dim-label"]))
    box.append(picker)
    return Adw.PreferencesRow(child=box, activatable=False, focusable=False)


def button_row(title, subtitle, label, callback, style=None):
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    button = Gtk.Button(label=label, valign=Gtk.Align.CENTER, css_classes=[style] if style else [])
    button.connect("clicked", lambda *_: callback())
    row.add_suffix(button)
    row.set_activatable_widget(button)
    return row


def dependency_row(name, command):
    """A program that is installed, or the command that installs it."""
    row = Adw.ActionRow(title=name, subtitle=command or "Installed")
    row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic" if command
                             else "object-select-symbolic"))
    if command.startswith(("sudo ", "flatpak ")):
        button = Gtk.Button(label="Copy Command", valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda *_: button.get_clipboard().set(command))
        row.add_suffix(button)
    return row


class InstancePage(Adw.NavigationPage):
    def __init__(self, window, data):
        super().__init__(title=data.name)
        self.window, self.name, self.inst = window, data.name, data.inst
        self.problem_rows = []
        self.shown_problems = None
        self.syncing = False  # True while a control is changed by the app, not the user

        actions = Gio.SimpleActionGroup()
        menu = Gio.Menu()
        self.stopped_actions = []
        for key, label, needs_stop, callback in (
                ("rename", "Rename…", True, lambda *_: window.ask_name(
                    f"Rename {self.name}", "Rename", self.name,
                    lambda new: window.work(self.name, "Renaming…", core.rename, new, then=new))),
                ("duplicate", "Duplicate…", False, lambda *_: window.ask_name(
                    f"Duplicate {self.name}", "Duplicate", "",
                    lambda new: window.work(self.name, "Copying…", core.duplicate, new,
                                            message=f"{new} created. Start it to log in"),
                    "Settings are copied. The login is not.")),
                ("folder", "Open Folder", False, lambda *_: window.open_path(self.inst.home)),
                ("report", "Report Problem…", False, lambda *_: window.ask_report(self.name)),
                ("copy-macro", "Copy Macro Settings To…", False,
                 lambda *_: window.choose_macro_target(self.name)),
                ("screenshot", "Save Screenshot", False, lambda *_: window.save_shot(self.name)),
                ("delete", "Delete…", True, lambda *_: window.ask_delete(self.name))):
            action = Gio.SimpleAction(name=key)
            action.connect("activate", callback)
            actions.add_action(action)
            menu.append(label, f"page.{key}")
            if needs_stop:
                self.stopped_actions.append(action)
            if key == "screenshot":
                self.shot_action = action
            elif key == "copy-macro":
                self.copy_action = action
        self.insert_action_group("page", actions)
        header = Adw.HeaderBar()
        header.pack_end(Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu,
                                       tooltip_text="More Options"))

        page = Adw.PreferencesPage()
        for group in (self.build_overview(), self.build_problems(), self.build_desktop(data),
                      self.build_details(data), self.build_settings(data),
                      self.build_performance(data), self.build_repair()):
            page.add(group)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(header)
        self.set_child(view)
        self.update(data)
        threading.Thread(target=self.measure, daemon=True).start()

    def build_overview(self):
        self.avatar = Adw.Avatar(size=64, text=self.name, show_initials=True)
        exact = Pango.AttrList()
        exact.insert(Pango.attr_insert_hyphens_new(False))  # a hyphen would look like part of a name
        self.account, self.username = (
            Gtk.Label(xalign=0, css_classes=[style], wrap=True, attributes=exact,
                      wrap_mode=Pango.WrapMode.WORD_CHAR) for style in ("title-3", "dim-label"))
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.usage = Gtk.Label(xalign=0, css_classes=["caption", "dim-label", "numeric"], wrap=True)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True,
                       spacing=2)
        for w in (self.account, self.username, self.status, self.usage):
            text.append(w)
        self.button = PlayButton(self.window, valign=Gtk.Align.CENTER)
        top = Gtk.Box(spacing=14, margin_bottom=14)
        for w in (self.avatar, text, self.button):
            top.append(w)

        group = Adw.PreferencesGroup()
        holder = Adw.PreferencesRow(activatable=False, child=top, focusable=False)
        for side in ("top", "start", "end"):
            top.set_property(f"margin-{side}", 14)
        group.add(holder)
        return group

    def build_problems(self):
        self.problems = group = Adw.PreferencesGroup(title="Last Session", visible=False)
        log = Gtk.Button(label="View Log", valign=Gtk.Align.CENTER, css_classes=["flat"])
        log.connect("clicked", lambda *_: self.window.show_log(self.name))
        group.set_header_suffix(log)
        return group

    def build_desktop(self, data):
        self.desktop_group = group = Adw.PreferencesGroup()
        self.runtime = Adw.ComboRow(
            title="Run with", model=Gtk.StringList.new([p.NAME for p in core.RUNTIMES.values()]),
            selected=[*core.RUNTIMES].index(data.runtime))
        self.runtime.connect("notify::selected", self.change_runtime)
        self.desktop = Adw.SwitchRow(title="Separate desktop", active=data.meta["separate_desktop"])
        self.desktop.connect("notify::active", self.toggle_desktop)
        self.desktop_row = Adw.ActionRow()
        self.view_button = Gtk.Button(label="View", valign=Gtk.Align.CENTER)
        self.view_button.connect("clicked", lambda *_: self.window.view_desktop(self.name))
        self.stop_button = Gtk.Button(label="Stop", valign=Gtk.Align.CENTER)
        self.stop_button.connect("clicked", lambda *_: self.window.ask_stop_desktops([self.name]))
        self.desktop_row.add_suffix(self.view_button)
        self.desktop_row.add_suffix(self.stop_button)
        self.needed_row, self.shown_hint = None, ""
        self.macro = Adw.SwitchRow(title="Also start Revolution Macro",
                                   subtitle="Blocks your input to the game while it plays. "
                                            "Roblox may moderate accounts that use macros",
                                   active=data.meta["start_macro"])
        self.macro.connect("notify::active", lambda r, _: self.save(start_macro=r.get_active()))
        self.macro_button = Gtk.Button(label="View", valign=Gtk.Align.CENTER,
                                       tooltip_text="View the Macro's Window")
        self.macro_button.connect("clicked", lambda *_: self.window.work(
            self.name, "Opening macro…", core.view_desktop, "side"))
        self.macro.add_suffix(self.macro_button)
        self.preview, self.picture = preview_button(self.window, self.name, -1, 200)
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        hide = Gtk.Button(icon_name="view-conceal-symbolic", tooltip_text="Hide Preview",
                          css_classes=["osd", "circular"], halign=Gtk.Align.END,
                          valign=Gtk.Align.START, margin_top=8, margin_end=8)
        hide.connect("clicked", lambda *_: self.save(preview=False))
        overlay = Gtk.Overlay(child=self.preview)
        overlay.add_overlay(hide)
        self.show_button = Gtk.Button(icon_name="view-reveal-symbolic", tooltip_text="Show Preview",
                                      valign=Gtk.Align.CENTER, css_classes=["flat"])
        self.show_button.connect("clicked", lambda *_: self.save(preview=True))
        self.desktop_row.add_suffix(self.show_button)
        self.preview_row = Adw.PreferencesRow(child=overlay, activatable=False, visible=False,
                                              focusable=False)
        self.size = Adw.ComboRow(
            title="Desktop size", subtitle="Smaller is lighter, but the macro may not recognise the game",
            model=Gtk.StringList.new([s.replace("x", " × ") for s in desktop.MAIN_SIZES]),
            selected=desktop.MAIN_SIZES[1:].count(data.meta["desktop_size"]))
        self.size.connect("notify::selected", lambda r, _: self.save(
            desktop_size=desktop.MAIN_SIZES[r.get_selected()]))
        self.session = Adw.ActionRow(title="Macro session", css_classes=["property"])
        for row in (self.preview_row, self.runtime, self.desktop, self.macro, self.session,
                    self.desktop_row, self.size):
            group.add(row)
        return group

    def build_details(self, data):
        group = Adw.PreferencesGroup()
        self.played = Adw.ActionRow(title="Playtime", css_classes=["property"])
        self.disk = Adw.ActionRow(title="Disk use", subtitle="Measuring…", css_classes=["property"])
        colour = colour_row(ColourPicker(data.meta["colour"], lambda c: self.save(colour=c)))
        notes = Adw.EntryRow(title="Notes", text=data.meta["notes"], show_apply_button=True)
        notes.connect("apply", lambda *_: self.save(notes=notes.get_text().strip()[:200]))
        self.volume = volume = Adw.SpinRow.new_with_range(0, 100, 10)
        volume.set_title("Game volume (%)")
        volume.set_value(data.meta["volume"])
        volume.connect("notify::value", lambda r, _: self.window.set_volume(
            self.name, int(r.get_value())))
        for row in (self.played, self.disk, volume, colour, notes):
            group.add(row)
        return group

    def build_settings(self, data):
        self.settings_group = group = Adw.PreferencesGroup(title="Settings")
        self.sober_rows, self.graphics_row, self.config_error = [], None, ""
        if data.runtime == "sober":  # Nightcap has a settings window of its own
            self.build_sober_settings(group)
        self.fps_values = sorted({*roblox_data.FPS_CHOICES, self.inst.fps})  # keep a custom value
        fps = Adw.ComboRow(title="Frame rate limit",
                           subtitle="Roblox's own setting, also in its in-game menu",
                           model=Gtk.StringList.new(["60 FPS (default)" if v == -1 else f"{v} FPS"
                                                     for v in self.fps_values]),
                           selected=self.fps_values.index(self.inst.fps))
        fps.connect("notify::selected", lambda r, _: self.window.attempt(
            lambda: self.inst.apply_fps(self.fps_values[r.get_selected()])))
        self.fps_row = fps
        group.add(fps)
        self.apply_all = Gtk.Button(
            label="Apply to All…", valign=Gtk.Align.CENTER, css_classes=["flat"],
            tooltip_text="Copy these settings to every other instance")
        self.apply_all.connect("clicked", lambda *_: self.ask_apply_all())
        group.set_header_suffix(self.apply_all)
        return group

    def build_sober_settings(self, group):
        try:
            config = sober.read_config(self.inst.home / sober.CONFIG)
        except sober.ConfigError as e:
            config, self.config_error = {}, str(e)
        for key, title, subtitle, default, choices in sober.SETTINGS:
            value = config.get(key, default)
            if choices:
                values = [c[0] for c in choices]
                row = Adw.ComboRow(title=title, subtitle=subtitle,
                                   model=Gtk.StringList.new([c[1] for c in choices]),
                                   selected=values.index(value) if value in values else 0)
                row.connect("notify::selected",
                            lambda r, _, k=key, v=values: self.set_option(k, v[r.get_selected()]))
            else:
                row = Adw.SwitchRow(title=title, subtitle=subtitle, active=value is True)
                row.connect("notify::active", lambda r, _, k=key: self.set_option(k, r.get_active()))
            if key == "graphics_optimization_mode":
                self.graphics_row = row
            self.sober_rows.append(row)
            group.add(row)

    def build_performance(self, data):
        self.performance_group = group = Adw.PreferencesGroup(
            title="Performance", description="Limits apply the next time this instance starts.")
        self.low = Adw.SwitchRow(title="Low-resource mode", active=data.meta["low_resource"],
                                 subtitle="Performance graphics, for instances in the background",
                                 visible=data.runtime == "sober")
        self.low.connect("notify::active", self.toggle_low)
        group.add(self.low)
        self.macro_mode = Adw.SwitchRow(
            title="Macro performance mode", active=data.meta["macro_mode"],
            subtitle="Lowest graphics and 30 FPS, the most the macro looks at. "
                     "Turn it off if the macro misses things")
        self.macro_mode.connect("notify::active", self.toggle_macro_mode)
        group.add(self.macro_mode)
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**30
        for key, title, subtitle, top in (
                ("cpu_limit", "CPU limit", "Processor threads it may use. 0 means no limit",
                 os.cpu_count()),
                ("memory_limit", "Memory limit (GiB)",
                 "Slows down above this. 0 means no limit; below 2 may stutter", max(total, 1))):
            row = Adw.SpinRow.new_with_range(0, top, 1)
            row.set_title(title)
            row.set_subtitle(subtitle)
            row.set_value(data.meta[key])
            row.connect("notify::value", lambda r, _, k=key: self.save(**{k: int(r.get_value())}))
            group.add(row)
        return group

    def build_repair(self):
        group = Adw.PreferencesGroup(title="Logs and Repair")
        self.cache_row = button_row("Clear cache", "Fixes missing textures and frees space",
                                    "Clear", self.ask_clear)
        self.copy_row = button_row("Re-copy Roblox files", "Fixes a broken install. Keeps your login",
                                   "Re-copy", lambda: self.window.work(
                                       self.name, "Copying Roblox files…", core.recopy_files,
                                       message="Roblox files replaced"))
        for row in (button_row("Log", "What was reported last time. Login details are hidden",
                               "View", lambda: self.window.show_log(self.name)),
                    self.cache_row, self.copy_row):
            group.add(row)
        return group

    def measure(self):
        try:
            out = subprocess.run(["du", "-sb", "--", self.inst.dir], capture_output=True, text=True)
            text = size(int(out.stdout.split()[0]))
        except (OSError, ValueError, IndexError):
            text = "Unknown"
        GLib.idle_add(self.disk.set_subtitle, text)

    def update(self, data):
        idle = not data.pid and not data.busy
        self.avatar.set_text(data.account["display"] if data.account else data.name)
        self.avatar.set_custom_image(self.window.texture(data))
        name, second = data.account_names
        self.account.set_label(name)
        self.username.set_label(second)
        self.username.set_visible(bool(second))
        text, style = data.status
        self.status.set_label("● " + text)
        self.status.set_css_classes([style])
        self.usage.set_label(data.usage_text)
        self.usage.set_visible(bool(data.usage_text))
        self.button.update(data)
        total = data.meta["playtime"]
        if data.meta["session_open"]:
            total += time.time() - data.meta["last_started"]
        last = data.meta["last_started"]
        when = GLib.DateTime.new_from_unix_local(last).format("%x %H:%M") if last else ""
        self.played.set_subtitle(f"{duration(total)} · last played {when}" if last else "Not played yet")

        for action in self.stopped_actions:
            action.set_enabled(idle and not data.desktop)
        self.update_desktop(data)
        easy = data.meta["macro_mode"]  # it sets the frame rate and graphics itself
        self.fps_row.set_sensitive(idle and not easy)
        editable = idle and not self.config_error
        for row in self.sober_rows:
            row.set_sensitive(editable and not (row is self.graphics_row and self.low.get_active()))
        self.low.set_sensitive(editable and not easy)
        self.apply_all.set_sensitive(not self.config_error)
        self.apply_all.set_visible(len(self.window.data) > 1)
        self.macro_mode.set_visible(core.macro_installed() or easy)
        self.macro_mode.set_sensitive(idle and not data.desktop)
        self.copy_action.set_enabled((data.inst.home / macro_data.SETTINGS).exists()
                                     and len(self.window.data) > 1)
        self.settings_group.set_description(
            self.config_error or ("" if idle else "Stop this instance to change its settings."))
        self.cache_row.set_sensitive(idle)
        self.copy_row.set_sensitive(idle)

        # Reading the log is only worth it when the outcome may have changed.
        key = (data.pid, data.meta["last_ended"], data.meta["unexpected"])
        if key != self.shown_problems:
            self.shown_problems = key
            for row in self.problem_rows:
                self.problems.remove(row)
            found = [] if data.pid else roblox_data.problems(
                roblox_data.tail(self.inst.log), self.inst.program.PROBLEMS)
            if not found and data.meta["unexpected"]:
                found = [("Closed unexpectedly", "The log may say why. If it keeps happening, "
                                                 "clear the cache or re-copy the Roblox files.")]
            self.problem_rows = [Adw.ActionRow(title=t, subtitle=a, icon_name="dialog-warning-symbolic")
                                 for t, a in found]
            for row in self.problem_rows:
                self.problems.add(row)
            self.problems.set_visible(bool(found))

    def update_desktop(self, data):
        hint = desktop_hint()
        if hint != self.shown_hint:
            self.shown_hint = hint
            if self.needed_row:
                self.desktop_group.remove(self.needed_row)
            self.needed_row = dependency_row("More programs needed", hint) if hint else None
            if self.needed_row:
                self.desktop_group.add(self.needed_row)
        self.show_preview(self.window.previews.textures.get(self.name))
        on = data.meta["separate_desktop"]
        locked = data.pid or data.busy or data.desktop
        if not data.busy:  # as below
            self.runtime.set_selected([*core.RUNTIMES].index(data.runtime))
        self.runtime.set_sensitive(not locked)
        self.runtime.set_subtitle("Stop the desktop to change this" if data.desktop
                                  else "Stop this instance to change this" if data.pid
                                  else "Unstable. Only one Sober can run at a time"
                                  if data.runtime == "sober" else "Any number can run together")
        if not data.busy:
            self.desktop.set_active(on)  # undoes a change that could not be saved
        self.desktop.set_sensitive(not locked and (on or not hint))
        self.desktop.set_subtitle("Stop the desktop to change this" if data.desktop
                                  else "Stop this instance to change this" if data.pid
                                  else "Runs hidden, with its own pointer and keyboard")
        self.macro.set_active(data.meta["start_macro"])  # the Play menu changes it too
        self.macro.set_visible(on and core.macro_installed())
        self.size.set_visible(on)
        self.size.set_sensitive(not locked)
        self.session.set_visible(bool(data.macro_text))
        self.session.set_subtitle(GLib.markup_escape_text(data.macro_text))
        self.macro_button.set_visible(data.desktop and data.meta["start_macro"])
        self.macro_button.set_sensitive(not data.busy)
        self.desktop_row.set_visible(data.desktop or on)
        self.desktop_row.set_title("Desktop open" if data.desktop else "Desktop closed")
        self.desktop_row.set_subtitle("Uses memory until you stop it" if data.desktop
                                      else "Opens when the instance starts")
        self.view_button.set_sensitive(not data.busy)
        self.stop_button.set_visible(data.desktop)
        self.show_button.set_visible(data.desktop and self.window.prefs["previews"]
                                     and not data.meta["preview"])
        self.shot_action.set_enabled(data.desktop and not data.busy)
        self.stop_button.set_sensitive(not data.busy)

    def show_preview(self, texture):
        self.picture.set_paintable(texture)
        self.preview_row.set_visible(bool(texture))

    def save(self, **changes):
        self.window.attempt(lambda: self.inst.update(**changes))

    def toggle_desktop(self, row, _):
        if row.get_active() != self.inst.meta["separate_desktop"]:
            # Not on the UI thread: it may wait for another desktop that is starting.
            self.window.work(self.name, "Saving…", core.set_separate_desktop, row.get_active())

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

    def ask_clear(self):
        self.window.confirm(f"Clear {self.name}'s cache?",
                            "The first start afterwards will be slower. Your login is kept.",
                            "Clear", lambda: self.window.work(
                                self.name, "Clearing cache…", core.clear_cache,
                                message="Cache cleared"))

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
                                valign=Gtk.Align.START, max_children_per_line=4, row_spacing=12,
                                column_spacing=12, margin_top=12, margin_bottom=12,
                                margin_start=12, margin_end=12)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=self.flow, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.update()

    def update(self):
        shown = {n: d for n, d in self.window.data.items() if d.desktop and d.meta["preview"]}
        for name in set(self.pictures) - set(shown):
            self.flow.remove(self.pictures.pop(name)[0])
        for name, data in shown.items():
            if name not in self.pictures:
                button, picture = preview_button(self.window, name, 320, 180)
                label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END)
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                box.append(button)
                box.append(label)
                child = Gtk.FlowBoxChild(child=box, focusable=False)
                self.flow.append(child)
                self.pictures[name] = child, picture, label
                self.show_preview(name, self.window.previews.textures.get(name))
            self.pictures[name][2].set_label(f"{name} · {data.status[0]}")

    def show_preview(self, name, texture):
        if name in self.pictures:
            self.pictures[name][1].set_paintable(texture)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME, default_width=820, default_height=640,
                         width_request=360, height_request=400)
        self.busy, self.data, self.cards = {}, {}, {}
        self.prefs = core.settings()
        self.selecting = False
        self.cancelled = set()  # instances to stop, or not start, once their launch step ends
        self.avatars = Avatars(lambda: self.refresh())
        self.previews = Previews(self.show_preview)
        self.sound = ThreadPoolExecutor(max_workers=1)
        self.muting = None
        self.macro_logs = {}

        self.nav = Adw.NavigationView()
        self.nav.add(self.build_main())
        for signal in ("popped", "pushed"):
            self.nav.connect(signal, lambda *_: self.refresh())
        self.connect("notify::suspended", lambda *_: self.refresh())
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_content(self.toasts)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 620sp"))
        narrow.add_setter(self.bar, "orientation", Gtk.Orientation.VERTICAL)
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
        for label, action in (("Preferences", "app.preferences"), ("Welcome Guide", "app.welcome"),
                              (f"About {APP_NAME}", "app.about"), ("Quit", "app.quit")):
            menu.append(label, action)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main Menu", primary=True))
        self.select_button = Gtk.ToggleButton(icon_name="selection-mode-symbolic",
                                              tooltip_text="Select Instances")
        self.select_button.connect("toggled", lambda b: self.set_selecting(b.get_active()))
        header.pack_end(self.select_button)
        self.wall_button = Gtk.Button(icon_name="view-grid-symbolic", visible=False,
                                      tooltip_text="Show All Desktops")
        self.wall_button.connect("clicked", lambda *_: self.nav.push(WallPage(self)))
        header.pack_end(self.wall_button)

        self.search = Gtk.SearchEntry(placeholder_text="Search instances", hexpand=True,
                                      tooltip_text="Search (Ctrl+F)")
        self.search.connect("search-changed", lambda *_: self.filter_cards())
        self.search.connect("stop-search", lambda entry: entry.set_text(""))
        self.group_names = [None]
        self.group = Gtk.DropDown(model=Gtk.StringList.new(["All instances"]),
                                  tooltip_text="Show a group")
        # The button's label may shrink, so a long group name cannot widen the window.
        self.group.set_list_factory(self.group.get_factory())
        short = Gtk.SignalListItemFactory()
        short.connect("setup", lambda _, item: item.set_child(
            Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=20)))
        short.connect("bind", lambda _, item: item.get_child().set_label(
            item.get_item().get_string()))
        self.group.set_factory(short)
        self.group.connect("notify::selected", lambda *_: self.filter_cards())
        self.start_all = Gtk.Button(label="Start All")
        self.start_all.connect("clicked", lambda *_: self.start_together(self.shown()))
        self.stop_all = Gtk.Button(label="Stop All")
        self.stop_all.connect("clicked", lambda *_: self.stop_many(self.shown()))
        spacer = Gtk.Box(hexpand=True)
        controls = Gtk.Box(spacing=8)
        for w in (self.group, spacer, self.start_all, self.stop_all):
            controls.append(w)
        self.bar = Gtk.Box(spacing=8, margin_top=12, margin_start=18, margin_end=18)
        self.bar.append(self.search)
        self.bar.append(controls)

        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                valign=Gtk.Align.START, activate_on_single_click=True,
                                min_children_per_line=1, max_children_per_line=5,
                                row_spacing=6, column_spacing=6, margin_top=12, margin_bottom=18,
                                margin_start=12, margin_end=12)
        self.flow.connect("child-activated", self.card_activated)
        grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        grid.append(self.bar)
        self.results = Gtk.Stack(vexpand=True)
        self.results.add_named(Gtk.ScrolledWindow(
            child=self.flow, hscrollbar_policy=Gtk.PolicyType.NEVER), "cards")
        self.results.add_named(Adw.StatusPage(
            icon_name="system-search-symbolic", title="No Results Found",
            description="Try another name, account or note."), "none")
        grid.append(self.results)

        create = Gtk.Button(label="Create Your First Instance", halign=Gtk.Align.CENTER,
                            css_classes=["pill", "suggested-action"])
        create.connect("clicked", lambda *_: self.ask_create())
        empty = Adw.StatusPage(icon_name="applications-games-symbolic", title="No Instances Yet",
                               description="Each instance is a separate game with its own Roblox "
                                           "login, so you can run several at once.", child=create)
        self.stack = Gtk.Stack()
        self.stack.add_named(empty, "empty")
        self.stack.add_named(grid, "grid")

        actions = Gtk.ActionBar()
        self.selection_buttons = []
        for label, callback in (
                ("Save as Group…", self.ask_group), ("Stop", lambda: self.finish_selection(self.stop_many)),
                ("Start", lambda: self.finish_selection(self.start_together))):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, c=callback: c())
            actions.pack_end(button)
            self.selection_buttons.append(button)
        self.selection_bar = Gtk.Revealer(child=actions, reveal_child=False)

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", lambda *_: self.ask_stop_desktops(
            [n for n, d in self.data.items() if d.desktop_left_open]))
        view.add_top_bar(self.banner)
        view.add_bottom_bar(self.selection_bar)
        escape = Gtk.ShortcutController()
        escape.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                             Gtk.CallbackAction.new(self.escape)))
        view.add_controller(escape)
        self.main_page = Adw.NavigationPage(title=APP_NAME, tag="main", child=view)
        return self.main_page

    # --- state ---

    def refresh(self):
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
            self.previews.update(data, self.preview_need(data))
            self.warn_frozen(data)
            self.follow_macro(data)
        self.keep_sound()
        for name in set(self.cards) - set(self.data):
            self.flow.remove(self.cards.pop(name))
        for n, name in enumerate(self.data):
            if name not in self.cards:
                self.cards[name] = card = Card(self, name)
                card.check.set_visible(self.selecting)
                self.flow.insert(card, n)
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
        if not self.prefs["previews"] or not data.meta["preview"]:
            return None
        page = self.nav.get_visible_page()
        if self.is_visible() and not self.is_suspended():
            slower = 3 if data.meta["macro_mode"] else 1
            if page is self.main_page:
                return 2, slower / 15
            if isinstance(page, WallPage):
                return 1, slower / 15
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
            self.sound.submit(self.save_freeze, data.inst)

    def save_freeze(self, inst):
        try:
            report.make(inst, inst.dir / "last-freeze.zip")
        except Exception as e:  # nobody asked for it, so nobody is waiting
            print(f"intoxicated: no freeze report: {type(e).__name__}", file=sys.stderr)

    def follow_macro(self, data):
        if not data.desktop:
            self.macro_logs.pop(data.name, None)
            return
        log = self.macro_logs.setdefault(data.name, macro_data.MacroLog(data.inst))
        failed = log.failed_opens
        stopped = log.poll()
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
            data.macro_text = " · ".join(parts)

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
        save = Adw.EntryRow(title="Save as (optional)")
        rows = [save]
        for title in sorted(self.data[name].meta["links"]):
            row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle="Saved link")
            button = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["flat"],
                                valign=Gtk.Align.CENTER, tooltip_text=f"Forget {title}")
            button.connect("clicked", lambda _, t=title, r=row: forget(t, r))
            row.add_suffix(button)
            rows.append(row)
        self.ask_text(f"Join with {name}", "Paste a Roblox game or private server link."
                      + (" The game restarts to join it." if self.data[name].pid else ""),
                      "Join", "", check, join, extra=rows, title="Link")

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
            current = self.group_names[self.group.get_selected()]
            self.group_names = names
            self.group.set_model(Gtk.StringList.new(["All instances", *names[1:]]))
            self.group.set_selected(names.index(current) if current in names else 0)
        self.group.set_visible(len(names) > 1)

    def filter_cards(self):
        index = self.group.get_selected()
        group = self.group_names[index] if index < len(self.group_names) else None
        members = self.prefs["groups"].get(group)
        self.search.set_visible(len(self.data) >= 6)
        query = self.search.get_text().lower() if len(self.data) >= 6 else ""
        for name, card in self.cards.items():
            data = self.data[name]
            text = f"{name} {data.account_text} {data.meta['notes']}".lower()
            card.set_visible((members is None or name in members) and query in text)
        shown = [self.data[n] for n in self.shown()]
        self.results.set_visible_child_name("cards" if shown else "none")
        self.start_all.set_sensitive(any(not d.pid and not d.busy for d in shown))
        self.stop_all.set_sensitive(any(d.busy in LAUNCHING if d.busy else d.pid for d in shown))

    def shown(self):
        return [n for n, card in self.cards.items() if card.get_visible() and n in self.data]

    def open_instance(self, name):
        if name in self.data:
            self.nav.pop_to_tag("main")
            self.nav.push(InstancePage(self, self.data[name]))

    def card_activated(self, _flow, card):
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
        self.main_page.set_title(APP_NAME if not self.selecting else
                                 f"{count} Selected" if count else "Select Instances")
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

        def done(error):
            if error or failed:
                self.show_error(error or "\n".join(f"{n}: {e}" for n, e in failed.items()))

        delay = self.prefs["launch_delay"]
        self.background(names, "Waiting to start…", lambda: core.start_many(
            names, delay, lambda n, r: GLib.idle_add(show, n, r),
            lambda n: n in self.cancelled), done)

    def stop_many(self, names):
        for name in names:
            if self.busy.get(name) in LAUNCHING:
                self.cancelled.add(name)
                self.busy[name] = "Cancelling…"
            elif name in self.data and self.data[name].pid:
                self.work(name, "Stopping…", core.stop)
        self.refresh()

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
        """Ask for one line of text. check returns a complaint, or None if the text is fine."""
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

    def check_name(self, name):
        if not core.NAME_RE.fullmatch(name):
            return NAME_HELP
        return "That name is already taken." if core.Instance(name).dir.exists() else None

    def ask_name(self, heading, label, text, callback, body="Pick a new name."):
        self.ask_text(heading, body, label, text, self.check_name, callback)

    def ask_create(self):
        names = list(self.data)
        source = Adw.ComboRow(title="Copy settings from",
                              model=Gtk.StringList.new(
                                  [core.RUNTIMES[core.default_runtime()].NAME, *names]))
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
                      self.check_name, create, (source, colour_row(picker)))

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
                            wrap_mode=Gtk.WrapMode.WORD_CHAR)
        scroller = Gtk.ScrolledWindow(child=text, vexpand=True)

        def load(*_):
            lines = roblox_data.redact(roblox_data.tail(core.Instance(name).log)).splitlines()[-2000:]
            text.get_buffer().set_text("\n".join(lines) or "No log yet. Start this instance first.")
            GLib.idle_add(lambda: scroller.emit("scroll-child", Gtk.ScrollType.END, False) and False)

        def copy(*_):
            buffer = text.get_buffer()
            self.get_clipboard().set(buffer.get_text(*buffer.get_bounds(), False))
            self.toast("Log copied, with login details hidden")

        header = Adw.HeaderBar()
        for icon, tip, callback in (("view-refresh-symbolic", "Refresh", load),
                                    ("edit-copy-symbolic", "Copy", copy)):
            button = Gtk.Button(icon_name=icon, tooltip_text=tip)
            button.connect("clicked", callback)
            header.pack_start(button)
        view = Adw.ToolbarView(content=scroller)
        view.add_top_bar(header)
        load()
        Adw.Dialog(title=f"{name} Log", child=view, content_width=760, content_height=560).present(self)

    def show_welcome(self):
        def group(title, rows, description=""):
            g = Adw.PreferencesGroup(title=title, description=description)
            for row in rows:
                g.add(row)
            return g

        page = Adw.PreferencesPage()
        page.add(group("How It Works", [
            Adw.ActionRow(title=t, subtitle=s, icon_name=i) for i, t, s in (
                ("list-add-symbolic", "Create an instance", "One for each Roblox account"),
                ("media-playback-start-symbolic", "Press Play and log in",
                 "The login is remembered for that instance only"),
                ("view-grid-symbolic", "Start the others", "They all run side by side"))]))
        page.add(group("Account Risk", [], "Nightcap and Sober do not support multiple instances, "
                       "because Roblox acts against them. Accounts used this way may be moderated. "
                       f"{APP_NAME} is not affiliated with Nightcap, Sober or Roblox."))
        page.add(group("Needed Programs", [
            dependency_row("Nightcap", "" if nightcap.installed() else "yay -S nightcap-bin"
                           if shutil.which("pacman") else "Get it from github.com/CoderDayton/nightcap"),
            dependency_row("Sober (optional, unstable)", "" if sober.installed() else sober.INSTALL),
            dependency_row("pasta", "" if shutil.which("pasta") else install_hint("passt")),
            dependency_row("Separate desktops (optional)", desktop_hint()),
            dependency_row("Muting and volume (optional)",
                           "" if shutil.which("pactl") else "Install pactl"),
            dependency_row("Revolution Macro (optional)", "" if core.macro_installed() else
                           "Get it from its own website if you want to use it")]))
        start = Gtk.Button(label="Get Started", css_classes=["pill", "suggested-action"],
                           halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=18)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        view.add_bottom_bar(start)
        dialog = Adw.Dialog(title=f"Welcome to {APP_NAME}", child=view, content_width=460,
                            content_height=620)
        start.connect("clicked", lambda *_: dialog.close())
        dialog.connect("closed", lambda *_: self.set_prefs(welcomed=True))
        dialog.present(self)
        return GLib.SOURCE_REMOVE

    def show_preferences(self):
        app = self.get_application()
        dialog = Adw.PreferencesDialog()
        page = Adw.PreferencesPage()
        general = Adw.PreferencesGroup(title="General")
        delay = Adw.SpinRow.new_with_range(0, 60, 1)
        delay.set_title("Delay between launches")
        delay.set_subtitle("Seconds to wait when starting several instances")
        delay.set_value(self.prefs["launch_delay"])
        delay.connect("notify::value", lambda r, _: self.set_prefs(launch_delay=int(r.get_value())))
        general.add(delay)
        for key, title, subtitle in (
                ("tray", "Tray icon", "Closing the window keeps Intoxicated in the tray"),
                ("notifications", "Notifications", "Tell me when an instance or macro stops unexpectedly"),
                ("previews", "Live previews", "Show a small picture of each separate desktop"),
                ("avatars", "Avatar pictures",
                 "Sends each account's user ID to Roblox to download its picture")):
            row = Adw.SwitchRow(title=title, subtitle=subtitle, active=self.prefs[key])
            row.connect("notify::active", lambda r, _, k=key: self.set_prefs(**{k: r.get_active()}))
            general.add(row)
        links = Adw.SwitchRow(title="Open Roblox links", active=links_enabled(),
                              subtitle="Choose an instance when you press Play on the Roblox website")

        def toggle_links(row, _):
            if row.get_active() == links_enabled():
                return
            try:
                enable_links() if row.get_active() else restore_links()
            except (core.Error, GLib.Error) as e:
                row.set_active(links_enabled())
                self.show_error(getattr(e, "message", None) or e)

        links.connect("notify::active", toggle_links)
        general.add(links)
        page.add(general)

        if self.prefs["groups"]:
            groups = Adw.PreferencesGroup(title="Groups")
            for name, members in sorted(self.prefs["groups"].items()):
                row = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=", ".join(members))
                remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                    css_classes=["flat"], tooltip_text=f"Remove group {name}")

                def drop(_, name=name, row=row):
                    self.set_prefs(groups={g: m for g, m in self.prefs["groups"].items() if g != name})
                    groups.remove(row)

                remove.connect("clicked", drop)
                row.add_suffix(remove)
                groups.add(row)
            page.add(groups)
        dialog.add(page)
        dialog.present(self)
        app.update_tray(self)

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
        dialog = Adw.Dialog(title="Join With…", content_width=420)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"],
                           valign=Gtk.Align.START)

        def picked(data):
            dialog.close()
            if data.pid:
                self.confirm(f"Restart {data.name}?",
                             "It is already running, so it has to restart to join. "
                             "It will leave its current game.", "Restart and Join",
                             lambda: self.work(data.name, "Restarting…", core.restart, link))
            else:
                self.join(data.name, link)

        for data in self.data.values():
            row = Adw.ActionRow(title=data.name, activatable=not data.busy, sensitive=not data.busy,
                                subtitle=GLib.markup_escape_text(
                                    f"{data.account_text} · {data.status[0]}"))
            avatar = Adw.Avatar(size=36, show_initials=True,
                                text=data.account["display"] if data.account else data.name)
            avatar.set_custom_image(self.texture(data))
            row.add_prefix(avatar)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _, d=data: picked(d))
            rows.append(row)
        for side in ("top", "bottom", "start", "end"):
            rows.set_property(f"margin-{side}", 14)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=rows, propagate_natural_height=True, max_content_height=460))
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        dialog.present(self)

    def closing(self, *_):
        if self.get_application().hide_to_tray(self):
            return True
        GLib.source_remove(self.timer)
        return False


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
                               ("new-instance", lambda *_: self.shortcut(Window.ask_create)),
                               ("find", lambda *_: self.shortcut(Window.find))):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", callback)
            self.add_action(action)
        log = Gio.SimpleAction(name="view-log", parameter_type=GLib.VariantType("s"))
        log.connect("activate", self.view_log)
        self.add_action(log)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("app.new-instance", ["<Control>n"])
        self.set_accels_for_action("app.find", ["<Control>f"])

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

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
            items = [(f"Open {APP_NAME}", self.activate), (None, None)]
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
