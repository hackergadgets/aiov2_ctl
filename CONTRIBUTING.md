# Contributing to uConsole AIO

Use Python 3.11 or later. The test workflow runs as an ordinary user on Debian 12 and Debian 13 with Debian's Python packages. The packages for CI are listed in [.github/workflows/tests.yml](.github/workflows/tests.yml).

From a checkout, run the tests without sudo.

```sh
sh -n install.sh
python3 -m py_compile aiov2_ctl.py
python3 -m pytest -q
```

Use a disposable checkout or VM for install and update rehearsals. For device testing, record the branch, commit, board revision, Debian version and the checks performed.

Check the Debug page's report preview before sharing it. Remove credentials, private network identifiers, locations and captures from reports.

## Release versions

Update the controller's `__version__` before tagging a release. Stable releases
use `vMAJOR.MINOR.PATCH` on main and beta releases use
`vMAJOR.MINOR.PATCH-beta.N` on beta (where N is a number). Publish the tag on
the channel's remote history. Until a channel has its first release tag, the
updater follows its branch tip. Development checkouts on other branches follow
their own branch.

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
