import http.client
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import serve_probe as sp


@pytest.fixture
def serve():
    servers = []

    def start(handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def answering(status):
    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(status)
            self.send_header("Location", "http://127.0.0.1:1/")  # must not be followed
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    return Backend


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("status", [200, 302, 401, 500])
def test_any_answer_from_the_service_is_up(serve, status):
    assert sp.probe(f"http://127.0.0.1:{serve(answering(status))}/") == (True, f"HTTP {status}")


@pytest.mark.parametrize("status", [502, 503, 504])
def test_gateway_error_is_down(serve, status):
    up, why = sp.probe(f"http://127.0.0.1:{serve(answering(status))}/")
    assert not up and str(status) in why


def test_refused_is_down():
    up, why = sp.probe(f"http://127.0.0.1:{closed_port()}/")
    assert not up and why


def test_hung_service_is_down():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()  # accepts, never answers
        up, why = sp.probe(f"http://127.0.0.1:{s.getsockname()[1]}/", timeout=0.2)
    assert not up and "timed out" in why.lower()


def test_failed_tls_is_down(serve):
    up, _ = sp.probe(f"https://127.0.0.1:{serve(answering(200))}/")
    assert not up


def test_health_endpoint(serve, monkeypatch):
    monkeypatch.setattr(sp.Handler, "targets", {
        "good": f"http://127.0.0.1:{serve(answering(302))}/",
        "dead": f"http://127.0.0.1:{closed_port()}/",
    })
    port = serve(sp.Handler)

    def status(path):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", path)
        code = conn.getresponse().status
        conn.close()
        return code

    assert status("/health/good") == 200
    assert status("/health/dead") == 503
    # Never 404: the home dashboard counts that as up.
    assert status("/health/typo") == 503
    assert status("/") == 503


def test_parse_targets():
    assert sp.parse_targets(" a=https://x:1/  b=http://y/ ") == {"a": "https://x:1/", "b": "http://y/"}
    for bad in ("", "a", "a=", "a=ftp://x/", "=http://x/"):
        with pytest.raises(ValueError):
            sp.parse_targets(bad)
