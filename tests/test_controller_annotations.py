"""Every controller function states its types, and each stated type can be resolved."""
import ast
import inspect
import typing
from pathlib import Path

import aiov2_ctl

SOURCE = Path(__file__).resolve().parents[1] / "aio_controller"


def unannotated(source):
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            given = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
            if node.returns is None or any(a and a.annotation is None and a.arg not in ("self", "cls") for a in given):
                found.append(node.name)
    return found


def test_a_missing_annotation_is_noticed():
    source = "def a(x) -> int: ...\ndef b(): ...\ndef c(*rest) -> None: ...\ndef d(x: int) -> int: ...\n"
    assert unannotated(source) == ["a", "b", "c"]


def test_every_controller_function_is_annotated():
    missing = {path.name: unannotated(path.read_text(encoding="utf-8")) for path in sorted(SOURCE.glob("*.py"))}
    assert {name: found for name, found in missing.items() if found} == {}


def test_controller_annotations_resolve():
    own = [obj for obj in vars(aiov2_ctl).values() if getattr(obj, "__module__", None) == aiov2_ctl.__name__]
    checked = 0
    for obj in own:
        members = [obj] if inspect.isfunction(obj) else vars(obj).values() if inspect.isclass(obj) else []
        for member in members:
            function = inspect.unwrap(getattr(member, "__func__", member)) if callable(member) else None
            if inspect.isfunction(function) and function.__module__ == aiov2_ctl.__name__:
                try:
                    typing.get_type_hints(function)
                except NameError as exc:      # PyQt6 is optional, so its names are only there for a type checker
                    assert exc.name.startswith("Q"), f"{function.__qualname__}: {exc}"
                checked += 1
    assert checked > 1000
