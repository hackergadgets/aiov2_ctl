"""Check the update dialog using private files, never an installer or a live report."""
import json
import os
import subprocess
import sys

import pytest

from ops_gui import features


@pytest.mark.parametrize("kind", ["link", "dangling", "oversize"])
def test_unusable_record_cannot_offer_restart(tmp_path, kind):
    path = tmp_path / "result"
    valid = json.dumps(dict(version=1, started=10, finished=11, outcome="ok", phase="update",
                            changed=["app"], features=["app"], failed=[], left=[], restart=True))
    if kind == "oversize":
        path.write_text(valid + " " * 1048576)
    else:
        target = tmp_path / "other"
        if kind == "link":
            target.write_text(valid)
        path.symlink_to(target)
    result = features.read_result_record(path, started=9)
    assert result == {"outcome": "invalid"}
    assert not features.restart_required(0, result)
    assert "not certain" in features.job_result_text("update", "", 0, result, "Already up to date.")
    assert features.read_result_record(path) is None


def test_unattended_pipe_cannot_freeze_the_update_dialog(tmp_path):
    path = tmp_path / "result"
    os.mkfifo(path)
    subprocess.run([sys.executable, "-B", "-c", """
import sys
from ops_gui import features
assert features.read_result_record(sys.argv[1], started=9) == {"outcome": "invalid"}
""", str(path)], check=True, timeout=5)
