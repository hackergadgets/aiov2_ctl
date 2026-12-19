"""Exercise the tray import failure without starting a desktop or touching hardware."""
import builtins
import os
import sys
from unittest.mock import patch

import pytest

import aiov2_ctl as controller


@pytest.mark.parametrize("retried", [False, True])
def test_symlinked_venv_retries_system_python_once(tmp_path, retried, capsys):
    python = tmp_path / "python3"
    python.symlink_to("/usr/bin/python3")
    real_import = builtins.__import__

    def missing_qt(name, *args, **kwargs):
        if name.startswith("PyQt6"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    with patch.object(sys, "executable", str(python)), \
         patch.object(sys, "argv", ["aiov2_ctl.py", "--gui"]), \
         patch.object(controller, "has_desktop_session", return_value=True), \
         patch.object(controller.os, "geteuid", return_value=1000), \
         patch.dict(os.environ), patch("builtins.__import__", side_effect=missing_qt), \
         patch.object(controller.os, "execv", side_effect=SystemExit(0)) as retry:
        os.environ.pop("AIOV2_CTL_REEXEC", None)
        if retried:
            os.environ["AIOV2_CTL_REEXEC"] = "1"
        with pytest.raises(SystemExit) as result:
            controller.run_gui()
        if retried:
            assert result.value.code == 1
            retry.assert_not_called()
            assert "PyQt6 could not be imported" in capsys.readouterr().out
        else:
            assert result.value.code == 0
            retry.assert_called_once_with("/usr/bin/python3",
                                          ["/usr/bin/python3", controller.__file__, "--gui"])
            assert os.environ["AIOV2_CTL_REEXEC"] == "1"
