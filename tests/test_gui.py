#!/usr/bin/env python3
"""Drives the real app off-screen, with throwaway data and fake programs.

Needs sway and pasta. Never starts Nightcap or Sober, uses the network or shows windows.
    python3 tests/test_gui.py [--screenshots FOLDER]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from unittest import mock

PROJECT = Path(__file__).resolve().parents[1]
SCENARIOS = {"launch": (900, 680), "edit": (420, 700)}  # name -> window size
FAKE_FLATPAK = """#!/bin/sh
[ "$1" = info ] && exit 0
echo "$*" >> "$HOME/calls"
exec sleep 120
"""
FAKE_NIGHTCAP = """#!/bin/sh
echo "$*" >> "$HOME/calls"
[ -e "$HOME/crash" ] && { sleep 2; echo boom; exit 1; }
ls "$XDG_RUNTIME_DIR" > "$HOME/runtime-folder"
exec sleep 120
"""
FAKE_VIEWER = """#!/bin/sh
echo "$*" >> "$HOME/viewed"
"""


# --- outer process: one headless sway per scenario ---

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--screenshots", type=Path, help="save pictures of the app here")
    parser.add_argument("--inside", choices=SCENARIOS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return Driver(args.inside, args.screenshots).run()
    missing = [tool for tool in ("sway", "pasta") if not shutil.which(tool)]
    if missing:
        print(f"SKIPPED: install {', '.join(missing)} to run this test")
        return 0
    if args.screenshots:
        args.screenshots = args.screenshots.resolve()
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="intoxicated-test-") as tmp:
        running = {name: start(name, Path(tmp) / name, args.screenshots) for name in SCENARIOS}
        return int(not all([finish(name, *job) for name, job in running.items()]))


def start(name, tmp, screenshots):
    (tmp / "bin").mkdir(parents=True)
    (tmp / "home").mkdir()
    (tmp / "bin/mocktail").write_text(FAKE_NIGHTCAP)
    (tmp / "bin/mocktail").chmod(0o755)
    (tmp / "bin/flatpak").write_text(FAKE_FLATPAK)
    (tmp / "bin/flatpak").chmod(0o755)
    (tmp / "bin/vncviewer").write_text(FAKE_VIEWER)
    (tmp / "bin/vncviewer").chmod(0o755)
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--inside", name]
    if screenshots:
        command += ["--screenshots", str(screenshots)]
    (tmp / "run.sh").write_text(f"""#!/bin/sh
"$@" > "{tmp}/log" 2>&1
echo $? > "{tmp}/status"
swaymsg exit
""")
    quoted = " ".join(f"'{part}'" for part in command)
    (tmp / "sway.conf").write_text(f"""output HEADLESS-1 resolution 1000x760
default_border none
for_window [app_id=".*"] floating enable
exec sh '{tmp}/run.sh' {quoted}
""")
    env = {k: v for k, v in os.environ.items() if k not in
           ("SWAYSOCK", "WAYLAND_DISPLAY", "DISPLAY", "XDG_DATA_HOME", "XDG_CONFIG_HOME")}
    env |= {"HOME": f"{tmp}/home", "XDG_CACHE_HOME": f"{tmp}/cache",
            "INTOXICATED_DIR": f"{tmp}/instances", "PATH": f"{tmp}/bin:{env['PATH']}",
            "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "WLR_RENDERER": "pixman",
            "GDK_BACKEND": "wayland", "GSK_RENDERER": "cairo"}
    return tmp, subprocess.Popen(["sway", "--unsupported-gpu", "-c", str(tmp / "sway.conf")], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def finish(name, tmp, sway):
    try:
        sway.wait(timeout=90)
    except subprocess.TimeoutExpired:
        sway.terminate()
        sway.wait()
    log = (tmp / "log").read_text() if (tmp / "log").exists() else "The app never started"
    status = (tmp / "status").read_text().strip() if (tmp / "status").exists() else "none"
    passed = status == "0" and "PASS" in log and "CRITICAL" not in log
    print(f"{name}: {'ok' if passed else 'FAILED'}")
    if not passed:
        print(log)
    return passed


# --- inner process: the app itself ---

class Driver:
    def __init__(self, scenario, screenshots):
        sys.path.insert(0, str(PROJECT))
        import intoxicated_gui as gui
        import tray
        from gi.repository import Adw, Gio, GLib, Graphene, Gsk, Gtk
        self.gui, self.core, self.data = gui, gui.core, gui.roblox_data
        self.desktop = gui.desktop
        runtime = Path(os.environ["HOME"]).parent / "runtime"
        self.desktop.folder = lambda inst: runtime / inst.name  # not beside the user's desktops
        self.desktop.accepts = lambda path: True  # a real desktop would be started otherwise
        gui.sober.running = lambda: False  # the user's may be open
        self.desktop.TOOLS = {"sway": "sway"}  # so the result does not depend on this computer
        self.Adw, self.GLib, self.Graphene, self.Gsk, self.Gtk = Adw, GLib, Graphene, Gsk, Gtk
        self.scenario, self.screenshots = scenario, screenshots
        self.failed = True
        self.notes = []
        tray.WATCHER = "org.intoxicated.TestWatcher"  # keeps the icon out of the user's tray
        self.app = gui.App()
        self.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE
                           | Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.app.send_notification = lambda key, note: self.notes.append(key)
        self.starting = self.app.connect_after("activate", self.begin)

    def run(self):
        self.app.run(["intoxicated"])
        for inst in self.core.instances():  # also after a failure
            if inst.pid:
                self.core.stop(inst.name)
            self.desktop.stop(inst)
        return int(self.failed)

    def begin(self, _app):
        self.app.disconnect(self.starting)  # opening the window again must not start over
        Adw = self.Adw
        dark = self.scenario == "launch"
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
        self.window = self.app.window()
        self.window.set_default_size(*SCENARIOS[self.scenario])
        self.steps = getattr(self, self.scenario)()
        self.GLib.idle_add(self.advance)

    def advance(self, condition=None, deadline=0):
        """Run steps. Each yields a condition to wait for, or a pause in milliseconds."""
        try:
            if condition and not condition():
                assert time.monotonic() < deadline, "timed out waiting for the step above"
                self.GLib.timeout_add(100, self.advance, condition, deadline)
                return False
            wait = next(self.steps)
        except StopIteration:
            self.failed = False
            print("PASS")
            self.app.quit()
        except Exception:
            traceback.print_exc()
            if self.steps.gi_frame:
                print(f"stopped at line {self.steps.gi_frame.f_lineno}")
            self.app.quit()
        else:
            if callable(wait):
                self.GLib.timeout_add(100, self.advance, wait, time.monotonic() + 15)
            else:
                self.GLib.timeout_add(wait, self.advance)
        return False

    # --- helpers ---

    def fake(self, name, account=None, ready=True, **meta):
        self.core.create(name)
        self.core.set_runtime(name, meta.pop("runtime", "nightcap"))
        inst = self.core.Instance(name)
        app_data = inst.app_data
        (app_data / "LocalStorage").mkdir(parents=True)
        if ready:
            (inst.home / inst.program.SETUP_MARKER).touch()
            (app_data / self.data.FPS_FILE).write_text('<int name="FramerateCap">-1</int>')
        if account:
            (app_data / "LocalStorage/appStorage.json").write_text(json.dumps(
                {"UserId": "1", "Username": account, "DisplayName": account.title()}))
        inst.update(**meta)
        return inst

    def open_desktop(self, name):
        """Pretend this instance's desktop is running. Real ones are too slow to start here."""
        inst = self.core.Instance(name)
        self.desktop.folder(inst).mkdir(parents=True)
        proc = subprocess.Popen(["sleep", "300"])
        self.desktop.save_state(inst, {"desktop": [proc.pid, self.core.start_time(proc.pid)],
                                       "display": 99, "apps": [], "ready": True})
        (self.desktop.folder(inst) / "vnc.sock").touch()
        self.window.refresh()
        return inst

    def walk(self, widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from self.walk(child)
            child = child.get_next_sibling()

    def find(self, parent, kind, **props):
        for widget in self.walk(parent):
            if isinstance(widget, kind) and all(widget.get_property(k) == v
                                                for k, v in props.items()):
                return widget
        raise AssertionError(f"no {kind.__name__} with {props}")

    def click(self, label):
        self.find(self.window, self.Gtk.Button, label=label).emit("clicked")

    @property
    def dialog(self):
        return self.window.get_visible_dialog()

    def respond(self, text=None):
        """Fill in the open question and accept it."""
        dialog = self.dialog
        if text is not None:
            self.find(dialog, self.Adw.EntryRow).set_text(text)
        assert dialog.get_response_enabled("ok")
        dialog.emit("response::ok", "ok")
        dialog.force_close()

    def running(self, *names):
        return lambda: ({n for n, d in self.window.data.items() if d.pid} == set(names)
                        and not self.window.busy)

    def status(self, name):
        return self.window.data[name].status[0]

    def shot(self, name):
        needed = self.window.nav.get_visible_page().get_child().measure(
            self.Gtk.Orientation.HORIZONTAL, -1).minimum
        assert needed <= self.window.get_width(), f"{name} is cut off: it needs {needed} pixels"
        if not self.screenshots:
            return
        window = self.window
        width, height = window.get_width(), window.get_height()
        snapshot = self.Gtk.Snapshot()
        self.Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node:
            renderer = self.Gsk.CairoRenderer()
            renderer.realize_for_display(window.get_display())
            area = self.Graphene.Rect().init(0, 0, width, height)
            renderer.render_texture(node, area).save_to_png(str(self.screenshots / f"{name}.png"))
            renderer.unrealize()

    def welcome(self):
        yield lambda: self.dialog
        yield 400  # let the opening animation finish
        self.shot(f"{self.scenario}-welcome")
        self.dialog.close()
        yield lambda: self.core.settings()["welcomed"] and not self.dialog
        self.window.set_prefs(avatars=False, launch_delay=1)  # no network use in tests

    # --- scenarios ---

    def launch(self):
        window, core, app = self.window, self.core, self.app
        yield from self.welcome()
        self.fake("main", "builder", colour="blue")
        self.fake("alt", "trader", colour="purple", notes="Trading account")
        self.fake("other", ready=False)
        (self.fake("broken").home / "crash").touch()
        window.refresh()
        assert self.status("main") == "Ready" and self.status("other") == "Needs setup"
        assert window.data["main"].account_text == "Builder (@builder)"

        # an instance that dies by itself is reported
        window.toggle("broken")
        yield lambda: self.status("broken") == "Closed unexpectedly"
        assert self.notes == ["closed-broken"], self.notes

        # select, save as a group, then start only that group
        window.select_button.set_active(True)
        for name in ("main", "alt"):
            window.cards[name].check.set_active(True)
        yield 300
        assert window.main_page.get_title() == "2 Selected"
        self.shot("launch-select")
        window.ask_group()
        self.respond("Trading & co")
        assert core.settings()["groups"] == {"Trading & co": ["alt", "main"]}
        window.group.set_selected(1)
        assert window.shown() == ["alt", "main"]
        self.click("Start All")
        yield self.running("alt", "main")
        yield lambda: "CPU" in window.data["main"].usage_text or not window.data["main"].usage
        self.shot("launch-running")

        # Stop All also cancels launches that are still waiting
        window.group.set_selected(0)
        self.click("Stop All")
        yield self.running()
        window.start_many(["alt", "main"])
        yield 300
        self.click("Stop All")
        yield self.running()
        assert not window.cancelled

        # links: refuse bad ones, drop the login ticket, join with the chosen instance
        window.choose_instance("https://example.com")
        assert self.dialog.get_heading() == "Something Went Wrong"
        self.dialog.force_close()
        window.choose_instance("roblox-player:1+gameinfo:SECRET"
                               "+placelauncherurl:https%3A%2F%2Fx%2F%3FplaceId%3D77")
        yield 400
        self.shot("launch-join")
        self.find(self.dialog, self.gui.studio.ActionTile, title="main").emit("clicked")
        yield self.running("main")
        calls = (core.Instance("main").home / "calls").read_text()
        assert "roblox://experiences/start?placeId=77" in calls and "SECRET" not in calls

        # a desktop that outlives the game is pointed out, and can be viewed and stopped
        assert not window.cards["alt"].view.get_visible() and not window.banner.get_revealed()
        core.Instance("alt").update(separate_desktop=True)
        self.open_desktop("alt")
        assert window.banner.get_revealed() and window.cards["alt"].view.get_visible()
        assert "View alt's Desktop" in [item[0] for item in app.tray.items]
        window.toggle("alt")
        yield self.running("alt", "main")
        assert not window.banner.get_revealed() and window.cards["alt"].view.get_visible()
        window.cards["alt"].view.emit("clicked")
        viewed = Path(os.environ["HOME"]) / "viewed"
        yield lambda: viewed.exists() and not window.busy
        assert "alt/vnc.sock" in viewed.read_text()
        window.toggle("alt")
        yield self.running("main")
        yield 500  # let the banner slide in
        self.shot("launch-desktop")
        assert "alt's desktop" in window.banner.get_title()
        dict(app.tray.items)["Stop alt's Desktop…"]()
        assert self.dialog.get_heading() == "Stop alt's desktop?"
        self.dialog.force_close()
        self.open_desktop("other")
        assert window.banner.get_button_label() == "Stop Desktops"
        window.banner.emit("button-clicked")
        assert "Nightcap" not in self.dialog.get_body()
        self.respond()
        yield lambda: not window.busy and not any(d.desktop for d in window.data.values())
        assert not window.banner.get_revealed()

        # one instance that cannot be saved, as on a full disk, must not end the refresh timer
        settle, core.Instance.settle = core.Instance.settle, mock.Mock(side_effect=OSError("full"))
        assert window.refresh() == self.GLib.SOURCE_CONTINUE
        core.Instance.settle = settle

        # tray menu over D-Bus, as a desktop panel would use it
        labels = [item[0] for item in app.tray.items]
        assert "Stop main" in labels and "Start alt" in labels, labels
        subprocess.Popen(["busctl", "--user", "call", app.tray.name, "/MenuBar",
                          "com.canonical.dbusmenu", "Event", "isvu",
                          str(labels.index("Stop main") + 1), "clicked", "s", "", "0"])
        yield self.running()

        # several run together, and each sees nothing of the others
        core.Instance("alt").update(separate_desktop=False)
        window.refresh()
        window.start_many(["alt", "main"])
        yield self.running("alt", "main")
        for name in ("alt", "main"):
            home = core.Instance(name).home
            yield (home / "runtime-folder").exists
            assert (home / "calls").read_text().splitlines()[-1] == "--play"
            seen = set((home / "runtime-folder").read_text().split())
            assert seen <= {"bus", "pulse", "pipewire-0", "discord-ipc-0",
                            os.environ["WAYLAND_DISPLAY"]}, seen
        yield 300
        self.shot("launch-nightcap")

        # one Sober can run beside them. The message about a second one names the way out
        for name in ("old1", "old2"):
            self.fake(name, runtime="sober")
        window.refresh()
        window.start_together(["old1", "old2"])
        yield self.running("alt", "main", "old1")
        calls = (core.Instance("old1").home / "calls").read_text()
        assert calls.startswith("run ") and self.gui.sober.APP_ID in calls, calls
        window.toggle("old2")
        yield lambda: self.dialog and not window.busy
        assert "run old2 with Nightcap" in self.dialog.get_body(), self.dialog.get_body()
        yield 300
        self.shot("launch-second-sober")
        self.dialog.force_close()
        for name in ("alt", "main", "old1"):
            window.toggle(name)
        yield self.running()
        app.tray.visible = lambda: True
        assert app.hide_to_tray(window) and not window.get_visible()

    def edit(self):
        window, core = self.window, self.core
        yield from self.welcome()
        self.shot("edit-empty")

        window.ask_create()
        self.find(self.dialog, self.Adw.EntryRow).set_text("../bad")
        assert not self.dialog.get_response_enabled("ok")
        yield 300
        self.shot("edit-create")
        self.respond("fresh")
        yield lambda: "fresh" in window.data and not window.busy

        self.fake("main", "builder", colour="blue")
        self.fake("alt", "trader")
        window.refresh()
        yield 300
        self.shot("edit-cards")

        # settings are locked while running
        window.toggle("main")
        yield self.running("main")
        window.open_instance("main")
        page = window.nav.get_visible_page()
        yield 400
        assert not page.fps_row.get_sensitive()
        window.toggle("main")
        yield self.running()
        assert page.fps_row.get_sensitive()

        # the frame rate reaches Roblox's file
        self.find(page, self.gui.studio.ChoiceDeck, title="Frame rate limit").set_selected(3)
        assert not page.desktop_row.get_visible()
        self.desktop.TOOLS = {"sway": "sway", "no-such-program": "some-package"}
        window.refresh()
        assert not page.desktop.is_sensitive()
        assert any(word in page.needed_row.get_subtitle()
                   for word in ("some-package", "no-such-program"))
        yield 200
        self.shot("edit-needed")
        self.desktop.TOOLS = {"sway": "sway"}
        window.refresh()
        assert page.desktop.is_sensitive() and not page.needed_row
        page.desktop.set_active(True)
        yield lambda: core.Instance("main").meta["separate_desktop"] and not window.busy
        assert page.desktop_row.get_visible()
        assert not page.stop_button.get_visible()  # it is not running
        assert "macro" not in page.modes  # it is not installed
        (Path(os.environ["HOME"]) / ".local/share/flatpak/app" / core.MACRO_ID).mkdir(parents=True)
        os.environ.pop("FLATPAK_USER_DIR", None)
        window.nav.pop()
        window.open_instance("main")  # the ways to play are found when the page opens
        yield 400
        page = window.nav.get_visible_page()
        page.how.buttons[page.modes.index("macro")].set_active(True)
        yield lambda: core.Instance("main").meta["start_macro"] and not window.busy
        assert core.Instance("main").fps == 240

        # the page puts an unexpected end and an open desktop first, and locks what they block
        assert not page.problems.get_visible()
        core.Instance("main").log.write_text("Could not resolve hostname")
        core.Instance("main").update(unexpected=True)
        self.open_desktop("main")
        yield lambda: page.problems.get_visible()
        assert page.problem_rows[0].get_title() == "Nightcap could not go online"
        assert not page.desktop.is_sensitive()
        assert page.macro_button.get_visible()
        (self.desktop.folder(core.Instance("main")) / "side.sock").touch()
        # a live picture, which counts as frozen only while the macro plays
        pixels = b"\x30\x70\x20\0" * (1920 * 1080)
        sizes = set()

        class Preview:
            def __init__(self, inst):
                pass

            def read(self, halvings=0):
                sizes.add(halvings)
                w, h = 1920 >> halvings, 1080 >> halvings
                return w, h, w * 4, pixels[:w * h * 4]

            def close(self):
                pass
        self.desktop.Preview = Preview
        yield lambda: page.preview_row.get_visible()
        assert window.previews.textures["main"].get_width() == 960
        data = window.data["main"]
        data.pid, data.still = 1, 90
        assert data.status[0] == "Running"
        data.playing = True
        assert "frozen" in data.status[0]
        data.pid, data.still, data.playing = None, 0, False
        yield 400
        self.shot("edit-preview")
        card = window.cards["main"]
        assert card.image.get_visible_child() is card.preview
        natural = card.measure(self.Gtk.Orientation.HORIZONTAL, -1).natural
        assert natural < 300, f"the preview makes its card {natural} pixels wide"
        os.environ["XDG_PICTURES_DIR"] = os.environ["HOME"]
        window.save_shot("main")
        yield lambda: 0 in sizes and not window.busy
        # hiding it stops the pictures, and the bigger view follows the desktop
        page.save(preview=False)
        assert not page.preview_row.get_visible() and "main" not in window.previews.wanted
        assert page.show_button.get_visible()
        page.show_button.emit("clicked")
        yield lambda: page.preview_row.get_visible()
        page.preview.emit("clicked")
        big = window.nav.get_visible_page()
        yield lambda: window.previews.wanted.get("main", (9, 9))[1] < 1 / 20
        assert big is not page and big.picture.get_paintable()
        yield 500
        self.shot("edit-bigger")
        core.apply_sound = mock.Mock()
        window.data["main"].inst.update(muted=False)
        window.set_muted("main", True)
        assert big.mute.get_active() and core.Instance("main").meta["muted"]
        window.nav.pop()
        yield lambda: window.nav.get_visible_page() is page
        # all desktops at once, and what the macro did
        logs = core.macro_data.log_folder(core.Instance("main"))
        logs.mkdir(parents=True)
        (logs / "2026.log").write_text("INFO: Starting Macro\nINFO: Hopping Server\n"
                                       "ERROR: Detection Failed: Red Cannon\n")
        self.open_desktop("alt")
        # The log is read in the background, and shows at the refresh after.
        yield lambda: window.refresh() and "1 server change" in page.session.get_subtitle()
        assert window.wall_button.get_visible()
        window.wall_button.emit("clicked")
        wall = window.nav.get_visible_page()
        yield lambda: all(p.get_paintable() for _, p, _ in wall.pictures.values())
        assert set(wall.pictures) == {"main", "alt"}
        yield 400
        self.shot("edit-wall")
        window.nav.pop()
        window.ask_stop_desktops(["alt"])
        self.respond()
        yield lambda: not window.data["alt"].desktop and not window.busy
        yield lambda: window.nav.get_visible_page() is page
        yield 400
        self.shot("edit-session")
        window.set_prefs(previews=False)
        window.refresh()
        assert not page.preview_row.get_visible()
        window.set_prefs(previews=True)
        page.macro_button.emit("clicked")
        viewed = Path(os.environ["HOME"]) / "viewed"
        yield lambda: viewed.exists() and not window.busy
        assert "main/side.sock" in viewed.read_text()
        yield 200
        self.shot("edit-page")
        window.show_help()
        yield 500
        self.shot("edit-help")
        window.nav.pop_to_tag("main")
        window.open_instance("main")
        yield 300
        page = window.nav.get_visible_page()
        page.stop_button.emit("clicked")
        self.respond()
        yield lambda: not window.data["main"].desktop and not window.busy
        assert page.desktop.is_sensitive() and not page.stop_button.get_visible()
        # the Play menu offers what is possible now, and remembers the way that was picked
        enabled = lambda key: page.button.group.lookup_action(key).get_enabled()
        assert enabled("normal") and enabled("separate") and enabled("with-macro")
        assert not enabled("view") and not enabled("restart") and not enabled("stop-all")
        page.button.group.activate_action("link", None)
        self.find(self.dialog, self.Adw.EntryRow).set_text("https://example.com")
        assert not self.dialog.get_response_enabled("ok")
        self.dialog.force_close()
        yield lambda: not self.dialog
        page.button.group.activate_action("normal", None)
        yield self.running("main")
        assert not page.desktop.get_active() and enabled("restart") and not enabled("normal")
        window.toggle("main")
        yield self.running()
        page.button.button.popup()
        yield 400
        self.shot("edit-menu")
        page.button.button.popdown()
        # performance mode changes the other settings, so the page opens again
        page.macro_mode.set_active(True)
        yield lambda: core.Instance("main").meta["macro_mode"] and not window.busy
        page = window.nav.get_visible_page()
        assert core.Instance("main").fps == 30 and not page.fps_row.get_sensitive()
        yield 300
        self.shot("edit-macro-mode")
        page.macro_mode.set_active(False)
        yield lambda: not core.Instance("main").meta["macro_mode"] and not window.busy
        page = window.nav.get_visible_page()
        assert core.Instance("main").fps == 240
        core.save_link("main", "Hive server", "roblox://placeId=1")
        window.refresh()
        assert page.button.links_menu.get_n_items() == 1
        window.ask_link("main")
        yield 300
        self.shot("edit-link")
        self.dialog.force_close()
        yield lambda: not self.dialog

        # Sober: the page shows its settings, and they reach its file
        assert page.runtime.get_selected() == 0 and page.runtime.get_sensitive()
        assert not page.sober_rows and not page.low.get_visible()
        yield 300
        self.shot("edit-nightcap")
        config = core.Instance("main").home / self.gui.sober.CONFIG
        config.parent.mkdir(parents=True)
        config.write_text('// comment\n{"use_opengl": false}')
        page.runtime.set_selected(1)
        yield lambda: core.Instance("main").runtime == "sober" and not window.busy
        page = window.nav.get_visible_page()
        assert "Unstable" in page.runtime.get_subtitle() and len(page.sober_rows) > 5
        self.find(page, self.gui.studio.SwitchTile, title="Use OpenGL").set_active(True)
        page.low.set_active(True)
        assert self.gui.sober.read_config(config) == {"use_opengl": True,
                                                      "graphics_optimization_mode": "performance"}
        assert config.read_text().startswith("// comment\n")
        assert page.graphics_row.get_selected() == 0  # shows Performance
        assert not page.graphics_row.get_sensitive()
        self.find(page, self.gui.studio.ChoiceDeck, title="Frame rate limit").set_selected(3)
        yield 300
        self.shot("edit-sober")
        core.set_runtime("alt", "sober")
        page.ask_apply_all()
        self.respond()
        alt = core.Instance("alt")
        assert self.gui.sober.read_config(alt.home / self.gui.sober.CONFIG)["use_opengl"] is True
        assert alt.fps == core.Instance("main").fps == 240
        yield lambda: not self.dialog
        # if it cannot change, the row goes back to what the instance uses
        installed, self.gui.nightcap.installed = self.gui.nightcap.installed, lambda: False
        page.runtime.set_selected(0)
        yield lambda: self.dialog and not window.busy
        assert "not installed" in self.dialog.get_body(), self.dialog.get_body()
        self.dialog.force_close()
        assert page.runtime.get_selected() == 1
        self.gui.nightcap.installed = installed
        yield lambda: not self.dialog

        # renaming keeps the page open on the new name
        window.work("main", "Renaming…", core.rename, "boss", then="boss")
        yield lambda: getattr(window.nav.get_visible_page(), "name", "") == "boss"
        window.ask_delete("fresh")
        self.respond()
        yield lambda: "fresh" not in window.data and not window.busy

        for name, show in (("log", lambda: window.show_log("boss")),
                           ("about", self.app.show_about)):
            show()
            yield 400
            self.shot(f"edit-{name}")
            self.dialog.close()
            yield lambda: not self.dialog

        window.show_preferences()
        yield 400
        self.shot("edit-preferences")
        window.nav.pop_to_tag("main")

        # with many instances: nothing widens a small window, search works, Escape leaves selecting
        for n in range(5):
            self.fake(f"spare{n}", "builder")
        window.set_prefs(groups={"A group with quite a long name": ["alt"]})
        window.group.set_selected(1)
        self.app.activate_action("find")
        assert window.nav.get_visible_page() is window.main_page
        window.select_button.set_active(True)
        yield 400
        self.shot("edit-many")
        window.escape()
        assert not window.selecting and window.main_page.get_title() == self.gui.APP_NAME
        window.group.set_selected(0)
        window.search.set_text("nobody")
        yield lambda: window.results.get_visible_child_name() == "none"
        yield 300
        self.shot("edit-no-results")
        window.search.emit("stop-search")
        yield lambda: len(window.shown()) == 7
        self.app.activate_action("new-instance")
        self.app.activate_action("new-instance")  # ignored while the dialog is open
        assert self.dialog.get_heading() == "New Instance"
        self.dialog.force_close()
        yield lambda: not self.dialog


if __name__ == "__main__":
    sys.exit(main())
