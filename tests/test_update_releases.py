"""Release selection uses fetched channel tags and ignores local or unrelated tags."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aiov2_ctl as controller


class UpdateReleaseTests(unittest.TestCase):
    def git(self, repo, *args):
        return subprocess.run(["git", *args], cwd=repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.origin = folder / "origin"
        self.checkout = folder / "checkout"
        self.origin.mkdir()
        self.git(self.origin, "init", "-b", "main")
        self.git(self.origin, "config", "user.name", "Test")
        self.git(self.origin, "config", "user.email", "test@example.invalid")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Initial")
        self.git(folder, "clone", str(self.origin), str(self.checkout))

    def test_stable_uses_the_reachable_release_and_ignores_local_tags(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Stable")
        stable = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "-am", "Stable", "v1.0.0")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        self.git(self.origin, "tag", "v2.0.0-beta.1")
        self.git(self.origin, "switch", "-c", "unrelated")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unrelated")
        self.git(self.origin, "tag", "v3.0.0")
        self.git(self.checkout, "tag", "v9.0.0")

        controller.fetch_update_refs(self.checkout, "main")
        self.assertEqual(controller.update_target(self.checkout, "main"), stable)
        self.git(self.checkout, "merge", "--ff-only", stable)
        with patch.object(controller, "load_install_meta", return_value={}):
            self.assertFalse(controller.check_update_available(self.checkout))

    def test_beta_uses_numeric_release_order_and_removes_deleted_tags(self):
        self.git(self.origin, "switch", "-c", "beta")
        self.git(self.origin, "tag", "v1.0.0-beta.2")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Beta 10")
        latest = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0-beta.10")
        controller.fetch_update_refs(self.checkout, "beta")
        self.assertEqual(controller.update_target(self.checkout, "beta"), latest)
        self.git(self.origin, "tag", "-d", "v1.0.0-beta.2", "v1.0.0-beta.10")
        controller.fetch_update_refs(self.checkout, "beta")
        self.assertEqual(controller.update_target(self.checkout, "beta"), "refs/remotes/origin/beta")
