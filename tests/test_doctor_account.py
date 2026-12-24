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


@pytest.mark.parametrize("answer", ["root\n", "", OSError("no login name")])
def test_an_ordinary_user_with_no_login_name_is_still_that_user(monkeypatch, answer):
    def logname(*_args, **_kwargs):
        if isinstance(answer, OSError):
            raise answer
        return answer
    monkeypatch.delenv("SUDO_USER", raising=False)
    monkeypatch.setattr(controller, "checked_output", logname)
    monkeypatch.setattr(controller.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: pwd.struct_passwd(("someone", "x", uid, uid, "", "/", "/bin/sh")))
    assert controller.target_user() == "someone"
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    assert controller.target_user() == ("root" if answer == "root\n" else None)
