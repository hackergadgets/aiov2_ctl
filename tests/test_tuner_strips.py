from ops_gui import ace_controls, sdr_panel


def test_tuner_strips_preserve_boundaries_and_flat_spacing():
    for width in (800, 1263, 1280):
        flat = sdr_panel.layout(width, 480)
        depth = sdr_panel.layout(width, 480, depth=True)
        for name in ("modes", "steps"):
            row = depth[name]
            assert all(a[0] + a[2] == b[0] for a, b in zip(row, row[1:]))
            assert row[0][0] == flat[name][0][0]
            assert row[-1][0] + row[-1][2] == flat[name][-1][0] + flat[name][-1][2]
            assert flat[name][0][0] + flat[name][0][2] < flat[name][1][0]
        x, y, w, h = depth["listen"]["switch"]
        for name in ("vol_down", "vol_up", "sq_down", "sq_up", "gain"):
            _, top, _, height = depth[name]
            assert height == ace_controls.COMPACT_HEIGHT
            assert abs((2 * top + height) - (2 * y + h)) <= 1
