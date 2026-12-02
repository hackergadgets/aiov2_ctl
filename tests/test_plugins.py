import unittest

from ops_gui import pixel, plugins


class PluginTests(unittest.TestCase):
    def test_manifest_requires_caption_and_only_known_read_only_sources(self):
        for changes in ({"really": " "}, {"really": "two\nlines"}, {"reads": ["tune"]},
                        {"reads": "gps_satellites"}, {"api": 2}, {"id": "../external"}):
            fields = dict(id="satellites", name="Satellites", really="Shows the existing GPS satellite count.")
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                plugins.Manifest(**(fields | changes))

    def test_registration_receives_only_declared_frozen_scalars_and_pixel_helpers(self):
        registry = plugins.Registry()
        manifest = plugins.Manifest("sample", "Sample", "Counts satellites.", ["gps_satellites", "mesh_nodes"])

        def draw(readings, drawing):
            self.assertEqual(dict(readings), {"gps_satellites": 12, "mesh_nodes": None})
            with self.assertRaises(TypeError):
                readings["gps_satellites"] = 0
            with self.assertRaises(TypeError):
                drawing.palette["bg"] = "red"
            self.assertEqual(drawing.nearest_size(17), pixel.nearest_size(17))
            self.assertEqual(drawing.spark_columns([0, 1], 0, 1, 10, 10),
                             pixel.spark_columns([0, 1], 0, 1, 10, 10))
            return plugins.Panel(f"{readings['gps_satellites']} satellites",
                                 drawing.spark_columns([0, 1], 0, 1, 10, 10))

        registry.register(manifest, draw=draw)
        self.assertEqual(registry.manifests(), (manifest,))
        with self.assertRaises(ValueError):
            registry.register(manifest, draw=draw)
        with registry.open("sample") as session:
            frame = session.render({"gps_satellites": 12, "mesh_nodes": object(), "wifi_networks": 3}, "light")
        self.assertEqual(frame.name, "Sample")
        self.assertEqual(frame.really, "Really: Counts satellites.")
        self.assertEqual(frame.panel.readout, "12 satellites")
        self.assertEqual(frame.panel.columns, tuple(pixel.spark_columns([0, 1], 0, 1, 10, 10)))

    def test_start_and_stop_are_scoped_to_a_session(self):
        events = []
        registry = plugins.Registry()
        registry.register(plugins.Manifest("sample", "Sample", "Reports status."),
                          start=lambda: events.append("start"), stop=lambda: events.append("stop"),
                          draw=lambda readings, drawing: plugins.Panel("Ready"))
        self.assertEqual(events, [])
        with registry.open("sample") as session:
            self.assertEqual(events, ["start"])
            self.assertEqual(session.render({}, "dark").panel.readout, "Ready")
        session.close()
        self.assertEqual(events, ["start", "stop"])
        with self.assertRaisesRegex(plugins.PluginError, "closed"):
            session.render({}, "dark")

    def test_draw_errors_report_the_registered_tool(self):
        def failing(_readings, _drawing):
            raise RuntimeError("tool failed")

        registry = plugins.Registry()
        for name, handler in (("exception", failing), ("empty", lambda _r, _d: "")):
            registry.register(plugins.Manifest(name, name, "Reports status."), draw=handler)
            with self.subTest(name=name), registry.open(name) as session:
                with self.assertRaisesRegex(plugins.PluginError, rf"^{name}: draw"):
                    session.render({}, "dark")


if __name__ == "__main__":
    unittest.main()

class PluginPreferencesTests(unittest.TestCase):
    def test_restores_order_and_drops_invalid_or_unavailable_entries(self):
        from ops_gui.plugin_panel import preferences

        order, enabled = preferences(
            {"order": ["third", "missing", "third", {}], "enabled": [None, "first", "missing", "first"]},
            ("first", "second", "third"),
        )
        self.assertEqual(order, ["third", "first", "second"])
        self.assertEqual(enabled, {"first"})

    def test_tools_start_disabled_with_no_or_malformed_preferences(self):
        from ops_gui.plugin_panel import preferences

        self.assertEqual(preferences(None, ("one",)), (["one"], set()))
        self.assertEqual(preferences({"order": "one", "enabled": True}, ("one",)), (["one"], set()))
