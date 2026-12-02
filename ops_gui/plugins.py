"""Minimum supported API for explicitly registered read-only tools and panels.

Plugins are trusted Python code. This API does not load files or sandbox a plugin.
"""
from dataclasses import dataclass
from math import isfinite
import re
from types import MappingProxyType
from typing import Callable, Mapping

from . import pixel

API_VERSION = 1
READINGS = MappingProxyType({
    "sdr_noise_floor_db": "SDR noise floor in dB",
    "gps_satellites": "GPS satellite count",
    "wifi_networks": "Wi-Fi network count",
    "bluetooth_devices": "Bluetooth device count",
    "mesh_nodes": "Mesh node count",
})
_ID = re.compile(r"[a-z][a-z0-9-]{0,47}")


class PluginError(RuntimeError):
    """A registered plugin failed at a lifecycle or rendering boundary."""


def _plain_text(value, limit):
    if isinstance(value, str) and 0 < len(value.strip()) <= limit and value.isprintable():
        return value.strip()
    raise ValueError("Expected a short, plain-text label.")


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    really: str
    reads: tuple[str, ...] = ()
    api: int = API_VERSION

    def __post_init__(self):
        if type(self.api) is not int or self.api != API_VERSION:
            raise ValueError("Unsupported AIO plugin API version.")
        if not isinstance(self.id, str) or not _ID.fullmatch(self.id):
            raise ValueError("Invalid AIO plugin ID.")
        object.__setattr__(self, "name", _plain_text(self.name, 80))
        object.__setattr__(self, "really", _plain_text(self.really, 240))
        if not isinstance(self.reads, (list, tuple)) or any(
                not isinstance(key, str) or key not in READINGS for key in self.reads):
            raise ValueError("Declare only the supported read-only readings.")
        object.__setattr__(self, "reads", tuple(dict.fromkeys(self.reads)))


@dataclass(frozen=True)
class Drawing:
    """Plain drawing values, without handles to the app, a widget or an engine."""

    palette: Mapping[str, str]
    spark_columns = staticmethod(pixel.spark_columns)
    nearest_size = staticmethod(pixel.nearest_size)


@dataclass(frozen=True)
class Panel:
    """The plugin-facing readout and optional plot columns from Drawing.spark_columns."""

    readout: str
    columns: tuple[tuple[int, int], ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "readout", _plain_text(self.readout, 160))
        if not isinstance(self.columns, (list, tuple)) or len(self.columns) > 512:
            raise ValueError("Expected at most 512 plot columns.")
        columns = []
        for column in self.columns:
            if (not isinstance(column, (list, tuple)) or len(column) != 2
                    or any(type(value) is not int or not 0 <= value <= 4096 for value in column)):
                raise ValueError("Expected non-negative pixel coordinates.")
            columns.append(tuple(column))
        object.__setattr__(self, "columns", tuple(columns))


@dataclass(frozen=True)
class Frame:
    """The plugin's panel with the host-provided title and caption."""

    name: str
    panel: Panel
    really: str


@dataclass(frozen=True)
class _Registration:
    manifest: Manifest
    draw: Callable
    start: Callable | None
    stop: Callable | None


class Session:
    def __init__(self, tool: _Registration):
        self._tool = tool
        self._closed = False
        self._call("start", tool.start)

    def _call(self, phase, handler, *args):
        if handler is not None:
            try:
                return handler(*args)
            except Exception as error:
                raise PluginError(f"{self._tool.manifest.id}: {phase} failed.") from error

    def render(self, supplied: Mapping[str, int | float | None], theme: str) -> Frame:
        """Render the declared scalar readings already collected by the host."""
        if self._closed:
            raise PluginError("The plugin session is closed.")
        manifest = self._tool.manifest
        readings = {}
        for key in manifest.reads:
            value = supplied.get(key)
            if type(value) is int or type(value) is float and isfinite(value):
                readings[key] = value
            else:
                readings[key] = None
        drawing = Drawing(MappingProxyType(dict(pixel.palette(theme))))
        panel = self._call("draw", self._tool.draw, MappingProxyType(readings), drawing)
        if not isinstance(panel, Panel):
            raise PluginError(f"{manifest.id}: draw must return a Panel.")
        return Frame(manifest.name, panel, f"Really: {manifest.really}")

    def close(self):
        if not self._closed:
            self._closed = True
            self._call("stop", self._tool.stop)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Registry:
    """The host explicitly registers trusted Python callables it chooses."""

    def __init__(self):
        self._tools: dict[str, _Registration] = {}

    def register(self, manifest: Manifest, *, draw: Callable,
                 start: Callable | None = None, stop: Callable | None = None):
        if not isinstance(manifest, Manifest):
            raise TypeError("AIO tools need a validated manifest.")
        if manifest.id in self._tools:
            raise ValueError(f"An AIO plugin is already registered as {manifest.id}.")
        if not callable(draw) or any(callback is not None and not callable(callback)
                                     for callback in (start, stop)):
            raise TypeError("AIO plugin lifecycle and drawing handlers must be callable.")
        self._tools[manifest.id] = _Registration(manifest, draw, start, stop)

    def manifests(self) -> tuple[Manifest, ...]:
        return tuple(tool.manifest for tool in self._tools.values())

    def open(self, identifier: str) -> Session:
        return Session(self._tools[identifier])
