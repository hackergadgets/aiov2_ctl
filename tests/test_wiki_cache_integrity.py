"""Check the beta repair planner and its user worker with local fixtures only."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import aiov2_ctl as standalone
from aio_controller import install


@pytest.fixture(params=[standalone, install])
def controller(request):
    return request.param


def test_status_and_user_check_agree_after_partial_upgrade(tmp_path, controller):
    who = SimpleNamespace(pw_name="tester", pw_dir=str(tmp_path / "home"))
    folder = Path(controller.wiki_home(who.pw_dir))
    source = tmp_path / "source"
    manifest = source / controller.WIKI_DIR / "pictures.json"
    manifest.parent.mkdir(parents=True)
    pictures = {"img/page.webp": {"bytes": 3, "sha256": hashlib.sha256(b"new").hexdigest()}}
    manifest.write_text(json.dumps(pictures))
    picture = folder / "img/page.webp"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"old")

    def run(args, **kwargs):
        assert args[:5] == ["sudo", "-u", "tester", "-H", "--"]
        assert args[-4:] == ["--wiki-pictures", "check", str(source), str(folder)]
        result = io.StringIO()
        with patch.object(controller.os, "geteuid", return_value=1000), redirect_stdout(result):
            code = controller.wiki_pictures_command(args[-3:])
        return code, result.getvalue(), ""

    def ready(uid):
        return controller._wiki_cache_ready(pictures, str(source), who, uid, run)

    with patch.object(controller, "fetch_wiki_pictures", side_effect=AssertionError("unexpected download")):
        assert not ready(0) and not ready(1000)
        assert picture.read_bytes() == b"old"
        picture.write_bytes(b"new")
        assert ready(0) and ready(1000)
        # A changed manifest with the same picture count must not confirm this plan.
        manifest.write_text(json.dumps({"img/page.webp": {"bytes": 3, "sha256": hashlib.sha256(b"old").hexdigest()}}))
        picture.write_bytes(b"old")
        assert not ready(0)
        manifest.write_text(json.dumps(pictures))
        picture.write_bytes(b"new")
        picture.rename(folder / "real.webp")
        picture.symlink_to("../real.webp")
        assert not ready(0) and not ready(1000)
        with patch.object(controller.os, "geteuid", return_value=0):
            assert controller.wiki_pictures_command(["check", str(source), str(folder)]) == 1


def test_directory_sync_failure_is_not_a_completed_download(tmp_path, controller):
    (tmp_path / "img").mkdir()
    path = "img/page.webp"
    pictures = {path: {"bytes": 3, "sha256": hashlib.sha256(b"new").hexdigest()}}
    sync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("simulated directory sync failure")
        sync(fd)

    with patch.object(controller.os, "fsync", side_effect=fail_directory):
        fetched, already, failed = controller.fetch_wiki_pictures(pictures, tmp_path, "", lambda _: b"new")
    assert not fetched and not already
    assert "could not save picture" in dict(failed)[path]
    assert (tmp_path / path).read_bytes() == b"new"
