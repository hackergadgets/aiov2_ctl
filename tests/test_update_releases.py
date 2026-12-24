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
        # These releases are empty commits. test_release_check.py covers the checks made on a release.
        for name in ("release_matches", "release_starts"):
            patcher = patch.object(controller, name, return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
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

        self.assertEqual(controller.fetch_update_target(self.checkout, "main"), stable)
        with patch.object(controller, "load_install_meta", return_value={}):
            self.assertTrue(controller.check_update_available(self.checkout))
        self.assertEqual([line.split(" ", 1)[1] for line in controller.channel_look(self.checkout, "main")[1]], ["Stable"])
        self.git(self.checkout, "merge", "--ff-only", stable)
        with patch.object(controller, "load_install_meta", return_value={}):
            self.assertFalse(controller.check_update_available(self.checkout))

    def test_beta_uses_numeric_release_order_and_removes_deleted_tags(self):
        self.git(self.origin, "switch", "-c", "beta")
        self.git(self.origin, "tag", "v1.0.0-beta.2")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Beta 10")
        latest = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0-beta.10")
        self.assertEqual(controller.fetch_update_target(self.checkout, "beta"), latest)
        self.git(self.origin, "commit", "--allow-empty", "-m", "Development")
        tip = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "-d", "v1.0.0-beta.2", "v1.0.0-beta.10")
        self.assertEqual(controller.fetch_update_target(self.checkout, "beta"), tip)

    def test_switch_creates_a_branch_at_the_reviewed_release(self):
        self.git(self.origin, "switch", "-c", "beta")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        release = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0-beta.1")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "report_and_disable_mesh_autostart_if_default"),
              patch.object(controller, "file_stamp", return_value=None),
              patch.object(controller, "finish_update", return_value=0) as finish):
            self.assertEqual(controller._switch_channel_locked(self.checkout, "main", "beta", True), 0)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), release)
        self.assertEqual(self.git(self.checkout, "rev-parse", "--abbrev-ref", "@{upstream}"), "origin/beta")
        self.assertEqual(finish.call_args.kwargs["commit"], release)

    def test_update_installs_the_reviewed_release(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        release = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "report_and_disable_mesh_autostart_if_default"),
              patch.object(controller, "finish_update", return_value=0) as finish):
            self.assertEqual(controller._update_self_locked(self.checkout, "main", True), 0)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), release)
        finish.assert_called_once_with(two_steps=True, commit=release)


    def test_changed_release_requires_another_review(self):
        initial = self.git(self.checkout, "rev-parse", "HEAD")
        self.git(self.origin, "commit", "--allow-empty", "-m", "New release")
        self.git(self.origin, "tag", "v1.0.0")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "finish_update") as finish,
              patch.object(controller, "report_and_disable_mesh_autostart_if_default") as mesh):
            self.assertEqual(controller._update_self_locked(
                self.checkout, "main", True, expected_target=initial), 1)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), initial)
        finish.assert_not_called()
        mesh.assert_not_called()

    def test_unrelated_tag_namespaces_and_malformed_versions_are_ignored(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        release = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Vendor")
        self.git(self.origin, "tag", "vendor/v9.0.0")
        self.git(self.origin, "tag", "v9３.0.0")
        self.git(self.origin, "tag", "v01.0.0")
        self.assertEqual(controller.fetch_update_target(self.checkout, "main"), release)

    def test_pending_finish_refuses_a_head_ahead_of_the_release(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        release = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        self.git(self.checkout, "pull", "--quiet", "--ff-only")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "pending_update", return_value="program"),
              patch.object(controller, "report_and_disable_mesh_autostart_if_default"),
              patch.object(controller, "finish_update", return_value=0) as finish):
            self.assertEqual(controller._update_self_locked(self.checkout, "main", True), 1)
        finish.assert_not_called()
        self.assertNotEqual(self.git(self.checkout, "rev-parse", "HEAD"), release)

    def test_pending_finish_at_the_release_installs_the_release(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        release = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0")
        self.git(self.checkout, "pull", "--quiet", "--ff-only")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "pending_update", return_value="program"),
              patch.object(controller, "report_and_disable_mesh_autostart_if_default"),
              patch.object(controller, "finish_update", return_value=0) as finish):
            self.assertEqual(controller._update_self_locked(self.checkout, "main", True), 0)
        finish.assert_called_once_with(two_steps=True, commit=release, choose=False)

    def test_switch_refuses_when_a_tag_named_like_the_branch_hides_local_commits(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        self.git(self.origin, "tag", "v1.0.0")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        self.git(self.origin, "switch", "-c", "beta")
        self.git(self.checkout, "pull", "--quiet", "--ff-only")
        self.git(self.checkout, "config", "user.name", "Test")
        self.git(self.checkout, "config", "user.email", "test@example.invalid")
        self.git(self.checkout, "tag", "main", "origin/main")
        self.git(self.checkout, "commit", "--allow-empty", "-m", "Private")
        private = self.git(self.checkout, "rev-parse", "HEAD")
        self.git(self.checkout, "fetch", "--quiet", "origin")
        self.git(self.checkout, "switch", "--quiet", "-c", "beta", "origin/beta")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "report_and_disable_mesh_autostart_if_default"),
              patch.object(controller, "file_stamp", return_value=None),
              patch.object(controller, "finish_update", return_value=0) as finish):
            self.assertEqual(controller._switch_channel_locked(self.checkout, "beta", "stable", True), 1)
        finish.assert_not_called()
        self.assertEqual(self.git(self.checkout, "rev-parse", "refs/heads/main"), private)

    def test_switch_back_to_stable_when_main_is_ahead_of_the_release(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Release")
        release = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "tag", "v1.0.0")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        self.git(self.origin, "switch", "-c", "beta")
        self.git(self.origin, "commit", "--allow-empty", "-m", "Beta")
        self.git(self.checkout, "pull", "--quiet", "--ff-only")
        self.git(self.checkout, "fetch", "--quiet", "origin")
        self.git(self.checkout, "switch", "--quiet", "beta")
        with (patch.object(controller, "load_config", return_value={}),
              patch.object(controller, "report_and_disable_mesh_autostart_if_default"),
              patch.object(controller, "file_stamp", return_value=None),
              patch.object(controller, "finish_update", return_value=0) as finish):
            self.assertEqual(controller._switch_channel_locked(self.checkout, "beta", "stable", True), 0)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), release)
        self.assertEqual(self.git(self.checkout, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(finish.call_args.kwargs["commit"], release)

    def test_signed_policy_rejects_missing_lightweight_and_unsigned_tags_including_preview(self):
        self.git(self.origin, "commit", "--allow-empty", "-m", "Unreleased")
        with (patch.object(controller, "load_config", return_value={"require_signed_updates": False}),
              patch.object(controller, "load_system_config", return_value={"require_signed_updates": True}),
              patch.object(controller, "finish_update") as finish):
            for tag in (None, ["v1.0.0"], ["-am", "Unsigned", "v2.0.0"]):
                if tag:
                    self.git(self.origin, "tag", *tag)
                with self.subTest(tag=tag):
                    _, incoming, _, _, error = controller.channel_look(self.checkout, "main")
                    self.assertIsNone(incoming)
                    self.assertIn("signed", error)
                    self.assertFalse(controller.check_update_available(self.checkout))
                    self.assertEqual(controller._update_self_locked(self.checkout, "main", True), 1)
            finish.assert_not_called()
