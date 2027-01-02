"""The app's widgets: tiles and decks that show what they control. No instance logic.

A page opens on a Stage that says the answer in large type. Below it, Groups of tiles: a switch is
a whole tile, a choice is a row of cards, a number is a wide slider.
"""
import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, GObject, Graphene, Gsk, Gtk, Pango, PangoCairo

GAP = 10
# Milliseconds. Things ease gently away and into place, and nothing moves at rest. Slower than
# usual for an app, which felt sharp. Adwaita jumps to the end if animations are turned off.
ENTER, EXIT, MOVE, STAGGER, STAGGER_CAP = 500, 320, 550, 45, 270


def tween(widget, duration, step, done=None):
    """Play step(0 to 1), starting and ending softly."""
    animation = Adw.TimedAnimation.new(widget, 0, 1, duration,
                                       Adw.CallbackAnimationTarget.new(step))
    animation.set_easing(Adw.Easing.EASE_IN_OUT_CUBIC)
    if done:
        animation.connect("done", lambda *_: done())
    animation.play()
    return animation


def smooth(t):
    """Ease 0 to 1 in and out."""
    t = min(max(t, 0), 1)
    return t * t * (3 - 2 * t)


def fade_in(widget, duration=ENTER):
    """Fade the widget in now, if it can be seen."""
    if widget.get_mapped():
        tween(widget, duration, widget.set_opacity)


def fading(widget):
    """Make the widget fade in every time it appears."""
    widget.connect("map", fade_in)
    return widget


# --- icons ---

def _has_symbols():
    return any(f.get_name() == "Material Symbols Rounded"
               for f in PangoCairo.FontMap.get_default().list_families())


# Material Symbols name -> the closest symbolic icon, for computers without that font.
FALLBACK_ICONS = {
    "add": "list-add-symbolic", "play_arrow": "media-playback-start-symbolic",
    "stop": "media-playback-stop-symbolic", "restart_alt": "view-refresh-symbolic",
    "desktop_windows": "video-display-symbolic", "visibility": "view-reveal-symbolic",
    "volume_up": "audio-volume-high-symbolic", "volume_off": "audio-volume-muted-symbolic",
    "delete": "user-trash-symbolic", "edit": "document-edit-symbolic",
    "content_copy": "edit-copy-symbolic", "folder_open": "folder-open-symbolic",
    "bug_report": "dialog-warning-symbolic", "warning": "dialog-warning-symbolic",
    "check": "object-select-symbolic", "link": "insert-link-symbolic",
    "description": "text-x-generic-symbolic", "cleaning_services": "edit-clear-all-symbolic",
    "download": "folder-download-symbolic", "photo_camera": "camera-photo-symbolic",
    "memory": "drive-harddisk-symbolic", "speed": "power-profile-performance-symbolic",
    "chevron_right": "go-next-symbolic",
    "crop_square": "window-maximize-symbolic", "smart_toy": "system-run-symbolic", "keep": "view-pin-symbolic", "move_to_inbox": "go-down-symbolic",
    "add_link": "insert-link-symbolic", "remove": "list-remove-symbolic",
}


def icon(name, size=""):
    """An icon by its Material Symbols name. size is "", "small" or "big"."""
    if _has_symbols():
        return Gtk.Label(label=name, css_classes=["symbol", *([size] if size else [])],
                         halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)
    image = Gtk.Image(icon_name=FALLBACK_ICONS.get(name, "applications-system-symbolic"),
                      halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    image.set_pixel_size({"small": 16, "big": 48}.get(size, 20))
    return image


def label(text="", *classes, wrap=False, **kwargs):
    """Left-aligned text that gives way when space is short."""
    widget = Gtk.Label(label=text, xalign=0, css_classes=list(classes), **kwargs)
    if wrap:
        widget.set_wrap(True)
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    return widget


def set_class(widget, name, on):
    (widget.add_css_class if on else widget.remove_css_class)(name)


# --- shapes ---

def _radius(name, angle):
    def wave(petals, power):
        return (0.5 + 0.5 * math.cos(petals * angle)) ** power
    if name == "cookie9":
        return 0.89 + 0.11 * wave(9, 1)
    if name == "cookie6":
        return 0.86 + 0.14 * wave(6, 1)
    if name == "clover":
        return 0.62 + 0.38 * wave(4, 0.55)
    if name == "squircle":
        return (abs(math.cos(angle)) ** 4 + abs(math.sin(angle)) ** 4) ** -0.25
    return 1.0


SAMPLES = 96
_radii = {}


def radii(name):
    """The outline of a shape as distances from its centre, the largest being 1."""
    if name not in _radii:
        found = [_radius(name, n / SAMPLES * math.tau) for n in range(SAMPLES)]
        _radii[name] = [r / max(found) for r in found]
    return _radii[name]


class Shape(Gtk.Widget):
    """A Material shape in the widget's CSS colour, which morphs when it changes.

    With a picture, the picture is cut to the shape instead.
    """

    def __init__(self, size=40, shape="circle", **kwargs):
        super().__init__(width_request=size, height_request=size, halign=Gtk.Align.CENTER,
                         valign=Gtk.Align.CENTER, **kwargs)
        self.name, self.texture = shape, None
        self.now = self.start = radii(shape)
        self.animation = Adw.SpringAnimation.new(
            self, 0, 1, Adw.SpringParams.new(0.9, 1, 140),
            Adw.CallbackAnimationTarget.new(self.step))

    def set_shape(self, shape):
        if shape == self.name:
            return
        self.name, self.start = shape, self.now
        if self.get_mapped():
            self.animation.play()  # jumps to the end if the system turned animations off
        else:
            self.step(1)

    def set_texture(self, texture):
        if texture is not self.texture:
            self.texture = texture
            self.queue_draw()

    def step(self, t, *_):
        self.now = [a + (b - a) * t for a, b in zip(self.start, radii(self.name))]
        self.queue_draw()

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        cx, cy, size = width / 2, height / 2, min(width, height) / 2
        path = Gsk.PathBuilder()
        for n, r in enumerate(self.now):
            angle = n / SAMPLES * math.tau - math.pi / 2
            point = cx + math.cos(angle) * r * size, cy + math.sin(angle) * r * size
            (path.line_to if n else path.move_to)(*point)
        path.close()
        path = path.to_path()
        if self.texture:
            snapshot.push_fill(path, Gsk.FillRule.WINDING)
            snapshot.append_texture(self.texture, Graphene.Rect().init(
                cx - size, cy - size, size * 2, size * 2))
            snapshot.pop()
        else:
            snapshot.append_fill(path, Gsk.FillRule.WINDING, self.get_color())


class Badge(Gtk.Overlay):
    """An icon on a shape. On, it turns from a circle into the page's shape."""

    def __init__(self, symbol, size=40, shape="cookie9", soft=False, big=False):
        self.shape = Shape(size, css_classes=["badge", *(["soft"] if soft else [])])
        super().__init__(child=self.shape, halign=Gtk.Align.START, valign=Gtk.Align.CENTER,
                         can_target=False)
        self.on_shape = shape
        self.symbol = icon(symbol, "big" if big else "")
        self.symbol.add_css_class("badge-icon")
        self.add_overlay(self.symbol)

    def set_on(self, on):
        self.shape.set_shape(self.on_shape if on else "circle")
        set_class(self.shape, "on", on)
        set_class(self, "on", on)


class Avatar(Gtk.Overlay):
    """An account's picture, or its first letter, cut to a shape."""

    def __init__(self, size=72):
        self.shape = Shape(size, css_classes=["badge"])
        super().__init__(child=self.shape, halign=Gtk.Align.CENTER, can_target=False)
        self.letter = Gtk.Label(css_classes=["readout", "badge-icon"])
        self.add_overlay(self.letter)

    def update(self, name, texture, on=False):
        self.letter.set_label(name[:1].upper())
        self.letter.set_visible(not texture)
        self.shape.set_texture(texture)
        self.shape.set_shape("cookie9" if on else "circle")
        set_class(self.shape, "on", on)
        set_class(self, "on", on)


# --- layout ---

class TileLayout(Gtk.LayoutManager):
    """Even columns, as many as fit. No holes: the last tile stretches over what is left."""

    def __init__(self, min_tile=200, max_columns=4):
        super().__init__()
        self.min_tile, self.max_columns = min_tile, max_columns

    @staticmethod
    def children(widget):
        child = widget.get_first_child()
        while child:
            if child.should_layout():
                yield child
            child = child.get_next_sibling()

    def columns(self, children, width):
        narrowest = max((c.measure(Gtk.Orientation.HORIZONTAL, -1).minimum for c in children),
                        default=0)
        tile = max(self.min_tile, narrowest)
        count = max(1, min((width + GAP) // (tile + GAP), self.max_columns, len(children)))
        while count > 2 and len(children) % count and not len(children) % (count - 1):
            count -= 1
        return count

    def rows(self, widget, width):
        """Yield (children with their x and width, height) for each row."""
        children = list(self.children(widget))
        if not children:
            return
        columns = self.columns(children, width)
        cell = (width - GAP * (columns - 1)) / columns
        for start in range(0, len(children), columns):
            row = []
            for n, child in enumerate(children[start:start + columns]):
                x = round(n * (cell + GAP))
                last = start + n == len(children) - 1
                row.append((child, x, width - x if last else round(cell)))
            yield row, max(c.measure(Gtk.Orientation.VERTICAL, w).natural for c, _, w in row)

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget, orientation, for_size):
        children = list(self.children(widget))
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [c.measure(orientation, -1) for c in children]
            least = max((s.minimum for s in sizes), default=0)
            columns = max(1, min(len(children), self.max_columns))
            natural = max(least, self.min_tile) * columns + GAP * (columns - 1)
            return least, natural, -1, -1
        width = for_size if for_size > 0 else self.do_measure(widget, Gtk.Orientation.HORIZONTAL,
                                                              -1)[1]
        heights = [height for _, height in self.rows(widget, width)]
        total = sum(heights) + GAP * max(0, len(heights) - 1)
        return total, total, -1, -1

    def do_allocate(self, widget, width, _height, _baseline):
        y = 0
        for row, height in self.rows(widget, width):
            for child, x, w in row:
                area = Gdk.Rectangle()
                area.x, area.y, area.width, area.height = x, y, w, height
                child.size_allocate(area, -1)
            y += height + GAP


def tiles(*children, min_tile=200, max_columns=4):
    box = Gtk.Box()
    box.set_layout_manager(TileLayout(min_tile, max_columns))
    for child in children:
        box.append(child)
    return box


class Page(Gtk.ScrolledWindow):
    """One centred column that scrolls."""

    def __init__(self, width=780):
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=GAP * 2,
                           margin_top=12, margin_bottom=24, margin_start=12, margin_end=12)
        super().__init__(child=Adw.Clamp(child=self.box, maximum_size=width,
                                         tightening_threshold=width - 80),
                         hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)

    def append(self, child):
        # The first screenful rises in, one part after another, when the page is opened.
        count = len(list(TileLayout.children(self.box)))
        if count < 8:
            child.add_css_class(f"enter-{count}")
        self.box.append(child)
        return child


class Group(Gtk.Box):
    """A large heading, then tiles. No card of its own: the tiles are the surfaces."""

    title = GObject.Property(type=str, default="")

    def __init__(self, title="", *children, description="", suffix=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=GAP, title=title)
        self.head = Gtk.Box(spacing=GAP, margin_start=4, visible=bool(title or suffix))
        heading = label(title, "heading-black", hexpand=True,
                        accessible_role=Gtk.AccessibleRole.HEADING)
        self.head.append(heading)
        if suffix:
            self.head.append(suffix)
        self.description = label(description, "dim", "caption", wrap=True, margin_start=4,
                                 visible=bool(description))
        super().append(self.head)
        super().append(self.description)
        for child in children:
            self.append(child)

    def set_description(self, text):
        self.description.set_label(text)
        self.description.set_visible(bool(text))


class CardGrid(Gtk.Widget):
    """Equal cards in as many columns as fit. They slide to new places, and fade in and out."""

    def __init__(self, min_card=220, max_columns=4):
        super().__init__(hexpand=True, valign=Gtk.Align.START)
        self.min_card, self.max_columns = min_card, max_columns
        self.cards, self.order = [], []
        self.places, self.starts, self.alpha = {}, {}, {}
        self.progress, self.animation, self.columns, self.width = 1, None, 0, 0

    def add(self, card):
        card.set_parent(self)
        card.set_child_visible(False)
        self.cards.append(card)

    def remove(self, card):
        self.cards.remove(card)
        for kept in (self.places, self.starts, self.alpha):
            kept.pop(card, None)
        if card in self.order:
            self.order.remove(card)
        card.unparent()
        self.queue_resize()

    def arrange(self, cards):
        """Show these, in this order."""
        if cards == self.order:
            return
        leaving = [c for c in self.order if c not in cards]
        entering = [c for c in cards if c not in self.order]
        self.order = list(cards)
        for card in entering:
            self.places.pop(card, None)  # it has nowhere to slide from
            card.set_child_visible(True)
            if self.get_mapped():
                delay = min(STAGGER * cards.index(card), STAGGER_CAP)
                self.fade(card, 0, 1, ENTER, delay)
            else:
                card.set_opacity(1)
        for card in leaving:
            card.set_can_target(False)
            if self.get_mapped():
                self.fade(card, card.get_opacity(), 0, EXIT, 0, lambda c=card: self.gone(c))
            else:
                self.gone(card)
        for card in cards:
            card.set_can_target(True)
        self.move()

    def fade(self, card, start, end, duration, delay, done=None):
        if old := self.alpha.get(card):
            old.pause()
        card.set_opacity(start)
        animation = Adw.TimedAnimation.new(
            card, start, end, duration + delay,
            Adw.CallbackAnimationTarget.new(lambda t: card.set_opacity(
                start + (end - start) * smooth((t * (duration + delay) - delay) / duration))))
        animation.set_easing(Adw.Easing.LINEAR)
        animation.set_value_from(0)
        animation.set_value_to(1)
        if done:
            animation.connect("done", lambda *_: done())
        self.alpha[card] = animation
        animation.play()

    def gone(self, card):
        if card not in self.order:
            card.set_child_visible(False)
            self.places.pop(card, None)

    def move(self):
        """Slide every card from where it is now to where it belongs."""
        self.starts = dict(self.places)
        if self.animation:
            self.animation.pause()
        self.queue_resize()
        if not self.get_mapped() or not self.starts:
            self.progress = 1
            return
        self.progress = 0

        def step(value):
            self.progress = value
            self.queue_allocate()
        self.animation = tween(self, MOVE, step)

    def count_columns(self, width):
        narrowest = max((c.measure(Gtk.Orientation.HORIZONTAL, -1).minimum for c in self.order),
                        default=0)
        tile = max(self.min_card, narrowest)
        return max(1, min((width + GAP) // (tile + GAP), self.max_columns))

    def rows(self, width):
        columns = self.count_columns(width)
        cell = (width - GAP * (columns - 1)) // columns
        height = max((c.measure(Gtk.Orientation.VERTICAL, cell).natural for c in self.order),
                     default=0)
        for n, card in enumerate(self.order):
            yield card, (n % columns) * (cell + GAP), (n // columns) * (height + GAP), cell, height

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            least = max((c.measure(orientation, -1).minimum for c in self.cards), default=0)
            return least, max(least, self.min_card), -1, -1
        width = for_size if for_size > 0 else self.min_card
        total = max((y + h for _, _, y, _, h in self.rows(width)), default=0)
        return total, total, -1, -1

    def do_size_allocate(self, width, _height, _baseline):
        # Resizing the window moves cards too, but only a change of columns is worth a slide.
        columns = self.count_columns(width)
        if self.columns and columns != self.columns and width != self.width:
            self.starts, self.progress = dict(self.places), 0
            GLib.idle_add(lambda: self.move() and False)
        self.columns, self.width = columns, width
        targets = {card: (x, y, w, h) for card, x, y, w, h in self.rows(width)}
        for card in self.cards:
            if not card.get_child_visible():
                continue
            card.measure(Gtk.Orientation.HORIZONTAL, -1)
            if card in targets:
                x, y, w, h = targets[card]
                if card in self.starts and self.progress < 1:
                    old = self.starts[card]
                    x = round(old[0] + (x - old[0]) * self.progress)
                    y = round(old[1] + (y - old[1]) * self.progress)
                self.places[card] = (x, y, w, h)
            elif card in self.places:  # fading out, where it was
                x, y, w, h = self.places[card]
            else:
                continue
            area = Gdk.Rectangle()
            area.x, area.y, area.width, area.height = x, y, w, h
            card.size_allocate(area, -1)

    def do_dispose(self):
        while self.cards:
            self.cards.pop().unparent()


# --- the top of a page ---

class StageLayout(Gtk.LayoutManager):
    """One slim row: shape, words, buttons. The buttons go below when there is no room."""

    @staticmethod
    def parts(widget):
        art = widget.get_first_child()
        words = art.get_next_sibling()
        return art, words, words.get_next_sibling()

    def split(self, widget, width):
        """Return the sizes of the parts, and whether the buttons fit beside the words."""
        art, words, actions = self.parts(widget)
        side = art.measure(Gtk.Orientation.HORIZONTAL, -1).natural + GAP + 4
        buttons = actions.measure(Gtk.Orientation.HORIZONTAL, -1).natural
        needed = words.measure(Gtk.Orientation.HORIZONTAL, -1).natural
        beside = width < 0 or side + min(needed, 220) + GAP + buttons <= width
        return side, buttons, beside

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget, orientation, for_size):
        art, words, actions = self.parts(widget)
        if orientation == Gtk.Orientation.HORIZONTAL:
            side = self.split(widget, -1)[0]
            least = max(side + words.measure(orientation, -1).minimum,
                        actions.measure(orientation, -1).minimum)
            natural = (side + words.measure(orientation, -1).natural + GAP
                       + actions.measure(orientation, -1).natural)
            return least, max(least, natural), -1, -1
        side, buttons, beside = self.split(widget, for_size)
        room = for_size - side - (buttons + GAP if beside else 0)
        text = words.measure(orientation, max(room, -1) if for_size >= 0 else -1)
        top = max(text.natural, art.measure(orientation, -1).natural)
        below = actions.measure(orientation, buttons if beside else for_size).natural
        height = max(top, below) if beside else top + GAP + below
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, _baseline):
        art, words, actions = self.parts(widget)
        side, buttons, beside = self.split(widget, width)
        art_size = side - GAP - 4
        below = actions.measure(Gtk.Orientation.VERTICAL, buttons if beside else width).natural
        top = height if beside else height - below - GAP

        def place(child, x, y, w, h):
            area = Gdk.Rectangle()
            area.x, area.y, area.width, area.height = x, y, w, h
            child.size_allocate(area, -1)

        place(art, 0, (top - art_size) // 2, art_size, art_size)
        place(words, side, 0, width - side - (buttons + GAP if beside else 0), top)
        if beside:
            place(actions, width - buttons, (height - below) // 2, buttons, below)
        else:
            place(actions, 0, top + GAP, width, below)


class Stage(Gtk.Box):
    """What the page is about, read at a glance: a shape, one large value, a line and buttons."""

    def __init__(self, art):
        super().__init__(css_classes=["stage"])
        inner = Gtk.Box(hexpand=True)
        inner.set_layout_manager(StageLayout())
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.caption = label("", "caption", "strong", "dim", ellipsize=Pango.EllipsizeMode.END)
        self.value = label("", "numeral")
        self.line = label("", "caption", "dim", wrap=True)
        for widget in (self.caption, self.value, self.line):
            words.append(widget)
        self.actions = Adw.WrapBox(child_spacing=GAP, line_spacing=GAP, valign=Gtk.Align.CENTER)
        self.art = art
        for widget in (art, words, self.actions):
            inner.append(widget)
        self.append(inner)

    def say(self, caption, value, line="", on=False):
        self.caption.set_label(caption)
        self.caption.set_visible(bool(caption))
        if value != self.value.get_label():
            self.value.set_label(value)
            fade_in(self.value)
        set_class(self.value, "small", len(value) > 14)
        self.line.set_label(line)
        self.line.set_visible(bool(line))
        set_class(self, "on", on)


# --- charts ---

class Bars(Gtk.Widget):
    """A column for each (name, amount), in the widget's CSS colour. The last one is now."""

    def __init__(self, height=96):
        super().__init__(height_request=height, hexpand=True, css_classes=["bars"])
        self.amounts = []

    def set_values(self, values, describe):
        """describe(amount) gives the words for a column's tooltip and for screen readers."""
        amounts = [amount for _, amount in values]
        text = "\n".join(f"{name}: {describe(amount)}" for name, amount in values if amount)
        self.set_tooltip_text(text or "Nothing played yet")
        self.update_property([Gtk.AccessibleProperty.LABEL], [text or "Nothing played yet"])
        if amounts != self.amounts:
            self.amounts = amounts
            self.queue_draw()

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        if not self.amounts:
            return
        gap, count = 4, len(self.amounts)
        column = (width - gap * (count - 1)) / count
        most = max(*self.amounts, 3600)  # so that one short game does not fill the chart
        colour = self.get_color()
        for n, amount in enumerate(self.amounts):
            tall = max(4, height * amount / most)
            area = Graphene.Rect().init(n * (column + gap), height - tall, column, tall)
            shape = Gsk.RoundedRect()
            shape.init_from_rect(area, min(column / 2, tall / 2, 8))
            faded = colour.copy()
            faded.alpha *= 1 if amount else .18
            snapshot.push_rounded_clip(shape)
            snapshot.append_color(faded, area)
            snapshot.pop()


# --- tiles ---

class _Tile(Gtk.Button):
    """A whole card that can be pressed: badge, name and one line."""

    title = GObject.Property(type=str, default="")
    subtitle = GObject.Property(type=str, default="")

    def __init__(self, title, subtitle="", symbol="check", shape="cookie9", soft=False, **kwargs):
        super().__init__(css_classes=["tile"], title=title, subtitle=subtitle, **kwargs)
        self.badge = Badge(symbol, shape=shape, soft=soft)
        self.name = label(title, "strong", wrap=True)
        self.detail = label(subtitle, "dim", "caption", wrap=True, visible=bool(subtitle))
        self.words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER,
                             hexpand=True)
        self.words.append(self.name)
        self.words.append(self.detail)
        self.row = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=14,
                           margin_end=14)
        self.row.append(self.badge)
        self.row.append(self.words)
        self.set_child(self.row)
        self.connect("notify::title", lambda *_: self.name.set_label(self.title))
        self.connect("notify::subtitle", lambda *_: self.show_detail(self.subtitle))
        self.update_property([Gtk.AccessibleProperty.LABEL], [title])

    def show_detail(self, text):
        self.detail.set_label(text)
        self.detail.set_visible(bool(text))
        self.update_property([Gtk.AccessibleProperty.DESCRIPTION], [text])

    def set_subtitle(self, text):
        self.subtitle = text

    def get_subtitle(self):
        return self.subtitle

    def get_title(self):
        return self.title


class SwitchTile(_Tile):
    """On or off. The whole tile is the switch."""

    active = GObject.Property(type=bool, default=False)

    def __init__(self, title, subtitle="", symbol="check", active=False):
        super().__init__(title, subtitle, symbol, accessible_role=Gtk.AccessibleRole.SWITCH)
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER, can_target=False, focusable=False)
        self.row.append(self.switch)
        self.connect("notify::active", lambda *_: self.show_active())
        self.connect("clicked", lambda *_: self.set_active(not self.active))
        self.set_active(active)
        self.show_active()

    def show_active(self):
        self.switch.set_active(self.active)
        self.badge.set_on(self.active)
        set_class(self, "on", self.active)
        self.update_state([Gtk.AccessibleState.CHECKED], [int(self.active)])

    def set_active(self, on):
        if bool(on) != self.active:  # GObject would also announce a value that did not change
            self.active = bool(on)

    def get_active(self):
        return self.active


class ActionTile(_Tile):
    """Something to do. confirm asks for a second press, for what cannot be undone."""

    def __init__(self, title, subtitle="", symbol="chevron_right", callback=None, confirm=False,
                 danger=False, arrow=True):
        super().__init__(title, subtitle, symbol, shape="squircle", soft=True)
        set_class(self.badge.shape, "danger", danger)
        self.callback, self.confirm, self.timer = callback, confirm, 0
        if arrow:
            self.row.append(icon("chevron_right"))
        self.connect("clicked", lambda *_: self.press())
        self.connect("unmap", lambda *_: self.disarm())

    def press(self):
        if self.confirm and not self.timer:
            self.timer = GLib.timeout_add(4000, self.disarm)
            self.add_css_class("armed")
            self.show_detail("Press again to confirm")
        else:
            self.disarm()
            if self.callback:
                self.callback()

    def disarm(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
            self.remove_css_class("armed")
            self.show_detail(self.subtitle)
        return GLib.SOURCE_REMOVE


class ChoiceDeck(Gtk.Box):
    """One of a few, as cards, or of many, as chips. choices are (label, detail, icon)."""

    title = GObject.Property(type=str, default="")
    selected = GObject.Property(type=int, default=0)

    def __init__(self, title, choices, selected=0, chips=False, subtitle=""):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, title=title)
        self.chips, self.buttons, self.syncing = chips, [], False
        self.heading = label(title, "strong", margin_start=4, visible=bool(title))
        self.subtitle = label(subtitle, "dim", "caption", wrap=True, margin_start=4,
                              visible=bool(subtitle))
        self.cards = (Adw.WrapBox(child_spacing=6, line_spacing=6) if chips
                      else tiles(min_tile=150))
        for widget in (self.heading, self.subtitle, self.cards):
            self.append(widget)
        self.connect("notify::selected", lambda *_: self.show_selected())
        self.set_choices(choices, selected)

    def set_choices(self, choices, selected=0):
        for button in self.buttons:
            self.cards.remove(button)
        self.buttons = []
        for n, (name, detail, symbol) in enumerate(choices):
            button = self.chip(name) if self.chips else self.card(name, detail, symbol)
            if self.buttons:
                button.set_group(self.buttons[0])
            button.connect("toggled", self.toggled, n)
            self.buttons.append(button)
            self.cards.append(button)
        self.set_selected(selected)
        self.show_selected()

    def chip(self, name):
        return Gtk.ToggleButton(child=Gtk.Label(label=name, ellipsize=Pango.EllipsizeMode.END,
                                                max_width_chars=24), css_classes=["chip"])

    def card(self, name, detail, symbol):
        button = Gtk.ToggleButton(css_classes=["tile"])
        button.badge = Badge(symbol or "check")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=12,
                      margin_bottom=10, margin_start=10, margin_end=10)
        button.badge.set_halign(Gtk.Align.CENTER)
        box.append(button.badge)
        for text, classes in ((name, ("strong",)), (detail, ("dim", "caption"))):
            if text:
                line = label(text, *classes, wrap=True, justify=Gtk.Justification.CENTER)
                line.set_xalign(0.5)
                box.append(line)
        button.set_child(box)
        return button

    def toggled(self, button, n):
        if button.get_active() and not self.syncing:
            self.set_selected(n)

    def show_selected(self):
        self.syncing = True
        for n, button in enumerate(self.buttons):
            on = n == self.selected
            button.set_active(on)
            set_class(button, "on", on and not self.chips)
            if not self.chips:
                button.badge.set_on(on)
        self.syncing = False

    def set_selected(self, n):
        if n != self.selected:
            self.selected = n

    def get_selected(self):
        return self.selected

    def set_subtitle(self, text):
        self.subtitle.set_label(text)
        self.subtitle.set_visible(bool(text))

    def get_subtitle(self):
        return self.subtitle.get_label()


class SliderTile(Gtk.Box):
    """A number on a wide track, with a large reading. on_change is called once it settles."""

    title = GObject.Property(type=str, default="")

    def __init__(self, title, value, top, step, readout, on_change, bottom=0, symbol="speed"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                         css_classes=["slider-tile"], title=title)
        self.readout, self.on_change, self.step, self.timer = readout, on_change, step, 0
        head = Gtk.Box(spacing=8)
        head.append(icon(symbol, "small"))
        head.append(label(title, "strong", hexpand=True))
        self.figure = label("", "readout")
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, bottom, top, step)
        self.scale.add_css_class("fat")
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        # A plain wheel scrolls the page, rather than changing what it passes over.
        for controller in self.scale.observe_controllers():
            if isinstance(controller, Gtk.EventControllerScroll):
                controller.set_propagation_phase(Gtk.PropagationPhase.NONE)
        track = Gtk.Box(spacing=8)
        track.append(self.button("remove", f"Less {title.lower()}", -1))
        track.append(self.scale)
        track.append(self.button("add", f"More {title.lower()}", 1))
        for widget in (head, self.figure, track):
            self.append(widget)
        self.scale.set_value(value)
        self.figure.set_label(readout(round(value)))
        self.scale.connect("value-changed", lambda *_: self.changed())
        # Closing the page must not drop the last change.
        self.connect("unrealize", lambda *_: self.flush())

    def button(self, symbol, name, direction):
        button = Gtk.Button(child=icon(symbol), css_classes=["circular"], valign=Gtk.Align.CENTER,
                            tooltip_text=name)
        button.connect("clicked", lambda *_: self.scale.set_value(
            self.scale.get_value() + direction * self.step))
        return button

    def get_value(self):
        value = self.scale.get_value()
        return int(round(value / self.step) * self.step)

    def set_value(self, value):
        """Show a value from elsewhere, unless the user is changing it."""
        if not self.timer and value != self.get_value():
            self.scale.set_value(value)
            GLib.source_remove(self.timer)
            self.timer = 0

    def changed(self):
        self.figure.set_label(self.readout(self.get_value()))
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(300, self.flush)

    def flush(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
            self.on_change(self.get_value())
        return GLib.SOURCE_REMOVE


class FieldTile(Gtk.Box):
    """A line of text on its own card. Saved on Enter, or when the focus leaves."""

    title = GObject.Property(type=str, default="")

    def __init__(self, title, text, on_commit, placeholder="", max_length=0):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                         css_classes=["field-tile"], title=title)
        self.saved, self.on_commit = text, on_commit
        self.entry = Gtk.Entry(text=text, placeholder_text=placeholder, max_length=max_length)
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.entry.connect("activate", lambda *_: self.commit())
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: self.commit())
        self.entry.add_controller(focus)
        self.append(label(title, "strong"))
        self.append(self.entry)

    def commit(self):
        text = self.entry.get_text().strip()
        if text != self.saved:
            self.saved = text
            self.on_commit(text)
