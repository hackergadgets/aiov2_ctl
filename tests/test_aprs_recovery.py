import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ops_agent import aprs


HEADER = 'utime,source,latitude,longitude,speed,course,comment'
ROW = '1,N0CALL,49.058333,-72.029167,NaN,inf,"Test, offline"'


def test_bad_rows_do_not_hide_the_next_station(tmp_path):
    store = aprs.new_store(clock=lambda: 1)
    log = aprs.AprsLog(store, str(tmp_path))
    rows = [HEADER, '2,X,1,2,3,4,' + 'x' * 200000, '2,Y,1,2,3,4,"broken', ROW]
    assert log.add_rows(rows, now=1) == 1
    record, = store.records()
    assert record['label'] == 'N0CALL' and record['comment'] == 'Test, offline'
    assert record['speed_kn'] is None and record['course'] is None
    json.dumps(record, allow_nan=False)


def test_link_and_fifo_do_not_take_over_daily_log(tmp_path):
    daily = tmp_path / '2026-12-20.log'
    daily.write_text(HEADER + '\n' + ROW + '\n')
    (tmp_path / 'y.log').symlink_to(daily)
    os.mkfifo(tmp_path / 'z.log')
    code = """import sys
from ops_agent import aprs
log = aprs.AprsLog(aprs.new_store(), sys.argv[1])
assert log.poll(now=1) == 1
assert log.follow.path.endswith("2026-12-20.log")
assert log.poll(now=1) == 0
"""
    subprocess.run([sys.executable, '-c', code, str(tmp_path)], check=True,
                   cwd=Path(__file__).resolve().parents[1], timeout=5)


def test_config_replacement_preserves_other_files(tmp_path):
    original = tmp_path / 'saved'
    original.write_text('original')
    conf = tmp_path / 'receiver.conf'
    conf.symlink_to(original)
    with pytest.raises(OSError):
        aprs.write_config(conf)
    assert original.read_text() == 'original'
    assert conf.is_symlink()


def test_long_partial_packet_and_bad_timestamp_do_not_create_fresh_tracks(tmp_path):
    daily = tmp_path / 'today.log'
    daily.write_text(HEADER + '\n' + 'X' * 70000)
    store = aprs.new_store(clock=lambda: 1)
    log = aprs.AprsLog(store, str(tmp_path))
    assert log.poll(now=1) == 0 and log.follow.rest is None
    with daily.open('a') as f:
        f.write(ROW + '\n' + 'NaN,BAD,1,2,3,4,old\n' + ROW + '\n')
    assert log.poll(now=1) == 1
    assert [r['label'] for r in store.records()] == ['N0CALL']
