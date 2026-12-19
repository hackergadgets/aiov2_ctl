"""Corrupt session lines must not hide other valid records."""
import json

from ops_gui import everything as session


def test_salvage_around_invalid_utf8_nesting_and_overflow(tmp_path):
    path = tmp_path / "walk.jsonl"
    first = '{"k":"event","ts":1,"text":"one\\u2028two"}'.replace("\\u2028", chr(0x2028)).encode()
    path.write_bytes(b"\n".join([first, b'{"k":"event","ts":2,"text":"\xff"}',
                                b"[" * 3000 + b"]" * 3000,
                                b'{"k":"sample","ts":' + b'9' * 400 + b'}',
                                b'{"k":"sample","ts":3}']))
    recovered, report = session.load_status(path)
    assert report == {"kept": 2, "skipped": 3, "truncated": False}
    assert recovered.events[0]["text"] == "one" + chr(0x2028) + "two"
    assert recovered.samples[0]["ts"] == 3


def test_byte_limit_keeps_complete_line_and_excludes_partial_record(tmp_path):
    path = tmp_path / "walk.jsonl"
    line = json.dumps({"k": "event", "ts": 1, "text": "café"}, ensure_ascii=False).encode() + b"\n"
    path.write_bytes(line * 3)
    for cap in (len(line), len(line) + 1, 2 * len(line) - 4):
        recovered, report = session.load_status(path, cap=cap)
        assert len(recovered.events) == 1
        assert report == {"kept": 1, "skipped": 0, "truncated": True}
    assert session.load_status(path, cap=0)[1]["kept"] == 0
    ascii_line = b'{"k":"sample","ts":1}\n'
    path.write_bytes(ascii_line * 2)
    assert session.load_status(path, cap=len(ascii_line))[1]["kept"] == 1


def test_read_error_is_distinct_from_an_empty_session(tmp_path):
    assert session.load_status(tmp_path)[1]["unreadable"]
    assert session.load_status(tmp_path / "gone")[1]["unreadable"]
