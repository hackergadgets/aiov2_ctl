"""The Wi-Fi Networks page: the radio and band drop-downs and the filter box are reached by the arrow keys (the
app's own model, focusnav over win.nav_widgets), and the status line wraps instead of running past its space,
with the depth controls off and on."""
import pytest

from tests.test_net_layout import reachable, show, win  # noqa: F401  (win is the shared window fixture)


@pytest.mark.parametrize("depth", [False, True])
def test_filters_are_reachable_by_arrows(win, depth):  # noqa: F811
    page = show(win, "Wi-Fi", depth)
    page.setCurrentIndex(0)
    mine, missed = reachable(win, page)
    for w in (page.radio, page.band, page.find):
        assert w in mine
    assert not missed, missed


@pytest.mark.parametrize("depth", [False, True])
def test_right_from_scan_walks_the_filter_row(win, depth):  # noqa: F811
    from ops_gui import focusnav
    page = show(win, "Wi-Fi", depth)
    _, widgets = win.nav_focus()
    rects = {id(w): win.nav_rect(w) for w in widgets}
    at, walked = page.scan_b, []
    for _ in range(4):
        at = focusnav.next_in_direction(rects[id(at)], [(o, rects[id(o)]) for o in widgets if o is not at], "right")
        walked.append(at)
    assert walked == [page.radio, page.band, page.find, page.save]
    walked = []
    for _ in range(4):
        at = focusnav.next_in_direction(rects[id(at)], [(o, rects[id(o)]) for o in widgets if o is not at], "left")
        walked.append(at)
    assert walked == [page.find, page.band, page.radio, page.scan_b]


@pytest.mark.parametrize("depth", [False, True])
def test_status_line_wraps_within_its_space(win, depth):  # noqa: F811
    page = show(win, "Wi-Fi", depth)
    lab = page.status
    assert lab.wordWrap()
    assert lab.height() >= lab.heightForWidth(lab.width())
    assert lab.parentWidget().rect().contains(lab.geometry())
