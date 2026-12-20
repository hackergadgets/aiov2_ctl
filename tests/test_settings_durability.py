"""GUI and console settings survive interrupted writes and keep a valid atomic recovery copy."""
from functools import partial
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from ops_agent import persistence, preferences
from ops_gui import data


class SettingsDurabilityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        gui = str(self.folder / "gui" / "settings.json")
        console = str(self.folder / "console" / "preferences.json")
        for name, value in (("PREFERENCES_PATH", console), ("PREFERENCES_DIR", str(Path(console).parent))):
            patcher = mock.patch.object(preferences, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.stores = [("gui", gui, partial(data.save_settings, path=gui), partial(data.load_settings, path=gui)),
                       ("console", console, preferences.save_preferences, preferences.load_preferences)]
        self.old = {"theme": "dark", "marker": "old"}
        self.new = {"theme": "light", "marker": "new"}

    def assert_no_temps(self, path):
        self.assertEqual(list(Path(path).parent.glob("*.tmp")), [])

    def test_new_nested_directories_are_private_and_synced_in_parent_order(self):
        path = self.folder / "nested" / "child"
        with mock.patch.object(persistence, "sync_directory", wraps=persistence.sync_directory) as sync:
            persistence.ensure_directory(path)
        self.assertEqual(sync.call_args_list, [mock.call(str(self.folder)), mock.call(str(path.parent))])
        for directory in (path.parent, path):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)

    def test_new_files_are_private_and_existing_settings_permissions_survive(self):
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(path + ".last-good").st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(Path(path).parent).st_mode), 0o700)
                os.chmod(path, 0o640)
                self.assertTrue(save(self.new))
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
                self.assertEqual(load(), self.new)

    def test_file_fsync_and_replace_failures_preserve_primary_backup_and_remove_temp(self):
        for name, path, save, load in self.stores:
            for operation in ("fsync", "replace"):
                with self.subTest(store=name, operation=operation):
                    self.assertTrue(save(self.old))
                    primary = Path(path).read_bytes()
                    backup = Path(path + ".last-good").read_bytes()
                    with mock.patch.object(persistence.os, operation, side_effect=OSError("full disk")):
                        self.assertFalse(save(self.new))
                    self.assertEqual(Path(path).read_bytes(), primary)
                    self.assertEqual(Path(path + ".last-good").read_bytes(), backup)
                    self.assert_no_temps(path)
                    self.assertEqual(load(), self.old)

    def test_partial_write_is_not_published_or_left_behind(self):
        fdopen = os.fdopen
        class PartialWriter:
            def __init__(self, stream):
                self.stream = stream
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def fileno(self):
                return self.stream.fileno()
            def write(self, text):
                self.stream.write(text[:max(1, len(text) // 2)])
                raise OSError("short write")
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                with mock.patch.object(persistence.os, "fdopen", side_effect=lambda *a, **k: PartialWriter(fdopen(*a, **k))):
                    self.assertFalse(save(self.new))
                self.assertEqual(load(), self.old)
                self.assert_no_temps(path)

    def test_directory_fsync_failure_reports_uncertain_durability_without_rolling_back(self):
        real_fsync = os.fsync
        def sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("directory sync failed")
            return real_fsync(fd)
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                old_backup = Path(path + ".last-good").read_bytes()
                with mock.patch.object(persistence.os, "fsync", side_effect=sync):
                    self.assertFalse(save(self.new))
                self.assertEqual(json.loads(Path(path).read_text()), self.new)
                self.assertEqual(Path(path + ".last-good").read_bytes(), old_backup)
                self.assert_no_temps(path)
                Path(path).write_text("{damaged after unconfirmed save")
                self.assertEqual(load(), self.old)

    def test_short_write_return_without_exception_is_not_published(self):
        real_fdopen = os.fdopen
        class ShortWriter:
            def __init__(self, stream):
                self.stream = stream
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def fileno(self):
                return self.stream.fileno()
            def write(self, contents):
                return self.stream.write(contents[:len(contents) // 2])
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                with mock.patch.object(persistence.os, "fdopen", side_effect=lambda *a, **k: ShortWriter(real_fdopen(*a, **k))):
                    self.assertFalse(save(self.new))
                self.assertEqual(load(), self.old)
                self.assert_no_temps(path)

    def test_failed_backup_replacement_keeps_previous_good_copy_and_primary_success(self):
        replace = os.replace
        def replace_unless_backup(source, destination):
            if str(destination).endswith(".last-good"):
                raise OSError("backup write failed")
            return replace(source, destination)
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                with mock.patch.object(persistence.os, "replace", side_effect=replace_unless_backup):
                    self.assertTrue(save(self.new), "primary saved durably; backup is best effort")
                self.assertEqual(json.loads(Path(path).read_text()), self.new)
                self.assertEqual(json.loads(Path(path + ".last-good").read_text()), self.old)
                self.assert_no_temps(path)
                Path(path).write_text("{damaged")
                self.assertEqual(load(), self.old)
                self.assertEqual(Path(path + ".corrupt").read_text(), "{damaged")

    def test_missing_primary_recovers_last_good_without_overwriting_it(self):
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                Path(path).unlink()
                self.assertEqual(load(), self.old)
                self.assertEqual(json.loads(Path(path + ".last-good").read_text()), self.old)

    def test_unchanged_loads_do_not_rewrite_or_resync_the_valid_backup(self):
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                backup_stat = os.stat(path + ".last-good")
                with mock.patch.object(persistence.os, "fsync", side_effect=AssertionError("no rewrite needed")):
                    for _ in range(5):
                        self.assertEqual(load(), self.old)
                after = os.stat(path + ".last-good")
                self.assertEqual((after.st_ino, after.st_mtime_ns), (backup_stat.st_ino, backup_stat.st_mtime_ns))

    def test_deep_nesting_recovers_and_preserves_bad_bytes(self):
        damaged = b"[" * 5000 + b"]" * 5000
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                Path(path).write_bytes(damaged)
                self.assertEqual(load(), self.old)
                self.assertEqual(Path(path + ".corrupt").read_bytes(), damaged)
                Path(path + ".last-good").write_bytes(damaged)
                self.assertEqual(load(), {})

    def test_non_object_json_recovers_last_good(self):
        for name, path, save, load in self.stores:
            for invalid in ("null", "[]", "42"):
                with self.subTest(store=name, invalid=invalid):
                    self.assertTrue(save(self.old))
                    Path(path).write_text(invalid)
                    self.assertEqual(load(), self.old)
                    self.assertEqual(Path(path + ".corrupt").read_text(), invalid)

    def test_invalid_utf8_recovers_last_good_and_preserves_the_exact_bad_bytes(self):
        bad = b'{"theme":"dark", "damaged":"\xff\xfe"}'
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                Path(path).write_bytes(bad)
                self.assertEqual(load(), self.old)
                self.assertEqual(Path(path + ".corrupt").read_bytes(), bad)
                self.assertEqual(json.loads(Path(path + ".last-good").read_text()), self.old)

    def test_serialisation_failure_does_not_touch_settings_or_leave_a_temp(self):
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                self.assertTrue(save(self.old))
                self.assertFalse(save({"bad": object()}))
                self.assertFalse(save(["not", "settings"]))
                self.assertEqual(load(), self.old)
                self.assert_no_temps(path)

    def test_delayed_gui_snapshot_cannot_replace_newer_process_backup(self):
        _, path, save, load = self.stores[0]
        keep = data._keep_last_good
        for action in ("load", "save"):
            with self.subTest(action=action):
                self.assertTrue(save(self.old))

                def delayed(*args, **kwargs):
                    subprocess.run([sys.executable, "-B", "-c",
                                    "from ops_gui import data; import sys, json; "
                                    "sys.exit(not data.save_settings(json.loads(sys.argv[2]), sys.argv[1]))",
                                    path, json.dumps(self.new)], check=True, timeout=5)
                    return keep(*args, **kwargs)

                with mock.patch.object(data, "_keep_last_good", delayed):
                    if action == "load":
                        self.assertEqual(load(), self.old)
                    else:
                        self.assertTrue(save(self.old))
                self.assertEqual(json.loads(Path(path).read_text()), self.new)
                Path(path).write_bytes(b"{")
                self.assertEqual(load(), self.new)

    def test_gui_busy_backup_lock_allows_reads_without_reentrant_deadlock(self):
        _, path, save, load = self.stores[0]
        self.assertTrue(save(self.old))
        fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse(save(self.new))
            self.assertEqual(load(), self.old)
            Path(path).write_text(json.dumps(self.new))
            self.assertEqual(load(), self.new)
            self.assertEqual(json.loads(Path(path + ".last-good").read_text()), self.old)
        finally:
            os.close(fd)
        self.assertEqual(load(), self.new)
        self.assertEqual(json.loads(Path(path + ".last-good").read_text()), self.new)

        self.assertTrue(save(self.old))

    def test_concurrent_saves_use_distinct_siblings_and_publish_only_complete_documents(self):
        replace = os.replace
        values = [{"marker": "A", "padding": "a" * 10000}, {"marker": "B", "padding": "b" * 10000}]
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                barrier = threading.Barrier(2)
                staged, results, errors = [], [], []
                def publish(source, destination):
                    if destination == path:
                        staged.append((source, json.loads(Path(source).read_text())))
                        barrier.wait(2)
                    return replace(source, destination)
                def writer(value):
                    try:
                        results.append(save(value))
                    except Exception as exc:
                        errors.append(exc)
                with mock.patch.object(persistence.os, "replace", side_effect=publish):
                    threads = [threading.Thread(target=writer, args=(value,), daemon=True) for value in values]
                    for worker in threads:
                        worker.start()
                    for worker in threads:
                        worker.join(3)
                        self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(results, [True, True])
                self.assertEqual(len({source for source, _ in staged}), 2)
                self.assertCountEqual([value for _, value in staged], values)
                self.assertIn(json.loads(Path(path).read_text()), values)
                self.assertIn(json.loads(Path(path + ".last-good").read_text()), values)
                self.assert_no_temps(path)

    def test_file_is_synced_before_publish_and_directory_afterwards(self):
        real_fsync, replace = os.fsync, os.replace
        for name, path, save, load in self.stores:
            with self.subTest(store=name):
                events = []
                def sync(fd):
                    events.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
                    return real_fsync(fd)
                def publish(source, destination):
                    events.append("publish")
                    self.assertIsInstance(json.loads(Path(source).read_text()), dict)
                    return replace(source, destination)
                with mock.patch.object(persistence.os, "fsync", side_effect=sync), \
                     mock.patch.object(persistence.os, "replace", side_effect=publish):
                    self.assertTrue(save(self.new))
                # First creation also persists the new settings directory in its parent.
                self.assertEqual(events, ["directory", "file", "publish", "directory", "file", "publish", "directory"])


if __name__ == "__main__":
    unittest.main()
