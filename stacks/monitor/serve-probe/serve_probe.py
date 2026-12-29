"""Health of services published only through `tailscale serve`, for containers.

Tailscale 1.104 binds serve's listeners to the tailscale0 interface, so a bridge
container on this host gets "connection refused" from them while the services are
fine (docs/monitoring.md). This runs with host networking, makes the
same HTTPS request a browser would, and answers on the LAN IP:

    /health/<name>   200 the service answered, 503 it did not (reason in the body)

Targets are fixed in the compose file. A caller picks a name, never a URL, so
this cannot be used to reach other loopback-only ports.
"""
import http.client
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Below the home dashboard's own 4 s limit, so it receives the reason.
TIMEOUT = 3
# tailscaled answering for a dead backend. Anything else, a login redirect or
# even a 500, is the service itself talking.
GATEWAY_DOWN = {502, 503, 504}


def parse_targets(raw):
    """'name=url name=url' -> {name: url}. Raises on anything malformed."""
    targets = {}
    for item in raw.split():
        name, sep, url = item.partition("=")
        parts = urllib.parse.urlsplit(url)
        if not (name and sep and parts.scheme in ("http", "https") and parts.hostname):
            raise ValueError(f"bad target {item!r}, expected name=http(s)://host/")
        targets[name] = url
    if not targets:
        raise ValueError("TARGETS is empty")
    return targets


def probe(url, timeout=TIMEOUT):
    """GET url once, without following redirects. Returns (up, reason)."""
    parts = urllib.parse.urlsplit(url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("GET", parts.path or "/")
        status = conn.getresponse().status
    except (OSError, http.client.HTTPException) as e:  # includes TLS and timeouts
        return False, f"{type(e).__name__}: {e}"
    finally:
        conn.close()
    if status in GATEWAY_DOWN:
        return False, f"HTTP {status}, the serve proxy has no backend"
    return True, f"HTTP {status}"


class Handler(BaseHTTPRequestHandler):
    targets = {}

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        name = urllib.parse.unquote(path[len("/health/"):]) if path.startswith("/health/") else None
        if name in self.targets:
            up, why = probe(self.targets[name])
        else:
            # 503, not 404: the dashboard reads a 404 as "the service is up",
            # so a typo in its config would show green.
            up, why = False, "unknown target, try /health/<name>"
        data = (why + "\n").encode()
        self.send_response(200 if up else 503)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    Handler.targets = parse_targets(os.environ["TARGETS"])
    address = (os.environ["LISTEN_ADDRESS"], int(os.environ["LISTEN_PORT"]))
    ThreadingHTTPServer(address, Handler).serve_forever()
