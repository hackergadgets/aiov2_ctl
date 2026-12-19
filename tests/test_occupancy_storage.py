import os

import pytest

from ops_agent import occupancy as occ


def make_recording(path):
    session = occ.Session(100, 101, 25, cols=1)
    session.save(path)
    session.add(1, None, b"a")
    return session


def test_failed_rewrite_leaves_previous_bytes_and_no_staging_file(tmp_path, monkeypatch):
    path = tmp_path / "recording.jsonl"
    session = make_recording(path)
    before = path.read_bytes()
    def fail(*args):
        raise OSError("write failed")
    monkeypatch.setattr(occ, "_row_line", fail)
    with pytest.raises(OSError):
        session.save(path)
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("replacement", ["missing", "link", "new"])
def test_never_append_to_a_replacement_or_create_a_headerless_file(tmp_path, replacement):
    path = tmp_path / "recording.jsonl"
    session = make_recording(path)
    original = tmp_path / "original"
    path.rename(original)
    if replacement == "link":
        path.symlink_to(original)
    elif replacement == "new":
        path.write_bytes(b"other data")
    with pytest.raises(OSError):
        session.add(2, None, b"b")
    assert len(occ.load(original).rows) == len(session.rows) == 1
    if replacement == "missing":
        assert not path.exists()
    if replacement == "new":
        assert path.read_bytes() == b"other data"


def test_append_after_a_torn_row_preserves_both_neighbouring_passes(tmp_path):
    path = tmp_path / "recording.jsonl"
    make_recording(path)
    with path.open("ab") as stream:
        stream.write(b'{"t":2')
    session = occ.load(path)
    session.add(3, None, b"b")
    recovered = occ.load(path)
    assert recovered.skipped_rows == 1
    assert [t for t, _, _ in recovered.rows] == [1, 3]
    assert os.stat(path).st_mode & 0o077 == 0


def test_changed_header_with_same_inode_is_not_extended(tmp_path):
    path = tmp_path / "session.jsonl"
    session = make_recording(path)
    path.write_bytes(b"unrelated\n")
    with pytest.raises(OSError, match="header"):
        session.add(2, None, b"b")
    assert path.read_bytes() == b"unrelated\n"


def test_exclusive_save_never_replaces_an_existing_recording(tmp_path):
    path = tmp_path / "session.jsonl"
    session = make_recording(path)
    prior = path.read_bytes()
    with pytest.raises(FileExistsError):
        session.save(path, exclusive=True)
    assert path.read_bytes() == prior
    assert list(tmp_path.iterdir()) == [path]


def test_no_hard_links_still_supports_exclusive_sessions(tmp_path, monkeypatch):
    import errno

    def no_links(*args):
        raise OSError(errno.EOPNOTSUPP, "no links")

    monkeypatch.setattr(os, "link", no_links)
    first = occ.new_session("2m", now=123, folder=tmp_path)
    second = occ.new_session("2m", now=123, folder=tmp_path)
    assert first.path != second.path
    first.add(123, None, bytes(first.cols))
    assert len(occ.load(first.path).rows) == 1
    assert not occ.load(second.path).rows


@pytest.mark.parametrize("replacement", [False, True])
def test_full_card_without_hard_links_does_not_publish_a_partial_copy(tmp_path, monkeypatch, replacement):
    import errno

    original = tmp_path / "original.jsonl"
    session = make_recording(original)
    before = original.read_bytes()
    destination = tmp_path / "copy.jsonl"

    def no_links(*args):
        raise OSError(errno.EOPNOTSUPP, "no links")

    def full(source, output):
        output.write(source.read(16))
        output.flush()
        if replacement:
            destination.unlink()
            destination.write_bytes(b"other recording")
        raise OSError(errno.ENOSPC, "no space left")

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(occ.shutil, "copyfileobj", full)
    with pytest.raises(OSError) as error:
        session.save(destination, exclusive=True)
    assert error.value.errno == errno.ENOSPC
    assert original.read_bytes() == before and session.path == original
    assert not list(tmp_path.glob(".occupancy-*"))
    if replacement:
        assert destination.read_bytes() == b"other recording"
    else:
        assert not destination.exists()
        assert occ.sessions(tmp_path) == [str(original)]


def test_replaced_destination_is_not_reported_as_a_successful_copy(tmp_path, monkeypatch):
    import errno

    original = tmp_path / "original.jsonl"
    session = make_recording(original)
    destination = tmp_path / "copy.jsonl"
    copy = occ.shutil.copyfileobj

    def no_links(*args):
        raise OSError(errno.EOPNOTSUPP, "no links")

    def replace(source, output):
        copy(source, output)
        destination.unlink()
        destination.write_bytes(b"another file")

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(occ.shutil, "copyfileobj", replace)
    with pytest.raises(OSError, match="destination changed"):
        session.save(destination, exclusive=True)
    assert destination.read_bytes() == b"another file"
    assert session.path == original
    assert not list(tmp_path.glob(".occupancy-*"))
