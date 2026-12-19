from ops_gui import sdr_panel, style


def test_plot_ink_stays_visible_with_custom_accent(monkeypatch):
    for mode in ("dark", "light"):
        tokens = style.TOKENS[mode]
        base = sdr_panel.colours(mode)["base"]
        monkeypatch.setitem(tokens, "accent", base)
        monkeypatch.setitem(tokens, "accent2", base)
        colours = sdr_panel.colours(mode)
        for key in ("trace", "peak", "warn", "accent"):
            assert sdr_panel.contrast(colours[key], base) >= 3
        assert tokens["accent"] == tokens["accent2"] == base
        assert sdr_panel._plot_ink(tokens["text"], base, tokens["text"]) == tokens["text"]
