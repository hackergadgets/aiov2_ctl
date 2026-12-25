# Contributing to uConsole AIO

Use Python 3.11 or later. The test workflow runs as an ordinary user on Debian 12 and Debian 13 with Debian's Python packages. The packages for CI are listed in [.github/workflows/tests.yml](.github/workflows/tests.yml).

From a checkout, run the tests without sudo.

```sh
sh -n install.sh
python3 -m py_compile aiov2_ctl.py
python3 -m pytest -q
```

Work goes into `dev`, then to `beta` as a numbered beta release, and on to `main` as a stable release once the update is confirmed. Base pull requests on `dev`.

Use a disposable checkout or VM for install and update rehearsals. For device testing, record the branch, commit, board revision, Debian version and the checks performed.

Check the Debug page's report preview before sharing it. Remove credentials, private network identifiers, locations and captures from reports.

## Release versions

Update the controller's `__version__` before tagging a release. Stable releases
use `vMAJOR.MINOR.PATCH` on main and beta releases use
`vMAJOR.MINOR.PATCH-beta.N` on beta (where N is a number). Publish the tag on
the channel's remote history. Until a channel has its first release tag, the
updater follows its branch tip. Development checkouts on other branches follow
their own branch.

Every release carries a `SHA256SUMS` file, and an updater refuses a release that
does not match it. Attach it as the release is published, never afterwards: a
device that updates in between sees a release without checksums.

1. Commit the generated `aiov2_ctl.py`, push the channel branch and tag that
   commit locally: `git tag -a v1.2.3-beta.4 -m "v1.2.3-beta.4"`. Do not push the
   tag yet.
2. Run `tools/release-checksums.py v1.2.3-beta.4`. It writes `SHA256SUMS` from the
   tagged commit, and refuses if that `aiov2_ctl` does not start.
3. Create a draft release for the tag with the file attached:
   `gh release create v1.2.3-beta.4 SHA256SUMS --draft --prerelease --target <full commit ID>`.
   Leave out `--prerelease` for a stable release.
4. Check that the draft shows `SHA256SUMS`, then push the tag and publish the
   draft straight away.
5. Download the published file and compare it with the tag:
   `tools/release-checksums.py v1.2.3-beta.4 --check <downloaded file>`. Then take
   the release on a device with `aiov2_ctl --update --yes`.

Never move a published tag or replace its `SHA256SUMS`. Publish the next number
instead. Do not commit `SHA256SUMS`.

`aiov2_ctl --version` has to keep working with no hardware, no settings and no
other files beside it: updaters already installed use it to try a new version.

## Debian package prototype

Run `tools/build-deb.sh <Debian version> <output directory>` from a committed
checkout. Inspect it with `dpkg-deb --info` and extract it with `dpkg-deb -x`
for a smoke check before attempting installation in a disposable guest. The
package stages the current source layout under `/usr/lib/aiov2-ops`. It leaves
controller installation, hardware integration and release-channel updates to
the existing workflow.

## House style and credits

Write user-facing text, documentation and commit messages in British English.
Avoid em dashes and en dashes; use a colon, semicolon or rephrase. Ordinary
hyphens in compound words are fine. Credit contributors and upstream work in
the appropriate credits and preserve licence and attribution notices.
