# Updates and Channels

The controller, the tray, the ops app and the ops console are one repository, so they update together, with one request for root.

## Updating

```bash
aiov2_ctl --update
```

Run it as yourself, not with `sudo`. It lists what is waiting, installs it, and keeps the features you have. A tray or ops app that is already open keeps running the old version until you restart it.

Coming from the original HackerGadgets version? One press of Update in its tray is enough. Then open **AIO v2 Controller**, and the installer opens with only what you had ticked. Everything new is optional. See [Coming from the original](Installation#coming-from-the-original-aiov2_ctl). From the AceMedia fork, see [Moving over from the fork](#moving-over-from-the-fork).

In the ops app, Settings > Features has an Update button, and the app shows a notice with "Update now" and "Dismiss" when an update is waiting.

If an update was left unfinished, Settings > Features says which kind it is: a newer version fetched into the checkout but never put in place, so the old one is still running, or a new version in place whose installer has not run. Update finishes either.

## Package and system updates

Separate from updating this software, the apt packages can be brought up to date: one feature's, or the whole system's. Nothing here updates by itself; there is no timer and no service.

```bash
aiov2_ctl --features packages              # each feature's packages, installed and available versions
sudo aiov2_ctl --features refresh          # fetch fresh package lists
sudo aiov2_ctl --features update gps       # upgrade or install only that feature's packages
aiov2_ctl --system-updates                 # what is waiting for the whole system
sudo aiov2_ctl --system-updates apply      # install it
```

Reading never uses the network: it looks at the package lists already on the uConsole and says how old they are. The only step that contacts the package servers is apt itself, when you refresh, update or install. No rail is switched.

`--system-updates` marks kernel, firmware and bootloader packages as needing a restart, and shows what a full upgrade would add on top: packages held back, packages newly installed, and any it would remove. `apply` runs `apt-get upgrade`; `apply --full` runs `apt-get full-upgrade`. On battery it refuses unless you add `--on-battery`, since an upgrade that stops half way on a flat battery is worse than waiting. It ends with "Restart needed: yes" or "Restart needed: no".

In the ops app: Settings > Features shows "2 updates" or "1 missing" on a feature that has some, with an Update button, and a "Refresh package lists" button. Settings > Updates shows the system updates and an "Install updates" button.

## If an update was cut off

A flat battery or a closed lid can stop an update part way. Start with these two, in this order:

```bash
sudo aiov2_ctl --repair
aiov2_ctl --finish-update
```

`--repair` finishes packages that were left half installed, after asking you. `--finish-update` finishes the update itself, and says so when there is nothing left to do. An update that began and never reached its end is always reported as unfinished by `aiov2_ctl --update-status`.

To do the same by hand:

- **apt says dpkg was interrupted, or has unmet dependencies.** Run `sudo dpkg --configure -a`, then `sudo apt-get -f install`, then `aiov2_ctl --finish-update`. The first command alone is not always enough.
- **git says `index.lock` exists, or the checkout has changes you did not make.** Run `aiov2_ctl --update` again. It sees that a move was cut off, puts the files back and carries on. If the installed version is too old to know this, run `install.sh` again as in [Installation](Installation).

An edit of your own in the checkout is never thrown away. When there is one, the update stops and names the files. Keep them with `git stash -u` in the checkout (`-u` takes new files too), then update again. `install.sh` installs nothing while the checkout holds a cut off update with an edit of yours among it.

## Channels

| Channel | What you get |
|---|---|
| stable | The tested version, from the `main` branch. |
| beta | Changes first, before they are well tested, from the `beta` branch. |

Each channel selects its highest numbered release reachable from its remote
branch. Stable uses tags such as `v1.2.3` and beta uses tags such as
`v1.2.3-beta.2`. Until a channel has a matching release tag, it follows the
remote branch tip. Use `aiov2_ctl --version` to see the installed controller's
version and SHA-256 fingerprint, and the release it came from when that is known.

See which you are on, and whether anything is waiting:

```bash
aiov2_ctl --channel
```

[![aiov2_ctl --channel](img/install/cli-10-channel.webp)](img/install/cli-10-channel.webp)

Switch:

```bash
aiov2_ctl --channel beta
aiov2_ctl --channel stable
```

`aiov2_ctl --channel beta` also runs the update. In the ops app: Settings > Features > **Switch channel**.

[![Settings > Features in the ops app](img/app/settings-08-features.webp)](img/app/settings-08-features.webp)

Going back to stable returns to the tested version, which is older. What beta set up is not removed. The ops app and console change channel with the rest, since they are in the same checkout.

## The branches

The main repository is [hackergadgets/aiov2_ctl](https://github.com/hackergadgets/aiov2_ctl). It has three branches:

| Branch | What it is for | In the app |
|---|---|---|
| `main` | The tested version | the **Stable** channel |
| `beta` | The next version, for people who like to try things early | the **Beta** channel |
| `dev` | Where work is put together. It can be broken at any time | never offered |

Work goes from `dev` to `beta`, and from `beta` to `main`. The app and `aiov2_ctl --channel` only know stable and beta, so nobody is moved to `dev` by an update. If you want it, for development, check it out with git yourself. To come back to a channel, run `aiov2_ctl --channel stable`.

## Moving over from the fork

If you installed from the AceMedia fork, `AceMedia/aiov2_ctl`, your checkout follows that repository. Its history is different from the main repository's, so `aiov2_ctl --update` cannot take you across. Make a new checkout beside the old one instead:

```bash
curl -fsSLO https://raw.githubusercontent.com/hackergadgets/aiov2_ctl/main/install.sh
AIOV2_DIR=~/aiov2_ctl-main sh install.sh
```

`AIOV2_DIR` matters. The usual folder, `~/aiov2_ctl-ace`, already holds the fork, and the script leaves a folder alone when it is a checkout of something else.

- It keeps the features you have, and your settings and saved data are not in the checkout.
- If you also have an original HackerGadgets checkout in `~/aiov2_ctl`, the script updates and uses that one in place of a new folder. If you have edited its files, it is left alone and you get the new folder.
- You start on stable. For beta, run `aiov2_ctl --channel beta` afterwards.
- The start menu, the entry that opens the Ops app at login and the screensavers all move to the new copy.
- Close and reopen the tray and the Ops app, then check with `aiov2_ctl --version` and `aiov2_ctl --channel`.
- Keep the old folder until you are happy. If you changed files in it, copy them out before you delete it.

## Release checks

A release can carry a `SHA256SUMS` file on GitHub. It names the release, the commit it was published from and the SHA-256 of every file. `--update` and `--channel` compare it with what was fetched before the checkout moves and before anything runs as root.

- Everything matches: the update goes on.
- Anything differs, is missing or is extra: the update is refused and says why. The installed version carries on.
- The release has no checksum file: the update goes on as before, with a note.
- The checksum file could not be downloaded: the update is refused for now. Try again later.

Then the new `aiov2_ctl` is started once with `--version`, as you and not as root. If it does not start, the update is refused in the same way. A version from before `--version` existed is only checked for errors that stop it being read.

`aiov2_ctl --update-status` shows the last result.

The checksums sit on the same GitHub account as the release, so they catch a moved tag, a damaged copy or an incomplete release. They do not protect against somebody who has taken over that account. For that, require signed updates: see [CLI Usage](CLI-Usage).

## Beta and crash reports

Switching to beta in the ops app also turns on saving a crash report on your uConsole if the app crashes. Nothing is sent. You can turn it off in Settings > Debug. See [Reporting Problems](Reporting-Problems).
