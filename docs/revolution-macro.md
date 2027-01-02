# Revolution Macro and Bee Swarm Simulator

[Revolution Macro](https://github.com/nosyliam/revolution-macro) is a separate program that plays
Bee Swarm Simulator. It needs the mouse, the keyboard and a view of the game, so it normally takes
over your computer. Intoxicated can run it with the game on a hidden desktop instead, so you can
keep working.

> **Your account is at risk.** Roblox can moderate accounts that use macros or multiple instances.
> A hidden desktop does not change that and hides nothing from Roblox. Do not use an account you cannot afford to lose.

Intoxicated contains no part of Revolution Macro. You install it yourself, from its own developer.

## Set up once

1. Install Intoxicated Revolution and the programs for hidden desktops, as the [README](../README.md#install)
   describes.
2. Download `RevolutionMacro.flatpak` from the macro's
   [releases](https://github.com/nosyliam/revolution-macro/releases) or from
   [revolutionmacro.com](https://revolutionmacro.com). Its Linux version is a beta. Then:

   ```bash
   flatpak install --user ./RevolutionMacro.flatpak
   ```

3. In Intoxicated, create an instance. Press **Play**, log in to Roblox, then press **Stop**.
4. On the instance's page, choose **With Revolution Macro** under **How Play starts it**.

![Instance page with both options on](images/instance-page.png)

## Play

1. Press **Play**. The game starts on the hidden desktop, and the macro's window opens on yours.
2. Press **View** beside "Desktop open" to see the game.
3. Set up the macro in its window. Each instance has its own macro settings and sign-in. Signing in
   opens the macro's website in your normal browser. You can paste text into the window with
   Ctrl+V, but not copy text out of it.
4. Press **Start** or F1 in the macro. It joins Bee Swarm Simulator if you have not. You can now close both windows; the game and the macro keep
   running.

While the macro plays:

- Your mouse and keyboard do nothing in the game's window, so you cannot disturb it by accident.
  The macro's window always works, with a pointer of its own.
- **Stop** or F3 gives you control back. Pausing with F2 does not.

Always start the macro from Intoxicated. Started from your app menu, it controls your real mouse.

## Use less power

**Macro performance mode**, under Revolution Macro on the instance's page, sets the lowest graphics and
30 FPS. The macro looks at the game 30 times a second at most by default, so it should not need more.
How much this saves depends on your computer. If the macro starts to miss things, turn it off, and
your earlier settings come back.

## Opening the game and changing servers

The macro may open and close the game of its own instance, and open its own website in your
browser. It can open nothing else on your computer:

- Press Start with the game closed or on Roblox's home page, and the macro opens the game itself.
- To change servers, for example for **Vic Hop**, the game closes and opens again. That takes longer
  than changing servers by hand.
- If you stop the game in Intoxicated, the macro cannot open it again until you press Start in the macro
  or Play in Intoxicated.

## Nightcap or Sober

| Run with | Several macros at once | State |
|---|---|---|
| Nightcap | Yes, one in each instance | **Not confirmed yet.** Loading a game and playing are not tested |
| Sober | No, only one Sober can run | Opening the game and changing servers worked |

Choose under **Run with** on the instance's page. If the macro does not play with Nightcap, please
[report it](../CONTRIBUTING.md#reporting-a-bug), and use Sober for that instance meanwhile.

The macro only knows Sober. With Nightcap, Intoxicated Revolution therefore names the game's window "Sober"
on the hidden desktop, and writes the line about the current server where Sober would. It also moves the
pointer by one pixel while a game joins, because Bee Swarm Simulator otherwise stays on "Loading...". Nothing in
the game or the macro is changed. On a hidden desktop here, shift lock and first person with Nightcap stop
turning at the edge of the screen.

## Friend messages

When a friend's name pops up, the macro clicks it away and leaves the pointer on the honey counter.
The tooltip there hides the hive's prompt, so the macro does not see that it has a hive. It then
stays on "Game Loaded", resets and walks into walls. On a 1920 × 1080 desktop, Intoxicated moves the
pointer to the middle after a second. It does nothing else in the game.

## Connecting macros with a relay

Tools such as RBC Gather need the macros on one relay. On one computer, use **Local** mode. The
instance's name is the first part of its macro's identity, so each macro has a different one.

## Problems

| Problem | What to do |
|---|---|
| Bee Swarm Simulator stays on "Loading..." | A known bug with no fix yet. Join the game yourself in **View**, then start the macro. It can return when the macro changes servers |
| The macro option is missing | Install the macro, then choose **With Revolution Macro** under **How Play starts it** |
| The macro opens a Sober of its own on your desktop | You started the macro from your app menu. Close both, and start it with **Play with Revolution Macro** |
| The macro never finds the game | Join Bee Swarm Simulator yourself, then press Start |
| It keeps changing servers and gets nowhere | Restarting the game may be too slow for it. Turn off **Vic Hop** in the macro of that instance |
| The macro window fills a tile on a tiling desktop | Make it float; its size is fixed |
| The macro itself makes mistakes | Ask in the macro's own community. Intoxicated only starts it |
