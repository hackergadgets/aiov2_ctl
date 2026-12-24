# IGA browser

IGA is a small web browser that lives in its own tab of the [Ops App](Ops-App). It has an address bar, Back,
Forward and Reload, up to four open pages, bookmarks, find in page, zoom and downloads. It is named after the
ninja training region. The tab and standalone window use the same pinned widget from the
[IGA Browser repository](https://github.com/AceMedia/iga-browser), which tracks the Windows and macOS versions.

It is optional and off by default. Until you install it, the app shows nothing of it: no tab, no setting, no
start-menu entry.

It uses Qt WebEngine (the Chromium engine, through PyQt6), the same engine as a full desktop browser, so ordinary
web sites work. That engine is not small: see [Memory](#memory) before you install it on a small Raspberry Pi.

## Installing and removing

In the app: **Settings > Features**, add **IGA browser**. From the command line, run the installer and pick the
feature called `browser`. Either way the installer:

- installs the package `python3-pyqt6.qtwebengine`;
- writes an empty switch file, `~/.local/share/aiov2_ctl/iga/enabled` (the folder is readable only by you);
- adds a start-menu entry, **IGA browser**, that opens its own window. You can also launch it from
  Apps or use `python3 -m ops_gui --iga "https://example.org/"` from the checkout.

Restart the app to see the tab. Settings > IGA > **Open AIO web links in IGA** sends clicked web links
from the wiki and report actions to the standalone browser. This is off by default. Standalone browsing
uses its own profile, so saved logins, bookmarks and history are separate from the embedded tab.

Removing the feature takes away the switch file and the start-menu entry. Your
bookmarks and browser data stay in `~/.local/share/aiov2_ctl/iga` by default. To delete them too, close IGA
and the Ops app, then select **Also delete IGA history, bookmarks and saved logins** on the installer review
screen. In a terminal use `sudo aiov2_ctl --uninstall --only browser --purge-browser-profile`.
Qt WebEngine stays installed unless you explicitly request package removal.

The engine is not loaded when the app starts, nor when the tab is made: only the first time you open the IGA tab.
If the package is missing or broken, the tab says so and gives the command that fixes it:

```
sudo apt install python3-pyqt6.qtwebengine
```

## Private sessions and lighter pages

IGA uses a private WebEngine profile by default. Cookies and site storage last for the session and the HTTP
cache is disabled. Browser history remains off by default. Bookmarks and files you choose to save are kept.
**Keep site logins and data** opts into the existing saved profile, with a 16 MiB HTTP cache budget.
**Clear the session on exit** uses a private session even if saved logins are enabled and clears IGA's own
history. Existing saved profiles are preserved. Restart the browser after changing either option.

**Load page images** can be turned off for a slow connection. Video still requires a playback gesture. IGA
keeps at most four open pages, and ignores unsolicited requests to open new windows. Open pages retain their
state when switching tabs. IGA does not maintain a download of an ad-block list.

## The top row

The page gets as much of the screen as it can: on the IGA tab the page runs to the sides and the bottom of the
window, with no frame round it, and the app's status bar (battery, CPU and the key hints) is hidden. It comes back
as soon as you choose another tab. To keep it on the IGA tab too, switch on **Show the app's status bar on the IGA
tab** in Settings > IGA (off by default); the page then ends at the top of the status bar. In full screen it is
hidden whatever the setting.

All of IGA's controls sit in one slim row, 36 pixels high. The pages are the app's own folder tabs, drawn like the
sub-tabs in Settings: the open page in the panel colour with the feature colour's stripe along its top, joined to
the page below; the others a little lower, tucked under it:

- **Back**, **Forward** and **Reload** (Stop while a page loads), as small pixel icons at the left;
- the open pages, each as a tab with the site's own icon (its favicon) and title. With many pages open the other
  tabs shrink to the favicon alone;
- the **current page's tab is the address bar**. It shows a padlock for a secure (https) page, an open padlock for
  one that is not secure (http), or the app's own mark for its start page, then the favicon, then the address
  with the site's name in the text colour and the rest of the address fainter. Hover over the padlock to see what it
  means. Click the tab, or press Ctrl+L (or Enter when the tabs have the keyboard), and the same tab opens across
  the whole row with the full address selected; type, then Enter. Escape, or clicking elsewhere, folds it back;
- **New page** (+), **Bookmark** and the **menu** at the right.

Every icon has a tooltip saying what it does and its key. A page without a favicon gets a small one in the app's
style. Favicons come from the site itself, as part of loading the page; IGA never asks another service for them.

The menu, the bookmarks list, naming a bookmark, downloads, find in page and messages such as the four-page limit
open as a small panel under the row, made of the app's own buttons and boxes. Nothing pops up over the app.

## Keys

In keyboard mode the uConsole D-pad sends arrow keys. In gamepad mode, with a web page focused in
either the Ops tab or the standalone window, press **Left** or **Right** to move between links and
form controls, **Up** or **Down** to scroll, and **A** to follow a link. From the row of page tabs,
press **Down** to focus the current page. In the address field,
**Left** and **Right** move the cursor and **A** opens the address. **B** acts like Escape,
**X** reloads the page and **Y** changes full screen.

In the standalone window, **F11** toggles full screen. The steps below for returning to the Ops
tabs and cycling through three full-screen states apply to the embedded browser.

| Key | What it does |
| --- | --- |
| Ctrl+L | Open the current page's tab into the address field |
| Enter (in the address field) | Open the address |
| Ctrl+T | New page |
| Ctrl+W | Close page |
| Ctrl+Shift+T | Open the last closed page again |
| Ctrl+Tab, Ctrl+Shift+Tab | Next or previous IGA page (from the app's row of tabs they switch the app's tabs, as before) |
| Ctrl+R | Reload |
| Ctrl+F | Find in page |
| Ctrl+plus, Ctrl+minus, Ctrl+0 | Zoom in, out, back to normal |
| Alt+Left, Alt+Right | Back, Forward |
| f, F11, the full-screen button | Full screen (see below) |
| Escape | One step back out (see below) |

While a web page or the address field has the keyboard, the app's single-letter and number shortcuts do nothing,
so you can type. Inside a web page Tab moves between the page's links and boxes.

**Getting out: Escape, one step per press.** In this order, the first that applies:

1. an open panel (the menu, find, a download question...) closes;
2. the address field folds back into the current page's tab;
3. a page that is loading stops;
4. in full screen, one full-screen state back;
5. from a page, the keyboard moves to the current page's tab;
6. from the current page's tab (or any other IGA control), the keyboard moves to the app's row of tabs. IGA stays
   the selected tab; there the letters, numbers and Tab switch tabs again.

From the row of tabs, a further Escape is the app's own, as on every tab: it leaves full screen, then goes to the
first tab. IGA itself never changes which tab is selected.

## Full screen

On the IGA tab the app's full-screen control (the button at the top right, `f`, or Y on the gamepad) steps through
three states:

1. **Normal**: as on every tab.
2. **Browser full screen**: the window fills the screen and the app's own row of tabs and status bar are hidden, so
   IGA's row and the page fill it.
3. **Page full screen**: IGA's row is hidden too; only the web page shows.

Pressing the control again from page full screen goes back to normal. **F11** and **Escape** step back one state
at a time. Rest the pointer on the top edge of the screen and a small strip slides in at the top right, with
**Back one step** and **Leave full screen** (and, in page full screen, the page's address); it goes when the pointer
moves away. Ctrl+L in page full screen brings the row back just long enough to type an address.

A web page cannot put itself in full screen (a video's own full-screen button does nothing): use the app's
control. Choosing another tab of the app brings the app's tabs and status bar back. On every other tab the full-screen
control works exactly as before.

## What it looks like

IGA's own controls are the app's ordinary buttons, boxes and tabs, so they follow the app's theme (light, dark or
the system's), high contrast, the feature colour and the pixel fonts. The icons are drawn in the
app's pixel style in the button text colour. The pages that belong to the app (the start
page, the "that is not an address" page and the page shown when a site cannot be loaded) are drawn in the app's
colours too and are redrawn when you change the theme.

Web pages keep their own look: IGA never changes another site's styles. The engine's own bits that sit over a page
are left as the engine draws them: the right-click menu on a page, the scroll bars inside a page and the boxes a
page's JavaScript opens.

## The address bar

- An address with `http://` or `https://` opens as it is.
- A site's name, with or without a path or a port (`example.org`, `example.org/news`), opens with `https://`.
  `localhost`, `.local` names and addresses on your own network (such as `192.168.0.10`) open with `http://`.
- `file://`, `javascript:`, `data:`, `chrome:`, `view-source:` and other kinds of address are refused from the
  address bar, with a line saying why.
- Anything else is not an address. By default it is **not sent anywhere**; the page says
  "That is not an address. Choose a search engine in Settings > IGA to search from the address bar."

In **Settings > IGA** you can choose **No search (addresses only)** (the default), **DuckDuckGo**, or **Custom**: a
search address with `%s` where the words go, such as `https://example.org/search?q=%s`. With a search engine
chosen, what you type goes to that engine and nowhere else.

**Open address** under **Tor Browser** in Settings > IGA opens an address in a separate Tor Browser you have
installed. If there is none, it offers the official download page. IGA itself does not use Tor.

## What is kept on the device, and where

IGA's saved files are under `~/.local/share/aiov2_ctl/iga`, a folder only you can read. The standalone browser uses its own `standalone/` subfolder.

| What | Where | Notes |
| --- | --- | --- |
| The switch | `enabled` | Written by the installer. |
| Bookmarks | `bookmarks.json` | Readable only by you. A damaged file is treated as empty and left alone until you add a bookmark. |
| Visited pages | `history.json` | **Off by default.** Only when **Remember visited pages** is on: up to 500 pages. **Clear history** in Settings > IGA empties it, with one key for the tab and one for the standalone window. |
| Cookies (signed-in sessions), site storage, cache | `profile/` | Saved between runs only when **Keep site logins and data** is on and **Clear the session on exit** is off. |

**Clear data now** in the menu requests cookie and HTTP cache clearing and clears IGA's history. Bookmarks
and other saved site storage remain. **Clear the session on exit** uses a private profile for new sessions
and clears IGA's history when you close the browser. Previously saved profiles can still be used by opting
back into saved site logins.

Downloads always ask where to save: a panel asks "Save example.pdf to ~/Downloads?" with **Save**, **Choose
folder** (a list of your folders, in the app's own list) and **Cancel**. While you choose, the file is written into
IGA's own private folder (`pending/`) and moved where you said once it has finished; a cancelled download is
removed. The name is made safe: no folders, no leading dot, and a number added when a file of that name is already
there.

## What it sends

IGA loads only what you ask for. It sends nothing of its own: no usage reports, no start page from the internet
(the start page is built by the app from your bookmarks), and no spelling, translation or search service unless you
choose a search engine. The engine is told not to fetch ahead (no DNS prefetching, no Chromium background
networking), to keep WebRTC to public interfaces only, and to let the app's own pages reach neither the network nor
your files.

The sites you visit can still do what web sites do: load things from other sites, set cookies and run scripts.

## What it refuses

- A page asking for your location, camera, microphone, notifications or screen is refused, without a question,
  in this first version.
- Pages cannot go full screen.
- Links that open a new window open as a new IGA page instead, up to four. With four open, IGA says "Four pages is
  the most IGA keeps open, to save memory. Close one first."
- Chromium's sandbox stays on. Web security is never switched off.

## Memory

Measured on a uConsole with a CM5: the engine takes about **220 MB** with a blank page, and about **350 MB** with
an ordinary page open. Each further page adds to that. Nothing smaller has been measured: a Pi with 2 GB or more
should manage, and a 512 MB Pi would be a poor fit, since one ordinary page needs most of that by itself.

## Not there yet

This is the first version. Not in it:

- ad and tracker blocking;
- reader mode;
- extensions;
- sync between devices;
- printing;
- per-site permissions (everything that asks is refused for now).

