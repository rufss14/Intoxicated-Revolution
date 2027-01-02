<div align="center">
  <img src="data/org.intoxicated.Intoxicated-512.png" alt="Intoxicated logo" width="150">
  <h1>Intoxicated Revolution</h1>
  <p>A fork of <a href="https://github.com/rufss14/Intoxicated">Intoxicated</a> that adds
  <a href="https://github.com/nosyliam/revolution-macro">Revolution Macro</a> for Bee Swarm Simulator.<br>
  Run several Roblox accounts side by side on Linux, and let the macro play on a hidden desktop.</p>
</div>

![Main window with four instances and the Play menu open](docs/images/main-window.png)

> [!WARNING]
> **Your accounts are at risk.** Roblox can moderate accounts that use macros, and accounts that use multiple
> instances. A hidden desktop does not change that. Neither Nightcap nor Sober supports multiple instances.
> Intoxicated deliberately gets around both programs' single-instance checks, which may conflict with Sober's
> license agreement. It does not patch either program or read its memory. Nightcap also tells Roblox that
> your computer is a Windows 11 PC, which is its own default.

If you do not use the macro, take [Intoxicated](https://github.com/rufss14/Intoxicated) instead. It is
simpler, and needs fewer programs.

## What this fork adds

- **The macro on a hidden desktop.** It plays with a pointer and keyboard of its own, while you use yours.
- Its window opens on your desktop, with a pointer for you. Close it whenever you like.
- While it plays, your input to the game is blocked, so you cannot disturb it by accident.
- It can open its own instance's game, change servers and rejoin. It can open nothing else on your computer,
  except its own website in your browser.
- Macro performance mode, a session summary, and notifications when it stops by itself or the game freezes.
- Copying macro settings between instances, without sign-ins, tokens or webhooks.

Everything else comes from Intoxicated: separate logins, live previews, groups, limits, volume and website
links.

## Known bug

**Bee Swarm Simulator can stay on "Loading..." when the macro opens the game.** The game's own startup
script crashes on a touch control that a computer does not have (`Thumbstick:35` in the log), and the
F9 console then fills with errors. The cause is not known, and no fix is in yet.

**Workaround:** press **Play** on the hidden desktop, join the game yourself in **View**, and start the
macro once it has loaded. The game can stick again when the macro rejoins or changes servers.

## Set up the macro

1. Install the macro yourself from its [releases](https://github.com/nosyliam/revolution-macro/releases).
   This repository contains no macro files.
2. On an instance's page, choose **With Revolution Macro** under **How Play starts it**.
3. Press **Play**, then press **Start** in the macro's window. It opens the game itself.

Always start the macro from here. Started from your app menu, it controls your real mouse and opens a Sober of
its own.

**[Full setup guide, limits and problems](docs/revolution-macro.md)**

<img src="docs/images/instance-page.png" alt="Instance page with a live preview and the macro option" width="620">

*Screenshots use made-up accounts. The preview shows our logo in place of a game.*

## Nightcap or Sober

Choose under **Run with** on an instance's page. Each keeps a login of its own.

| | Nightcap | Sober |
|---|---|---|
| Runs together | Any number | One at a time. With two, one crashes after one to four minutes |
| State | Recommended, and what new instances use | **Unstable here** |
| With the macro | **Not confirmed yet** | Opening the game and changing servers worked |

Two instances with Nightcap ran side by side for seven minutes on Roblox's login screen. Longer sessions
inside games are not tested yet.

Instances from a version with only Sober keep using Sober, with the login they have.

## Install

Intoxicated is developed on Arch Linux with Hyprland. Other distributions should work if they have
these programs:

| Needed for | Programs |
|---|---|
| Everything | [Nightcap](https://github.com/CoderDayton/nightcap), `pasta`, Python 3.10 or newer, PyGObject, GTK 4, libadwaita 1.6 or newer |
| Hidden desktops | sway, Xwayland, openbox, wayvnc, TigerVNC, xrandr, xdotool |
| Usage figures and limits | systemd |
| The macro | Flatpak, and [Revolution Macro](https://github.com/nosyliam/revolution-macro/releases) |
| Sober, optional | [Sober](https://flathub.org/apps/org.vinegarhq.Sober) from Flathub |

On Arch:

```bash
yay -S nightcap-bin
sudo pacman -S --needed passt python-gobject gtk4 libadwaita
sudo pacman -S --needed sway xorg-xwayland openbox wayvnc tigervnc xorg-xrandr xdotool  # hidden desktops
```

Then, in a copy of this repository:

```bash
./install.sh          # installs or updates, for this user only
./install.sh remove   # uninstalls, and keeps your instances
```

On Arch, `packaging/aur/PKGBUILD` builds a package instead, with `makepkg -si` in that folder.

It installs to the same place as Intoxicated and uses the same instances, so installing one replaces the
other. Your logins and macro options are kept.

After an update, quit it from its menu or the tray and open it again. Closing the window
only hides it.

Nightcap has to be installed as a normal package or program. Its Flatpak and AppImage are not used.

## Quick start

1. Start Nightcap once by itself, so it downloads Roblox. New instances copy those files.
2. Open **Intoxicated Revolution**, choose **New Instance** and name it.
3. Press **Play** and log in. The login stays in that instance.
4. Repeat for each account.

The [user guide](docs/user-guide.md) covers everything else.

## How it works

```mermaid
flowchart LR
  app[Intoxicated] --> a & b
  subgraph a [Instance in a normal window]
    n1[Private network] --> s1[Nightcap with its own home folder]
  end
  subgraph b [Instance on a hidden desktop]
    d[Hidden sway and Xwayland] --> n2[Private network] --> s2[Nightcap with its own home folder]
    d --> m[Revolution Macro, optional]
  end
  d -. preview and viewer .-> app
```

- **Separate home folders** keep logins, settings and logs apart.
- **Private networks.** `pasta` gives each instance its own network with internet access, so they
  cannot reach each other or programs on your computer.
- **Private runtime folders.** Nightcap finds other instances through a lock file in `/run/user`, so
  each instance gets a folder of its own there.
- **Hidden desktops.** Sway runs without a screen and hosts one Xwayland display. It keeps drawing
  when nobody looks, and its pointer and keyboard are not yours. The viewer connects through a
  socket on your computer, so no network port is open.
- **Two pointers.** The macro has one, and you get another for its window. While the macro plays,
  Intoxicated drops your input to the game.

It is not a security sandbox. [Architecture](docs/architecture.md) has the details and the reasons.

## Privacy

Instances are stored in `~/.local/share/intoxicated`. That folder contains your logins, so treat it
like a password. Intoxicated never reads the login cookies. Its only own network requests fetch avatar
pictures from Roblox, and you can turn those off.

## Credits

- [Intoxicated](https://github.com/rufss14/Intoxicated), which this is a fork of.
- [Nightcap](https://github.com/CoderDayton/nightcap) by CoderDayton, based on
  [Mocktail](https://github.com/komaruworld/mocktail), which runs Roblox on Linux.
- [Sober](https://sober.vinegarhq.org) by [VinegarHQ](https://github.com/vinegarhq), which runs Roblox
  on Linux.
- [Withdrawal](https://github.com/dim-ghub/Withdrawal) by dim-ghub, the multi-instance launcher
  for Sober that inspired this one. Intoxicated does not use its code.
- [Revolution Macro](https://github.com/nosyliam/revolution-macro) by nosyliam, the Bee Swarm Simulator
  macro.

Intoxicated is an unofficial project. It is not affiliated with or endorsed by Roblox, Nightcap, VinegarHQ,
Revolution Macro or Withdrawal.

## License

[MIT](LICENSE). It covers Intoxicated only, not Nightcap, Sober or Revolution Macro.
See [Contributing](CONTRIBUTING.md) to help.
