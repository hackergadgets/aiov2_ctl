"""The setup wrapper must be able to fall back if the last result is unusable."""
import json
import os
import subprocess
import sys
from pathlib import Path

import aiov2_ctl as ctl


def test_bounded_regular_result(tmp_path):
    path = tmp_path / "result"
    record = {"version": ctl.INSTALL_RESULT_VERSION, "phase": "install"}
    path.write_text(json.dumps(record))
    assert ctl.load_install_result(path) == record
    link = tmp_path / "link"
    link.symlink_to(path)
    assert ctl.load_install_result(link) is None
    path.write_text(json.dumps(record) + " " * 1048576)
    assert ctl.load_install_result(path) is None
    path.write_text('{"version":true}')
    assert ctl.load_install_result(path) is None


def test_pipe_without_writer_does_not_hold_setup(tmp_path):
    pipe = tmp_path / "result"
    os.mkfifo(pipe)
    subprocess.run([sys.executable, "-c", "import aiov2_ctl as a, sys; "
                    "assert a.load_install_result(sys.argv[1]) is None", str(pipe)],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=10)
