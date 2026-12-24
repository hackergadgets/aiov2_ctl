# Open Windows

A tab with a card for each open window: its icon, name and title, how long its program has been running and what it costs in processor and memory. Switch to a window or close it from the D-pad.

Off by default. Turn it on in **Settings > Tabs > Windows**, and a **Windows** tab appears.

**Status.** On the uConsole's own desktop the page needs `wlrctl`, which the installer's **Open windows** feature adds. On an X11 desktop it needs `wmctrl`. Other desktops may not let a program list the windows. The checks at the end of this page show what yours allows.

## Using it

- One window fills the page, two sit side by side, four make quarters. Past six, the page scrolls.
- **Switch** brings that window to the front.
- **Close** asks first, then sends the window the same request as its own close button. The program may ask you to save. Nothing is ever forced to stop.
- The app's own window is not listed.

If the desktop does not allow windows to be listed, the page says why instead of showing an empty grid.

## What it needs

| Desktop | Program used | Install |
| --- | --- | --- |
| Wayland with labwc or another wlroots desktop | `wlrctl` | `sudo apt install wlrctl` |
| X11 | `wmctrl` | `sudo apt install wmctrl` |

Debian 13 (trixie) has wlrctl 0.2.2. A search of Debian's packages found no wlrctl for Debian 12 (bookworm). Tick **Open windows** in the installer to add wlrctl. wmctrl is not in the installer.

## What is possible on Wayland

| What | labwc | How |
| --- | --- | --- |
| List windows | Yes | wlr-foreign-toplevel-management, in labwc 0.8.3 (Debian 13) and 0.9.7 |
| Switch to a window | Yes | The same protocol |
| Ask a window to close | Yes | The same protocol |
| Which process owns a window | Not given | The app works it out from the program's name, or says it is not known |
| A picture of one window | Not before labwc 0.20 | See below |

Not every Wayland desktop offers this protocol. Where it is missing, the page says so.

### Limits that come with it

- **Cost and running time are for the program, not the window.** They cover the program and everything started from it. When several listed windows belong to one process, the card says how many share the figures. A terminal's figures include whatever is running in it.
- **They can be unknown.** Wayland gives a program id, not a process number. If no process has that name, or two separate copies do, the card says not known rather than guessing.
- **Twins cannot be told apart.** Two windows with the same program and the same title look identical to `wlrctl`. Switch goes to the first. Close is refused, because it would close both.
- **A window without a program id is not listed.** `wlrctl` leaves it out.
- **Memory is approximate.** Memory shared between a program's processes is counted once.

On X11 each window has its own number, so twins are not a problem. Windows pinned to every desktop are left out, because panels are listed that way.

## Pictures of windows

There are none. The cards show icons instead.

- `grim` in Debian 13 (1.4.0) photographs a whole screen or a region of it, not one window. Cutting a window out of that would show whatever is on top of it, and would show the Ops app itself.
- labwc 0.8.3 has no way to capture a single window. labwc 0.9 added the newer capture protocol (ext-image-copy-capture), but in 0.9.7 only for whole screens.
- labwc 0.20 is the first whose release notes mention capturing specific windows, and they call it partial. `grim` 1.5.0 has a `-T` option that captures one window by its identifier. Debian 13 has neither version.

So a genuine picture of one window is possible in principle with labwc 0.20 or later, `grim` 1.5.0 or later, and a tool that gives the window's identifier, which `wlrctl` does not. `lswt` can give it, but Debian does not package it. If pictures are added later, they must go straight to the page and never be saved to disk.

## Confirming it on the device

Run these in a terminal on the uConsole's own desktop, not over SSH, with a text editor or file manager open as well.

1. Which desktop and versions:

   ```
   echo "$XDG_SESSION_TYPE $XDG_CURRENT_DESKTOP $WAYLAND_DISPLAY"
   labwc --version
   apt-cache policy labwc wlrctl grim
   ```

2. Install the tool, and one that lists what the desktop offers:

   ```
   sudo apt install wlrctl wayland-utils
   wayland-info | grep -E "foreign_toplevel|image_copy_capture|image_capture_source|screencopy"
   ```

   `zwlr_foreign_toplevel_manager_v1` must be in the list. If `ext_foreign_toplevel_image_capture_source_manager_v1` is there too, pictures of single windows may be possible.

3. Listing. Every open window should be one line, `program: title`:

   ```
   wlrctl toplevel list; echo "exit $?"
   ```

4. Switching. Put a program id from the list in place of `PROGRAM`. Its window should come to the front. Then minimise it and try again:

   ```
   wlrctl toplevel focus app_id:PROGRAM; echo "exit $?"
   ```

5. Closing. Use a window with nothing unsaved in it, and its exact title:

   ```
   wlrctl toplevel close app_id:PROGRAM "title:EXACT TITLE"; echo "exit $?"
   ```

6. A window that is not there should fail, with an exit code other than 0:

   ```
   wlrctl toplevel focus app_id:no-such-program; echo "exit $?"
   ```

7. In the app: turn on **Settings > Tabs > Windows**, open the **Windows** tab, and check the cards against step 3. Then switch and close with the D-pad.

On an X11 desktop, steps 3 to 5 become:

```
sudo apt install wmctrl
wmctrl -u -l -p -x
wmctrl -i -a WINDOW_NUMBER
wmctrl -i -c WINDOW_NUMBER
```
