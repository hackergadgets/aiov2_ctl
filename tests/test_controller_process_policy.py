"""The installed single-file controller must preserve bounded synchronous calls."""

import ast
from pathlib import Path


def test_controller_waits_have_a_timeout_and_explicit_exit_handling():
    source = Path(__file__).resolve().parents[1] / "aiov2_ctl.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        module = node.func.value
        if not isinstance(module, ast.Name) or module.id != "subprocess":
            continue
        name = node.func.attr
        if name in {"call", "check_call", "check_output"}:
            problems.append((node.lineno, name))
        elif name == "run":
            keywords = {kw.arg: kw.value for kw in node.keywords}
            timeout = keywords.get("timeout")
            if timeout is None or isinstance(timeout, ast.Constant) and timeout.value is None:
                problems.append((node.lineno, "missing timeout"))
            if "check" not in keywords:
                problems.append((node.lineno, "missing check"))
    assert not problems
