"""Recent chat messages, open customer tickets and resolved tickets for an alert's service.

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

    def params(self) -> dict:
        return {"minutes": self.minutes}

    def fetch(self, service: str, **extra) -> dict:
        query = urllib.parse.urlencode({"service": service, **self.params(), **extra})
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


class ResolvedTickets(_Lookup):
    """Tickets for the service closed in the last `days`, with how each was fixed.

    Tickets raised by the same alert come first: their fix is the one most likely
    to apply again, so only such a ticket becomes `fixed_before`.
    """

    path = "/tickets/resolved"

    def __init__(self, url: str, days: int = 120, limit: int = 3, timeout: float = 3.0):
        super().__init__(url, limit=limit, timeout=timeout)
        self.days = days

    def params(self) -> dict:
        return {"days": self.days}

    def __call__(self, alert: Alert) -> dict:
        service = alert.labels.get("service")
        if not service:
            return {}
        tickets = self.fetch(service, alert=alert.name)["tickets"]
        tickets.sort(key=lambda t: t.get("alert") != alert.name)  # stable: keeps newest first
        tickets = tickets[: self.limit]
        lines = [
            f"{t['id']} (closed {t['closed_at'][:10]}): {t['title']}. Fix: {t['resolution']}"
            for t in tickets
        ]
        same_alert = [
            line for t, line in zip(tickets, lines, strict=True) if t.get("alert") == alert.name
        ]
        return {"resolved_tickets": lines, "fixed_before": same_alert[0] if same_alert else None}
