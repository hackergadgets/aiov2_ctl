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


def test_partial_positions_keep_other_measurements_and_report_loss(tmp_path):
    path = tmp_path / "session.jsonl"
    raw = (b'{"k":"sample","ts":1,"lat":null,"lon":null,"sys":{"temp":23}}\n'
           b'{"k":"sample","ts":2,"lat":null}\n'
           b'{"k":"sample","ts":3,"lat":0,"lon":0}\n')
    path.write_bytes(raw)
    recovered, report = session.load_status(path)
    assert "23.0" in session.readout(recovered.samples[0])
    assert session.summarise(recovered)["fix_samples"] == 1
    assert report == {"skipped": 0, "kept": 3, "truncated": False, "positions_dropped": 2}
    assert path.read_bytes() == raw


def test_invalid_event_fields_do_not_break_review_or_csv(tmp_path):
    path = tmp_path / "session.jsonl"
    raw = (b'{"k":"event","ts":1,"text":"first"}\n'
           b'{"k":"event","ts":2,"text":null}\n'
           b'{"k":"event","ts":3,"what":[],"text":"invalid"}\n'
           b'{"k":"sample","ts":4}\n'
           b'{"k":"event","ts":5,"text":"last"}\n')
    path.write_bytes(raw)
    recovered, report = session.load_status(path)
    assert "first; last" in session.csv_text(recovered)
    assert report == {"skipped": 2, "kept": 3, "truncated": False}
    assert path.read_bytes() == raw
