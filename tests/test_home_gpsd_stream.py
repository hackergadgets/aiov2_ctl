"""Offline byte-stream fixtures for the shared gpsd reader."""
from unittest.mock import MagicMock

from ops_gui import home_panel as home

TPV = b'{"class":"TPV","mode":3}'
SKY = b'{"class":"SKY","satellites":[]}'


def stream(monkeypatch, *chunks):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    sock.recv.side_effect = chunks
    monkeypatch.setattr(home.socket, "create_connection", lambda *a, **kw: sock)
    return sock


def test_split_character_and_incomplete_class_do_not_end_read(monkeypatch):
    prefix = b'{"class":"DEVICE","name":"TPV","path":"'
    sock = stream(monkeypatch, prefix + b'\xc3', b'\xa9"}\r\n' + SKY + b'\n{"class":"TPV"',
                  TimeoutError(), b',"mode":3}\n')
    assert home.query_gpsd() == [(prefix + b'\xc3\xa9"}').decode(), SKY.decode(), TPV.decode()]
    assert sock.recv.call_count == 4


def test_bad_reports_cannot_complete_pair(monkeypatch):
    bad = [b'{"class":"T\xffPV"}', b'{"class":"SKY","class":"TPV"}',
           b'{"class":"TPV","data":{"a":1,"a":2}}', b'{"class":"TPV","lat":NaN}',
           b'{"class":"TPV","lat":1e400}', b'{"class":[]}', b'[]', b'{']
    for depth in (50, 1500):
        bad.append(b'{"class":"TPV","data":' + b'[' * depth + b']' * depth + b'}')
    stream(monkeypatch, SKY + b'\n', *(item + b'\n' for item in bad), TPV + b'\n')
    assert home.query_gpsd() == [SKY.decode(), TPV.decode()]


def test_unterminated_report_is_not_returned_at_eof(monkeypatch):
    stream(monkeypatch, TPV + b'\n' + SKY, b'')
    assert home.query_gpsd() == [TPV.decode()]


def test_oversized_line_cannot_supply_valid_tail_and_limit_is_inclusive(monkeypatch):
    exact = SKY.ljust(16384)
    stream(monkeypatch, *([b' ' * 4096] * 5), TPV + b'\n',
           *(exact[i:i + 4096] for i in range(0, len(exact), 4096)), b'\n', TPV + b'\n')
    assert home.query_gpsd() == [exact.decode(), TPV.decode()]


def test_deadline_bounds_each_read(monkeypatch):
    sock = stream(monkeypatch, TimeoutError())
    clock = MagicMock()
    clock.monotonic.side_effect = [10, 10.25, 10.5]
    monkeypatch.setattr(home, "time", clock)
    assert home.query_gpsd(0.5) == []
    sock.settimeout.assert_called_once_with(0.25)


def test_continuous_unterminated_input_has_a_byte_budget(monkeypatch):
    sock = stream(monkeypatch)
    sock.recv.side_effect = lambda n: b'x' * n
    assert home.query_gpsd() == []
    assert sum(call.args[0] for call in sock.recv.call_args_list) == 256 * 1024
