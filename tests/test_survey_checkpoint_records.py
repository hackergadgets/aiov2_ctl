"""Only disposable local files and synthetic records."""
import json

import pytest

from ops_gui.survey import WigleLog


def record(**fields):
    return {"first": 1000, "rssi": -50, "lat": 1, "lon": 2, "ssid": "example",
            "auth": "", "channel": "", **fields}


@pytest.mark.parametrize("bad", [record(first=10**500), record(best=1e100), record(lat=91),
                                  record(lon=-181), record(alt=float("nan"))])
def test_bad_record_cannot_replace_previous_checkpoint(tmp_path, bad):
    path = tmp_path / "checkpoint.json"
    log = WigleLog()
    log.nets["valid"] = record()
    assert log.checkpoint(path=path)
    previous = path.read_bytes()
    log.nets["bad"] = bad
    assert log.checkpoint(path=path) is None
    assert path.read_bytes() == previous


def test_damaged_records_do_not_hide_the_rest(tmp_path):
    path = tmp_path / "checkpoint.json"
    log = WigleLog()
    log.nets = {"early": record(), "bad": record(first=10**500),
                "late": record(first=1200, best=None), "impossible": record(best=1e100)}
    original = json.dumps(log.state())
    path.write_text(original)
    restored = WigleLog.recover(path=path)
    assert list(restored.nets) == ["early", "late"]
    assert restored.recovery_skipped == 2
    assert restored.nets["early"]["best"] == 1000
    assert restored.nets["late"]["best"] == 1200
    assert path.read_text() == original
