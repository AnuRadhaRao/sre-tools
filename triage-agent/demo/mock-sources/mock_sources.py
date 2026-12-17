"""Stand-in for the team chat, the on-call schedule and the customer ticket system.

GET /chat?service=&minutes=     channel messages about a service from the last N minutes
GET /tickets?service=&minutes=  open customer tickets for a service from the last N minutes
GET /tickets/resolved?service=&days=&alert=
                                tickets for a service closed in the last N days, with how
                                they were fixed: those raised by `alert` first, then the
                                rest, each most recently closed first
GET /oncall?service=            who is on call for a service
POST /chat                      post {"service", "channel", "author", "text"}, plus
                                "thread": <id> to reply in a thread; answers the new id
GET /chat/thread?id=            a posted message and its replies, oldest reply first
GET /healthz                    200 while the process is serving

The data is made up and comes from seed.json. Its times are minutes before now,
so the demo always has recent messages and tickets, however long ago it was
built. `minutes` defaults to 60. Thread replies stay in their thread, out of
GET /chat, like in a real chat. Posts are kept in memory only, so a restart
goes back to the seed.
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
MAX_BODY_BYTES = 16_000
MAX_POSTED = 1000
POST_FIELDS = ("service", "channel", "author", "text")


def load_seed(path: Path = SEED) -> dict:
    data = json.loads(path.read_text())
    for kind in ("chat", "tickets"):
        if not isinstance(data.get(kind), list):
            raise ValueError(f"{path} needs a list called {kind!r}")
    if not isinstance(data.get("oncall"), dict):
        raise ValueError(f"{path} needs an object called 'oncall', service -> engineer")
    return data


def _when(item: dict, now: datetime) -> datetime:
    # Seed items are relative to now; posted ones carry the time they arrived.
    if "posted_at" in item:
        return item["posted_at"]
    return now - timedelta(minutes=item["minutes_ago"])


def select(items: list, service: str, minutes: int, now: datetime, open_only=False) -> list:
    """Items for one service from the last `minutes`, newest first, with real timestamps."""
    found = []
    for item in sorted(items, key=lambda i: _when(i, now), reverse=True):
        at = _when(item, now)
        if item["service"] != service or now - at > timedelta(minutes=minutes):
            continue
        if open_only and item.get("status") != "open":
            continue
        out = {k: v for k, v in item.items() if k not in ("service", "minutes_ago", "posted_at")}
        out["at"] = at.isoformat(timespec="seconds")
        found.append(out)
    return found


def resolved(tickets: list, service: str, days: int, now: datetime, alert: str = "") -> list:
    """Closed tickets for one service from the last `days`: those raised by `alert`
    first, then the rest, each group most recently closed first."""
    found = []

    def order(t):
        return (not alert or t.get("alert") != alert, t.get("closed_days_ago", 0))

    for t in sorted(tickets, key=order):
        if t["service"] != service or t.get("status") != "closed":
            continue
        if t.get("closed_days_ago", 0) > days or not t.get("resolution"):
            continue
        closed = now - timedelta(days=t["closed_days_ago"])
        found.append(
            {
                "id": t["id"],
                "alert": t.get("alert"),
                "title": t["title"],
                "resolution": t["resolution"],
                "closed_at": closed.isoformat(timespec="seconds"),
            }
        )
    return found


def parse_post(raw: bytes) -> dict:
    """A posted chat message, or ValueError saying what is wrong with it."""
    body = json.loads(raw or b"null")
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    message = {}
    for name in POST_FIELDS:
        value = body.get(name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name!r} must be a non-empty string")
        message[name] = value
    thread = body.get("thread")
    if thread is not None and not isinstance(thread, str):
        raise ValueError("'thread' must be a message id")
    if thread:
        message["thread"] = thread
    return message


def make_server(port: int, data: dict, clock=lambda: datetime.now(UTC)) -> ThreadingHTTPServer:
    chat = list(data["chat"])  # channel messages: the seed, then posted ones
    threads = {}  # posted message id -> its replies
    lock = threading.Lock()

    def stamp(message: dict) -> dict:
        out = {k: v for k, v in message.items() if k not in ("posted_at", "thread")}
        out["at"] = message["posted_at"].isoformat(timespec="seconds")
        return out

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path == "/healthz":
                return self._send(200, {"status": "ok"})
            if url.path == "/oncall":
                service = query.get("service", [""])[0]
                if service not in data["oncall"]:
                    return self._send(404, {"error": f"no on-call engineer for {service!r}"})
                return self._send(200, {"service": service, "engineer": data["oncall"][service]})
            if url.path == "/chat/thread":
                return self._thread(query.get("id", [""])[0])
            if url.path == "/tickets/resolved":
                return self._resolved(query)
            if url.path not in ("/chat", "/tickets"):
                return self._send(404, {"error": "not found"})
            service = query.get("service", [""])[0]
            try:
                minutes = int(query.get("minutes", ["60"])[0])
            except ValueError:
                minutes = -1
            if not service or not 0 < minutes <= 1440:
                return self._send(400, {"error": "pass ?service= and ?minutes= between 1 and 1440"})
            if url.path == "/chat":
                with lock:
                    messages = list(chat)
                body = {"messages": select(messages, service, minutes, clock())}
            else:
                body = {"tickets": select(data["tickets"], service, minutes, clock(), True)}
            self._send(200, body)

        def _resolved(self, query):
            service = query.get("service", [""])[0]
            try:
                days = int(query.get("days", ["120"])[0])
            except ValueError:
                days = -1
            if not service or not 0 < days <= 365:
                return self._send(400, {"error": "pass ?service= and ?days= between 1 and 365"})
            alert = query.get("alert", [""])[0]
            body = {"tickets": resolved(data["tickets"], service, days, clock(), alert)}
            self._send(200, body)

        def _thread(self, message_id):
            with lock:
                root = next((m for m in chat if m.get("id") == message_id), None)
                replies = list(threads.get(message_id, []))
            if root is None:
                return self._send(404, {"error": f"no message {message_id!r}"})
            self._send(200, {"root": stamp(root), "replies": [stamp(r) for r in replies]})

        def do_POST(self):
            if urlsplit(self.path).path != "/chat":
                return self._send(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length", 0))
            if length > MAX_BODY_BYTES:
                return self._send(413, {"error": "body too large"})
            try:
                message = parse_post(self.rfile.read(length))
            except ValueError as exc:  # JSONDecodeError is a ValueError too
                return self._send(400, {"error": str(exc)})
            message["posted_at"] = clock()
            with lock:
                if len(threads) + sum(map(len, threads.values())) >= MAX_POSTED:
                    return self._send(507, {"error": "message limit reached, restart to reset"})
                thread = message.get("thread")
                if thread and thread not in threads:
                    return self._send(404, {"error": f"no thread {thread!r}"})
                message["id"] = f"m{len(threads) + sum(map(len, threads.values())) + 1}"
                if thread:
                    threads[thread].append(message)
                else:
                    chat.append(message)
                    threads[message["id"]] = []
            self._send(201, {"id": message["id"], "at": stamp(message)["at"]})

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
