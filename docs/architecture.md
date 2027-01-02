# Architecture

This is a fork of [Intoxicated](https://github.com/rufss14/Intoxicated). What it adds is under
[Separate desktops](#separate-desktops), and [The fork](#the-fork) says how the two fit together.

Every instance runs a program of its own that runs Roblox: [Nightcap](#nightcap), of which any number can
run, or [Sober](#sober), of which only one can.

## Nightcap

`nightcap.py` holds what is special about [Nightcap](https://github.com/CoderDayton/nightcap). It is open
source (Apache 2.0), so these findings come from its code and from watching version 0.7.3 run. Nothing here
patches it or reads its memory. Keep it that way.

- **The check.** Nightcap takes a lock on `/run/user/<uid>/mocktail.<hash>.instance.lock`, where the hash
  stands for its program's path. It ignores `HOME` and `XDG_RUNTIME_DIR` for that, so a separate `HOME`
  fails with "Mocktail is already running for this user". The socket that passes links to a running
  game is beside it.
- **Private runtime folder.** `root_prefix()` mounts an empty folder over `/run/user/<uid>` and puts
  only the wanted parts back: sound, and either the hidden desktop's X password, or the real desktop's
  Wayland socket, session bus and Discord. Without the bus, a hidden instance shows no tray icon on
  the user's desktop.
- **Tested.** Two ran together for 420 seconds on the login screen. Not
  tested: logged in, inside games, or with the macro. Roblox's servers could still compare accounts.
- **Its makers' view.** Nightcap's FAQ refuses multiple instances, because Roblox prohibits getting
  around its protections and can suspend accounts.
- **What Roblox is told.** By default Nightcap says that it runs on a "Windows 11 PC". That is its own
  setting (`device`), which we neither set nor change. When asked for a hardware attestation, it
  answers that there is none.
- **Read-only files.** It makes `payloads` read-only, so deleting needs `remove_tree()`.
- **First start.** It restarts itself once, after downloading Roblox's menus. So `ended_well()` only
  counts an exit that no new window follows.
- **For the macro.** `show_as_sober()` renames the window twice a second at most, as a restart makes a new
  one. `joins()` reads the current server from `output.log`, and `share_server()` writes it as Sober would.

- **XInput2 is off** on separate desktops (`SDL_VIDEO_X11_XINPUT2=0`). SDL 3.4 follows only the last main
  pointer in X's list, and ours for the macro's screen comes last. The game then saw no movement of the
  main pointer, which the macro uses. It also counted quick clicks twice, because openbox holds a click in a
  window back to focus it, and sends it again. Without XInput2, SDL cannot lock the pointer, so shift
  lock and first person stop turning at the edge of the screen. Dragging with the right button works.
- **A mouse from the start.** Each game takes the player for a touch one until a mouse or key is used in
  it. Bee Swarm Simulator then turns on a thumbstick that does not exist, its startup script fails
  (`Thumbstick:35: attempt to index nil with 'Visible'`) and "Loading..." stays. That script runs about two
  seconds after `launchUGCGame` appears in the log. The macro's bridge waits for that line, and
  `show_mouse()` then moves the pointer by one pixel for 20 seconds.

## Sober

`sober.py` holds what is special about [Sober](https://sober.vinegarhq.org), which an instance can use
instead. Its license bans reverse engineering, so these findings come only from its files, sockets, logs and
processes, watched from the outside in version 1.8.0. Nothing here disassembles it, patches it or reads its
memory. Keep it that way.

- **The check.** Sober listens on `127.0.0.1:55097`. When a second one shares the same loopback interface,
  either the first quits, or after about 20 seconds the second shows "There's a frozen instance of this app
  running in the background". A separate `HOME` and `--unshare=ipc` do not help. A private network does.
- **Shared folders.** Flatpak gives every instance of an app the same `/tmp` and `/run/user/<uid>`, in
  `$XDG_RUNTIME_DIR/.flatpak/<app>/` and `$XDG_RUNTIME_DIR/app/<app>/`. `root_prefix()` mounts an empty folder
  over both.
- **Hidden desktops.** Sober prefers Wayland, so it gets `--nosocket=wayland --socket=x11`.
- **Beside Nightcap.** The two ran together for seven minutes, but that Sober only showed its own welcome
  window, because going on accepts its license. Not tested: both with Roblox loaded.

### Why only one Sober can run

With all of that, one of two Sobers still ended 72 to 198 seconds after its start, with `application called
abort: status != SL_RESULT_SUCCESS`. In all 28 cases another Sober was running, and the one started last
ended, even when that was the user's normal Sober. The same instance ran alone for 600 seconds, and survived
360 seconds of heavy CPU and GPU load. The message names an audio library, but it also aborted without access
to the sound server and without joining a game.

| Hidden from the other Sober | Result |
|---|---|
| Folders Flatpak shares between instances of an app | Aborted after 154 seconds |
| Those, the session and accessibility buses, and Discord's socket | Aborted after 72 seconds |
| All of those, with its own copy of Sober's program files | Aborted after 91 seconds |

The cause is unknown. What is left includes the computer's hardware details and internet address, which a
server could compare. That is a guess. Do not fake either one: it would be evading what looks like a
deliberate check, and it puts accounts at more risk. Instead, `require_free()` refuses a second Sober, also
beside one that Intoxicated did not start, and `startable()` leaves it out when several start together.

## Which program an instance uses

`runtime` in `instance.json` says it, and `Instance.program` is the module for it. `create()` and
`set_runtime()` write it. Without a valid one, an instance from an earlier version uses Sober if only Sober is
set up in it, since its login is there, and Nightcap otherwise. Never change that choice by itself.

Each program keeps its own files in the instance's folder, so changing back and forth loses no login.
`seed()` only copies what is missing. An `android` folder comes from a short-lived version that ran Waydroid.
It is never read, and goes when the instance is deleted. Its files belong to other users, so
`delete_android()` asks for the password first and never follows a link.

## How an instance is launched

`run()` in `intoxicated.py` builds one nested command:

```text
systemd-run --user --scope     usage figures and limits (skipped without systemd)
  pasta                        private network with internet, no root needed
    unshare --mount            gives it a runtime folder of its own
      unshare --user           maps us back from root to the real user
        mocktail --play        Nightcap, or "flatpak run" for Sober, with HOME set to the
                               instance's folder
```

- **pasta options:** `-t/-u/-T/-U none` turn off port forwarding in both directions, and
  `--no-map-gw` keeps the host unreachable through the gateway address.
- **unshare --mount:** see [Nightcap](#nightcap) and [Sober](#sober). Mounting needs root, so it comes
  before the user is mapped back. The mounts end with the instance.
- **unshare --user:** pasta makes us root inside its namespace. D-Bus, Nightcap and Flatpak need the real
  user ID, so it is mapped back.
- **Sound:** `PULSE_PROP` gives an instance's sound its own `application.id`. Without it all games
  sound the same, and `apply_sound()` could not mute one instance alone.
- **Environment:** `FLATPAK_USER_DIR` and `XAUTHORITY` keep pointing at the real home, so
  per-user Flatpak installs and X11 still work. The `XDG_*_HOME` variables are
  removed, so they cannot point instances at shared folders.

## Separate desktops

`desktop.py` runs this for each instance that has the option on:

```text
unshare --pid                  killing its child ends everything below
  sway, headless backend       draws without a screen, and reads no input devices
    Xwayland :20 or higher     one X server on the GPU, divided into two screens
    wayvnc, side_screen.py     viewer access through unix sockets, with no network port
unshare ... openbox            with our own config; also one for each "desktop exec" program
```

- **Why headless:** a nested window stops being drawn when its workspace is hidden, which can
  stall the game.
- **Why one X server window:** programs get a normal X display with its own pointer.
- **Why PID namespaces:** Flatpak moves apps out of our systemd scope, and one test program
  was still running after its X server had gone. `--kill-child` alone does not work for sway,
  so `end()` kills the namespace's init.
- **Two screens:** one Xwayland window, wider than sway's only output. `divide()` tells X programs
  about two monitors, so full screen fills only the main one, which wayvnc serves. The small one
  holds Revolution Macro's window, and `side_screen.py` serves it straight from the X server. As a
  second sway output it froze whenever nothing else on the desktop changed.
- **Two pointers:** X11 allows several. The macro moves the main one, and the user gets another with
  its own keyboard on the small screen, so neither disturbs the other. F1 to F3 still go to the main
  keyboard, where the macro looks for its hotkeys. `XIWarpPointer` moves the second pointer because
  XTest would also send raw motion, which can turn a game's camera. Sober ignores short
  key presses while the main pointer is outside the game, so `keep_pointer()` moves it back if a
  program takes it away.
- **Clipboard:** you can paste into the macro's window, but nothing is copied out of it, and the
  game's window has no clipboard. The viewer sends whatever you copy, once its window has focus.
  Any program on the desktop could read that, so `side_screen.py` holds it until you press Ctrl+V,
  Shift+Insert or the right mouse button. The protocol sends Latin-1, so other characters are lost.
- **Why not x0vncserver:** it knows only the main pointer, and it crashed after some minutes with
  `xcb_xlib_threads_sequence_lost`, so the macro's window vanished. `helper()` also starts our own
  programs again if they end.
- **Input lock:** viewers of the game connect through `gate()`, which drops their input while the file
  `locked` exists. Revolution Macro shares its pointer and keyboard with the user, so a stray
  Shift turned on shift lock. `lock_while()` runs the macro and reads its log for the lines it
  writes when it starts and stops playing. If those lines change, nothing gets locked.
- **Previews:** `serve_preview()` answers each request with an uncompressed picture. The X server
  halves its size on the GPU once or twice, because copying full pictures costs several times more.
  It is a separate process because Xlib ends its process when the X server goes away. The app asks 5
  times a second for the small pictures, 15 on an instance's page and 30 for the enlarged view, and only
  for pictures that can be seen. While the macro plays unseen it asks every five seconds, and compares
  checksums to spot a frozen game.
- **Macro bridge:** Revolution Macro only knows Sober, which it opens with `flatpak-spawn --host flatpak run
  org.vinegarhq.Sober roblox://placeId=…`, adding `&gameInstanceId=…` to change servers. It
  first closes the game with `flatpak kill`, and it checks for the game
  with `flatpak ps` and `pgrep`. The real flatpak-spawn needs the session bus, which would let it
  run anything on the host. `macro_bridge.py` puts a stand-in first in the macro's `PATH`, which
  sends the command over a socket. The other side never runs it: it recognises these few commands,
  answers the checks with this instance's PID, and uses `run()` and `stop()` on this instance.
  Anything else fails.
  - `xdg-open` has a stand-in too, for the macro's login page, as the real one also needs the
    session bus. Only links to `revolutionmacro.com` open, in the user's default browser. The
    login returns to the macro through `127.0.0.1`, as it shares the host's network.
  - Opening waits until the game ends, as `flatpak run` does.
  - The same link again while the game runs is a retry, so it does not restart the game.
  - `stopped-by-user` marks a stop from Intoxicated. The macro may not open the game again until it
    starts playing anew (`locked` is newer) or the user presses Play.
  - With Roblox on its home page, the macro waited over a minute for the game before it
    reopened it. The bridge closes the game after Start if its log ends on that page. It
    waits three seconds: if the window goes while the macro starts its capture, the macro shows
    "Capture failed (lost_identity)".
- **Computer name:** the macro's name on a relay is `computer/user/account`, which it does not let
  you edit, and a relay refuses a name it already has. `host_name_prefix()` gives each instance's
  macro a UTS namespace with the instance's name, so several can share one relay.
- **Viewer speed:** 60 FPS, compressed. wayvnc's default is 30 FPS. 120 Hz gave an uneven
  81 FPS and no less delay. Uncompressed frames use less CPU but froze the picture for good while
  the game kept running: neatvnc 1.0.3 keeps its bandwidth estimate in an `int`, and raw frames
  over a local socket pass its limit of 2.1 GB/s.
- **Display number:** chosen by us, after checking for lock files and sockets. Xwayland's own
  `-displayfd` picked `:0` while Hyprland was using it, and replaced its socket.
- **Files:** `$XDG_RUNTIME_DIR/intoxicated/<name>-<hash>/` holds the X password, sockets, logs
  and `state.json`. It is deleted when the desktop stops.

A program can still reach the real desktop through `/dev/uinput`, a compositor's control
socket or the session bus (portals, Flatpak's host access), if its permissions include them.
Remove those for each program. Flatpak always allows portals unless it gets `--no-session-bus`.

## Tracking and stopping

The `pid` file stores the host PID of the pasta process and its kernel start
time, which guards against reused PIDs. `stop()` kills pasta's child. That child is the
namespace's init, so the kernel ends everything inside, and pasta then exits.

For Sober, Flatpak records a PID that means something else on the host, because pasta also creates a PID
namespace. `flatpak ps` shows `1`, and `flatpak kill` would signal the wrong process.

The process is called `passt.avx2` on some machines, so searching for `pasta` by process
name can miss it.

A session counts as **unexpected** when it ends with no Stop request and
`ended_well()` finds no normal exit in the log. Reboots and first starts are not counted.

## Files on disk

```text
~/.local/share/intoxicated/       or $INTOXICATED_DIR
  settings.json                   preferences and groups
  <name>/
    instance.json                 program, colour, notes, limits, playtime, session state
    pid                           "<host pid> <start time>"
    output.log                    the program's output, replaced at each start
    home/                         HOME for Nightcap or Sober
      .config/mocktail/config.yaml                        Nightcap's settings
      .local/share/mocktail/
        auth/                                             login: never read or copied
        payloads/, current.json                           Roblox's program files
        android/data/files/appData/
          rbx-storage.db                                  exists once setup is finished
          GlobalBasicSettings_13.xml                      Roblox settings, FramerateCap
          LocalStorage/appStorage.json                    account name and ID
      .var/app/org.vinegarhq.Sober/
        config/sober/config.json                          Sober's settings
        data/sober/cookies                                login: never read or copied
        data/sober/packages/, assets/                     Roblox's program files
        data/sober/appData/                               the same files as in Nightcap's
        data/sober/sober_logs/                            with Nightcap: the server, for the macro
    runtime/                      only used while Nightcap starts
~/.cache/intoxicated/avatars/     avatar pictures, kept for 7 days
```

Missing or invalid values in our JSON files fall back to defaults, so new settings need no
migration. Values that this version does not know stay in the file, because
[Intoxicated](#the-fork) may need them.

`SEED` in `nightcap.py` and `sober.py` lists the only paths copied into new instances. Roblox's
settings file does not exist until the first session, so an inherited frame-rate cap waits
in `pending_fps` and is written at a later start.

## Code

| File | Role |
|---|---|
| `intoxicated.py` | Core: instances, launching, stopping, metadata. Also the command line |
| `desktop.py` | Hidden desktops: starting, stopping, viewing, and running programs on them |
| `nightcap.py` | Runs an instance with Nightcap: its paths, runtime folder, settings and log |
| `sober.py` | The same for Sober, including its settings file |
| `roblox_data.py` | Reads and edits Roblox's files: frame rate, account, usage, logs, links, avatars |
| `intoxicated_gui.py` | GTK 4 and libadwaita app |
| `studio.py` | The app's widgets: tiles, decks, sliders and the top of a page |
| `tuck.py` | Tuck Away: moves a normal window to a hidden Hyprland workspace |
| `theme.py` | Colours, from pywal when it is there, and CSS |
| `tests/screenshots.py` | Takes pictures of the app with made-up accounts. Those in `docs/images` are real |
| `tray.py` | Tray icon: StatusNotifierItem and DBusMenu over D-Bus, since GTK 4 has no tray API |
| `side_screen.py` | Shows the macro's window to viewers, with a pointer and keyboard of its own |
| `macro_bridge.py` | Lets the macro open and close its own instance's game |
| `macro_data.py` | Reads the macro's log and copies its settings |
| `report.py` | Problem reports without private details |
| `packaging/aur/PKGBUILD` | Arch package, built from GitHub |
| `install.sh` | Per-user install and uninstall |

The core and data files do not import GTK.

### Desktop app

- `Window.refresh()` runs every 2 seconds and after each action. It builds a `Data`
  snapshot per instance and updates existing widgets, so focus and menus survive. It leaves
  `settle()` to the working thread while an instance is busy.
- Windows can be as narrow as 360 pixels, and content that needs more is cut off. The GUI test
  checks this at each screenshot.
- Slow work goes through `Window.background()`, which runs it in a thread, marks the
  instances busy and holds the app open until it finishes. Only touch widgets from the main
  thread; use `GLib.idle_add` to get back.
- Stop during a launch adds the name to `cancelled`. `start_many()` checks it before each
  start.

## The fork

Both versions use the same app ID, command and instances, and installing one replaces the other. Intoxicated's
`install.sh` deletes the files that only this fork has. Its first start of an instance also turns macro
performance mode off, because it could not show that.

To bring in what is new in Intoxicated:

```bash
git fetch upstream && git merge upstream/main
```

The commit that moved the macro here is already recorded as merged, so Git does not remove the macro again. If
a merge conflicts in `desktop.py`, keep this fork's window manager settings and `SDL_VIDEO_X11_XINPUT2=0`:

- Intoxicated lets the focus follow the pointer. Here the user's own pointer is on the macro's screen, and it
  would take the keyboard away from the game.
- Intoxicated leaves XInput2 on, which only works with one pointer. See [Nightcap](#nightcap).

## Tests

- `tests/test_intoxicated.py`: core and data files, in a temporary `HOME`.
- `tests/test_gui.py`: runs the real app in headless sway with a fake `mocktail` and `flatpak`, so real
  pasta and systemd scopes are used but no game starts. Its tray watches a made-up D-Bus name,
  which keeps the test icon out of the real tray. A `sleep` process stands in for a desktop.

Neither starts Nightcap or Sober, so changes to launching still need a manual run with real, throwaway
instances.

## Roblox links

`clean_link()` rebuilds website links as `roblox://experiences/start?...` with only the
place, server and invite details. The login ticket belongs to the browser's account and
would otherwise be visible in the process list.

- The app uses `HANDLES_COMMAND_LINE`, because `HANDLES_OPEN` would pass the link through
  `GFile`, which can rewrite it.
- The desktop file has no `MimeType` on purpose. Listing it could make Intoxicated the
  default handler without the user asking.

Joining a real game from a website link has not been confirmed yet.

## When Nightcap or Sober updates

For Nightcap:

1. Look for changes to `src/runtime/single_instance_lock.cc` and `external_launch_broker.cc`.
2. Run two throwaway instances for at least 6 minutes.
3. Check that the window's class is still `mocktail` and that the log still has `native runtime
   exit_status=` and `[I/Roblox]` lines.
4. Check that `GlobalBasicSettings_13.xml`, `appStorage.json` and `rbx-storage.db` still have the same
   names.

For Sober:

1. Start one instance and find its listening port from inside its network, with `/proc/<pid>/net/tcp`. Port
   55097 appears there as `D739`.
2. Look for changes to the messages in `PROBLEMS`, to `clean_exit_success` and to the keys in `SETTINGS`.
3. To see whether two can run by now, use two throwaway instances for at least 6 minutes and look for
   `frozen instance` and `SL_RESULT_SUCCESS` in both `output.log` files.
