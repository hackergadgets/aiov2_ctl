"""Install robustness built on the #352 integrity work:

  #260  the installed files are swapped in atomically, with one previous copy kept to fall back on by hand
  #261  an install is recorded as complete only once the whole thing has succeeded
  #266  the app reports a result from a record the installer wrote, not from matching the printed text
  #267  services are checked to be really enabled before that is announced

    python3 -m unittest discover -s tests
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402
from ops_gui import features  # noqa: E402


def fail_opening(dir_path):
    """An os.open stand-in that raises only when asked to open `dir_path` (the directory fsync target), so
    mkstemp and the real file opens still work. Used to prove a directory fsync failure is swallowed."""
    real_open = os.open

    def _open(path, *args, **kwargs):
        if path == dir_path:
            raise OSError("no directory fsync here")
        return real_open(path, *args, **kwargs)

    return _open


# ---- #260: atomic swap and one kept copy to fall back on -----------------------------------------------------

class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "thing")

    def test_it_writes_the_whole_file_and_sets_the_mode(self):
        a._atomic_write(self.path, "hello", mode=0o600)
        with open(self.path) as f:
            self.assertEqual(f.read(), "hello")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_an_interrupted_write_leaves_the_old_file_whole_and_removes_the_temp(self):
        with open(self.path, "w") as f:
            f.write("old")
        with mock.patch.object(a.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                a._atomic_write(self.path, "new")
        with open(self.path) as f:
            self.assertEqual(f.read(), "old")                   # never half-written
        self.assertEqual([n for n in os.listdir(self.dir) if n != "thing"], [])

    def test_write_system_file_reports_change_and_no_change(self):
        self.assertTrue(a._write_system_file(self.path, "a"))
        self.assertFalse(a._write_system_file(self.path, "a"))
        self.assertTrue(a._write_system_file(self.path, "b"))

    def test_the_directory_is_synced_after_the_rename(self):
        # The device can brown out mid-write, so the rename itself must be flushed to survive a power cut.
        with mock.patch.object(a, "_fsync_dir") as fsync_dir:
            a._atomic_write(self.path, "hello")
        fsync_dir.assert_called_once_with(self.dir)

    def test_a_directory_fsync_that_cannot_be_done_is_swallowed(self):
        # Some filesystems do not allow a directory fsync; it must stay non-fatal and the write still succeed.
        with mock.patch.object(a.os, "open", side_effect=fail_opening(self.dir)):
            a._atomic_write(self.path, "hello")
        with open(self.path) as f:
            self.assertEqual(f.read(), "hello")


class KeepAndRestoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "aiov2_ctl")

    def test_a_previous_copy_is_kept_and_only_one(self):
        with open(self.path, "w") as f:
            f.write("v1")
        self.assertTrue(a._keep_previous(self.path))
        with open(a._backup_path(self.path)) as f:
            self.assertEqual(f.read(), "v1")
        with open(self.path, "w") as f:
            f.write("v2")
        a._keep_previous(self.path)
        with open(a._backup_path(self.path)) as f:
            self.assertEqual(f.read(), "v2")                    # the older copy is overwritten; only one kept

    def test_keeping_a_missing_file_is_not_fatal(self):
        self.assertFalse(a._keep_previous(self.path))
        self.assertFalse(os.path.exists(a._backup_path(self.path)))

    def test_restore_puts_the_kept_copy_back(self):
        with open(self.path, "w") as f:
            f.write("good")
        a._keep_previous(self.path)
        with open(self.path, "w") as f:
            f.write("bad")
        self.assertTrue(a.restore_previous(self.path))
        with open(self.path) as f:
            self.assertEqual(f.read(), "good")

    def test_restore_with_nothing_kept_does_nothing(self):
        self.assertFalse(a.restore_previous(self.path))


class CoreCopyAtomicTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.src = os.path.join(self.dir, "src", "aiov2_ctl.py")
        os.makedirs(os.path.dirname(self.src))
        with open(self.src, "w") as f:
            f.write("NEW\n")
        self.exe = os.path.join(self.dir, "bin", "aiov2_ctl")
        self.cfg = os.path.join(self.dir, "share", "config.json")

    def _ctx(self):
        return {"source": (self.src, None, {}), "added": set()}

    def copy(self):
        with mock.patch.object(a, "INSTALLED_PATH", self.exe), \
                mock.patch.object(a, "CONFIG_PATH", self.cfg), \
                mock.patch.object(a, "ensure_sudo_path_link"):
            return a._act_core_copy({}, self._ctx())

    def test_a_fresh_copy_lands_whole_and_executable(self):
        status, _ = self.copy()
        self.assertEqual(status, "done")
        with open(self.exe) as f:
            self.assertEqual(f.read(), "NEW\n")
        self.assertTrue(os.stat(self.exe).st_mode & 0o111)

    def test_an_identical_program_is_left_alone_and_kept_no_backup(self):
        os.makedirs(os.path.dirname(self.exe))
        with open(self.exe, "w") as f:
            f.write("NEW\n")
        status, _ = self.copy()
        self.assertEqual(status, "already")
        self.assertFalse(os.path.exists(a._backup_path(self.exe)))

    def test_a_version_change_keeps_the_old_program_and_config_to_fall_back_on(self):
        os.makedirs(os.path.dirname(self.exe))
        with open(self.exe, "w") as f:
            f.write("OLD\n")
        os.makedirs(os.path.dirname(self.cfg))
        with open(self.cfg, "w") as f:
            f.write("{}")
        status, _ = self.copy()
        self.assertEqual(status, "done")
        with open(a._backup_path(self.exe)) as f:
            self.assertEqual(f.read(), "OLD\n")                 # fall back by hand with --restore-previous
        self.assertTrue(os.path.exists(a._backup_path(self.cfg)))
        # the swap is explicit-restore only: nothing put the old one back on its own
        with open(self.exe) as f:
            self.assertEqual(f.read(), "NEW\n")

    def test_an_interruption_during_the_swap_leaves_the_old_program_runnable(self):
        os.makedirs(os.path.dirname(self.exe))
        with open(self.exe, "w") as f:
            f.write("OLD\n")
        with mock.patch.object(a, "INSTALLED_PATH", self.exe), \
                mock.patch.object(a, "CONFIG_PATH", self.cfg), \
                mock.patch.object(a, "ensure_sudo_path_link"), \
                mock.patch.object(a.os, "replace", side_effect=OSError("power lost")):
            with self.assertRaises(OSError):
                a._act_core_copy({}, self._ctx())
        with open(self.exe) as f:
            self.assertEqual(f.read(), "OLD\n")                 # old program is whole, not half written
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.exe))], ["aiov2_ctl"])

    def test_the_directory_is_synced_after_the_controller_swap(self):
        with mock.patch.object(a, "_fsync_dir") as fsync_dir:
            status, _ = self.copy()
        self.assertEqual(status, "done")
        self.assertEqual(fsync_dir.call_args_list, [
            mock.call(a.Path(self.dir), strict=True),
            mock.call(os.path.dirname(self.exe), strict=True),
        ])

    def test_a_failed_dir_fsync_during_the_swap_reports_uncertain_durability(self):
        with mock.patch.object(a, "INSTALLED_PATH", self.exe), \
                mock.patch.object(a, "CONFIG_PATH", self.cfg), \
                mock.patch.object(a, "ensure_sudo_path_link"), \
                mock.patch.object(a.os, "open", side_effect=fail_opening(os.path.dirname(self.exe))):
            with self.assertRaises(OSError):
                a._act_core_copy({}, self._ctx())
        with open(self.exe) as f:
            self.assertEqual(f.read(), "NEW\n")

    def test_an_unreadable_source_fails_cleanly_and_changes_nothing(self):
        self.src = os.path.join(self.dir, "gone.py")
        status, words = self.copy()
        self.assertEqual(status, "failed")
        self.assertIn("could not be read", words)
        self.assertFalse(os.path.exists(self.exe))


class RestoreCommandTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.exe = os.path.join(self.dir, "aiov2_ctl")
        lock = mock.patch.object(a, "privileged_lock_path", return_value=os.path.join(self.dir, "privileged.lock"))
        lock.start()
        self.addCleanup(lock.stop)

    def test_bad_target_is_refused(self):
        said = []
        self.assertEqual(a.restore_command(["nope"], euid=0, say=said.append), 2)
        self.assertEqual(a.restore_command([], euid=0, say=said.append), 2)

    def test_it_needs_root(self):
        said = []
        self.assertEqual(a.restore_command(["controller"], euid=1000, say=said.append), 1)
        self.assertIn("sudo", " ".join(said))

    def test_nothing_to_restore_says_so(self):
        said = []
        with mock.patch.object(a, "INSTALLED_PATH", self.exe):
            self.assertEqual(a.restore_command(["controller"], euid=0, say=said.append), 1)
        self.assertIn("no kept previous copy", " ".join(said))

    def test_it_restores_the_controller_when_asked(self):
        with open(self.exe, "w") as f:
            f.write("good")
        a._keep_previous(self.exe)
        with open(self.exe, "w") as f:
            f.write("bad")
        said = []
        with mock.patch.object(a, "INSTALLED_PATH", self.exe):
            self.assertEqual(a.restore_command(["controller"], euid=0, say=said.append), 0)
        with open(self.exe) as f:
            self.assertEqual(f.read(), "good")


# ---- #261: completion recorded only when the whole install succeeds ------------------------------------------

class JournalTests(unittest.TestCase):
    def test_initial_checkpoint_failure_prevents_install_steps(self):
        plan = [{"id": "core.copy", "feature": "core", "kind": "copy", "detail": "copy"}]
        action = mock.Mock()
        ctx = {"source": (None, None, {"installed_by": "abc"}), "full_install": True}
        with mock.patch.object(a, "_write_system_file", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                a.run_install(plan, ctx, say=lambda _: None, action_for=action)
        action.assert_not_called()

    def test_interrupted_install_keeps_current_progress_and_pending_steps(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "install.json")
            ctx = {"source": (None, None, {"installed_by": "abc", "journal": {"completed": True}}),
                   "features": ["core", "gps"], "requested": ["core", "gps"],
                   "stamp": "abc", "full_install": True}
            plan = [{"id": key, "feature": key.split(".")[0], "kind": "copy", "detail": key}
                    for key in ("core.copy", "core.meta", "gps.apt", "gps.setup")]

            def action(step, context):
                if step["id"] == "core.meta":
                    return a._act_core_meta(step, context)
                if step["id"] == "gps.apt":
                    raise KeyboardInterrupt()
                return "done", ""

            with mock.patch.object(a, "INSTALL_META_PATH", path):
                with self.assertRaises(KeyboardInterrupt):
                    a.run_install(plan, ctx, say=lambda _: None, action_for=lambda _: action)
                with open(path) as f:
                    meta = json.load(f)
                self.assertEqual(a.unfinished_steps(meta), ["gps.apt", "gps.setup"])
                self.assertEqual(meta["journal"]["steps"][0]["status"], "done")
                self.assertEqual(a.update_state(meta, "abc"), "installer")
                self.assertIn("gps.apt, gps.setup", a.format_repair(["core", "gps"], state_present(), meta))

                outcomes = a.run_install(plan, ctx, say=lambda _: None,
                                         action_for=lambda _: lambda s, c: ("done", ""))
                a._finalize_install_meta(ctx, outcomes, completed=True)
                with open(path) as f:
                    meta = json.load(f)
                self.assertEqual(a.unfinished_steps(meta), [])
                self.assertEqual(a.update_state(meta, "abc"), "")

    def test_a_targeted_run_leaves_the_journal_and_completion_alone(self):
        # A feature add (--only) is not the run that records the full install as finished.
        written = {}
        ctx = {"source": (None, None, {"journal": {"completed": True}}), "features": ["core", "gps"],
               "stamp": "abc", "requested": ["gps"], "full_install": False}
        with mock.patch.object(a, "_write_system_file",
                               side_effect=lambda p, t: written.update({p: t}) or True):
            a._act_core_meta({}, ctx)
        meta = json.loads(written[a.INSTALL_META_PATH])
        self.assertEqual(meta["features"], ["core", "gps"])
        self.assertNotIn("installed_by", meta)
        self.assertEqual(meta["journal"], {"completed": True})   # the full install's journal is untouched

    def test_naming_features_on_a_new_machine_is_the_whole_install(self):
        opts = {"only": ["core"], "whole": False, "pick": False}
        with mock.patch.dict(os.environ):
            os.environ.pop(a.PRIV_LOCK_ENV, None)
            self.assertTrue(a.is_whole_install(opts, True, True))
            self.assertFalse(a.is_whole_install(opts, True, False))        # the original is here: its update goes on
            self.assertFalse(a.is_whole_install(opts, False, False))       # adding a feature later
            self.assertTrue(a.is_whole_install({**opts, "whole": True}, False, False))
            self.assertTrue(a.is_whole_install({**opts, "only": None}, False, False))
            self.assertFalse(a.is_whole_install({**opts, "only": None, "pick": True}, False, False))
            os.environ[a.PRIV_LOCK_ENV] = "1"
            self.assertFalse(a.is_whole_install(opts, True, True))         # an update's own first step

    def test_the_journal_lists_each_steps_outcome(self):
        outcomes = [({"id": "core.copy", "feature": "core", "kind": "copy"}, "done", ""),
                    ({"id": "x.note", "feature": "x", "kind": "note"}, "note", "hi"),
                    ({"id": "gps.apt", "feature": "gps", "kind": "apt"}, "failed", "no")]
        j = a.build_install_journal("rev", ["core", "gps"], outcomes, completed=False)
        ids = [s["id"] for s in j["steps"]]
        self.assertIn("core.copy", ids)
        self.assertIn("gps.apt", ids)
        self.assertNotIn("x.note", ids)                          # plain notes are not steps
        self.assertEqual(j["revision"], "rev")
        self.assertFalse(j["completed"])

    def test_unfinished_steps_is_empty_for_a_completed_or_recordless_install(self):
        self.assertEqual(a.unfinished_steps({"journal": {"completed": True, "steps":
                         [{"id": "x", "status": "failed"}]}}), [])
        self.assertEqual(a.unfinished_steps({}), [])
        self.assertEqual(a.unfinished_steps(None), [])

    def test_a_part_done_install_is_seen_as_unfinished_by_the_update_check(self):
        # With no installed_by recorded (completion not reached), the installed program is not the one whose
        # installer finished, so the update check reports it as unfinished.
        self.assertEqual(a.update_state({"features": ["core"]}, "stamp", None), "installer")
        self.assertEqual(a.update_state({"installed_by": "stamp"}, "stamp", None), "")

    def test_repair_preview_shows_the_steps_that_did_not_finish(self):
        meta = {"features": ["core"], "journal": {"completed": False,
                "steps": [{"id": "sdr.recovery", "status": "failed"}]}}
        text = a.format_repair(["core"], state_present(), meta)
        self.assertIn("did not finish these steps: sdr.recovery", text)
        self.assertIn("Repair runs them again", text)


def state_present():
    return {"installed": set(), "present": {"exe"}, "unavailable": set()}


# ---- #266: a result record, read rather than guessed from printed text ---------------------------------------

class ResultRecordTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "install-result.json")

    def test_outcome_is_ok_partial_or_failed(self):
        self.assertEqual(a.build_install_result("install", ["gps"], [], [], True, ["gps"], 1, 2)["outcome"], "ok")
        self.assertEqual(a.build_install_result("install", [], [], ["adsb"], False, [], 1, 2)["outcome"], "partial")
        self.assertEqual(a.build_install_result("install", [], ["gps"], [], False, [], 1, 2)["outcome"], "failed")

    def test_first_update_step_cannot_publish_a_final_success(self):
        preview = {"transactions": [], "unavailable": [], "errors": [], "token": "same"}
        with mock.patch.object(a, "run_install", return_value=[]) as run, \
                mock.patch.object(a, "install_state", return_value={}), \
                mock.patch.object(a, "install_plan", return_value=[]), \
                mock.patch.object(a, "install_source", return_value=(None, None, {})), \
                mock.patch.object(a, "plan_package_preview", return_value=preview), \
                mock.patch.object(a, "approve_preview", return_value=True), \
                mock.patch.object(a, "acquire_privileged_lock"), mock.patch.object(a, "release_lock"), \
                mock.patch.object(a, "_finalize_install_meta"), \
                mock.patch.object(a, "write_install_result") as write, \
                mock.patch.dict(os.environ, {a.PRIV_LOCK_ENV: "1"}):
            def install(args):
                return a.install_command(["--yes", *args], facts={}, state={}, execute=run,
                                         isatty=False, euid=0, say=lambda s: None, known=["core"])

            self.assertEqual(install(["--only", "core"]), 0)
            write.assert_not_called()
            self.assertEqual(install([]), 0)
            write.assert_called_once()
            del os.environ[a.PRIV_LOCK_ENV]
            self.assertEqual(install(["--only", "core"]), 0)
            self.assertEqual(write.call_count, 2)

    def test_final_update_restarts_the_app_even_when_core_was_already_copied(self):
        preview = {"transactions": [], "unavailable": [], "errors": [], "token": "same"}
        staged = os.path.join(self.dir, "aiov2_ctl.py")
        with open(staged, "w") as f:
            f.write("revision = 2\n")
        step = {"id": "core.copy", "kind": "copy", "feature": "core"}
        with mock.patch.object(a, "run_install", return_value=[(step, "already", "")]) as run, \
                mock.patch.object(a, "install_state", return_value={}), \
                mock.patch.object(a, "install_plan", return_value=[]), \
                mock.patch.object(a, "install_source", return_value=(staged, None, {})), \
                mock.patch.object(a, "is_trusted_dir", return_value=True), \
                mock.patch.object(a, "plan_package_preview", return_value=preview), \
                mock.patch.object(a, "approve_preview", return_value=True), \
                mock.patch.object(a, "acquire_privileged_lock"), mock.patch.object(a, "release_lock"), \
                mock.patch.object(a, "_finalize_install_meta"), \
                mock.patch.object(a, "write_install_result") as write, \
                mock.patch.dict(os.environ, {a.PRIV_LOCK_ENV: "1"}):
            source = ["--source", self.dir]
            for args, known, restart in (([], ["core", "app"], False), (source, ["core"], False),
                                         (source, ["core", "app"], True)):
                write.reset_mock()
                self.assertEqual(a.install_command(["--yes", *args], facts={}, state={}, execute=run,
                                                  isatty=False, euid=0, say=lambda s: None, known=known), 0)
                write.assert_called_once()
                record = write.call_args.args[0]
                self.assertEqual(record["changed"], [])
                self.assertIs(record["restart"], restart)
                if restart:
                    for action in ("update", "switch"):
                        message = features.job_result_text(action, "beta", 0, record)
                        self.assertIn("Restart the app", message)

    def test_a_record_round_trips_and_a_wrong_version_is_ignored(self):
        rec = a.build_install_result("install", ["gps"], [], [], True, ["core", "gps"], 10.0, 20.0)
        self.assertTrue(a.write_install_result(rec, self.path))
        self.assertEqual(a.load_install_result(self.path), rec)
        with open(self.path, "w") as f:
            json.dump({"version": 999, "outcome": "ok"}, f)
        self.assertIsNone(a.load_install_result(self.path))

    def test_the_app_and_the_controller_agree_on_the_path_and_version(self):
        self.assertEqual(features.RESULT_PATH, a.INSTALL_RESULT_PATH)
        self.assertEqual(features.RESULT_VERSION, a.INSTALL_RESULT_VERSION)

    def test_the_app_reads_only_a_record_from_the_run_it_just_did(self):
        rec = a.build_install_result("install", ["gps"], [], [], True, ["gps"], 100.0, 150.0)
        a.write_install_result(rec, self.path)
        self.assertIsNotNone(features.read_result_record(self.path, started=100.0))
        self.assertIsNone(features.read_result_record(self.path, started=140.0))  # another job overlapping ours
        self.assertIsNone(features.read_result_record(self.path, started=150.1))  # just before this job
        self.assertIsNone(features.read_result_record(self.path, started=300.0))      # an earlier run's record
        self.assertIsNone(features.read_result_record(os.path.join(self.dir, "none.json")))


class ResultTextTests(unittest.TestCase):
    def rec(self, outcome, restart=False):
        return {"version": 1, "outcome": outcome, "restart": restart, "changed": [], "failed": [], "left": []}

    def test_a_feature_change_reads_from_the_record_when_there_is_one(self):
        self.assertEqual(features.result_text("add", "GPS", 0, record=self.rec("ok")), "GPS added.")
        self.assertIn("not everything could be installed",
                      features.result_text("add", "GPS", 0, record=self.rec("partial")))
        self.assertIn("did not finish", features.result_text("add", "GPS", 0, record=self.rec("failed")))

    def test_without_a_record_a_failed_add_is_called_uncertain_not_a_guess(self):
        self.assertIn("not certain what changed", features.result_text("add", "GPS", 1))

    def test_the_old_exit_code_behaviour_is_kept_for_recordless_runs(self):
        self.assertEqual(features.result_text("add", "GPS", 0), "GPS added.")
        self.assertIn("nothing was changed", features.result_text("add", "GPS", 126))
        self.assertIn("could not be started", features.result_text("remove", "GPS", None))
        self.assertIn("did not finish (exit 1)", features.result_text("remove", "GPS", 1))

    def test_an_update_result_reads_restart_from_the_record(self):
        self.assertIn("Restart Ops", features.job_result_text("update", "", 0, record=dict(self.rec("ok", True), phase="update")))
        self.assertIn("No restart needed", features.job_result_text("update", "", 0, record=self.rec("ok", False)))
        self.assertIn("Not everything", features.job_result_text("update", "", 0, record=self.rec("partial")))
        self.assertIn("did not finish", features.job_result_text("update", "", 0, record=self.rec("failed")))

    def test_interrupted_second_stage_cannot_use_the_core_copy_as_success(self):
        for outcome in ("ok", "partial"):
            record = dict(self.rec(outcome, True), phase="update", changed=["core"])
            for code in (1, 126, None, -9):
                for action in ("switch", "update"):
                    text = features.job_result_text(action, "beta", code, record=record)
                    self.assertNotIn("Updated.", text)
                    self.assertNotIn("Now on", text)
                    self.assertNotIn("Restart Ops", text)
            self.assertIn("different operation", features.result_text("add", "Wiki", 0, record=record))
            for action, phase in (("add", "install"), ("remove", "remove")):
                text = features.result_text(action, "Wiki", 1, record=dict(record, phase=phase))
                self.assertIn("did not finish", text)
        result = features.job_result_text("switch", "beta", 0, record=dict(self.rec("ok"), phase="remove"))
        self.assertIn("not certain what changed", result)

    def test_an_update_without_a_record_reports_an_uncertain_outcome(self):
        self.assertNotIn("Restart Ops", features.job_result_text("update", "", 0))
        self.assertIn("not certain what changed", features.job_result_text("switch", "beta", 126))
        self.assertIn("not certain what changed", features.job_result_text("update", "", 0))
        self.assertIn("did not finish", features.job_result_text("switch", "beta", 126, record=self.rec("failed")))
        self.assertIn("exit 1", features.job_result_text("update", "", 1))


# ---- #267: services are checked to be really enabled before that is announced --------------------------------

class VerifyUnitTests(unittest.TestCase):
    def test_a_whole_service_timer_and_dropin_pass(self):
        self.assertEqual(a.verify_unit(a.RAILS_BOOT_SERVICE_UNIT, "service"), (True, ""))
        self.assertEqual(a.verify_unit(a.SDR_WATCHDOG_TIMER_UNIT, "timer"), (True, ""))
        self.assertEqual(a.verify_unit(a.SDR_RECOVERY_DROPIN, "dropin"), (True, ""))

    def test_a_truncated_or_malformed_unit_is_refused(self):
        self.assertFalse(a.verify_unit("", "service")[0])
        self.assertFalse(a.verify_unit("[Unit]\nDescription=x\n", "service")[0])      # no [Service]
        self.assertFalse(a.verify_unit("[Unit]\n[Service]\nType=oneshot\n", "service")[0])  # no ExecStart
        self.assertFalse(a.verify_unit("[Unit]\nDescription=x\n", "timer")[0])        # no [Timer]


class EnableUnitTests(unittest.TestCase):
    def fakes(self, reload_rc=0, enable_rc=0, enabled=True):
        calls = []

        def run(cmd):
            calls.append(list(cmd))
            return reload_rc if cmd[1] == "daemon-reload" else enable_rc

        return run, (lambda name: enabled), calls

    def test_a_clean_enable_that_reads_back_enabled_is_ok(self):
        run, is_enabled, calls = self.fakes()
        ok, detail = a.enable_unit("u.service", run=run, is_enabled=is_enabled)
        self.assertTrue(ok)
        self.assertEqual(detail, "")
        self.assertEqual(calls, [["systemctl", "daemon-reload"], ["systemctl", "enable", "u.service"]])

    def test_a_failed_enable_is_reported_with_the_journal_command(self):
        run, is_enabled, _ = self.fakes(enable_rc=1)
        ok, detail = a.enable_unit("u.service", run=run, is_enabled=is_enabled)
        self.assertFalse(ok)
        self.assertIn("journalctl -xeu u.service", detail)

    def test_an_enable_that_did_not_take_is_caught_by_the_readback(self):
        run, is_enabled, _ = self.fakes(enable_rc=0, enabled=False)
        ok, _ = a.enable_unit("u.service", run=run, is_enabled=is_enabled)
        self.assertFalse(ok)

    def test_now_adds_the_now_flag(self):
        run, is_enabled, calls = self.fakes()
        a.enable_unit("u.timer", now=True, run=run, is_enabled=is_enabled)
        self.assertIn(["systemctl", "enable", "--now", "u.timer"], calls)


class ServiceActionTests(unittest.TestCase):
    def test_rails_boot_fails_apart_from_the_file_when_enable_does_not_take(self):
        with mock.patch.object(a, "_write_system_file", return_value=True), \
                mock.patch.object(a, "enable_unit", return_value=(False, "nope journalctl")):
            status, words = a._act_core_rails_boot({}, {})
        self.assertEqual(status, "failed")
        self.assertIn("journalctl", words)

    def test_rails_boot_is_done_when_the_unit_is_written_and_enabled(self):
        with mock.patch.object(a, "_write_system_file", return_value=True), \
                mock.patch.object(a, "enable_unit", return_value=(True, "")):
            self.assertEqual(a._act_core_rails_boot({}, {})[0], "done")

    def test_sdr_recovery_checks_every_unit_before_writing_any(self):
        wrote = []
        with mock.patch.object(a, "verify_unit", return_value=(False, "empty")), \
                mock.patch.object(a, "_write_system_file", side_effect=lambda *x: wrote.append(x)):
            status, words = a._act_sdr_recovery({}, {})
        self.assertEqual(status, "failed")
        self.assertEqual(wrote, [])                              # nothing written when a unit is bad

    def test_sdr_recovery_fails_when_the_timer_does_not_enable(self):
        with mock.patch.object(a, "verify_unit", return_value=(True, "")), \
                mock.patch.object(a, "_write_system_file", return_value=True), \
                mock.patch.object(a, "enable_unit", return_value=(False, "nope")):
            self.assertEqual(a._act_sdr_recovery({}, {})[0], "failed")


class MeshBootHonestyTests(unittest.TestCase):
    def test_it_only_announces_a_change_that_the_readback_confirms(self):
        with mock.patch("builtins.print") as pr, \
                mock.patch.object(a, "command_status", return_value=0), \
                mock.patch.object(a.GpioController, "_service_enabled", return_value=True):
            self.assertTrue(a.apply_mesh_on_boot(True, update_config=False, announce=True))
        self.assertIn("will start on boot", " ".join(str(c.args[0]) for c in pr.call_args_list))

    def test_a_change_that_did_not_take_is_not_announced_as_done(self):
        with mock.patch("builtins.print") as pr, \
                mock.patch.object(a, "command_status", return_value=1), \
                mock.patch.object(a.GpioController, "_service_enabled", return_value=True):
            self.assertFalse(a.apply_mesh_on_boot(False, update_config=False, announce=True))
        printed = " ".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertIn("was not changed", printed)
        self.assertNotIn("will not start on boot", printed)


if __name__ == "__main__":
    unittest.main()
