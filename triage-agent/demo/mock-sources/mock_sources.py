"""Stand-in for the team chat and the customer ticket system, with made-up data.

GET /chat?service=&minutes=     chat messages about a service from the last N minutes
GET /tickets?service=&minutes=  open customer tickets for a service from the last N minutes
GET /healthz                    200 while the process is serving

The data comes from seed.json. Its times are minutes before now, so the demo
always has recent messages and tickets, however long ago it was built.
`minutes` defaults to 60.
"""

import json
import os
import signal
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SEED = Path(__file__).with_name("seed.json")


def load_seed(path: Path = SEED) -> dict:
    data = json.loads(path.read_text())
    for kind in ("chat", "tickets"):
        if not isinstance(data.get(kind), list):
            raise ValueError(f"{path} needs a list called {kind!r}")
    return data


def select(items: list, service: str, minutes: int, now: datetime, open_only=False) -> list:
    """Items for one service from the last `minutes`, newest first, with real timestamps."""
    found = []
    for item in sorted(items, key=lambda i: i["minutes_ago"]):
        if item["service"] != service or item["minutes_ago"] > minutes:
            continue
        if open_only and item.get("status") != "open":
            continue
        out = {k: v for k, v in item.items() if k not in ("service", "minutes_ago")}
        at = now - timedelta(minutes=item["minutes_ago"])
        out["at"] = at.isoformat(timespec="seconds")
        found.append(out)
    return found


def make_server(port: int, data: dict, clock=lambda: datetime.now(UTC)) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/healthz":
                return self._send(200, {"status": "ok"})
            if url.path not in ("/chat", "/tickets"):
                return self._send(404, {"error": "not found"})
            query = parse_qs(url.query)
            service = query.get("service", [""])[0]
            try:
                minutes = int(query.get("minutes", ["60"])[0])
            except ValueError:
                minutes = -1
            if not service or not 0 < minutes <= 1440:
                return self._send(400, {"error": "pass ?service= and ?minutes= between 1 and 1440"})
            if url.path == "/chat":
                body = {"messages": select(data["chat"], service, minutes, clock())}
            else:
                body = {"tickets": select(data["tickets"], service, minutes, clock(), True)}
            self._send(200, body)

        def _send(self, code, body):
            payload = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt, *args):
            pass

    # Listen on all interfaces: inside a container that's how other services reach it.
    return ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104


def main() -> None:
    server = make_server(int(os.environ.get("PORT", "8080")), load_seed())
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"mock-sources listening on :{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
