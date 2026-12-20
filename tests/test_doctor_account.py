"""Missing user records must not interrupt unrelated health checks."""
import os
import pwd

import pytest

import aiov2_ctl as controller


@pytest.mark.parametrize("error", [KeyError, OSError])
def test_unknown_account_skips_only_groups(monkeypatch, error):
    def missing(uid):
        raise error(uid)

    monkeypatch.setattr(controller, "target_user", lambda: None)
    monkeypatch.setattr(pwd, "getpwuid", missing)
    (level, text), = controller._doctor_groups()
    assert level == "warn"
    assert str(os.getuid()) in text
    assert "Group checks skipped" in text
