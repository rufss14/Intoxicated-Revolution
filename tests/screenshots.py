#!/usr/bin/env python3
"""Takes pictures of the app, off-screen, with made-up accounts. Those in docs/images are real.

    python3 tests/screenshots.py --screenshots /tmp
Needs what test_gui.py needs, and grim. The live previews show our own logo.
"""
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import test_gui

test_gui.__file__ = __file__  # test_gui starts this file again inside headless sway
test_gui.SCENARIOS = {"main-window": (1000, 760), "instance-page": (1000, 760)}


class Driver(test_gui.Driver):
    def __getattr__(self, name):  # scenario names are file names here
        if name in ("main-window", "instance-page"):
            return getattr(self, name.replace("-", "_"))
        raise AttributeError(name)

    def picture(self):
        """Return our logo on black, in the form Preview.read() returns."""
        from gi.repository import GdkPixbuf
        size, width, height = 900, 1920, 1080
        logo = GdkPixbuf.Pixbuf.new_from_file_at_size(
            str(test_gui.PROJECT / "data/IntoxicatedLogo.png"), size, size)
        source, step, channels = logo.get_pixels(), logo.get_rowstride(), logo.get_n_channels()
        out = bytearray(width * height * 4)
        for y in range(size):
            row = source[y * step:y * step + size * channels]
            start = ((y + (height - size) // 2) * width + (width - size) // 2) * 4
            for offset, channel in enumerate((2, 1, 0)):  # RGB to BGRX
                out[start + offset:start + size * 4:4] = row[channel::channels]
        return width, height, width * 4, bytes(out)

    def prepare(self):
        self.shot = lambda name: None
        self.Adw.StyleManager.get_default().set_color_scheme(self.Adw.ColorScheme.FORCE_DARK)
        yield from self.welcome()
        macro = Path(os.environ["HOME"]) / ".local/share/flatpak/app" / self.core.MACRO_ID
        macro.mkdir(parents=True)  # makes its option appear
        os.environ.pop("FLATPAK_USER_DIR", None)
        picture = self.picture()
        self.desktop.Preview = lambda inst: mock.Mock(read=lambda halvings=0: picture)
        self.fake("main", "builder", colour="blue")
        self.fake("hive", "beekeeper", colour="yellow", separate_desktop=True, start_macro=True)
        self.fake("trading", "trader", colour="purple", notes="Trading account")
        self.fake("new", ready=False)
        self.core.start_macro = lambda name: None  # there is no real macro here
        self.open_desktop("hive")
        self.window.start_many(["hive", "main"])
        yield self.running("hive", "main")
        (self.desktop.folder(self.core.Instance("hive")) / "locked").touch()
        self.window.fullscreen()
        yield lambda: "hive" in self.window.previews.textures
        yield 2500  # usage figures need two readings

    def save(self):
        subprocess.run(["grim", str(self.screenshots / f"{self.scenario}.png")], check=True)

    def main_window(self):
        yield from self.prepare()
        self.window.cards["trading"].button.button.popup()
        yield 700
        self.save()

    def instance_page(self):
        yield from self.prepare()
        self.window.open_instance("hive")
        yield 1200
        self.save()


test_gui.Driver = Driver
if __name__ == "__main__":
    sys.exit(test_gui.main())
