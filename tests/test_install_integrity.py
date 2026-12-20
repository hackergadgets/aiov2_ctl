"""Install and update integrity: the controller installs exactly the commit that was reviewed (#259), one lock
guards every privileged change without the nested installs deadlocking (#262), and there is a small window to
fall back on when a session has no system tray (#292).

    python3 -m unittest discover -s tests
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402

HAVE_GIT = bool(__import__("shutil").which("git"))
HAVE_TAR = bool(__import__("shutil").which("tar"))


def fake_git(answers):
    """A _run_text stand-in: maps the first distinctive git word (rev-parse, verify-commit, ...) to a canned
    (rc, out, err)."""
    def run(cmd, cwd=None, timeout=None):
        for key, result in answers.items():
            if key in cmd:
                return result
        return (0, "", "")
    return run


# ---- #259: install exactly the reviewed commit -------------------------------------------------------------

class ResolveVerifiedCommitTests(unittest.TestCase):
    SHA = "a" * 40

    def test_it_pins_the_sha_the_ref_points_at(self):
        run = fake_git({"rev-parse": (0, self.SHA + "\n", "")})
        sha, reason = a.resolve_verified_commit("/repo", "origin/beta", require_signed=False, run=run)
        self.assertEqual(sha, self.SHA)
        self.assertEqual(reason, "")

    def test_an_unresolvable_ref_is_refused(self):
        run = fake_git({"rev-parse": (128, "", "bad revision")})
        sha, reason = a.resolve_verified_commit("/repo", "origin/beta", require_signed=False, run=run)
        self.assertEqual(sha, "")
        self.assertIn("which commit", reason)

    def test_output_that_is_not_a_sha_is_refused(self):
        run = fake_git({"rev-parse": (0, "not-a-sha\n", "")})
        sha, reason = a.resolve_verified_commit("/repo", "origin/beta", require_signed=False, run=run)
        self.assertEqual(sha, "")

    def test_a_signed_commit_passes_when_signing_is_required(self):
        run = fake_git({"rev-parse": (0, self.SHA + "\n", ""), "verify-commit": (0, "", "Good signature")})
        sha, reason = a.resolve_verified_commit("/repo", "origin/beta", require_signed=True, run=run)
        self.assertEqual(sha, self.SHA)
        self.assertEqual(reason, "")

    def test_an_unsigned_commit_is_refused_when_signing_is_required(self):
        run = fake_git({"rev-parse": (0, self.SHA + "\n", ""), "verify-commit": (1, "", "no signature")})
        sha, reason = a.resolve_verified_commit("/repo", "origin/beta", require_signed=True, run=run)
        self.assertEqual(sha, "")
        self.assertIn("signed", reason)

    def test_the_signature_is_not_even_checked_when_it_is_not_required(self):
        calls = []

        def run(cmd, cwd=None, timeout=None):
            calls.append(cmd)
            return (0, self.SHA + "\n", "")
        a.resolve_verified_commit("/repo", "origin/beta", require_signed=False, run=run)
        self.assertFalse(any("verify-commit" in c for c in calls))


@unittest.skipUnless(HAVE_GIT and HAVE_TAR, "needs git and tar")
class StageCommitTests(unittest.TestCase):
    def _repo(self, base):
        repo = os.path.join(base, "checkout")
        os.makedirs(os.path.join(repo, "img"))
        with open(os.path.join(repo, "aiov2_ctl.py"), "w") as f:
            f.write("print('reviewed')\n")
        with open(os.path.join(repo, "img", "x.txt"), "w") as f:
            f.write("icon\n")
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-q", "-m", "reviewed"]):
            subprocess.check_call(["git", "-C", repo, *cmd], env=env)
        sha = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], env=env, text=True).strip()
        return repo, sha, env

    def test_the_committed_tree_is_laid_out_and_a_local_edit_is_ignored(self):
        with tempfile.TemporaryDirectory() as base:
            repo, sha, env = self._repo(base)
            # A local change on top of the commit must not reach the staged tree.
            with open(os.path.join(repo, "aiov2_ctl.py"), "w") as f:
                f.write("print('tampered')\n")
            dest = os.path.join(base, "staged")
            os.makedirs(dest)
            with mock.patch.dict(os.environ, env):
                reason = a.stage_commit(repo, sha, dest)
            self.assertEqual(reason, "")
            with open(os.path.join(dest, "aiov2_ctl.py")) as f:
                self.assertEqual(f.read(), "print('reviewed')\n")
            self.assertTrue(os.path.isdir(os.path.join(dest, "img")))
            self.assertFalse(os.path.exists(os.path.join(dest, ".aiov2_ctl-stage.tar")))

    def test_a_staged_controller_that_does_not_match_the_commit_is_refused(self):
        with tempfile.TemporaryDirectory() as base:
            repo, sha, env = self._repo(base)
            dest = os.path.join(base, "staged")
            os.makedirs(dest)

            def wrong_archive(repo_, sha_, tar_path):
                # Lay down a controller that is not what the commit records.
                with open(os.path.join(dest, "aiov2_ctl.py"), "w") as f:
                    f.write("print('evil')\n")
                open(tar_path, "wb").close()
                return 0

            with mock.patch.dict(os.environ, env):
                reason = a.stage_commit(repo, sha, dest, archive=wrong_archive, extract=lambda t, d: 0)
            self.assertIn("does not match the reviewed commit", reason)

    def test_a_failed_export_is_refused(self):
        with tempfile.TemporaryDirectory() as base:
            repo, sha, env = self._repo(base)
            dest = os.path.join(base, "staged")
            os.makedirs(dest)
            reason = a.stage_commit(repo, sha, dest, archive=lambda r, s, t: 1, extract=lambda t, d: 0)
            self.assertIn("export", reason)

    def test_the_blob_id_matches_gits_own(self):
        with tempfile.TemporaryDirectory() as base:
            repo, sha, env = self._repo(base)
            want = subprocess.check_output(["git", "-C", repo, "rev-parse", f"{sha}:aiov2_ctl.py"],
                                           env=env, text=True).strip()
            self.assertEqual(a.git_blob_id(os.path.join(repo, "aiov2_ctl.py")), want)


class UpdateInstallStagingTests(unittest.TestCase):
    SHA = "b" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.meta = {"repo_path": self.tmp.name}
        patch = mock.patch.object(a, "load_install_meta", return_value=self.meta)
        patch.start()
        self.addCleanup(patch.stop)
        patch3 = mock.patch.object(a, "privileged_lock_path",
                                   return_value=os.path.join(self.tmp.name, "privileged.lock"))
        patch3.start()
        self.addCleanup(patch3.stop)
        self.base = os.path.join(self.tmp.name, "stage-base")
        os.makedirs(self.base)
        patch4 = mock.patch.object(a, "staging_base", return_value=self.base)
        patch4.start()
        self.addCleanup(patch4.stop)
        os.environ.pop(a.PRIV_LOCK_ENV, None)

    def test_with_a_commit_it_stages_then_installs_only_from_the_staged_tree(self):
        ran = []
        staged_seen = {}

        def fake_stage(repo, sha, dest):
            staged_seen["repo"] = repo
            staged_seen["sha"] = sha
            # make it look like a real root-owned staged tree
            open(os.path.join(dest, "aiov2_ctl.py"), "w").close()
            return ""

        with mock.patch.object(a, "is_trusted_dir", return_value=True):
            code = a.update_install_command(run=lambda c: ran.append(c) or 0, say=lambda s: None,
                                            euid=0, trusted=True, args=["--commit", self.SHA], stage=fake_stage)
        self.assertEqual(code, 0)
        self.assertEqual(staged_seen["sha"], self.SHA)
        self.assertEqual(os.path.realpath(staged_seen["repo"]), os.path.realpath(self.tmp.name))
        self.assertEqual(len(ran), 2)
        for cmd in ran:
            self.assertIn("--source", cmd)
            src = cmd[cmd.index("--source") + 1]
            self.assertFalse(os.path.exists(src), "the staged tree is cleaned up afterwards")

    def test_a_staging_failure_aborts_before_any_install_step(self):
        ran = []
        code = a.update_install_command(run=lambda c: ran.append(c) or 0, say=lambda s: None, euid=0,
                                        trusted=True, args=["--commit", self.SHA],
                                        stage=lambda r, s, d: "the staged controller does not match")
        self.assertEqual(code, 1)
        self.assertEqual(ran, [])

    def test_an_untrusted_staged_tree_aborts_before_any_install_step(self):
        ran = []
        with mock.patch.object(a, "is_trusted_dir", return_value=False):
            code = a.update_install_command(run=lambda c: ran.append(c) or 0, say=lambda s: None, euid=0,
                                            trusted=True, args=["--commit", self.SHA], stage=lambda r, s, d: "")
        self.assertEqual(code, 1)
        self.assertEqual(ran, [])

    def test_a_bad_commit_is_refused_before_anything_runs(self):
        ran = []
        code = a.update_install_command(run=lambda c: ran.append(c) or 0, say=lambda s: None, euid=0,
                                        trusted=True, args=["--commit", "nope"])
        self.assertEqual(code, 1)
        self.assertEqual(ran, [])

    def test_with_no_commit_it_behaves_as_before(self):
        ran = []
        code = a.update_install_command(run=lambda c: ran.append(c) or 0, say=lambda s: None, euid=0,
                                        trusted=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(ran), 2)
        for cmd in ran:
            self.assertNotIn("--source", cmd)


class UpdateCommandPinningTests(unittest.TestCase):
    SHA = "c" * 40

    def test_the_commit_is_carried_to_the_root_half(self):
        cmds = a.update_commands("/usr/bin/python3", a.INSTALLED_PATH, two_steps=True, lead=["sudo"],
                                 commit=self.SHA)
        self.assertEqual(cmds, [["sudo", "/usr/bin/python3", a.INSTALLED_PATH, "--update-install",
                                 "--commit", self.SHA]])

    def test_no_commit_leaves_the_command_as_it_was(self):
        cmds = a.update_commands("/usr/bin/python3", a.INSTALLED_PATH, two_steps=True, lead=["sudo"])
        self.assertEqual(cmds, [["sudo", "/usr/bin/python3", a.INSTALLED_PATH, "--update-install"]])

    def test_finish_update_passes_the_commit_through(self):
        ran = []
        a.finish_update(True, run=lambda c: ran.append(c) or 0, trusted=True, say=lambda s: None,
                        lead=["sudo"], commit=self.SHA)
        self.assertIn("--commit", ran[0])
        self.assertIn(self.SHA, ran[0])

    def test_the_two_install_steps_take_a_source_when_staged(self):
        steps = a.update_install_steps("/usr/bin/python3", a.INSTALLED_PATH, source="/run/aiov2_ctl/stage")
        for step in steps:
            self.assertEqual(step[step.index("--source") + 1], "/run/aiov2_ctl/stage")


class InstallSourceStagedTests(unittest.TestCase):
    def test_the_staged_tree_supplies_the_files_but_the_meta_is_unchanged(self):
        with tempfile.TemporaryDirectory() as stage, mock.patch.object(a, "get_git_root", return_value=None), \
                mock.patch.object(a, "load_install_meta", return_value={"branch": "beta"}), \
                mock.patch.object(a, "INSTALLED_PATH", a.CONTROLLER_PATH):
            os.mkdir(os.path.join(stage, "img"))
            plain = a.install_source()
            staged = a.install_source(staged=stage)
        self.assertEqual(staged[0], os.path.join(stage, "aiov2_ctl.py"))
        self.assertEqual(staged[1], os.path.join(stage, "img"))
        # The files come from the staged tree, but the metadata still describes the real checkout, so later
        # update checks keep looking in the right place.
        self.assertEqual(staged[2], plain[2])


class InstallCommandSourceTests(unittest.TestCase):
    def _state(self):
        return {"user": "u", "home": "/home/u", "installed": (), "present": ()}

    def test_a_missing_or_unwritable_staged_tree_is_refused_before_installing(self):
        calls = []

        def execute(plan, ctx, say):
            calls.append(ctx)
            return []
        with mock.patch.object(a, "is_trusted_dir", return_value=False):
            code = a.install_command(["--yes", "--only", "core", "--source", "/tmp/evil"],
                                     facts={}, state=self._state(), execute=a.run_install,
                                     euid=0, isatty=False, say=lambda s: None)
        # run_install must never be reached: we injected the real run_install but the guard returns first.
        self.assertEqual(code, 1)


# ---- #262: one lock for every privileged change ------------------------------------------------------------

class PrivilegedLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "privileged.lock")
        # a clean environment, so no inherited marker leaks in
        patch = mock.patch.dict(os.environ, {}, clear=False)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(a.PRIV_LOCK_ENV, None)

    def test_a_second_holder_is_told_it_is_already_running(self):
        token = a.acquire_privileged_lock(path=self.path, environ={})
        try:
            with self.assertRaises(a.AlreadyRunning) as cm:
                a.acquire_privileged_lock(path=self.path, environ={})
            self.assertIn("already running", str(cm.exception).lower())
        finally:
            a.release_lock(token)

    def test_releasing_lets_the_next_one_in(self):
        token = a.acquire_privileged_lock(path=self.path, environ={})
        a.release_lock(token)
        again = a.acquire_privileged_lock(path=self.path, environ={})
        a.release_lock(again)

    def test_a_nested_process_shares_the_lock_instead_of_deadlocking(self):
        # The supervisor holds it and marks the environment; a nested acquire must return at once, sharing it,
        # never blocking on the lock its own parent holds.
        held = a.acquire_privileged_lock(path=self.path, environ={})
        try:
            nested = a.acquire_privileged_lock(path=self.path, environ={a.PRIV_LOCK_ENV: "1"})
            self.assertEqual(nested, ("inherited", None))
            a.release_lock(nested)                       # a no-op: it owns nothing
            # the real lock is still held, so an unmarked caller still cannot take it
            with self.assertRaises(a.AlreadyRunning):
                a.acquire_privileged_lock(path=self.path, environ={})
        finally:
            a.release_lock(held)

    def test_the_supervisor_marks_then_restores_the_environment(self):
        previous = a.mark_privileged_lock_held(True)
        self.assertEqual(os.environ.get(a.PRIV_LOCK_ENV), "1")
        a.restore_privileged_lock_mark(previous)
        self.assertIsNone(os.environ.get(a.PRIV_LOCK_ENV))

    def test_update_install_holds_the_lock_so_its_two_installs_do_not_deadlock(self):
        # Prove it end to end: while update_install_command runs, each nested install (simulated by the fake
        # run) takes the lock the same way install_command would, and gets the shared token rather than
        # hanging.
        self.meta = {"repo_path": "/x"}
        results = []

        def nested_install(cmd):
            # what install_command does at the top of a real install
            token = a.acquire_privileged_lock()
            results.append(token)
            a.release_lock(token)
            return 0

        with mock.patch.object(a, "load_install_meta", return_value=self.meta), \
                mock.patch.object(a, "privileged_lock_path", return_value=self.path):
            code = a.update_install_command(run=nested_install, say=lambda s: None, euid=0, trusted=True)
        self.assertEqual(code, 0)
        self.assertEqual(results, [("inherited", None), ("inherited", None)])
        # environment is left clean afterwards
        self.assertIsNone(os.environ.get(a.PRIV_LOCK_ENV))


class CheckoutLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "checkout.lock")

    def test_one_update_at_a_time_on_a_checkout(self):
        token = a.acquire_checkout_lock("/repo", path=self.path)
        try:
            with self.assertRaises(a.AlreadyRunning):
                a.acquire_checkout_lock("/repo", path=self.path)
        finally:
            a.release_lock(token)

    def test_the_second_caller_waits_then_gets_it(self):
        first = a.acquire_checkout_lock("/repo", path=self.path)
        got = []
        t = threading.Thread(target=lambda: got.append(a.acquire_checkout_lock("/repo", wait=5, path=self.path)))
        t.start()
        time.sleep(0.4)
        self.assertEqual(got, [])
        a.release_lock(first)
        t.join(5)
        self.assertEqual(len(got), 1)
        a.release_lock(got[0])

    def test_the_path_is_per_checkout(self):
        self.assertNotEqual(a.checkout_lock_path("/one"), a.checkout_lock_path("/two"))


class LockOrderTests(unittest.TestCase):
    def test_the_user_side_takes_the_checkout_lock_before_handing_to_root(self):
        import inspect
        src = inspect.getsource(a.update_self)
        self.assertIn("acquire_checkout_lock", src)
        # the privileged lock is taken on the root side, never here, so the order is always checkout then
        # privileged
        self.assertNotIn("acquire_privileged_lock", src)


# ---- #292: a small window to fall back on when there is no tray --------------------------------------------

class FallbackWindowTests(unittest.TestCase):
    SHORTCUTS = [("gui", "/s/ops.desktop", "Open uConsole Ops"),
                 ("console", "/s/console.desktop", "Open Ops Console")]

    def test_it_offers_every_shortcut_then_quit(self):
        actions = a.fallback_window_actions(self.SHORTCUTS, open_ops=lambda k, p: None, quit_fn=lambda: None)
        self.assertEqual([label for label, _ in actions],
                         ["Open uConsole Ops", "Open Ops Console", "Quit"])

    def test_a_shortcut_button_opens_through_ops_open(self):
        opened = []
        actions = a.fallback_window_actions(self.SHORTCUTS, open_ops=lambda k, p: opened.append((k, p)),
                                            quit_fn=lambda: None)
        dict(actions)["Open Ops Console"]()
        self.assertEqual(opened, [("console", "/s/console.desktop")])

    def test_the_quit_button_quits(self):
        quit_calls = []
        actions = a.fallback_window_actions(self.SHORTCUTS, open_ops=lambda k, p: None,
                                            quit_fn=lambda: quit_calls.append(True))
        dict(actions)["Quit"]()
        self.assertEqual(quit_calls, [True])

    def test_with_no_shortcuts_installed_only_quit_is_offered(self):
        actions = a.fallback_window_actions([], open_ops=lambda k, p: None, quit_fn=lambda: None)
        self.assertEqual([label for label, _ in actions], ["Quit"])

    def test_the_gui_shows_the_fallback_window_instead_of_exiting(self):
        import inspect
        src = inspect.getsource(a.run_gui)
        self.assertIn("run_tray_fallback_window", src)
        # the no-tray branch must no longer hard-exit with 1
        tray_branch = src[src.index("isSystemTrayAvailable"):]
        tray_branch = tray_branch[:tray_branch.index("tray = QSystemTrayIcon()")]
        self.assertNotIn("sys.exit(1)", tray_branch)

    def test_the_fallback_keeps_the_single_instance_lock_alive(self):
        import inspect
        src = inspect.getsource(a.run_tray_fallback_window)
        self.assertIn("_instance_lock", src)


if __name__ == "__main__":
    unittest.main()
