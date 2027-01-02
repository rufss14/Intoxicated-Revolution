#!/usr/bin/env python3
"""Lets Revolution Macro open and close its own instance's game, and open its website.

The macro only knows Sober, a Flatpak, and opens it by running commands outside its sandbox with
flatpak-spawn. On a separate desktop it may not do that: it could run anything, and the game would
open on the user's own desktop. So it gets a stand-in for flatpak-spawn, which only sends the
command here. This side never runs that command. It recognises the few that the macro needs, and
answers or does them for this one instance, also if it runs with Nightcap.

Its login page has the same problem: xdg-open needs the session bus. That gets a stand-in too,
and only links to the macro's own website reach the user's browser.
"""

import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

import desktop
import intoxicated as core
import nightcap
import sober
import tuck

# Runs inside the macro's sandbox. -I and -S skip what it does not need, as it runs often.
STAND_IN = '''#!/usr/bin/python3 -IS
import json, os, socket, sys
name, args = os.path.basename(__file__), sys.argv[1:]
if name != "flatpak-spawn":
    args = [name, *args]
with socket.socket(socket.AF_UNIX) as s:
    s.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bridge.sock"))
    s.sendall(json.dumps(args).encode())
    s.shutdown(socket.SHUT_WR)
    code, text = json.loads(b"".join(iter(lambda: s.recv(65536), b"")))
sys.stdout.write(text)
sys.exit(code)
'''
STAND_INS = "flatpak-spawn", "xdg-open"
# Strict, because the link goes to a program outside the sandbox. A login link holds a secret,
# so it must not be logged.
WEBSITE = re.compile(r"https?://(?:[a-z0-9-]+\.)*revolutionmacro\.com(?:[/?#][!-\[\]-~]*)?")


def folder(inst):
    """The only folder the macro's sandbox sees of the desktop's private files."""
    return desktop.folder(inst) / "bridge"


def sandbox_options(inst):
    here = folder(inst)
    return [f"--filesystem=xdg-run/{here.relative_to(os.environ['XDG_RUNTIME_DIR'])}:ro",
            f"--env=PATH={here}:/app/bin:/usr/bin"]


def understand(args, pid):
    """Return what a flatpak-spawn command asks for, as (kind, value).

    kind is "answer" with (exit code, text), "open" with a link or None, "close", or
    "browse" with a link to the macro's website. Anything unknown is answered with a failure.
    pid is the running instance's, or None.
    """
    while args and args[0].startswith("--"):  # --host, --env and such change nothing here
        args = args[1:]
    found = "answer", (0, f"{pid}\n") if pid else (1, "")
    match args:
        case ["flatpak", "run", *rest]:
            rest = [a for a in rest if not a.startswith("-")]
            if rest[:1] == [sober.APP_ID] and len(rest) <= 2:
                return "open", rest[1] if len(rest) == 2 else None
        case ["xdg-open", link] if len(link) <= 8192 and WEBSITE.fullmatch(link):
            return "browse", link
        case ["flatpak", "kill", sober.APP_ID]:
            return "close", None
        case ["kill", "-TERM" | "-KILL" | "-15" | "-9", target] if pid and target == str(pid):
            return "close", None
        case ["flatpak", "ps", "--columns=application,pid,child-pid"]:
            return "answer", (0, f"{sober.APP_ID}\t{pid}\t{pid}\n" if pid else "")
        case ["pgrep", *_, "-x", "sober"]:
            return found
        case ["pgrep", *_, "-f", pattern] if "vinegarhq" in pattern:
            return "answer", (0, f"{pid} {sober.APP_ID}\n") if pid else (1, "")
        case ["sh", "-c", script] if "app-flatpak-org" in script and "/cgroup" in script:
            return found
    return "answer", (1, "")


def program_of(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return os.path.basename(f.read().split(b"\0")[0]).decode(errors="replace")
    except OSError:
        return ""


class Bridge:
    # The macro starts capturing the game's window within a second of Start. If the window goes
    # during that, it shows "Capture failed". Once it captures, it reopens the game without a word.
    SETTLE = 3  # seconds
    RENAME = 2  # seconds between looks at a window that already has its name
    HOME_WAIT = 60  # seconds to wait for Roblox's home page before joining anyway

    def __init__(self, inst):
        self.inst, self.busy, self.link = inst, threading.Lock(), None
        self.desktop = desktop.state(inst).get("desktop")
        self.named = None, 0  # the game whose window was named, and when to look again

    def alive(self):
        return desktop.running(self.inst) and desktop.state(self.inst)["desktop"] == self.desktop

    def handle(self, args):
        kind, value = understand(args, self.inst.pid)
        if kind == "answer":
            return value
        if kind == "browse":
            return self.browse(value)
        try:
            return self.open(value) if kind == "open" else self.close()
        except (core.Error, OSError, ValueError) as e:
            print(f"the macro could not {kind} the game: {e}", file=sys.stderr, flush=True)
            return 1, f"{e}\n"

    def browse(self, link):
        """Open a link in the user's browser. This process still has the user's own desktop."""
        try:
            opener = subprocess.Popen(["xdg-open", link], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
            code = opener.wait(timeout=5)
        except subprocess.TimeoutExpired:  # it can stay open for as long as the browser does
            threading.Thread(target=opener.wait, daemon=True).start()
            code = 0
        except OSError:
            code = 1
        print("the macro's website " + ("could not be opened" if code else "opens in the browser"),
              file=sys.stderr, flush=True)
        return code, ""

    def close(self):
        with self.busy:
            if not self.inst.pid:
                return 1, ""
            print("the macro closes the game", file=sys.stderr, flush=True)
            core.stop(self.inst.name, by_user=False)
            self.forget_server()
        return 0, ""

    def forget_server(self):
        """Empty the log that the macro reads its server from. Sober writes its own."""
        if self.inst.runtime == "nightcap":
            nightcap.share_server(self.inst)

    def open(self, link):
        if link:
            link = core.roblox_data.clean_link(link)
        with self.busy:
            if not self.alive():
                raise core.Error("the desktop was stopped")
            if self.held():
                raise core.Error("the user stopped it. Start the macro again to open it")
            # The macro expects a new window for a new link. The same link again means that it did
            # not see the window yet, and restarting would only make that take longer.
            if self.inst.pid and link and link != self.link:
                core.stop(self.inst.name, by_user=False)
            if not self.inst.pid:
                print("the macro opens the game", file=sys.stderr, flush=True)
                self.forget_server()
                self.start(link)
                self.link = link
            pid = self.inst.pid
        while pid and self.inst.pid == pid and self.alive():  # as "flatpak run" does
            time.sleep(0.2)
        return 0, ""

    def start(self, link):
        """Start the game. With Nightcap, join a link only after using the mouse on the home page.

        Opened straight into Bee Swarm Simulator, it stays on "Loading...". See show_mouse().
        """
        if not link or self.inst.runtime != "nightcap":
            core.run(self.inst.name, link, macro=False)
            return
        core.run(self.inst.name, macro=False)
        deadline = time.monotonic() + self.HOME_WAIT
        while not nightcap.home_page_ready(core.roblox_data.tail(self.inst.log)):
            if not self.inst.pid or not self.alive():
                raise core.Error("the game closed before its home page")
            if time.monotonic() > deadline:
                break  # perhaps Roblox changed what it logs; joining is still worth a try
            time.sleep(0.5)
        time.sleep(self.SETTLE)
        try:
            nightcap.show_mouse(self.inst)
        except (core.Error, OSError) as e:
            print(f"could not show the game a mouse: {e}", file=sys.stderr, flush=True)
        self.join(link)

    def join(self, link):
        """Hand a link to the running game, as a website's Play button would.

        Nightcap listens in the game's own mounts, so this has to run in its namespaces.
        """
        pid = next((p for p in tuck.descendants(self.inst.pid) if program_of(p) == "mocktail"), None)
        if not pid:
            raise core.Error("the game closed before it could join")
        env = desktop.environment(self.inst, core.environment(self.inst))
        env = nightcap.environment(self.inst, env, core.sound_id(self.inst))
        # -p too: without its processes, /proc/self is missing and Nightcap finds no libraries.
        sent = subprocess.run(["nsenter", "-t", str(pid), "-U", "-m", "-n", "-p",
                               "--preserve-credentials",
                               nightcap.PROGRAM, "--play", "--launch-uri", link], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        if sent.returncode:  # not its output: it may hold the link, which can be private
            raise core.Error(f"Nightcap did not take the link (exit status {sent.returncode})")

    def played(self):
        """Return when the macro last started playing, or None while it does not play."""
        try:
            return (desktop.folder(self.inst) / "locked").stat().st_mtime
        except FileNotFoundError:
            return None

    def leave_home_page(self):
        """Close a game that is on Roblox's home page, so that the macro opens the game itself.

        It would otherwise wait for the game in that window, and only reopen it after failing
        for over a minute.
        """
        pid, began = self.inst.pid, self.played()
        # Not while open() is on the home page itself, on its way into a game.
        if not pid or not began or self.busy.locked():
            return
        time.sleep(self.SETTLE)
        # Not if the macro reopened it or stopped meanwhile. A new one may be joining a game.
        if (self.inst.pid == pid and self.played() == began and not self.busy.locked()
                and self.outside_game()):
            self.handle(["flatpak", "kill", sober.APP_ID])

    def outside_game(self):
        return self.inst.program.on_home_page(core.roblox_data.tail(self.inst.log))

    def follow_window(self):
        """Name Nightcap's window for the macro. A game that starts again has a new one."""
        pid = self.inst.pid
        if not pid or self.inst.runtime != "nightcap":
            return
        # Each look runs xdotool. Often until a new game's window appears, then seldom.
        if self.named[0] == pid and time.monotonic() < self.named[1]:
            return
        try:
            if nightcap.show_as_sober(self.inst):
                self.named = pid, time.monotonic() + self.RENAME
        except (core.Error, OSError, subprocess.SubprocessError) as e:
            print(f"could not name the game's window: {e}", file=sys.stderr, flush=True)

    def follow_server(self):
        """Tell the macro which server the game is on, as Sober's log would."""
        try:
            for line in nightcap.joins(self.inst.log, self.alive):
                if not self.alive():
                    return
                nightcap.share_server(self.inst, line)
                print("the macro can see which server the game is on", file=sys.stderr, flush=True)
        except (core.Error, OSError) as e:
            print(f"could not follow the game's server: {e}", file=sys.stderr, flush=True)

    def held(self):
        """Return whether the user stopped the game since the macro last started playing."""
        here = desktop.folder(self.inst)
        try:
            stopped = (here / core.STOPPED).stat().st_mtime
        except FileNotFoundError:
            return False
        for _ in range(10):  # the lock follows the macro's log, so it comes a moment later
            if (self.played() or 0) > stopped:
                return False
            time.sleep(0.1)
        return True

    def serve(self, server):
        def answer(client):
            with client:
                try:
                    client.settimeout(5)
                    data = b""
                    while part := client.recv(65536):
                        data += part
                        if len(data) > 1 << 20:
                            return
                    args = json.loads(data)
                    if isinstance(args, list) and all(isinstance(a, str) for a in args):
                        client.sendall(json.dumps(self.handle(args)).encode())
                except (OSError, ValueError):
                    pass  # it gave up, or this was not the stand-in

        # It cannot change while this runs: that needs the desktop to be stopped.
        if self.inst.runtime == "nightcap":
            threading.Thread(target=self.follow_server, daemon=True).start()
        server.settimeout(0.5)
        before = self.played()
        while self.alive():
            now = self.played()
            if now and now != before:
                threading.Thread(target=self.leave_home_page, daemon=True).start()
            before = now
            self.follow_window()
            try:
                client, _ = server.accept()
            except TimeoutError:
                continue
            threading.Thread(target=answer, args=(client,), daemon=True).start()


def main(name):
    inst = core.Instance(name).require()
    here = folder(inst)
    # One per desktop. Not on the desktop itself: the game has to outlive it, and its PIDs differ.
    with open(desktop.folder(inst) / "bridge.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        here.mkdir(mode=0o700, exist_ok=True)
        for name in STAND_INS:
            (here / name).write_text(STAND_IN)
            (here / name).chmod(0o700)
        sock = here / "bridge.sock"
        sock.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(sock))
            server.listen()
            Bridge(inst).serve(server)


if __name__ == "__main__":
    main(sys.argv[1])
