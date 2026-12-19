"""Optional HTTPS chat. The caller confirms each question and displays the reply as plain text."""
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

_PROFILE_LIMIT = 4096
_QUESTION_LIMIT = 16384
_RESPONSE_LIMIT = 262144
_TIMEOUT = 30  # seconds per blocking socket operation


def _endpoint(value: str) -> str:
    if (not isinstance(value, str) or len(value) > 2048 or not value.isascii()
            or not value.isprintable() or any(c in value for c in " ?#@%\\")):
        raise ValueError
    url = urlsplit(value)
    host = url.hostname
    if (url.scheme != "https" or not host or url.netloc.endswith(":") or url.port == 0
            or not re.fullmatch(r"(/[A-Za-z0-9_~-][A-Za-z0-9_.~-]*)*/chat/completions", url.path)):
        raise ValueError
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host)}]"
        if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](:[0-9]+)?", url.netloc):
            raise ValueError
    elif all(c in "0123456789." for c in host):
        host = str(ipaddress.IPv4Address(host))
    elif len(host) > 253 or any(not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", label)
                               for label in host.split(".")):
        raise ValueError
    port = f":{url.port}" if url.port not in (None, 443) else ""
    return f"https://{host}{port}{url.path}"


def _model(value: str) -> str:
    if (not isinstance(value, str) or len(value) > 256
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]*(/[a-zA-Z0-9][a-zA-Z0-9._:-]*)*", value)):
        raise ValueError
    return value


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def profile(path: Path) -> dict[str, str]:
    """Read only a small regular file. Reject ambiguous keys and extra settings."""
    try:
        path = Path(path)
        if (not path.name.endswith(".remote.json") or not path.name.isprintable()
                or path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode)):
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            data = source.read(_PROFILE_LIMIT + 1)
        if len(data) > _PROFILE_LIMIT:
            raise ValueError
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(obj, dict) or set(obj) != {"endpoint", "model"}:
            raise ValueError
        return {"endpoint": _endpoint(obj["endpoint"]), "model": _model(obj["model"])}
    except (OSError, TypeError, ValueError, RecursionError):
        raise ValueError("Invalid HTTPS chat profile.") from None


def profiles(directory: Path) -> list[Path]:
    found = []
    try:
        directory = Path(directory)
        if directory.is_symlink():
            return []
        for path in directory.glob("*.remote.json"):
            try:
                profile(path)
            except ValueError:
                continue
            found.append(path)
    except OSError:
        return []
    return sorted(found)


def reply(endpoint: str, model: str, question: str) -> str:
    """One direct POST, using HTTPSConnection's verified TLS, with no stored state."""
    try:
        url = urlsplit(_endpoint(endpoint))
        model = _model(model)
        if (not isinstance(question, str) or len(question) > _QUESTION_LIMIT or not question.strip()
                or len(question.encode("utf-8")) > _QUESTION_LIMIT
                or re.search(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f]", question)):
            raise ValueError
    except ValueError:
        raise ValueError("Invalid HTTPS endpoint, model or question (maximum 16 KiB).") from None
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": question}]},
                      ensure_ascii=False).encode("utf-8")
    conn = None
    try:
        conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=_TIMEOUT)
        conn.request("POST", url.path, body, {"Content-Type": "application/json", "Connection": "close"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError
            raw = response.read(_RESPONSE_LIMIT + 1)
            if len(raw) > _RESPONSE_LIMIT or response.length:
                raise ValueError
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        message = data["choices"][0]["message"]
        answer = message["content"]
        if (message.get("role") != "assistant" or not isinstance(answer, str) or not answer.strip()
                or message.get("tool_calls") or message.get("function_call")):
            raise ValueError
        if re.search(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", answer):
            raise ValueError
        return answer
    except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError, RecursionError):
        raise RuntimeError("HTTPS chat failed. Check the service and its response.") from None
    finally:
        if conn is not None:
            conn.close()
