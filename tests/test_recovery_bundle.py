import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ops_gui import everything, recovery_bundle as bundle

NOW = 1750000000
RECORDS = [
    {**everything.start_record(NOW, []), "bookmark": {"note": "Bridge"}},
    {"k": "sample", "t": everything.stamp(NOW + 1), "ts": NOW + 1, "lat": 52, "lon": -1},
    everything.event(NOW + 2, "source", "GPS available"),
    everything.stop_record(NOW + 3, {}),
]
OBSERVATION = {"kind": "wifi", "addr": "b0:00:00:00:00:01", "name": "Test",
               "ts": NOW + 1, "rssi": -62, "lat": 52, "lon": -1}


class RecoveryBundleTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.directory / ("test" + bundle.EXTENSION)
        self.local = self.directory / "local"

    def test_round_trip_keeps_original_data_and_publishes_new_private_sessions(self):
        bundle.write(self.archive, RECORDS, [OBSERVATION])
        self.assertEqual(os.stat(self.archive).st_mode & 0o777, 0o600)
        preview = bundle.inspect(self.archive)
        self.assertIn("Bookmark note: Bridge", preview.describe())
        self.assertFalse(self.local.exists())
        first = bundle.install(preview, self.local, NOW)
        second = bundle.install(preview, self.local, NOW)
        self.assertNotEqual(first, second)
        session, report = everything.load_status(first)
        self.assertEqual(everything.session_records(session), RECORDS)
        self.assertEqual(session.bundle_map[0], [OBSERVATION])
        self.assertEqual(report["skipped"], 0)
        self.assertEqual(os.stat(first).st_mode & 0o777, 0o600)
        self.assertEqual(set(everything.files(self.local)), {first, second})

    def test_preview_counts_invalid_records_and_out_of_range_observations(self):
        invalid = [{"k": "event", "ts": NOW}, {"k": "sample", "ts": NOW, "t": "x", "gps": 1}]
        bundle.write(self.archive, RECORDS + invalid + [RECORDS[0]],
                     [OBSERVATION, {**OBSERVATION, "lat": 999}, {**OBSERVATION, "ts": NOW + 100}])
        preview = bundle.inspect(self.archive)
        self.assertEqual(preview.records, RECORDS)
        self.assertEqual((preview.skipped_records, preview.skipped_observations), (3, 2))
        self.assertEqual(preview.observations, [OBSERVATION])
        self.assertIn("Skipped during validation: 3 session records and 2 map observations", preview.describe())

    def test_rejects_checksum_mismatch_unknown_version_and_unexpected_paths(self):
        bundle.write(self.archive, RECORDS, [OBSERVATION])
        with zipfile.ZipFile(self.archive) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(parts[bundle.MANIFEST])
        for replacements, error in (
            ({bundle.SESSION: b"{}\n"}, "Checksum mismatch"),
            ({bundle.MANIFEST: json.dumps({**manifest, "version": 2})}, "Unsupported"),
            ({"../escape": b"outside"}, "Unexpected"),
        ):
            with self.subTest(error=error), zipfile.ZipFile(self.archive, "w") as archive:
                for name, payload in {**parts, **replacements}.items():
                    archive.writestr(name, payload)
            with self.assertRaisesRegex(ValueError, error):
                bundle.inspect(self.archive)
        self.assertFalse(self.local.exists())
        self.assertFalse((self.directory.parent / "escape").exists())

    def test_budget_refusal_leaves_no_new_session(self):
        bundle.write(self.archive, RECORDS, [])
        with patch.object(everything, "within_budget", return_value=False):
            with self.assertRaisesRegex(OSError, "storage budget"):
                bundle.install(bundle.inspect(self.archive), self.local)
        self.assertEqual(everything.files(self.local), [])
