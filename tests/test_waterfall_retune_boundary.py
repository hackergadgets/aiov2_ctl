"""Paint two synthetic rows without activating a receiver."""
from types import SimpleNamespace

import pytest

from ops_gui import sdr_panel


@pytest.mark.parametrize("fixed", [False, True])
def test_marker_separates_new_row_from_previous_frequency(tmp_path, monkeypatch, fixed):
    from PyQt6.QtGui import QImage
    from PyQt6.QtWidgets import QApplication, QCheckBox

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    page.sched_timer.stop()
    try:
        page.resize(1280, 720)
        page.show()
        app.processEvents()
        v = page.view
        v.fixed_time = fixed
        frame = SimpleNamespace(sample_rate=2400000, freq_mhz=98.0, spectrum=[-60.0] * 512)
        v.push(frame)
        frame.freq_mhz = 101.0
        v.push(frame)
        assert v.seams[v._wf_head]
        _, top, width, height = sdr_panel.view_layout(
            v.width(), v.height(), max(10, len(v.freq_text)), len(v.status))["waterfall"]

        def snapshot():
            image = QImage(v.size(), QImage.Format.Format_RGB32)
            v.render(image)
            return image

        marked = snapshot()
        v.seams[v._wf_head] = False
        plain = snapshot()
        changed = [y for y in range(top, top + height)
                   if any(marked.pixel(x, y) != plain.pixel(x, y) for x in range(width // 4, width // 3))]
        assert changed == [top + (sdr_panel.WATERFALL_ROW_PX if fixed else height // 2)]
    finally:
        page.close()
        page.deleteLater()
