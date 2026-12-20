"""Real TLS handshake on IPv4 loopback with throwaway trust and synthetic text."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import shutil
import ssl
import subprocess
import threading

import pytest

from ops_gui import chat_remote


def test_reply_requires_trusted_https(tmp_path, monkeypatch):
    openssl = shutil.which("openssl")
    if not openssl or not hasattr(ssl, "PROTOCOL_TLS_SERVER"):
        pytest.skip("TLS fixture needs OpenSSL with server support")
    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    trust = tmp_path / "empty"
    trust.mkdir()
    monkeypatch.setenv("SSL_CERT_DIR", str(trust))
    monkeypatch.setenv("SSL_CERT_FILE", str(trust / "absent.pem"))
    cert, key = tmp_path / "loopback.pem", tmp_path / "key.pem"
    try:
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=loopback", "-addext", "subjectAltName=IP:127.0.0.1",
             "-addext", "basicConstraints=critical,CA:FALSE", "-keyout", str(key), "-out", str(cert)],
            cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        pytest.skip("Cannot generate the temporary loopback certificate")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, json.loads(body), self.headers))
            payload = b'{"choices":[{"message":{"role":"assistant","content":"fixture reply"}}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    class Loopback(HTTPServer):
        # Avoid HTTPServer's reverse lookup of the bound address.
        def server_bind(self):
            self.socket.bind(self.server_address)
            self.server_address = self.socket.getsockname()

        def get_request(self):
            sock, address = super().get_request()
            sock.settimeout(5)
            return context.wrap_socket(sock, server_side=True), address

    try:
        server = Loopback(("127.0.0.1", 0), Handler)
    except OSError:
        pytest.skip("IPv4 loopback is unavailable")
    with server:
        endpoint = f"https://127.0.0.1:{server.server_address[1]}/v1/chat/completions"
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            with pytest.raises(RuntimeError) as error:
                chat_remote.reply(endpoint, "fixture", "untrusted question")
            assert isinstance(error.value.__context__, ssl.SSLCertVerificationError)
            assert not requests
            monkeypatch.setenv("SSL_CERT_FILE", str(cert))
            assert chat_remote.reply(endpoint, "fixture", "trusted question") == "fixture reply"
        finally:
            server.shutdown()
            thread.join(timeout=6)
    assert not thread.is_alive()
    (path, body, headers), = requests
    assert path == "/v1/chat/completions"
    assert body == {"model": "fixture", "messages": [{"role": "user", "content": "trusted question"}]}
    assert "Authorization" not in headers and "Cookie" not in headers
