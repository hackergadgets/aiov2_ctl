"""The per-user enabled marker shared by optional features."""
from contextlib import suppress
import os


def enabled(folder, isfile=os.path.isfile):
    return isfile(os.path.join(folder, "enabled"))


def disable(folder):
    with suppress(FileNotFoundError):
        os.remove(os.path.join(folder, "enabled"))
