# IGA source snapshot

This directory is the shared IGA widget from the [IGA Browser repository](https://github.com/AceMedia/iga-browser).
`REVISION` identifies its exact source commit. Update from an authenticated local IGA checkout using
`python3 tools/sync_iga.py /path/to/iga-browser FULL_COMMIT_SHA`. Add `--check` to verify an existing pin.
AIO's adapter lives in `ops_gui/iga.py`. Make browser changes in the IGA repository first.

The snapshot is committed so that offline installs, `git archive` and the Debian updater all carry the same
browser code. No second checkout, network request or Python package install is needed on the uConsole.
