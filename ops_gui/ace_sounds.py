"""Optional, synthesised interface and radar sounds for the local speaker."""

import subprocess
import threading
from functools import lru_cache


@lru_cache(maxsize=5)
def render(name):
    """Return a short mono PCM WAV, or None for an unknown sound."""
    if name == "thock":
        duration, frequency, decay, gain = 0.045, 240, 0.009, 0.12
    elif name == "tick":
        duration, frequency, decay, gain = 0.025, 850, 0.004, 0.07
    else:
        from ops_agent import alert_tones
        return alert_tones.render(name)

    import numpy as np
    from ops_agent.alert_tones import RATE, FULL, edge, wav_bytes

    count = int(duration * RATE)
    t = np.arange(count) / RATE
    # A brief overtone adds the impact of a click to the decaying fundamental.
    signal = np.sin(2 * np.pi * frequency * t)
    signal += 0.25 * np.sin(2 * np.pi * frequency * 2.7 * t)
    signal *= gain * np.exp(-t / decay) * edge(count, int(0.001 * RATE))
    return wav_bytes(np.round(signal * FULL), RATE)


def sound_for(enabled, checkable):
    """Choose the sound for an activation, with silence as the default."""
    if enabled is not True:
        return None
    return "tick" if checkable else "thock"


_playing = threading.Lock()


def _play(name):
    # Drop overlapping sounds so rapid input cannot pile up player processes.
    if not _playing.acquire(blocking=False):
        return

    def work():
        try:
            subprocess.run(["aplay", "-q", "-"], input=render(name),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=2)
        except Exception:
            pass
        finally:
            _playing.release()

    try:
        threading.Thread(target=work, daemon=True).start()
    except Exception:
        _playing.release()


def play_thock():
    _play("thock")


def play_tick():
    _play("tick")


def play_radar(win, name):
    """Use the same setting and speaker as the button sounds."""
    if win.flag("ui_sounds") is True:
        _play(name)


def flock_notice(win, entry):
    """Sound a HIGH match once through the existing notification path."""
    if entry.get("source") == "flock" and entry.get("level") == "hot":
        if win.flag("alert_tones") is not True:  # the existing alert listener already plays this tone
            play_radar(win, "flock")


def install(win):
    """Listen to button activations across the app, including later dialogs and pages."""
    from PyQt6.QtCore import QObject, QEvent, pyqtSlot
    from PyQt6.QtWidgets import QApplication, QAbstractButton

    app = QApplication.instance()
    if app is None or getattr(app, "_ace_sound_filter", None) is not None:
        return

    class SoundFilter(QObject):
        def watch(self, button):
            if isinstance(button, QAbstractButton) and not button.property("_ace_sound_hook"):
                button.clicked.connect(self.clicked)
                button.setProperty("_ace_sound_hook", True)

        @pyqtSlot(bool)
        def clicked(self, checked):
            try:
                # clicked also covers keyboard activation and remains silent on state refreshes.
                name = sound_for(win.flag("ui_sounds"), self.sender().isCheckable())
                if name == "tick":
                    play_tick()
                elif name == "thock":
                    play_thock()
            except Exception:
                pass

        def eventFilter(self, obj, event):
            try:
                if event.type() in (QEvent.Type.Polish, QEvent.Type.Show):
                    self.watch(obj)
            except Exception:
                pass
            return False

    hook = SoundFilter(app)
    for widget in app.allWidgets():
        hook.watch(widget)
    app._ace_sound_filter = hook
    app.installEventFilter(hook)

    from . import radar
    radar.install_sounds(win)
    win.notifier.listeners.append(lambda entry: flock_notice(win, entry))
