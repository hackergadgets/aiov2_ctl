"""The dedicated key file uses durable private replacement and deletion. All values are dummy text."""
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from ops_agent import persistence
from ops_gui import data


class ClaudeKeyDurabilityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "private" / "dummy-key")

    def test_new_key_is_private_and_does_not_create_settings_or_recovery_copies(self):
        self.assertTrue(data.save_claude_key("  dummy-one  ", self.path))
        self.assertEqual(data.load_claude_key(self.path), "dummy-one")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(Path(self.path).parent).st_mode), 0o700)
        self.assertEqual([entry.name for entry in Path(self.path).parent.iterdir()], ["dummy-key"])

    def test_replacement_has_private_permissions_before_it_becomes_visible(self):
        self.assertTrue(data.save_claude_key("dummy-one", self.path))
        os.chmod(self.path, 0o644)
        replace = os.replace
        def publish(source, destination):
            self.assertEqual(stat.S_IMODE(os.stat(source).st_mode), 0o600)
            self.assertEqual(Path(source).read_text(), "dummy-two")
            return replace(source, destination)
        with mock.patch.object(persistence.os, "replace", side_effect=publish):
            self.assertTrue(data.save_claude_key("dummy-two", self.path))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_file_sync_and_rename_failures_preserve_the_old_key_and_remove_temp(self):
        for operation in ("fsync", "replace"):
            with self.subTest(operation=operation):
                self.assertTrue(data.save_claude_key("dummy-one", self.path))
                with mock.patch.object(persistence.os, operation, side_effect=OSError("write failed")):
                    self.assertFalse(data.save_claude_key("dummy-two", self.path))
                self.assertEqual(data.load_claude_key(self.path), "dummy-one")
                self.assertEqual(list(Path(self.path).parent.glob("*.tmp")), [])

    def test_post_replace_directory_sync_failure_is_false_without_rollback(self):
        self.assertTrue(data.save_claude_key("dummy-one", self.path))
        fsync = os.fsync
        def sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("directory sync failed")
            return fsync(fd)
        with mock.patch.object(persistence.os, "fsync", side_effect=sync):
            self.assertFalse(data.save_claude_key("dummy-two", self.path))
        self.assertEqual(data.load_claude_key(self.path), "dummy-two")
        self.assertEqual(list(Path(self.path).parent.glob("*.tmp")), [])

    def test_deletion_syncs_the_directory_and_is_idempotent(self):
        self.assertTrue(data.save_claude_key("dummy-one", self.path))
        with mock.patch.object(data, "sync_directory", wraps=persistence.sync_directory) as sync:
            self.assertTrue(data.save_claude_key("", self.path))
            sync.assert_called_once_with(str(Path(self.path).parent))
            self.assertTrue(data.save_claude_key(None, self.path))
            sync.assert_called_once()
        self.assertFalse(Path(self.path).exists())

    def test_deleting_an_already_missing_key_does_not_create_its_directory(self):
        with mock.patch.object(data, "sync_directory") as sync:
            self.assertTrue(data.save_claude_key("", self.path))
            sync.assert_not_called()
        self.assertFalse(Path(self.path).parent.exists())

    def test_permission_failure_during_deletion_returns_false_and_preserves_key(self):
        self.assertTrue(data.save_claude_key("dummy-one", self.path))
        with mock.patch.object(data.os, "unlink", side_effect=PermissionError("cannot delete")):
            self.assertFalse(data.save_claude_key("", self.path))
        self.assertEqual(data.load_claude_key(self.path), "dummy-one")

    def test_post_delete_directory_sync_failure_returns_false_without_recreating_key(self):
        self.assertTrue(data.save_claude_key("dummy-one", self.path))
        with mock.patch.object(data, "sync_directory", side_effect=OSError("directory sync failed")):
            self.assertFalse(data.save_claude_key("", self.path))
        self.assertFalse(Path(self.path).exists())


if __name__ == "__main__":
    unittest.main()
