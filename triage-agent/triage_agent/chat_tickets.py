"""Recent chat messages and open customer tickets for an alert's service.

Both come from HTTP APIs that take `?service=&minutes=` and answer JSON: in
the demo, the mock-sources service stands in for the team chat and the ticket
system. Each is its own source, so one being down doesn't hide the other.
"""

import json
import urllib.parse
import urllib.request

from .alerts import Alert
from .notify import AUTHOR


class _Lookup:
    path = ""

    def __init__(self, url: str, minutes: int = 60, limit: int = 5, timeout: float = 3.0):
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise ValueError(f"{type(self).__name__} URL must be http or https, got {url!r}")
        self.url = url.rstrip("/")
        self.minutes = minutes
        self.limit = limit
        self.timeout = timeout

    def fetch(self, service: str) -> dict:
        query = urllib.parse.urlencode({"service": service, "minutes": self.minutes})
        # The URL comes from the agent's own config and is checked to be http(s) above.
        with urllib.request.urlopen(  # noqa: S310
            f"{self.url}{self.path}?{query}", timeout=self.timeout
        ) as resp:
            return json.load(resp)


class Chat(_Lookup):
    """The latest chat messages about the service, newest first, minus the agent's own."""

    path = "/chat"

    def __call__(self, alert: Alert) -> dict:
        service = alert.labels.get("service")
        if not service:
            return {}
        messages = [m for m in self.fetch(service)["messages"] if m.get("author") != AUTHOR]
        messages = messages[: self.limit]
        return {"chat": [f"{m['channel']} {m['author']}: {m['text']}" for m in messages]}


class Tickets(_Lookup):
    """Open customer tickets for the service, newest first."""

    path = "/tickets"

    def __call__(self, alert: Alert) -> dict:
        service = alert.labels.get("service")
        if not service:
            return {}
        tickets = self.fetch(service)["tickets"]
        # All of them count towards impact; only the newest few are listed.
        return {
            "tickets": [f"{t['id']}: {t['title']}" for t in tickets][: self.limit],
            "ticket_count": len(tickets),
        }
