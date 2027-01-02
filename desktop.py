"""Separate desktops: a hidden X11 desktop per instance, with its own pointer and keyboard.

sway runs without a screen or input devices, and shows one full-screen Xwayland. Programs
started here can only reach that X server, so they never touch the user's own windows.
Of the game it only knows the window's class. No GTK.
"""
import ctypes
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

TOOLS = {"sway": "sway", "Xwayland": "xorg-xwayland", "openbox": "openbox", "wayvnc": "wayvnc",
         "xrandr": "xorg-xrandr", "xdotool": "xdotool"}
# Two screens side by side. The small one is as big as Revolution Macro's window, so that window
# can be shown by itself while the game has the main screen.
SIDE = 600, 420
MAIN_SIZES = "1920x1080", "1280x720"
# Each of these would lead a program back to the user's own desktop.
HOST_VARS = ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "SWAYSOCK", "I3SOCK", "DISPLAY",
             "HYPRLAND_INSTANCE_SIGNATURE", "NIRI_SOCKET", "XDG_CURRENT_DESKTOP",
             "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")
# Not openbox's default: that has four virtual desktops, and scrolling on the background moves
# to an empty one. Alt+Tab and clicking the background bring back minimised windows.
OPENBOX = """<?xml version="1.0" encoding="UTF-8"?>
<openbox_config xmlns="http://openbox.org/3.4/rc">
  <focus><focusNew>yes</focusNew></focus>
  <theme><titleLayout>NLMC</titleLayout></theme>
  <desktops><number>1</number><popupTime>0</popupTime></desktops>
  <keyboard>
    <keybind key="A-Tab"><action name="NextWindow"/></keybind>
  </keyboard>
  <mouse>
    <context name="Client">
      <mousebind button="Left" action="Press">
        <action name="Focus"/><action name="Raise"/>
      </mousebind>
      <mousebind button="Right" action="Press">
        <action name="Focus"/><action name="Raise"/>
      </mousebind>
    </context>
    <context name="Titlebar">
      <mousebind button="Left" action="Press">
        <action name="Focus"/><action name="Raise"/>
      </mousebind>
      <mousebind button="Left" action="Drag"><action name="Move"/></mousebind>
    </context>
    <context name="Maximize">
      <mousebind button="Left" action="Click"><action name="ToggleMaximize"/></mousebind>
    </context>
    <context name="Close">
      <mousebind button="Left" action="Click"><action name="Close"/></mousebind>
    </context>
    <context name="Root">
      <mousebind button="Left" action="Press">
        <action name="ShowMenu"><menu>client-list-combined-menu</menu></action>
      </mousebind>
    </context>
  </mouse>
  <applications>
    <application class="Revolution-macro.bin" type="normal">
      <decor>no</decor>
    </application>
    <application class="io.github.CoderDayton.nightcap" name="mocktail" type="normal">
      <maximized>yes</maximized>
    </application>
  </applications>
</openbox_config>
"""


class Error(Exception):
    pass


def start_time(pid):
    """Kernel start time of a live process; guards against reused PIDs."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return None if fields[0] in "ZX" else fields[19]


def folder(inst):
    """Private folder for sockets. Short, because socket paths are limited to 107 bytes."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise Error("separate desktops need XDG_RUNTIME_DIR to be set")
    # The hash keeps instances with the same name in different INTOXICATED_DIRs apart.
    tag = hashlib.sha256(str(inst.dir.resolve()).encode()).hexdigest()[:8]
    return Path(runtime) / "intoxicated" / f"{inst.name}-{tag}"


def state(inst):
    try:
        return json.loads((folder(inst) / "state.json").read_text())
    except (OSError, ValueError, Error):
        return {}


def save_state(inst, data):
    path = folder(inst) / "state.json"
    new = path.with_suffix(".new")
    new.write_text(json.dumps(data))
    os.replace(new, path)


def running(inst):
    pid, started = state(inst).get("desktop", (0, ""))
    return bool(pid) and start_time(pid) == started


@contextmanager
def locked(inst):
    """Hold while changing any desktop.

    Two starting together would choose the same display number, and two programs saving their
    PIDs together would lose one of them.
    """
    parent = folder(inst).parent
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(parent / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def host_environment():
    return {k: v for k, v in os.environ.items() if k not in HOST_VARS}


def environment(inst, base):
    """base, changed so that programs open on this instance's desktop."""
    display = state(inst).get("display")
    if display is None:
        raise Error(f"{inst.name}'s desktop was stopped")
    env = {k: v for k, v in base.items() if k not in HOST_VARS}
    # Without these, toolkits may still find the user's compositor under its default name.
    return env | {"DISPLAY": f":{display}", "XDG_SESSION_TYPE": "x11",
                  "XAUTHORITY": str(folder(inst) / "Xauthority"),
                  "GDK_BACKEND": "x11", "QT_QPA_PLATFORM": "xcb"}


def contained(cmd):
    """Run cmd so that end() also ends everything it started.

    Flatpak moves apps to a systemd scope of their own, and some linger after their X server
    is gone, so neither can be relied on. A PID namespace cannot be left.
    Slave, so that what is mounted here never reaches the rest of the computer.
    """
    return ["unshare", "--user", "--map-current-user", "--pid", "--fork", "--kill-child=SIGKILL",
            "--propagation", "slave", "--mount-proc", "--", *cmd]


def end(pid):
    """Kill a contained() process. Its child is the namespace's init, so nothing survives.

    Killing only pid is not enough: --kill-child has no effect on programs with file
    capabilities, such as sway.
    """
    try:
        for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split():
            os.kill(int(child), signal.SIGKILL)
        os.kill(pid, signal.SIGKILL)
    except (FileNotFoundError, ProcessLookupError):
        pass  # it ended by itself


def launch(inst, cmd, env, log):
    with open(folder(inst) / log, "a") as out:
        proc = subprocess.Popen(contained(cmd), env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
    # A process that has already ended must not be saved as None, which would match later.
    return proc, [proc.pid, start_time(proc.pid) or "ended"]


def write_cookie(path):
    """An X password file, so other programs cannot connect to the display."""
    def field(data):
        return struct.pack(">H", len(data)) + data
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        # 0xffff matches any host name and display number.
        f.write(struct.pack(">H", 0xffff) + field(b"") + field(b"")
                + field(b"MIT-MAGIC-COOKIE-1") + field(os.urandom(16)))


def x_files(display):
    return Path(f"/tmp/.X{display}-lock"), Path(f"/tmp/.X11-unix/X{display}")


def free_display():
    # Do not use Xwayland's -displayfd: it ignores another server's lock file and can
    # replace the socket of the user's own display.
    try:
        abstract = Path("/proc/net/unix").read_text().split()
    except OSError:
        abstract = []
    for number in range(20, 200):
        if (not any(os.path.lexists(p) for p in x_files(number))
                and f"@/tmp/.X11-unix/X{number}" not in abstract):
            return number
    raise Error("no free X display was found")


def remove_x_files(data):
    """Delete what a killed X server left, unless another server now uses its number."""
    if "display" not in data or accepts(x_files(data["display"])[1]):
        return
    # An interrupted start saves no inodes. Its files would block the number until a reboot.
    for path, inode in zip(x_files(data["display"]), data.get("x_inodes", (None, None))):
        try:
            if inode in (None, path.lstat().st_ino):
                path.unlink()
        except OSError:
            pass


def accepts(path):
    with socket.socket(socket.AF_UNIX) as s:
        try:
            s.connect(str(path))
        except OSError:
            return False
    return True


def start(inst):
    """Start the desktop, or do nothing if it is already running."""
    with locked(inst):
        data = state(inst)
        # sway can outlive its X server, or a start that was interrupted.
        if not (running(inst) and data.get("ready") and accepts(x_files(data["display"])[1])):
            _start(inst)


def main_size(inst):
    size = inst.meta["desktop_size"]
    return tuple(map(int, (size if size in MAIN_SIZES else MAIN_SIZES[0]).split("x")))


def frame_rate(inst):
    """Frames a second for the desktop and View: the game's own limit, and no fewer than 60.

    A higher rate costs more processor while View is open, so only those who raised the limit pay.
    """
    return min(max(inst.fps, 60), 240)


def _start(inst):
    for tool, package in TOOLS.items():
        if not shutil.which(tool):
            raise Error(f"{tool} is not installed (package: {package}). "
                        "It is needed for separate desktops")
    _stop(inst)  # clears what a crashed desktop left
    here = folder(inst)
    here.mkdir(mode=0o700)
    write_cookie(here / "Xauthority")
    display = free_display()
    width, height = main_size(inst)
    rate = 30 if inst.meta["macro_mode"] else frame_rate(inst)
    quoted = {k: shlex.quote(str(here / k)) for k in ("Xauthority", "vnc-raw.sock", "vncctl.sock")}
    (here / "sway.conf").write_text(f"""xwayland disable
output HEADLESS-1 resolution {width}x{height}@{rate}Hz position 0 0
default_border none
default_floating_border none
floating_maximum_size -1 x -1
for_window [app_id=".*"] floating enable, move absolute position 0 0
exec Xwayland :{display} -auth {quoted['Xauthority']} -geometry {width + SIDE[0]}x{height} -noreset -nolisten tcp
exec wayvnc --config=/dev/null --disable-resizing --max-fps={rate} --name={inst.name} \
--socket={quoted['vncctl.sock']} \
--unix-socket {quoted['vnc-raw.sock']}
""")
    (here / "openbox.xml").write_text(OPENBOX)
    env = host_environment() | {
        "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "XDG_SESSION_TYPE": "wayland",
        # sway names this socket after its PID, which repeats between PID namespaces.
        "SWAYSOCK": str(here / "sway.sock")}
    proc, desktop = launch(inst, ["sway", "--unsupported-gpu", "-c", str(here / "sway.conf")],
                           env, "desktop.log")
    deadline = time.monotonic() + 10

    def wait_for(ready, process, log):
        while not ready():
            if process.poll() is not None or time.monotonic() > deadline:
                raise Error(f"the desktop did not start. See {here / log}")
            time.sleep(0.05)

    try:
        data = {"desktop": desktop, "display": display, "apps": [], "size": [width, height]}
        save_state(inst, data)
        wait_for(lambda: accepts(x_files(display)[1]), proc, "desktop.log")
        data["x_inodes"] = [p.lstat().st_ino for p in x_files(display)]
        save_state(inst, data)
        wait_for(lambda: accepts(here / "vnc-raw.sock"), proc, "desktop.log")
        divide(inst)
        ready = here / "openbox-ready"
        manager = _execute(inst, ["openbox", "--config-file", str(here / "openbox.xml"),
                                  "--startup", f"touch {shlex.quote(str(ready))}"],
                           host_environment())
        wait_for(ready.exists, manager, "programs.log")
        # Not a second sway output with its own wayvnc: Xwayland got no more frames from sway
        # while only that part changed, so Revolution Macro's window froze.
        side = helper(inst, Path(__file__).with_name("side_screen.py"), here / "side.sock",
                      f"{inst.name}-macro", width, 0, *SIDE)
        gate = helper(inst, __file__, "gate", here)
        for sock, process in (("side.sock", side), ("vnc.sock", gate)):
            wait_for(lambda: accepts(here / sock), process, "programs.log")
        helper(inst, __file__, "pointer", here, width, height)
        helper(inst, __file__, "preview", here, width, height)
        save_state(inst, state(inst) | {"ready": True})
    except BaseException:
        end(proc.pid)  # in case saving its PID is what failed
        _stop(inst, keep_logs=True)  # the message points to them
        raise


def helper(inst, file, *args):
    """Run one of our own files on the desktop, and again if it ends, until the desktop does."""
    return _execute(inst, ["sh", "-c", 'while :; do "$@"; sleep 1; done', "helper",
                           sys.executable, "-B", str(file), *map(str, args)], host_environment())


def divide(inst):
    """Tell X programs about the two screens, so full screen fills only one."""
    x, env = 0, environment(inst, os.environ)
    for name, (width, height), output in (("main", main_size(inst), "XWAYLAND0"),
                                          ("side", SIDE, "none")):
        area = f"{width}/{width // 4}x{height}/{height // 4}+{x}+0"
        done = subprocess.run(["xrandr", "--setmonitor", "*main" if name == "main" else name, area,
                               output], env=env, capture_output=True, text=True)
        if done.returncode:
            raise Error(f"could not set up {inst.name}'s desktop: {done.stderr.strip()}")
        x += width


class PointerKeeper:
    """Decides when to move the pointer from the small screen back to the main one.

    Sober ignored short key presses while the pointer was outside its window. The user has a
    pointer of their own there, so this one only gets there if a program moves it.

    Revolution Macro clicks away a message about friends, and leaves the pointer on the game's honey
    counter. The tooltip there covers the hive's prompt, so the macro cannot tell that it has a
    hive, and walks into walls looking for one.
    """
    COUNTER = 869, 44  # where it clicks, on a screen of 1920x1080

    def __init__(self, width, height, idle=0.25):
        self.width, self.height = width, height
        self.idle, self.home, self.last, self.since = idle, (width // 2, height // 2), None, 0

    def step(self, position, pressed, now, playing=False):
        """Return where to put the pointer, or None to leave it alone."""
        if position[0] < self.width:
            self.home = position
        if pressed or position != self.last:
            self.last, self.since = position, now
        elif position[0] >= self.width and now - self.since >= self.idle:
            return self.home
        elif self.on_counter(position) and playing and now - self.since >= 1:  # it has clicked
            return self.width // 2, self.height // 2
        return None

    def on_counter(self, position):
        return self.width == 1920 and all(abs(a - b) <= 3 for a, b in zip(position, self.COUNTER))


def keep_pointer(here, width, height):
    """Run a PointerKeeper on $DISPLAY until its X server ends, which ends this process too."""
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    display = ctypes.c_void_p(x11.XOpenDisplay(None))
    if not display:
        raise SystemExit("could not open the desktop's display")
    root = ctypes.c_ulong(x11.XDefaultRootWindow(display))
    window, buttons = ctypes.c_ulong(), ctypes.c_uint()
    x, y, unused = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
    keeper = PointerKeeper(width, height)
    while True:
        x11.XQueryPointer(display, root, ctypes.byref(window), ctypes.byref(window),
                          ctypes.byref(x), ctypes.byref(y), ctypes.byref(unused),
                          ctypes.byref(unused), ctypes.byref(buttons))
        target = keeper.step((x.value, y.value), bool(buttons.value & 0x1f00), time.monotonic(),
                             (here / "locked").exists())
        if target:
            x11.XWarpPointer(display, ctypes.c_ulong(0), root, 0, 0, 0, 0, *target)
            x11.XFlush(display)
        time.sleep(0.05)


class InputFilter:
    """Reads what a viewer sends, and drops the user's input while the desktop is locked.

    feed() takes the viewer's bytes and returns what to pass on. Function keys F1 to F3 always
    pass, so Revolution Macro can be stopped. Anything already held when the lock starts can still
    be released.
    """
    KEYS = range(0xffbe, 0xffc1)  # F1 to F3

    def __init__(self, is_locked, on_hotkey=lambda: None):
        self.is_locked, self.on_hotkey = is_locked, on_hotkey
        self.data, self.greeting = b"", [12, 1, 1]  # version, security type, shared flag
        self.keys, self.buttons, self.position = set(), 0, (0, 0)

    def feed(self, data):
        self.data += data
        out = b""
        while self.data:
            size = self.greeting[0] if self.greeting else self.size()
            if not size or len(self.data) < size:
                break
            message, self.data = self.data[:size], self.data[size:]
            if self.greeting:
                self.greeting.pop(0)
                out += message
            else:
                out += self.filter(message)
        return out

    def size(self):
        """Return the length of the next message, or None if more bytes are needed to tell."""
        data, kind = self.data, self.data[0]
        fixed = {0: 20, 3: 10, 4: 8, 150: 10}  # pixel format, update request, key, updates on
        if kind in fixed:
            return fixed[kind]
        # Messages with a length inside: where it is, its format, and how to use it.
        at, layout, total = {
            2: (2, ">H", lambda n: 4 + 4 * n),       # encodings
            5: (1, ">B", lambda n: 7 if n & 0x80 else 6),  # pointer, with or without extra buttons
            6: (4, ">i", lambda n: 8 + abs(n)),      # clipboard
            248: (8, ">B", lambda n: 9 + n),         # fence
            251: (6, ">B", lambda n: 8 + 16 * n),    # desktop size
            255: (1, ">B", lambda n: 12 if n == 0 else 0)}.get(kind, (0, ">B", lambda n: 0))
        if len(data) < at + struct.calcsize(layout):
            return None
        size = total(struct.unpack_from(layout, data, at)[0])
        if not size:  # letting it through unread could let input through
            raise ValueError(f"unknown viewer message {kind}")
        return size

    def filter(self, message):
        kind = message[0]
        if kind in (4, 255):
            down, key = (struct.unpack(">xB2xI", message) if kind == 4
                         else struct.unpack(">2xHI4x", message))
            if down and self.is_locked():
                if key not in self.KEYS:
                    return b""
                self.on_hotkey()
            if not down and key not in self.keys and self.is_locked():
                return b""
            (self.keys.add if down else self.keys.discard)(key)
        elif kind == 5:
            buttons, position = message[1], struct.unpack_from(">HH", message, 2)
            if self.is_locked():
                if self.buttons and buttons & self.buttons != self.buttons:
                    # A release. It happens where the press was, so that nothing is dragged.
                    self.buttons = 0
                    return struct.pack(">BBHH", 5, 0, *self.position)
                return b""
            self.buttons, self.position = buttons, position
        return message


def gate(here):
    """Pass viewers of the main screen on to wayvnc, through an InputFilter."""
    lock = here / "locked"

    def copy(source, target, change=bytes):
        try:
            while data := source.recv(1 << 18):
                target.sendall(change(data))
        except (OSError, ValueError) as e:
            print(f"viewer connection ended: {e}", file=sys.stderr)
        for end_of in (source, target):
            try:
                end_of.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed

    sock = here / "vnc.sock"
    sock.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(sock))
        server.listen()
        while True:
            viewer, _ = server.accept()
            raw = socket.socket(socket.AF_UNIX)
            try:
                raw.connect(str(here / "vnc-raw.sock"))
            except OSError:
                viewer.close()
                raw.close()
                continue
            keep = InputFilter(lock.exists, (here / "used").touch).feed
            threading.Thread(target=copy, args=(raw, viewer), daemon=True).start()
            threading.Thread(target=copy, args=(viewer, raw, keep), daemon=True).start()


class XImage(ctypes.Structure):
    """The start of Xlib's XImage. Only Xlib creates these, so the rest is left out."""
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
                ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
                ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
                ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int)]


class PictureAttributes(ctypes.Structure):
    """XRenderPictureAttributes. Only subwindow_mode is used."""
    _fields_ = [("repeat", ctypes.c_int), ("alpha_map", ctypes.c_ulong),
                *((n, ctypes.c_int) for n in ("alpha_x", "alpha_y", "clip_x", "clip_y")),
                ("clip_mask", ctypes.c_ulong), ("graphics_exposures", ctypes.c_int),
                ("subwindow_mode", ctypes.c_int), ("poly_edge", ctypes.c_int),
                ("poly_mode", ctypes.c_int), ("dither", ctypes.c_ulong),
                ("component_alpha", ctypes.c_int)]


class Grabber:
    """Takes pictures of the main screen, halved in size by the X server, so on the GPU."""

    def __init__(self, width, height):
        x11, xr = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXrender.so.1")
        ulong, pointer = ctypes.c_ulong, ctypes.c_void_p
        for func, result in ((x11.XOpenDisplay, pointer), (x11.XDefaultRootWindow, ulong),
                             (x11.XDefaultVisual, pointer), (x11.XCreatePixmap, ulong),
                             (x11.XGetImage, ctypes.POINTER(XImage)),
                             (xr.XRenderFindVisualFormat, pointer),
                             (xr.XRenderCreatePicture, ulong)):
            func.restype = result
        self.x11, self.lock = x11, threading.Lock()
        self.display = display = pointer(x11.XOpenDisplay(None))
        if not display:
            raise SystemExit("could not open the desktop's display")
        root = ulong(x11.XDefaultRootWindow(display))
        visual = pointer(x11.XDefaultVisual(display, x11.XDefaultScreen(display)))
        depth = x11.XDefaultDepth(display, x11.XDefaultScreen(display))
        kind = pointer(xr.XRenderFindVisualFormat(display, visual))
        attributes = PictureAttributes(subwindow_mode=1)  # include the windows on the screen
        halve = ((ctypes.c_int * 3) * 3)((2 << 16, 0, 0), (0, 2 << 16, 0), (0, 0, 1 << 16))
        self.sizes, self.pictures = [(width, height)], []
        self.drawables = [root]
        for level in range(3):
            source = ulong(xr.XRenderCreatePicture(display, self.drawables[level], kind, 1 << 8,
                                                   ctypes.byref(attributes)))
            self.pictures.append(source)
            if level < 2:
                xr.XRenderSetPictureTransform(display, source, ctypes.byref(halve))
                xr.XRenderSetPictureFilter(display, source, b"bilinear", None, 0)
                width, height = (n // 2 for n in self.sizes[level])
                self.sizes.append((width, height))
                self.drawables.append(ulong(x11.XCreatePixmap(display, root, width, height, depth)))
        self.composite = xr.XRenderComposite

    def grab(self, halvings):
        """Return a header and BGRX pixels, or None."""
        with self.lock:
            for level in range(halvings):
                self.composite(self.display, 1, self.pictures[level], ctypes.c_ulong(0),
                               self.pictures[level + 1], 0, 0, 0, 0, 0, 0, *self.sizes[level + 1])
            image = self.x11.XGetImage(self.display, self.drawables[halvings], 0, 0,
                                       *self.sizes[halvings], ctypes.c_ulong(-1), 2)  # ZPixmap
            if not image:
                return None
            head = image.contents
            size = struct.pack(">3I", head.width, head.height, head.bytes_per_line)
            data = ctypes.string_at(head.data, head.bytes_per_line * head.height)
            self.x11.XDestroyImage(image)  # head is gone after this
            return size + data


def serve_preview(here, width, height):
    """Answer each byte from a viewer with one picture, halved in size that many times.

    A separate process, because Xlib ends the process when its X server goes away.
    """
    grabber = Grabber(width, height)

    def serve(client):
        with client:
            try:
                while asked := client.recv(1):
                    client.sendall(grabber.grab(min(asked[0], 2)) or b"")
            except OSError:
                pass  # it stopped waiting

    with socket.socket(socket.AF_UNIX) as server:
        (here / "preview.sock").unlink(missing_ok=True)
        server.bind(str(here / "preview.sock"))
        server.listen()
        while True:
            threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()


class Preview:
    """A connection that fetches pictures of a desktop's main screen. Raises OSError."""

    def __init__(self, inst):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(3)
        try:
            self.sock.connect(str(folder(inst) / "preview.sock"))
        except OSError:
            self.close()
            raise

    def read(self, halvings=0):
        """Return (width, height, bytes per line, BGRX pixels)."""
        self.sock.sendall(bytes([halvings]))
        width, height, stride = struct.unpack(">3I", self._exactly(12))
        return width, height, stride, bytes(self._exactly(stride * height))

    def _exactly(self, count):
        data = bytearray(count)
        view = memoryview(data)
        while view:
            got = self.sock.recv_into(view)
            if not got:
                raise ConnectionError("the preview ended")
            view = view[got:]
        return data

    def close(self):
        self.sock.close()


def lock_active(inst):
    """Return whether the user's input is blocked, which means Revolution Macro is playing."""
    return (folder(inst) / "locked").exists()


def last_used(inst):
    """Return when the user last clicked or typed in the macro's window, or pressed a hotkey."""
    try:
        return (folder(inst) / "used").stat().st_mtime
    except OSError:
        return 0


def lock_command(inst, logs, begin, finish, cmd):
    """Return a command that runs cmd, and locks the desktop between two lines in its log."""
    return [sys.executable, "-B", __file__, "lock-while", str(folder(inst) / "locked"),
            str(logs), begin, finish, *cmd]


def lock_state(text, begin, finish, before):
    """Return whether the last begin or finish line in text leaves the desktop locked."""
    starts, ends = text.rfind(begin), text.rfind(finish)
    return before if starts == ends else starts > ends  # equal only when both are missing


def lock_while(lock, logs, begin, finish, *cmd):
    lock, logs, began = Path(lock), Path(logs), time.time()
    log, position, busy = None, 0, False
    lock.unlink(missing_ok=True)
    proc = subprocess.Popen(cmd)
    try:
        while proc.poll() is None:
            time.sleep(0.1)
            files = []
            for path in logs.glob("*.log"):
                try:
                    files.append((path.stat().st_mtime, path))
                except OSError:
                    pass  # deleted meanwhile. Failing here would unblock input while it plays
            newest = max(files, default=(0, None))
            if newest[0] < began - 1:
                continue
            if newest[1] != log:
                log, position = newest[1], 0
            try:
                with log.open("rb") as f:
                    f.seek(position)
                    # Whole lines only: the rest of an unfinished one comes later.
                    text = f.read().rpartition(b"\n")
            except FileNotFoundError:
                continue
            position += len(text[0]) + len(text[1])
            now = lock_state(text[0].decode(errors="replace"), begin, finish, busy)
            if now != busy:
                busy = now
                lock.touch() if busy else lock.unlink(missing_ok=True)
    finally:
        lock.unlink(missing_ok=True)
    return proc.returncode


def move_to_side(inst, title):
    """Move a window to the small screen, now or when it opens in the next few seconds.

    Tries for a while, because programs may restore their last position after opening.
    """
    find = f"xdotool search --onlyvisible --name {shlex.quote(f'^{title}$')}"
    execute(inst, ["sh", "-c", "for i in $(seq 40); do "
                   f"{find} windowmove %@ {state(inst).get('size', main_size(inst))[0]} 0; sleep 0.25; done"],
            host_environment())


def viewing(inst, screen):
    pid, started = state(inst).get("viewers", {}).get(screen, (0, ""))
    return bool(pid) and start_time(pid) == started


def execute(inst, cmd, base):
    """Run a program on the desktop. It ends when the desktop is stopped.

    The program must stay in the foreground: when it exits, everything it started ends too.
    """
    with locked(inst):
        return _execute(inst, cmd, base)


def _execute(inst, cmd, base):
    if not running(inst):
        raise Error(f"{inst.name}'s desktop is not running")
    if not shutil.which(cmd[0]):
        raise Error(f"{cmd[0]} was not found")
    proc, app = launch(inst, cmd, environment(inst, base), "programs.log")
    try:
        data = state(inst)
        data["apps"] = [a for a in data["apps"] if start_time(a[0]) == a[1]] + [app]
        save_state(inst, data)
    except BaseException:
        end(proc.pid)
        raise
    return proc


def stop(inst):
    with locked(inst):
        _stop(inst)


def _stop(inst, keep_logs=False):
    data = state(inst)
    started_here = [*data.get("apps", ()), data.get("desktop", (0, ""))]
    alive = [(pid, started) for pid, started in started_here if pid and start_time(pid) == started]
    for pid, _ in alive:
        end(pid)
    deadline = time.monotonic() + 5
    while any(start_time(pid) == started for pid, started in alive):
        if time.monotonic() > deadline:
            raise Error(f"{inst.name}'s desktop did not stop")
        time.sleep(0.05)
    remove_x_files(data)
    here = folder(inst)
    if keep_logs:
        (here / "state.json").unlink(missing_ok=True)
    elif here.exists():
        shutil.rmtree(here)


def view(inst, screen="main"):
    """Show one of the desktop's screens in a window. Closing that window stops nothing."""
    sock = folder(inst) / {"main": "vnc.sock", "side": "side.sock"}[screen]
    if not sock.exists():
        raise Error(f"{inst.name}'s desktop is from an older version. Stop it and start it again")
    if not shutil.which("vncviewer"):
        raise Error("vncviewer is not installed (package: tigervnc)")
    # Never Raw: neatvnc 1.0.3 keeps its bandwidth estimate in an int. Uncompressed frames over a
    # local socket pass 2.1 GB/s, which overflows it, and the picture then freezes for good.
    # Without the last two options it shows an error when the desktop is stopped.
    # The macro's window sends no pointer shape, so there the user sees their own.
    # Only there can the user paste: side_screen.py keeps the clipboard until they do.
    own = (["-AlwaysCursor=1", "-CursorType=System", "-SendClipboard=1", "-SendPrimary=0"]
           if screen == "side" else ["-SendClipboard=0"])
    proc = subprocess.Popen(["vncviewer", *own, "-RemoteResize=0", "-Shared=1",
                             "-AcceptClipboard=0", "-AutoSelect=0", "-PreferredEncoding=Tight",
                             "-PointerEventInterval=0", "-ReconnectOnError=0",
                             "-AlertOnFatalError=0", str(sock)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    with locked(inst):
        data = state(inst)
        if data:
            data.setdefault("viewers", {})[screen] = [proc.pid, start_time(proc.pid) or "ended"]
            save_state(inst, data)


if __name__ == "__main__":
    # Helpers that run on the desktop itself, and end with it.
    task, *rest = sys.argv[1:]
    if task == "pointer":
        keep_pointer(Path(rest[0]), *map(int, rest[1:]))
    elif task == "gate":
        gate(Path(rest[0]))
    elif task == "preview":
        serve_preview(Path(rest[0]), *map(int, rest[1:]))
    elif task == "lock-while":
        sys.exit(lock_while(*rest))
