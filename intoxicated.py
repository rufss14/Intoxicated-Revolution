#!/usr/bin/env python3
"""Intoxicated: run several isolated Roblox instances side by side.

Each instance has its own HOME and private network. It runs with Nightcap (nightcap.py), or with
Sober (sober.py), of which only one can run at a time.
"""
import argparse
import copy
import datetime
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import desktop
import macro_data
import nightcap
import roblox_data
import sober
import tuck
from desktop import Error, start_time

MACRO_ID = macro_data.MACRO_ID
# These close its ways back to the user's real desktop: /dev/uinput, Hyprland's socket, Wayland
# and the session bus (portals, commands outside its sandbox). It must never run without them.
MACRO = ["flatpak", "run", "--nodevice=all", "--device=dri", "--nosocket=wayland", "--socket=x11",
         "--nofilesystem=xdg-run/hypr", "--no-session-bus",
         # Not part of the fence: without it, the macro does not find its own ONNX Runtime, and
         # its text reading and buff detection stay off.
         "--env=LD_LIBRARY_PATH=/app/lib", MACRO_ID]
# In a desktop's folder: the user stopped the game, so the macro may not simply open it again.
STOPPED = "stopped-by-user"
# What an instance can run with. Each keeps a login and settings of its own.
RUNTIMES = {"nightcap": nightcap, "sober": sober}
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


def data_home():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def root():
    return Path(os.environ.get("INTOXICATED_DIR") or data_home() / "intoxicated")


DEFAULT_SETTINGS = {
    "groups": {},  # group name -> list of instance names
    "launch_delay": 5, "notifications": True, "tray": True, "avatars": True,
    "previews": True,
    "previous_handlers": {},  # set while Intoxicated handles Roblox links
    "welcomed": False,
    "sort": "name",  # one of SORTS, for the app's cards. Pinned instances come first
}
DEFAULT_META = {
    "colour": "", "notes": "", "cpu_limit": 0, "memory_limit": 0,  # cores, GiB; 0 = no limit
    "runtime": "",  # one of RUNTIMES; see Instance.runtime for those without a choice
    "low_resource": False, "saved_graphics": "",  # Sober only
    "separate_desktop": False,  # run on a hidden desktop of its own; see desktop.py
    "start_macro": False,  # with separate_desktop: start Revolution Macro there too
    "desktop_size": "",  # of the separate desktop; "" = the largest
    "macro_mode": False,  # run at the least that Revolution Macro needs
    "before_macro_mode": {},  # what to put back when it is turned off
    "preview": True,  # show live pictures of the separate desktop
    "muted": False,
    "volume": 100,
    "links": {},  # name -> Roblox link, for games and private servers
    "pending_fps": 0,  # frame-rate cap to apply at the next start; 0 = none
    "playtime": 0, "last_started": 0, "last_ended": 0,
    "days": {},  # "2027-01-02" -> seconds played, for the last KEPT_DAYS that have any
    "pinned": False,
    "tuck_away": False,  # without separate_desktop: hide its window; see tuck.py
    "session_open": False, "session_boot": "", "stop_requested": False, "unexpected": False,
}

SORTS = ("name", "recent", "running")
KEPT_DAYS = 60


def add_days(days, start, end):
    """Add the time from start to end to days, split at each local midnight."""
    days = dict(days)
    while start < end:
        day = datetime.date.fromtimestamp(start)
        midnight = time.mktime((day + datetime.timedelta(1)).timetuple())
        part = min(end, midnight) - start
        days[day.isoformat()] = days.get(day.isoformat(), 0) + int(part)
        start += part
    return {day: days[day] for day in sorted(days)[-KEPT_DAYS:]}


# path -> (what identifies this version of the file, its contents). The app asks for the same
# files many times in every refresh. A save replaces the file, so its inode changes.
_read = {}


def read_json(path):
    try:
        found = os.stat(path)
        version = found.st_ino, found.st_mtime_ns, found.st_size
        if _read.get(path, (None,))[0] != version:
            data = json.loads(path.read_text())
            _read[path] = version, data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
    return copy.deepcopy(_read[path][1])


def load_json(path, defaults):
    data = read_json(path)
    return {k: data[k] if type(data.get(k)) is type(v) else v
            for k, v in copy.deepcopy(defaults).items()}


def save_json(path, changes):
    """Change some values, and keep the rest, also what another version saved there.

    Locked, because the app's threads and the command line may save at the same time.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f".{path.name}.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        roblox_data.write_atomic(path, json.dumps(read_json(path) | changes, indent=2) + "\n")


def settings():
    return load_json(root() / "settings.json", DEFAULT_SETTINGS)


def update_settings(**changes):
    save_json(root() / "settings.json", changes)


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


class Instance:
    def __init__(self, name):
        if not NAME_RE.fullmatch(name):
            raise Error(f"invalid name {name!r}: use 1-32 letters, digits, '-' or '_', "
                        "starting with a letter or digit")
        self.name = name
        self.dir = root() / name
        self.home = self.dir / "home"
        self.log = self.dir / "output.log"
        self.pid_file = self.dir / "pid"
        self.meta_file = self.dir / "instance.json"

    def require(self):
        if self.dir.is_symlink() or not self.home.is_dir():
            raise Error(f"no instance named {self.name!r}")
        return self

    def require_stopped(self):
        self.require()
        if self.pid:
            raise Error(f"{self.name} is running; stop it first")
        return self

    def require_closed(self):
        """Stopped, and with no desktop whose programs still use this folder."""
        self.require_stopped()
        if desktop.running(self):
            raise Error(f"{self.name}'s desktop is running; stop it first")
        if desktop.state(self):
            desktop.stop(self)  # it crashed, so its programs may still be here
        return self

    @property
    def meta(self):
        return load_json(self.meta_file, DEFAULT_META)

    def update(self, **changes):
        save_json(self.meta_file, changes)

    @property
    def runtime(self):
        chosen = self.meta["runtime"]
        if chosen in RUNTIMES:
            return chosen
        # Not every earlier version saved it. The login is in the program that was set up.
        return ("sober" if (self.home / sober.SETUP_MARKER).exists()
                and not (self.home / nightcap.SETUP_MARKER).exists() else "nightcap")

    @property
    def program(self):
        """The module that runs it: nightcap or sober."""
        return RUNTIMES[self.runtime]

    @property
    def app_data(self):
        """Where Roblox keeps its settings and the account's name."""
        return self.home / self.program.APP_DATA

    @property
    def fps(self):
        """The chosen frame-rate cap; -1 is Roblox's default."""
        return self.meta["pending_fps"] or roblox_data.read_fps(self.app_data) or -1

    def apply_fps(self, fps):
        """Set the cap now, or at a later start if Roblox has no settings file yet."""
        self.require_stopped()
        self.update(pending_fps=0 if roblox_data.write_fps(self.app_data, fps) else fps)

    @property
    def quality(self):
        """Roblox's graphics quality, 0 for automatic, or None before it has saved settings."""
        return roblox_data.read_quality(self.app_data)

    def apply_quality(self, level):
        self.require_stopped()
        roblox_data.write_quality(self.app_data, level)

    def settle(self, ended=None):
        """Record the end of a finished session. Returns "clean", "unexpected" or None.

        Without a known end time, the last log entry is the best estimate.
        """
        meta = self.meta
        if not meta["session_open"] or self.pid:
            return None
        if ended is None:
            try:
                ended = self.log.stat().st_mtime
            except OSError:
                ended = 0
        ended = max(ended, meta["last_started"])
        clean = (meta["stop_requested"]
                 or meta["session_boot"] != boot_id()  # the computer was shut down
                 or not self.ready  # it never got past the first start
                 or self.program.ended_well(roblox_data.tail(self.log, 65536)))
        self.update(session_open=False, unexpected=not clean, last_ended=int(ended),
                    playtime=meta["playtime"] + int(ended - meta["last_started"]),
                    days=add_days(meta["days"], meta["last_started"], ended))
        return "clean" if clean else "unexpected"

    @property
    def ready(self):
        return (self.home / self.program.SETUP_MARKER).exists()

    @property
    def pid(self):
        """Host PID of this instance's pasta process, or None if not running."""
        try:
            pid, started = self.pid_file.read_text().split()
        except (FileNotFoundError, ValueError):
            return None
        return int(pid) if start_time(pid) == started else None


def instances():
    if not root().is_dir():
        return []
    return [Instance(p.name) for p in sorted(root().iterdir())
            if NAME_RE.fullmatch(p.name) and not p.is_symlink() and (p / "home").is_dir()]


def default_runtime():
    """What a new instance runs with."""
    return "sober" if not nightcap.installed() and sober.installed() else "nightcap"


def network_prefix(as_root):
    """Command prefix giving a process its own loopback plus normal internet access.

    as_root is a command prefix to put where we are still root, which it takes to mount folders.
    pasta itself needs no root; the forwarding options keep host and instance ports apart.
    """
    if not shutil.which("pasta"):
        raise Error("pasta is not installed (package: passt)")
    return ["pasta", "--config-net", "--quiet", "--no-map-gw",
            "-t", "none", "-u", "none", "-T", "none", "-U", "none", "--",
            *as_root,
            # pasta maps us to root; map back, or D-Bus, Nightcap and Flatpak reject the user.
            "unshare", "--user", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}"]


def scope_prefix(inst):
    """Run in a named systemd scope, for usage figures and optional limits."""
    if not shutil.which("systemd-run") or not Path("/run/systemd/system").is_dir():
        return []
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
           f"--unit=intoxicated-{inst.name}-{time.time_ns()}"]
    meta = inst.meta
    if meta["cpu_limit"] > 0:
        cmd += ["-p", f"CPUQuota={meta['cpu_limit'] * 100}%"]
    if meta["memory_limit"] > 0:
        # MemoryHigh slows the game down at the limit; MemoryMax would kill it.
        cmd += ["-p", f"MemoryHigh={meta['memory_limit']}G"]
    return cmd + ["--"]


def copy_tree(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-r", "--reflink=auto", "--", src, dst], check=True)


def remove_tree(path):
    """Delete a folder. Nightcap makes Roblox's files read-only, which would stop rmtree."""
    for folder, _, _ in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


def seed(inst, source=None):
    """Copy settings and Roblox's files that inst does not have, from source or the user's own."""
    homes = [source.home, Path.home()] if source else [Path.home()]
    program = inst.program
    config = inst.home / program.CONFIG
    new_config = not config.exists()
    for rel in program.SEED:
        origin = next((home / rel for home in homes if (home / rel).exists()), None)
        if origin and not (inst.home / rel).exists():
            copy_tree(origin, inst.home / rel)
    if new_config and config.exists():
        program.adapt_config(config)
    if not inst.meta["pending_fps"] and roblox_data.read_fps(inst.app_data) is None:
        # Roblox's settings file does not exist yet, so this is set at a later start.
        inst.update(pending_fps=30 if inst.meta["macro_mode"] else source.fps if source else
                    roblox_data.read_fps(Path.home() / program.APP_DATA) or 0)


def create(name, source=None):
    """Make an instance, copying settings and Roblox files from the user's own or another one."""
    inst = Instance(name)
    if inst.dir.exists() or inst.dir.is_symlink():
        raise Error(f"instance {name!r} already exists")
    origin = Instance(source).require() if source else None
    inst.home.mkdir(parents=True, mode=0o700)
    try:
        inst.update(runtime=origin.runtime if origin else default_runtime())
        seed(inst, origin)
        if origin:
            meta = origin.meta
            inst.update(**{k: meta[k] for k in ("colour", "cpu_limit", "memory_limit",
                                                "low_resource", "saved_graphics",
                                                "separate_desktop", "start_macro",
                                                "desktop_size", "macro_mode",
                                                "before_macro_mode")})
    except BaseException:
        remove_tree(inst.dir)
        raise
    print(f"Created {name}. Start it with: intoxicated run {name}")


def duplicate(name, new_name):
    create(new_name, source=name)


def rename(name, new_name):
    inst, new = Instance(name).require_closed(), Instance(new_name)
    if new.dir.exists() or new.dir.is_symlink():
        raise Error(f"instance {new_name!r} already exists")
    inst.settle()
    os.rename(inst.dir, new.dir)
    update_settings(groups={g: [new_name if n == name else n for n in names]
                            for g, names in settings()["groups"].items()})
    print(f"Renamed {name} to {new_name}")


def environment(inst):
    """Environment for programs that use the instance's folder as their HOME."""
    env = os.environ.copy()
    # Changing HOME would otherwise hide per-user Flatpak installs, overrides and X11 auth.
    env.setdefault("FLATPAK_USER_DIR", str(data_home() / "flatpak"))
    env.setdefault("XAUTHORITY", str(Path.home() / ".Xauthority"))
    env["HOME"] = str(inst.home)
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env.pop(var, None)
    return env


def sound_id(inst):
    return f"org.intoxicated.{desktop.folder(inst).name}"


def apply_sound(instances):
    """Mute the sound of these instances and set its volume to match their settings."""
    if not shutil.which("pactl"):
        raise Error("Muting needs pactl. Install libpulse (Arch) or pulseaudio-utils.")
    wanted = {sound_id(i): i.meta for i in instances}
    found = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True,
                           text=True, timeout=5)
    try:
        streams = json.loads(found.stdout)
    except ValueError:
        raise Error("Could not read the list of sounds from pactl") from None
    for stream in streams:
        meta, index = wanted.get(stream.get("properties", {}).get("application.id")), stream["index"]
        if not meta:
            continue
        if meta["muted"] != stream["mute"]:
            subprocess.run(["pactl", "set-sink-input-mute", str(index), str(int(meta["muted"]))],
                           timeout=5)
        volume = f"{max(0, min(meta['volume'], 100))}%"
        if any(v.get("value_percent") != volume for v in stream.get("volume", {}).values()):
            subprocess.run(["pactl", "set-sink-input-volume", str(index), volume], timeout=5)


def set_muted(name, on):
    inst = Instance(name).require()
    inst.update(muted=on)
    apply_sound([inst])


def set_volume(name, volume):
    inst = Instance(name).require()
    inst.update(volume=max(0, min(volume, 100)))
    if inst.pid:
        apply_sound([inst])


def set_fps(name, fps):
    Instance(name).apply_fps(fps)


def save_link(name, title, link):
    """Remember a link under a title, or forget the title if link is None."""
    inst = Instance(name).require()
    links = dict(inst.meta["links"])
    if link is None:
        links.pop(title, None)
    else:
        links[title] = roblox_data.clean_link(link)
    inst.update(links=links)


def make_report(name, folder):
    import report  # only needed here
    inst = Instance(name).require()
    return report.make(inst, Path(folder) / f"intoxicated-report-{time.strftime('%Y%m%d-%H%M%S')}.zip")


def copy_macro_settings(name, target):
    source, target = Instance(name).require(), Instance(target).require()
    if macro_running(target):  # it would write its own settings back
        raise Error(f"close Revolution Macro on {target.name} first")
    if not (source.home / macro_data.SETTINGS).exists():
        raise Error(f"Revolution Macro has no settings on {source.name} yet")
    macro_data.copy_settings(source, target)


def check():
    """Return [(name, whether it is there, what it is needed for)]."""
    tools = [*desktop.TOOLS, "vncviewer"]
    return [("Nightcap", nightcap.installed(), "running instances"),
            ("Sober", sober.installed(), "running one instance with Sober instead"),
            ("pasta", bool(shutil.which("pasta")), "everything"),
            *((tool, bool(shutil.which(tool)), "separate desktops") for tool in tools),
            ("systemd-run", bool(shutil.which("systemd-run")), "limits and usage figures"),
            ("pactl", bool(shutil.which("pactl")), "muting and volume"),
            ("flatpak", bool(shutil.which("flatpak")), "Sober and the macro option"),
            ("Revolution Macro", macro_installed(), "the macro option")]


def show_check():
    for name, found, purpose in check():
        print(f"{'ok     ' if found else 'MISSING'}  {name:<17} for {purpose}")


@contextmanager
def starting(inst):
    """Hold while starting an instance: the user and Revolution Macro may both try at once."""
    # Shared by all that use Sober, because only one of them may run.
    path = root() / ".starting-sober" if inst.runtime == "sober" else inst.dir / "starting"
    with open(path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def require_free(inst):
    """Only one Sober can run: with two, one aborts after a few minutes."""
    if inst.runtime != "sober":
        return
    other = next((i.name for i in instances()
                  if i.name != inst.name and i.runtime == "sober" and i.pid), None)
    if other or sober.running():
        raise Error(f"{other + ' already uses' if other else 'You already have'} Sober"
                    f"{'' if other else ' open'}, and with a second one, one of them crashes after "
                    f"a few minutes. Close it first, or run {inst.name} with Nightcap")


def startable(names):
    """Split names into (the ones that can start together, the rest)."""
    taken = any(i.pid and i.runtime == "sober" for i in instances())
    chosen, skipped = [], []
    for name in names:
        uses_sober = Instance(name).runtime == "sober"
        (skipped if uses_sober and taken else chosen).append(name)
        taken = taken or uses_sober
    return chosen, skipped


def run(name, uri=None, macro=True, step=lambda text: None):
    """Start an instance. macro=False leaves Revolution Macro alone even if it is chosen.

    step is told what is being done, as the start goes along.
    """
    inst = Instance(name).require()
    with starting(inst):
        if inst.pid:
            raise Error(f"{name} is already running")
        if uri:
            try:
                uri = roblox_data.clean_link(uri)
            except ValueError as e:
                raise Error(str(e)) from None
        require_free(inst)
        with_macro = macro and inst.meta["separate_desktop"] and inst.meta["start_macro"]
        start_game(inst, uri, step)
        # Not before it was set up: the user has to see the first window to log in.
        if mode(inst.meta) == "tuck" and inst.ready and tuck.available():
            tuck.watch_in_background(name)
    if with_macro:
        step("Starting Revolution Macro…")
        try:
            start_macro(name)
        except (Error, OSError) as e:
            raise Error(f"The game started, but Revolution Macro did not: {e}") from None


def session_started(inst):
    inst.update(session_open=True, session_boot=boot_id(), last_started=int(time.time()),
                stop_requested=False, unexpected=False)


def start_game(inst, uri, step):
    name, program = inst.name, inst.program
    command = program.command(inst, uri, sound_id(inst))
    inst.settle()
    step("Preparing files…")  # a new or repaired instance copies hundreds of megabytes
    seed(inst)  # Roblox's files may be missing, as in one that an earlier version ran with Sober
    if inst.meta["pending_fps"]:
        inst.apply_fps(inst.meta["pending_fps"])
    if inst.meta["macro_mode"]:  # also when the instance was new, without Roblox's settings
        roblox_data.write_quality(inst.app_data, 1)

    env = environment(inst)
    if inst.meta["separate_desktop"]:
        step("Opening desktop…")
        desktop.start(inst)
        (desktop.folder(inst) / STOPPED).unlink(missing_ok=True)
        env = desktop.environment(inst, env)

    env = program.environment(inst, env, sound_id(inst))
    cmd = scope_prefix(inst) + network_prefix(program.root_prefix(inst)) + command
    step(f"Starting {program.NAME}…")
    with open(inst.log, "w") as log:
        proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
    inst.pid_file.write_text(f"{proc.pid} {start_time(proc.pid)}")
    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        session_started(inst)
        print(f"Started {name}")
        return
    lines = roblox_data.redact(roblox_data.tail(inst.log)).strip().splitlines()
    raise Error(f"{program.NAME} did not start: {lines[-1] if lines else 'no error message'}")


def start_many(names, delay, progress, cancelled=lambda name: False,
               step=lambda name, text: None):
    """Start instances one after another, carrying on past failures.

    Calls progress(name, None) before each start and progress(name, result) after it,
    where result is True, False if cancelled(name) said to skip it, or the exception.
    step(name, text) is told what each start is doing.
    """
    started = False
    for name in names:
        deadline = time.monotonic() + (delay if started else 0)
        while time.monotonic() < deadline and not cancelled(name):
            time.sleep(0.1)
        if cancelled(name):
            progress(name, False)
            continue
        progress(name, None)
        started = True
        try:
            run(name, step=lambda text: step(name, text))
        except Exception as e:
            progress(name, e)
        else:
            progress(name, True)


def stop(name, by_user=True):
    inst = Instance(name).require()
    pid = inst.pid
    if not pid:
        raise Error(f"{name} is not running")
    if by_user and desktop.running(inst):
        (desktop.folder(inst) / STOPPED).touch()
    inst.update(stop_requested=True)
    kill_game(pid)
    deadline = time.monotonic() + 5
    while inst.pid:
        if time.monotonic() > deadline:
            raise Error(f"{name} did not stop (PID {pid})")
        time.sleep(0.05)
    inst.settle(time.time())
    print(f"Stopped {name}")


def kill_game(pid):
    # Not "flatpak kill" for Sober: pasta adds a PID namespace, so Flatpak records a PID that means
    # something else on the host. pasta's child is that namespace's init, so killing it ends the
    # whole instance, and pasta then exits.
    try:
        for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split():
            os.kill(int(child), signal.SIGKILL)
    except (FileNotFoundError, ProcessLookupError):
        pass  # it ended by itself


def restart(name, uri=None):
    if Instance(name).require().pid:
        stop(name)
    run(name, uri)


def old_android(inst):
    """The Android that an instance had when Intoxicated could also run it in Waydroid."""
    return inst.dir / "android"


def delete_android(inst):
    """The user cannot delete it alone, because Android owns the files."""
    path = old_android(inst)
    if path.is_dir() and not path.is_symlink():
        done = subprocess.run(["pkexec", "/bin/rm", "-rf", "--one-file-system", "--",
                               str(path.resolve())], capture_output=True, text=True)
        if done.returncode:
            raise Error("the old Android was not deleted, so the instance was kept")


def delete(name, yes=False):
    inst = Instance(name).require_closed()
    if not yes:
        raise Error(f"this permanently deletes {inst.dir}, including its login. "
                    "Add --yes to confirm")
    delete_android(inst)  # first, because the user can refuse the password
    remove_tree(inst.dir)
    groups = {g: [n for n in names if n != name] for g, names in settings()["groups"].items()}
    if groups != settings()["groups"]:
        update_settings(groups={g: names for g, names in groups.items() if names})
    print(f"Deleted {name}")


def set_runtime(name, runtime):
    """Choose which of RUNTIMES an instance runs with. Each keeps a login of its own."""
    inst = Instance(name).require()
    if runtime not in RUNTIMES:
        raise Error(f"choose {' or '.join(RUNTIMES)}")
    if inst.runtime == runtime:
        inst.update(runtime=runtime)
        return
    program = RUNTIMES[runtime]
    if not program.installed():
        raise Error(f"{program.NAME} is not installed ({program.INSTALL})")
    inst.require_closed().settle()
    macro_mode = inst.meta["macro_mode"]
    if macro_mode:  # it changed the settings of the old one
        set_macro_mode(name, False)
    inst.update(runtime=runtime, pending_fps=0, unexpected=False)
    seed(inst)
    if macro_mode:
        set_macro_mode(name, True)


def set_low_resource(name, on):
    """Switch Sober to performance graphics, remembering the old mode so it can come back."""
    inst = Instance(name).require_stopped()
    config, key = inst.home / sober.CONFIG, "graphics_optimization_mode"
    if on == inst.meta["low_resource"]:
        return
    if on:
        old = sober.read_config(config).get(key, "balanced")
        sober.write_config(config, {key: "performance"})
        inst.update(low_resource=True, saved_graphics=old)
    else:
        sober.write_config(config, {key: inst.meta["saved_graphics"] or "balanced"})
        inst.update(low_resource=False, saved_graphics="")


def set_macro_mode(name, on):
    """Lowest graphics and 30 FPS, for an instance that only a macro looks at."""
    inst = Instance(name).require_closed()
    if on == inst.meta["macro_mode"]:
        return
    if on:
        before = {"low": inst.meta["low_resource"], "fps": inst.fps,
                  "quality": roblox_data.read_quality(inst.app_data) or 0}
        if inst.runtime == "sober":  # Nightcap has no such setting
            set_low_resource(name, True)
        inst.apply_fps(30)
        roblox_data.write_quality(inst.app_data, 1)
        inst.update(macro_mode=True, before_macro_mode=before)
    else:
        before = inst.meta["before_macro_mode"]
        if inst.runtime == "sober":
            set_low_resource(name, before.get("low", False))
        inst.apply_fps(before.get("fps", -1))
        roblox_data.write_quality(inst.app_data, before.get("quality", 0))
        inst.update(macro_mode=False, before_macro_mode={})


def clear_cache(name):
    inst = Instance(name).require_stopped()
    cache = inst.home / inst.program.CACHE
    if cache.is_symlink():
        raise Error(f"{cache} is a link, so it was left alone")
    if cache.exists():
        shutil.rmtree(cache)


def recopy_files(name):
    """Replace Roblox's program files with the user's own copy. Login and settings are kept."""
    inst = Instance(name).require_stopped()
    program = inst.program
    paths = [rel for rel in program.ROBLOX_FILES if (Path.home() / rel).exists()]
    if not paths:
        raise Error(f"{program.NAME} has no Roblox files to copy. Start it once by itself first")
    for rel in paths:
        dst = inst.home / rel
        new = dst.with_name(dst.name + ".new")
        if new.is_dir():
            remove_tree(new)
        copy_tree(Path.home() / rel, new)
        if dst.is_dir():
            remove_tree(dst)
        os.replace(new, dst)


def set_separate_desktop(name, on):
    inst = Instance(name).require()
    if inst.meta["separate_desktop"] != on:
        inst.require_closed().update(separate_desktop=on)


# How Play starts an instance. "macro" is a hidden desktop with Revolution Macro on it.
MODES = ("window", "tuck", "desktop", "macro")


def mode(meta):
    if meta["separate_desktop"]:
        return "macro" if meta["start_macro"] else "desktop"
    return "tuck" if meta["tuck_away"] else "window"


def set_mode(name, chosen):
    if chosen not in MODES:
        raise Error(f"choose {', '.join(MODES)}")
    hidden = chosen in ("desktop", "macro")
    set_separate_desktop(name, hidden)
    # Left alone in a window, where the macro cannot run, so that it is still chosen later.
    if hidden:
        Instance(name).update(start_macro=chosen == "macro")
    Instance(name).update(tuck_away=chosen == "tuck")


def play(name, chosen, uri=None, step=lambda text: None):
    """Start an instance in a chosen way, and remember that way for next time."""
    set_mode(name, chosen)
    run(name, uri, step=step)


def start_desktop(name):
    desktop.start(Instance(name).require())


def view_desktop(name, screen="main"):
    inst = Instance(name).require()
    desktop.start(inst)
    desktop.view(inst, screen)


def stop_desktop(name):
    """Close the desktop and every program on it, including the instance."""
    inst = Instance(name).require()
    if inst.pid and inst.meta["separate_desktop"]:
        stop(name)
    desktop.stop(inst)


def macro_installed():
    return any((Path(base) / "app" / MACRO_ID).is_dir() for base in (
        os.environ.get("FLATPAK_USER_DIR") or data_home() / "flatpak", "/var/lib/flatpak"))


def macro_running(inst):
    """Return whether Revolution Macro is open on the instance's desktop."""
    try:
        inode = (desktop.folder(inst) / "macro.lock").stat().st_ino
        # Trying the lock instead could make a macro that starts right now give up.
        locks = Path("/proc/locks").read_text()
    except OSError:
        return False
    return re.search(rf"FLOCK .*:{inode} ", locks) is not None


def start_macro(name):
    """Start Revolution Macro on the instance's desktop, unless it is already running there.

    It has to run there, because it clicks and captures on whichever desktop it is on. Its
    window has a screen to itself, which is shown as a window on the user's desktop.
    """
    if not macro_installed():
        raise Error("Revolution Macro is not installed")
    inst = Instance(name).require()
    if not inst.meta["separate_desktop"]:
        raise Error(f"turn on {name}'s separate desktop first")
    # Both use one pointer and keyboard, so the user's input is dropped while the macro plays.
    cmd = [*host_name_prefix(inst), *MACRO[:-1], *start_bridge(inst), MACRO[-1]]
    macro = desktop.lock_command(inst, macro_data.log_folder(inst), macro_data.STARTED,
                                 macro_data.STOPPED, cmd)
    # The macro holds macro.lock for as long as it runs.
    run_on_desktop(name, ["flock", "--nonblock", "--conflict-exit-code", "0",
                          str(desktop.folder(inst) / "macro.lock"), *macro])
    desktop.move_to_side(inst, "Revolution Macro")
    if not desktop.viewing(inst, "side"):
        desktop.view(inst, "side")


def host_name_prefix(inst):
    """Command prefix giving a process the instance's name as its computer name.

    The macro makes its name on a relay from the computer, the user and the account. It cannot be
    edited, and a relay refuses a second macro with the same one.
    """
    code = ("import os, socket, sys; socket.sethostname(sys.argv[1]); "
            "os.execvp(sys.argv[2], sys.argv[2:])")
    return ["unshare", "--user", "--map-root-user", "--uts", sys.executable, "-c", code, inst.name,
            # Setting it needs root. Map back, or Flatpak rejects the user.
            "unshare", "--user", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}", "--"]


def start_bridge(inst):
    """Let the macro open its own game. Returns the sandbox options it needs for that.

    The process ends with the desktop, and a second one for the same desktop ends at once.
    """
    import macro_bridge  # it imports this file
    desktop.start(inst)
    with open(desktop.folder(inst) / "programs.log", "a") as log:
        proc = subprocess.Popen([sys.executable, "-B", macro_bridge.__file__, inst.name],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                start_new_session=True)
    sock, deadline = macro_bridge.folder(inst) / "bridge.sock", time.monotonic() + 5
    while not desktop.accepts(sock):
        if proc.poll() or time.monotonic() > deadline:
            raise Error("the macro's connection to the game did not start. "
                        f"See {desktop.folder(inst) / 'programs.log'}")
        time.sleep(0.05)
    return macro_bridge.sandbox_options(inst)


def run_on_desktop(name, command):
    inst = Instance(name).require()
    desktop.start(inst)
    proc = desktop.execute(inst, command, environment(inst))
    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        return
    if proc.returncode:
        raise Error(f"{command[0]} failed. See {desktop.folder(inst) / 'programs.log'}")


def show():
    for i in instances():
        i.settle()
        state = "running" if i.pid else "stopped"
        state += f", {i.program.NAME}"
        print(f"{i.name}\t{state}{'' if i.ready else ' (setup not finished)'}")


def start_all():
    failed = []

    def progress(name, result):
        if isinstance(result, Exception):
            failed.append(name)
            print(f"intoxicated: {name}: {result}", file=sys.stderr)

    chosen, skipped = startable([i.name for i in instances() if not i.pid])
    start_many(chosen, settings()["launch_delay"], progress)
    if skipped:
        print(f"Not started: {', '.join(skipped)}. Only one Sober can run at a time")
    if failed:
        raise Error(f"could not start: {', '.join(failed)}")


def stop_all():
    failed = []
    for i in instances():
        if i.pid:
            try:
                stop(i.name)
            except (Error, OSError) as e:
                failed.append(i.name)
                print(f"intoxicated: {i.name}: {e}", file=sys.stderr)
    if failed:
        raise Error(f"could not stop: {', '.join(failed)}")


def desktop_command(action, name, command=None):
    if action == "exec":
        run_on_desktop(name, command)
    elif action in ("on", "off"):
        set_separate_desktop(name, action == "on")
    else:
        {"start": start_desktop, "view": view_desktop, "stop": stop_desktop,
         "macro": start_macro}[action](name)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="intoxicated", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show instances")
    sub.add_parser("check", help="show whether the needed programs are installed")
    p = sub.add_parser("report", help="save logs and pictures for looking into a problem")
    p.add_argument("name")
    p.add_argument("folder", nargs="?", default=".")
    sub.add_parser("start-all", help="start every instance that can run together")
    sub.add_parser("stop-all", help="stop every running instance")
    for cmd, text in (("rename", "rename a stopped instance"),
                      ("duplicate", "copy an instance's settings, without its login")):
        p = sub.add_parser(cmd, help=text)
        p.add_argument("name")
        p.add_argument("new_name")
    for cmd, text in (("create", "make a new instance"), ("run", "start an instance"),
                      ("stop", "stop an instance"), ("delete", "delete an instance and its data")):
        p = sub.add_parser(cmd, help=text)
        p.add_argument("name")
        if cmd == "run":
            p.add_argument("uri", nargs="?", help="optional roblox:// link")
        if cmd == "delete":
            p.add_argument("--yes", action="store_true", help="confirm deletion")
    for cmd, text in (("restart", "stop an instance's game and start it again"),
                      ("mute", "mute an instance's game"), ("unmute", "unmute it")):
        sub.add_parser(cmd, help=text).add_argument("name")
    for cmd, value, text in (("volume", "volume", "set an instance's volume, 0 to 100"),
                             ("fps", "fps", "set a stopped instance's frame-rate limit")):
        p = sub.add_parser(cmd, help=text)
        p.add_argument("name")
        p.add_argument(value, type=int)
    p = sub.add_parser("runtime", help="choose what an instance runs with")
    p.add_argument("name")
    p.add_argument("runtime", choices=tuple(RUNTIMES), help="Sober is unstable: only one can run")
    p = sub.add_parser("desktop", help="use an instance's separate desktop")
    actions = p.add_subparsers(dest="action", required=True)
    for action, text in (("on", "run the instance on a desktop of its own"),
                         ("off", "run the instance on your desktop"),
                         ("start", "start the desktop"), ("view", "show the desktop in a window"),
                         ("stop", "close the desktop and everything on it"),
                         ("macro", "start Revolution Macro on the desktop"),
                         ("exec", "run a program on the desktop")):
        a = actions.add_parser(action, help=text)
        a.add_argument("name")
        if action == "exec":
            a.add_argument("command", nargs="+", help="put -- before it")
    args = vars(parser.parse_args(argv))
    cmd = args.pop("cmd")
    try:
        {"list": show, "check": show_check,
         "report": lambda name, folder: print(f"Saved {make_report(name, folder)}"),
         "create": create, "run": run, "stop": stop, "delete": delete,
         "rename": rename, "duplicate": duplicate, "start-all": start_all,
         "stop-all": stop_all, "runtime": set_runtime,
         "desktop": desktop_command, "restart": restart, "volume": set_volume, "fps": set_fps,
         "mute": lambda name: set_muted(name, True),
         "unmute": lambda name: set_muted(name, False)}[cmd](**args)
    except (Error, sober.ConfigError, OSError, subprocess.CalledProcessError) as e:
        print(f"intoxicated: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
