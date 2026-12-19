"""Only synthetic files and a fake transport, including failure cases."""
import json
import os
from unittest.mock import MagicMock

import pytest

from ops_gui import chat_remote as chat

URL = "https://chat.example.test/v1/chat/completions"
MODEL = "org/model-v2.5:tiny"


@pytest.fixture(autouse=True)
def connection(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(chat.http.client, "HTTPSConnection", factory)
    response = factory.return_value.getresponse.return_value.__enter__.return_value
    response.length = 0
    response.status = 200
    response.read.return_value = b'{"choices":[{"message":{"role":"assistant","content":"Hi"}}]}'
    return factory, response


def test_listing_and_validation(tmp_path, connection):
    good = tmp_path / "one.remote.json"
    data = {"endpoint": "HTTPS://Chat.Example.Test:443/v1/chat/completions", "model": MODEL}
    good.write_text(json.dumps(data))
    assert chat.profile(good) == dict(data, endpoint=URL)
    (tmp_path / "extra.remote.json").write_text(json.dumps(dict(data, token="secret")))
    (tmp_path / "duplicate.remote.json").write_text('{"model":"a",' + json.dumps(data)[1:])
    (tmp_path / "wrong.json").write_bytes(good.read_bytes())
    (tmp_path / "link.remote.json").symlink_to(good)
    (tmp_path / "large.remote.json").write_text(" " * 4096 + json.dumps(data))
    (tmp_path / "nested.remote.json").write_bytes(b"[" * 3000)
    (tmp_path / "bad.remote.json").write_bytes(b"\xff")
    os.mkfifo(tmp_path / "pipe.remote.json")
    assert chat.profiles(tmp_path) == [good]
    assert chat.profiles(tmp_path / "missing") == []
    connection[0].assert_not_called()


@pytest.mark.parametrize("url", [
    URL.replace("https", "http"), URL + "#", URL + "?", URL + "?secret", URL + "\n",
    URL.replace("chat.", "user:pass@chat."), URL.replace("chat.", "chat\\."),
    URL.replace("chat.", "chat.."), URL.replace("v1", ".."), URL.replace("v1", "%2f"),
    URL.replace("v1", "\t"), URL.replace(".test", ".test:0"), URL.replace(".test", ".test:65536"),
    "https:///chat/completions", "https://chat.example.test/v1", None,
])
def test_invalid_endpoints_never_connect(url, tmp_path, connection):
    path = tmp_path / "bad.remote.json"
    path.write_text(json.dumps(dict(endpoint=url, model=MODEL)))
    assert chat.profiles(tmp_path) == []
    with pytest.raises(ValueError):
        chat.reply(url, MODEL, "hello")
    connection[0].assert_not_called()


@pytest.mark.parametrize("model,question", [
    ("", "hello"), ("a\nb", "hello"), (MODEL, " "), (MODEL, "x\0y"),
    (MODEL, "é" * 8193), (MODEL, ["hello"]), (None, "hello"), ("https://bad", "hello"),
])
def test_invalid_payload_never_connects(model, question, connection):
    with pytest.raises(ValueError):
        chat.reply(URL, model, question)
    connection[0].assert_not_called()


def test_single_post_no_credentials_or_history(connection, monkeypatch):
    factory, response = connection
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy.invalid")
    assert chat.reply("https://[::1]:8443/chat/completions", MODEL, "Hello\nworld") == "Hi"
    factory.assert_called_once_with("::1", 8443, timeout=30)
    conn = factory.return_value
    conn.request.assert_called_once()
    method, path, body, headers = conn.request.call_args.args
    assert (method, path) == ("POST", "/chat/completions")
    assert headers == {"Content-Type": "application/json", "Connection": "close"}
    assert json.loads(body) == {"model": MODEL, "messages": [{"role": "user", "content": "Hello\nworld"}]}
    response.read.assert_called_once_with(262145)
    conn.close.assert_called_once()


@pytest.mark.parametrize("fault", [302, 401, 500, "timeout", "large", "truncated", "tools", "empty"])
def test_failure_is_private_and_never_retried(connection, fault):
    factory, response = connection
    if isinstance(fault, int):
        response.status = fault
    elif fault == "timeout":
        response.read.side_effect = TimeoutError("private")
    elif fault == "large":
        response.read.return_value += b" " * 262144
    elif fault == "truncated":
        response.length = 1
    elif fault == "tools":
        response.read.return_value = response.read.return_value.replace(b'"Hi"', b'"Hi","tool_calls":[{}]')
    else:
        response.read.return_value = b""
    with pytest.raises(RuntimeError) as exc:
        chat.reply(URL, MODEL, "private")
    assert "private" not in str(exc.value)
    factory.assert_called_once()
    factory.return_value.request.assert_called_once()
    factory.return_value.close.assert_called_once()
    if isinstance(fault, int):
        response.read.assert_not_called()
