from ops_gui import fieldlog


def test_field_log_clears_vertical_readings_on_fix_loss():
    fix = dict(mode=3, lat=50, lon=1, altMSL=0, altHAE=50, climb=2, speed=4)
    fields = fieldlog.gps_fields(fix, None)
    assert (fields["alt_msl"], fields["alt_hae"], fields["climb"]) == (0, 50, 2)
    for mode in (2, 1, 0, None, "unknown"):
        fields = fieldlog.gps_fields(dict(fix, mode=mode), None)
        assert fields["alt_msl"] is fields["alt_hae"] is fields["climb"] is None
        if mode == 2:
            assert (fields["lat"], fields["lon"], fields["speed"]) == (50, 1, 4)
