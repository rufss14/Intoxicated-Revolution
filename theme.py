"""The app's colours and CSS.

Colours follow pywal's colors.json when there is one, so the app matches a desktop themed from its
wallpaper. Without it, a built-in palette follows the light or dark style of the system.
"""
import json
import os
import re
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

FALLBACK = {
    True: {"base": "#141218", "text": "#e8e0ec", "primary": "#c9a6ff",
           "success": "#8fd49a", "warning": "#e6c26a", "danger": "#ff8f9c"},
    False: {"base": "#fbf7ff", "text": "#1d1a22", "primary": "#6d2fd0",
            "success": "#1c6b30", "warning": "#7a5600", "danger": "#b3202e"},
}
COLOURS = {"blue": "#3584e4", "teal": "#2190a4", "green": "#3a944a", "yellow": "#c88800",
           "orange": "#ed5b00", "red": "#e62d42", "pink": "#d56199", "purple": "#9141ac"}


def wal_file():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "wal/colors.json"


def rgb(colour):
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, t):
    """The colour t of the way from a to b."""
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(rgb(a), rgb(b)))


def luminance(colour):
    def linear(v):
        v /= 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = map(linear, rgb(colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    light, dark = sorted((luminance(a), luminance(b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def legible(colour, on, toward, target=4.5):
    """colour, moved toward another until it can be read on a ground."""
    for step in range(21):
        found = mix(colour, toward, step / 20)
        if contrast(found, on) >= target:
            return found
    return toward


def wal_seeds(path):
    """The colours in pywal's file, or None if it has no usable ones."""
    try:
        data = json.loads(path.read_text())
        colours = data["colors"]
        seeds = {"base": data["special"]["background"], "text": colours["color7"],
                 "primary": colours["color1"], "success": colours["color2"],
                 "warning": colours["color3"], "danger": colours["color1"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(c, str) and re.fullmatch("#[0-9a-fA-F]{6}", c) for c in seeds.values()):
        return None
    # A wallpaper's first accent need not be red, and danger has to read as danger.
    seeds["danger"] = mix(seeds["danger"], "#ff4d5e", 0.7)
    return seeds


def roles(seeds):
    """Every colour the app uses, from a few. The mixes are those of the user's Quickshell."""
    base, text = seeds["base"], seeds["text"]
    primary = legible(seeds["primary"], base, text)
    container = mix(mix(base, text, 0.07), primary, 0.08)
    picked = mix(container, primary, 0.26)
    return {
        "base": base, "fg": text, "primary": primary, "on_primary": base,
        "surface": mix(base, primary, 0.03), "section": container,
        "high": mix(mix(base, text, 0.12), primary, 0.10),
        "picked": picked, "on_picked": legible(mix(primary, text, 0.6), picked, text),
        "dim": legible(mix(base, text, 0.66), container, text),
        **{name: legible(seeds[name], container, text) for name in ("success", "warning", "danger")},
    }


def css(colours):
    variables = "".join(f"  --i-{name.replace('_', '-')}: {value};\n"
                        for name, value in colours.items())
    adwaita = {
        "accent-bg-color": "primary", "accent-fg-color": "on-primary", "accent-color": "primary",
        "window-bg-color": "base", "window-fg-color": "fg", "view-bg-color": "base",
        "view-fg-color": "fg", "headerbar-bg-color": "base", "headerbar-fg-color": "fg",
        "headerbar-backdrop-color": "base", "card-bg-color": "section", "card-fg-color": "fg",
        "dialog-bg-color": "surface", "dialog-fg-color": "fg", "popover-bg-color": "high",
        "popover-fg-color": "fg",
    }
    variables += "".join(f"  --{name}: var(--i-{role});\n" for name, role in adwaita.items())
    dots = "".join(f".dot.c-{n} {{ background: {c}; }}\n" for n, c in COLOURS.items())
    return f":root {{\n{variables}}}\n" + STYLE + dots


# Corners are modest at rest and open when a tile is picked or on, as in the Quickshell kit.
STYLE = """
window.studio { background: var(--i-base); color: var(--i-fg); }

.heading-black { font-size: 22px; font-weight: 900; }
.numeral { font-size: 46px; font-weight: 900; }
.numeral.small { font-size: 30px; }
.stage .numeral { font-size: 26px; line-height: 1.15; }
.stage .numeral.small { font-size: 20px; }
.readout { font-size: 24px; font-weight: 900; }
.strong { font-weight: 600; }
.dim { color: var(--i-dim); }
.caption { font-size: 12px; }
.symbol { font-family: "Material Symbols Rounded"; font-size: 20px; font-weight: normal; }
.symbol.big { font-size: 56px; }
.symbol.small { font-size: 16px; }

.tile, .stage, .field-tile, .slider-tile {
  background: var(--i-section); color: var(--i-fg); border-radius: 20px;
  transition: border-radius 450ms cubic-bezier(.4, 0, .2, 1), background 300ms,
              transform 180ms cubic-bezier(.3, 1.35, .5, 1);
}
button.tile { padding: 0; border: none; box-shadow: none; font-weight: normal; min-height: 64px; }
button.tile:hover { background: color-mix(in srgb, var(--i-section), var(--i-fg) 7%);
                    border-radius: 24px; transform: scale(1.012); }
button.tile:active { transform: scale(0.97); }
button.tile:focus-visible { outline: 2px solid var(--i-primary); outline-offset: 1px; }
button.tile:disabled { opacity: 1; filter: opacity(.6); }
.tile.on, button.tile.on:hover {
  background: var(--i-picked); color: var(--i-on-picked); border-radius: 30px; }
.tile.on .dim { color: var(--i-on-picked); opacity: .8; }
.tile.armed, button.tile.armed:hover {
  background: color-mix(in srgb, var(--i-section), var(--i-warning) 30%); }

.stage { padding: 12px 16px; border-radius: 26px; }
.stage.on { background: var(--i-picked); color: var(--i-on-picked); }
.stage.on .dim { color: var(--i-on-picked); opacity: .8; }
.bars { color: var(--i-primary); }
.field-tile, .slider-tile { padding: 14px; }

.badge { color: var(--i-high); transition: color 300ms; }
.badge.on { color: var(--i-primary); }
.badge-icon { color: var(--i-fg); }
.on > .badge-icon { color: var(--i-on-primary); }
.badge.soft { color: var(--i-picked); }
.badge.soft.danger { color: alpha(var(--i-danger), .28); }

scale.fat { padding: 0; }
scale.fat trough { min-height: 12px; border-radius: 999px; background: var(--i-high); }
scale.fat highlight { min-height: 12px; border-radius: 999px; background: var(--i-primary); }
scale.fat slider { min-width: 6px; min-height: 30px; margin: -9px 0; border-radius: 999px;
                   background: var(--i-primary); }

.pill { border-radius: 999px; }
button.chip { border-radius: 999px; padding: 6px 14px; background: var(--i-high); }
button.chip:checked { background: var(--i-primary); color: var(--i-on-primary); }

.status { font-weight: 700; font-size: 12px; }
.status.success, .on .status.success { color: var(--i-success); }
.status.warning { color: var(--i-warning); }
.status.error { color: var(--i-danger); }
.status.accent { color: var(--i-primary); }
.status.dim-label { color: var(--i-dim); }

.instance-card { border-radius: 30px; }
.instance-card:focus-visible { outline: 2px solid var(--i-primary); outline-offset: 1px; }
button.pin { opacity: 0; transition: opacity 300ms; }
.instance-card:hover button.pin, .instance-card:focus-within button.pin, button.pin:checked {
  opacity: 1; }
@keyframes rise { from { opacity: 0; transform: translateY(14px); }
                  to { opacity: 1; transform: translateY(0); } }
.instance { padding: 16px 12px 12px 12px; }
.preview { padding: 0; border-radius: 14px; }
.preview picture { border-radius: 14px; }
.dot { min-width: 10px; min-height: 10px; border-radius: 999px; }
.swatch { min-width: 30px; min-height: 30px; padding: 0; border-radius: 999px; }
.swatch:checked { outline: 2px solid currentColor; outline-offset: 2px; }
.swatch.none { border: 2px dashed alpha(currentColor, .4); }
.log { background: var(--i-base); }
""" + "".join(f".swatch.c-{n} {{ background: {c}; }}\n" for n, c in COLOURS.items())


# Parts of a page arrive one after another.
STYLE += "".join(
    f".enter-{n} {{ animation: rise 500ms cubic-bezier(.4, 0, .2, 1) {n * 45}ms backwards; }}\n"
    for n in range(8))


class Theme:
    """Keeps the display in the current colours, and follows changes to them."""

    def __init__(self):
        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.style = Adw.StyleManager.get_default()
        self.style.connect("notify::dark", lambda *_: self.apply())
        path = wal_file()
        self.monitor = None
        if path.parent.is_dir():
            self.monitor = Gio.File.new_for_path(str(path)).monitor_file(
                Gio.FileMonitorFlags.WATCH_MOVES, None)
            self.monitor.connect("changed", lambda *_: self.later())
        self.waiting = 0
        self.apply()

    def later(self):
        """Once the file has been still for a moment: it is written in pieces."""
        if self.waiting:
            GLib.source_remove(self.waiting)
        self.waiting = GLib.timeout_add(300, self.apply)

    def apply(self):
        self.waiting = 0
        seeds = wal_seeds(wal_file())
        if seeds:
            dark = luminance(seeds["base"]) < 0.18
            self.style.set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark
                                        else Adw.ColorScheme.FORCE_LIGHT)
        self.provider.load_from_string(css(roles(seeds or FALLBACK[self.style.get_dark()])))
        return GLib.SOURCE_REMOVE
