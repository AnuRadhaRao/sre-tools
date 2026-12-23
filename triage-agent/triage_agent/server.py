import json
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .alerts import parse_alertmanager
from .handoff import build_handoff, parse_hours
from .store import Store
from .triage import DEFAULT_SOURCES_TIMEOUT, triage

MAX_BODY_BYTES = 1_000_000


def make_server(
    port: int,
    model,
    store: Store,
    sources: dict | None = None,
    sources_timeout: float = DEFAULT_SOURCES_TIMEOUT,
    notify=None,
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/healthz":
                self._send(200, {"status": "ok"})
            elif self.path == "/triages":
                self._send(200, store.all())
            elif urlsplit(self.path).path == "/handoff":
                query = parse_qs(urlsplit(self.path).query)
                try:
                    hours = parse_hours(query.get("hours", [None])[0])
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                self._send(200, build_handoff(store, hours, datetime.now(timezone.utc)))
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/webhook/alertmanager":
                return self._send(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length", 0))
            if length > MAX_BODY_BYTES:
                return self._send(413, {"error": "body too large"})
            try:
                alerts = parse_alertmanager(json.loads(self.rfile.read(length) or b"null"))
            except (ValueError, json.JSONDecodeError) as exc:
                return self._send(400, {"error": str(exc)})

            results = []
            for alert in alerts:
                if alert.status != "firing":
                    continue  # resolved notifications need no triage
                result = triage(alert, model, sources, sources_timeout).to_dict()
                result["notification"] = self._notify(result, alert)
                store.add(result)
                results.append(result)
            self._send(200, results)

        def _notify(self, result: dict, alert) -> dict | None:
            """Tell on-call about the triage. A failure is logged, never fatal."""
            if notify is None:
                return None
            try:
                return notify(result, alert.labels.get("service") or "unknown")
            except Exception as exc:
                print(f"could not notify on-call about {alert.name}: {exc!r}", flush=True)
                return None

        def _send(self, code, body):
            payload = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt, *args):
            # One line per request on stdout, so `docker logs` shows it.
            print(f"{self.address_string()} {fmt % args}", flush=True)

    # Listen on all interfaces: inside a container that's how a published port reaches the app.
    return ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104
