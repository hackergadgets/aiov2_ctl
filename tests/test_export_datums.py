from types import SimpleNamespace

import pytest

from ops_gui import mqtt_telemetry, walkmap


@pytest.mark.parametrize('mode,height,expected', [(3, 0, 0), (3, -5, -5), (2, 15, None), (3, None, None)])
def test_recovered_walk_and_telemetry_use_sea_level(monkeypatch, mode, height, expected):
    fix = dict(mode=mode, lat=51, lon=0, alt=45, altHAE=49, altMSL=height)
    point, = walkmap.track_of([dict(ts=1000, lat=51, lon=0, gps=fix)])
    assert point['alt'] == expected
    held = {'gps': {'state': 'active', 'data': {'fix': fix}}}
    monkeypatch.setattr(mqtt_telemetry.radio_snapshot, 'capture', lambda *a, **kw: held)
    opts = {'allow': {'gps': True}, 'position': True}
    values, = dict(mqtt_telemetry.readings(SimpleNamespace(snap={}), opts, now=1000))['gps']
    assert values['latitude'] == 51 and values.get('altitude') == expected
    if expected is None:
        assert 'altitude' not in values
