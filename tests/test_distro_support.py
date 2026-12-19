"""Running on distros other than Raspberry Pi OS, Kali first (issue #521)."""
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import aiov2_ctl as a
from ops_agent import bootstrap

KALI = {"ID": "kali", "ID_LIKE": "debian", "VERSION_CODENAME": "kali-rolling", "PRETTY_NAME": "Kali GNU/Linux Rolling"}


def debian_version(text):
    f = tempfile.NamedTemporaryFile("w", delete=False, suffix=".debver")
    f.write(text)
    f.close()
    return f.name


class MeshtasticRepoTests(unittest.TestCase):
    def test_kali_rolling_is_debian_13(self):
        self.assertEqual(a.meshtastic_repo_dir(KALI, "/nonexistent"), "Debian_13")

    def test_kali_last_snapshot_is_trixie_based(self):
        self.assertEqual(a.meshtastic_repo_dir(dict(KALI, VERSION_CODENAME="kali-last-snapshot"), "/nonexistent"),
                         "Debian_13")

    def test_kali_with_an_unknown_codename_is_debian_13(self):
        self.assertEqual(a.meshtastic_repo_dir(dict(KALI, VERSION_CODENAME="kali-dev"), "/nonexistent"), "Debian_13")

    def test_non_numeric_debian_version_does_not_crash(self):
        for text, want in (("kali-rolling\n", "Debian_13"), ("trixie/sid\n", "Debian_13"),
                           ("bookworm/sid\n", "Debian_12"), ("12.7\n", "Debian_12"), ("13.1\n", "Debian_13")):
            path = debian_version(text)
            try:
                self.assertEqual(a.meshtastic_repo_dir({"ID": "debian"}, path), want, text)
            finally:
                os.unlink(path)

    def test_bookworm_stays_on_12(self):
        self.assertEqual(a.meshtastic_repo_dir({"ID": "raspbian", "VERSION_CODENAME": "bookworm"}), "Raspbian_12")


class HackerGadgetsRepoTests(unittest.TestCase):
    def runner(self, out, code=0):
        return lambda *args, **kw: SimpleNamespace(returncode=code, stdout=out)

    def test_no_candidate_means_no_repo(self):
        self.assertFalse(a.hackergadgets_repo_available(self.runner("x:\n  Installed: (none)\n  Candidate: (none)\n")))
        self.assertFalse(a.hackergadgets_repo_available(self.runner("")))

    def test_a_candidate_means_the_repo_is_there(self):
        self.assertTrue(a.hackergadgets_repo_available(self.runner("x:\n  Installed: (none)\n  Candidate: 1.2\n")))

    def test_add_apps_skips_the_hackergadgets_packages_without_the_repo(self):
        installs = []
        with mock.patch.object(a.os, "geteuid", return_value=0), \
             mock.patch.object(a, "draw_header"), \
             mock.patch.object(a.subprocess, "call", return_value=0), \
             mock.patch.object(a, "hackergadgets_repo_available", return_value=False), \
             mock.patch.object(a, "read_os_release", return_value=KALI), \
             mock.patch.object(a, "apt_install", side_effect=lambda pkgs, **kw: installs.append(pkgs) or []), \
             mock.patch.object(a.GpioController, "set_feature") as rails, \
             mock.patch("builtins.print") as out:
            self.assertEqual(a.add_apps(), 0)
        self.assertEqual(installs, [])
        rails.assert_not_called()
        said = " ".join(str(c.args[0]) for c in out.call_args_list if c.args)
        self.assertIn("HackerGadgets apt source is not configured on Kali", said)
        for pkg in a.HACKERGADGETS_PACKAGES:
            self.assertIn(pkg, said)


class GpioFallbackTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        patches = [mock.patch.object(a.subprocess, "call", side_effect=lambda argv, **kw: self.calls.append(argv) or 0),
                   mock.patch.object(a, "mark_rails_changed", return_value=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def which(self, *present):
        return mock.patch.object(a.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name in present else None)

    def test_pinctrl_is_used_when_present(self):
        with self.which("pinctrl", "gpioset"):
            a.GpioController.set_gpio(27, True)
        self.assertEqual(self.calls, [["pinctrl", "set", "27", "op", "dh"]])

    def test_gpioset_v2_when_pinctrl_is_absent(self):
        with self.which("gpioset"), mock.patch.object(a.GpioController, "run", return_value="gpioset (libgpiod) v2.1.3"):
            a.GpioController.set_gpio(27, False)
        self.assertEqual(self.calls, [["gpioset", "-t0", "-c", "gpiochip0", "27=0"]])

    def test_gpioset_v1_when_pinctrl_is_absent(self):
        with self.which("gpioset"), mock.patch.object(a.GpioController, "run", return_value="gpioset (libgpiod) v1.6.3"):
            a.GpioController.set_gpio(27, True)
        self.assertEqual(self.calls, [["gpioset", "gpiochip0", "27=1"]])

    def test_neither_tool_gives_a_hint(self):
        with self.which(), mock.patch("builtins.print") as out:
            a.GpioController.set_gpio(27, True)
        self.assertIn("gpiod", str(out.call_args_list))

    def test_gpioget_v2_reads_without_reconfiguring(self):
        seen = []

        def run(argv):
            seen.append(argv)
            return "gpioget v2.1" if "--version" in argv else '"27"=active'
        with self.which("gpioset", "gpioget"), mock.patch.object(a.GpioController, "run", side_effect=run):
            self.assertEqual(a.GpioController.get_pin_state(27), (True, "gpiod"))
        self.assertIn(["gpioget", "--as-is", "-c", "gpiochip0", "27"], seen)

    def test_gpiod_v1_leaves_the_state_unknown(self):
        with self.which("gpioset"), mock.patch.object(a.GpioController, "run", return_value="v1.6.3"):
            self.assertEqual(a.GpioController.get_pin_state(27), (False, "unknown"))


class BootFileTests(unittest.TestCase):
    def test_prefers_boot_firmware(self):
        self.assertEqual(a.boot_file("config.txt", lambda p: True), "/boot/firmware/config.txt")

    def test_falls_back_to_boot(self):
        self.assertEqual(a.boot_file("cmdline.txt", lambda p: p == "/boot/cmdline.txt"), "/boot/cmdline.txt")

    def test_defaults_to_boot_firmware(self):
        self.assertEqual(a.boot_file("config.txt", lambda p: False), "/boot/firmware/config.txt")


class RpiEepromTests(unittest.TestCase):
    def test_kali_says_not_available(self):
        hint = a.rpi_eeprom_hint("Try: sudo apt install rpi-eeprom", KALI, which=lambda n: None)
        self.assertEqual(hint, a.RPI_EEPROM_UNAVAILABLE)
        self.assertNotIn("apt install", hint)

    def test_pi_os_keeps_the_install_hint(self):
        self.assertEqual(a.rpi_eeprom_hint("Try: x", {"ID": "raspbian"}, which=lambda n: None), "Try: x")

    def test_installed_tool_keeps_the_hint(self):
        self.assertEqual(a.rpi_eeprom_hint("Try: x", KALI, which=lambda n: "/usr/bin/" + n), "Try: x")

    def test_fix_is_not_applicable_without_rpi_eeprom(self):
        f = a.fix_eeprom_poweroff(None, available=False)
        self.assertEqual(f.state, "n-a")
        self.assertIn("not available on this distro", f.detail)

    def test_set_boot_order_on_kali(self):
        with mock.patch.object(a, "have_rpi_eeprom_config", return_value=False), \
             mock.patch.object(a.shutil, "which", return_value=None), \
             mock.patch.object(a, "read_os_release", return_value=KALI), \
             mock.patch("builtins.print") as out:
            self.assertEqual(a.set_boot_order(a.SD_FIRST_BOOT_ORDER), 1)
        self.assertIn(a.RPI_EEPROM_UNAVAILABLE, str(out.call_args_list))


class BootstrapInstallTests(unittest.TestCase):
    def test_apt_is_preferred(self):
        argv = bootstrap.install_argv("python3-numpy", ["numpy"], which=lambda n: "/usr/bin/apt-get")
        self.assertEqual(argv, ["sudo", "/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get", "install", "-y", "python3-numpy"])

    def test_noninteractive_without_sudo_is_scoped_to_apt(self):
        argv = bootstrap.install_argv("python3-textual", ["textual"], which=lambda n: "/usr/bin/apt-get", sudo=False)
        self.assertEqual(argv, ["/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get", "install", "-y", "python3-textual"])
        self.assertEqual(bootstrap.install_argv(None, ["textual"]), ["pip3", "install", "--user", "textual"])

    def test_declined_install_and_eof_do_not_run_apt(self):
        for answer in ("n", EOFError()):
            with mock.patch.dict("sys.modules", {"numpy": None}), mock.patch("builtins.print"), mock.patch(
                    "builtins.input", side_effect=[answer]), mock.patch.object(bootstrap.subprocess, "run") as run:
                with self.assertRaises(SystemExit):
                    bootstrap._ensure_numpy_import()
                run.assert_not_called()

    def test_pip_user_without_apt_and_never_break_system_packages(self):
        argv = bootstrap.install_argv("python3-numpy", ["numpy"], which=lambda n: None)
        self.assertEqual(argv, ["pip3", "install", "--user", "numpy"])
        self.assertNotIn("--break-system-packages", bootstrap.manual_hint("python3-textual", ["textual"]))

    def test_source_never_passes_break_system_packages(self):
        src = open(bootstrap.__file__).read()
        self.assertNotIn('"--break-system-packages"', src)

    def test_numpy_prompt_runs_apt(self):
        ran = []
        real_import = __import__

        def no_numpy(name, *args, **kw):
            if name == "numpy":
                raise ImportError("no numpy")
            return real_import(name, *args, **kw)
        with mock.patch("builtins.__import__", side_effect=no_numpy), \
             mock.patch("builtins.input", return_value="y"), \
             mock.patch("builtins.print"), \
             mock.patch.object(bootstrap.shutil, "which", return_value="/usr/bin/apt-get"), \
             mock.patch.object(bootstrap.subprocess, "run",
                               side_effect=lambda argv, **kw: ran.append(argv) or subprocess.CompletedProcess(argv, 1)), \
             self.assertRaises(SystemExit):
            bootstrap._ensure_numpy_import()
        self.assertEqual(ran, [["sudo", "/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get", "install", "-y", "python3-numpy"]])


if __name__ == "__main__":
    unittest.main()
