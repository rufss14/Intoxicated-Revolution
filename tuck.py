"""Tuck Away: a normal window on a hidden workspace of Hyprland. No GTK.

The game runs as smoothly as any window, since nothing copies its picture. It shares the user's
pointer and keyboard, unlike a separate desktop (desktop.py).
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from desktop import Error

# How long after a start to keep tucking its windows. The first one can take this long to open.
WATCH = 90


def available():
    return bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"))


def hyprctl(*args):
    try:
        done = subprocess.run(["hyprctl", *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as e:
        raise Error(f"could not ask Hyprland: {e}") from None
    return done.stdout.strip()


def query(what):
    try:
        return json.loads(hyprctl("-j", what))
    except ValueError:
        raise Error("could not ask Hyprland about its windows") from None


def descendants(pid):
    """The process and everything it started."""
    found = {pid}
    try:
        for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split():
            found |= descendants(int(child))
    except OSError:
        pass  # it ended meanwhile
    return found


def windows(pid):
    mine = descendants(pid)
    return [w for w in query("clients") if w.get("pid") in mine]


def move(address, workspace, follow):
    target = json.dumps(str(workspace))
    lua = (f"hl.dsp.window.move({{ workspace = {target}, window = \"address:{address}\", "
           f"follow = {'true' if follow else 'false'} }})")
    if hyprctl("dispatch", lua) == "ok":
        return
    # A Hyprland with the older configuration language takes the older command.
    legacy = "movetoworkspace" if follow else "movetoworkspacesilent"
    if hyprctl("dispatch", legacy, f"{workspace},address:{address}") != "ok":
        raise Error("Hyprland would not move the window")


def workspace(name):
    return f"special:intoxicated-{name}"


def toggle(inst):
    """Bring the instance's tucked windows to the current workspace, or else tuck them away."""
    if not available():
        raise Error("Tuck Away needs Hyprland")
    pid = inst.pid
    found = windows(pid) if pid else []
    if not found:
        raise Error(f"{inst.name} has no window yet")
    home = workspace(inst.name)
    hidden = [w for w in found if w["workspace"]["name"] == home]
    if hidden:
        here = query("activeworkspace")["id"]
        for w in hidden:
            move(w["address"], here, True)
    else:
        for w in found:
            move(w["address"], home, False)


def watch(inst, seconds=WATCH):
    """Tuck each window the instance opens for a while. Each only once, so it stays when the
    user brings it back."""
    done, end = set(), time.monotonic() + seconds
    while time.monotonic() < end and (pid := inst.pid):
        for w in windows(pid):
            if w["address"] not in done:
                done.add(w["address"])
                move(w["address"], workspace(inst.name), False)
        time.sleep(0.25)


def watch_in_background(name):
    """A process of its own, so that the command line does not have to wait for the window."""
    subprocess.Popen([sys.executable, "-B", __file__, name], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, start_new_session=True)


if __name__ == "__main__":
    import intoxicated
    watch(intoxicated.Instance(sys.argv[1]).require())
