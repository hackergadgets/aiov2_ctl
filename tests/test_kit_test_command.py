"""`aiov2_ctl --kit-test` runs under whichever python3 is first on the PATH (#556)."""

def test_the_command_needs_no_qt():
    import subprocess
    import sys
    code = ("import sys; sys.modules['PyQt6'] = None; from ops_gui import kit_test as k; "
            "print(k.command(['all'], ask=lambda m: k.send(m, 'aio_nobody_here')))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert "not running" in done.stdout and done.stdout.strip().endswith("2"), done.stderr[-500:]
