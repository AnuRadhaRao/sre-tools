"""Earlier triages of the same alert, so the on-call engineer sees whether
this has happened before, what was suspected then, and where it was discussed.

They come from the agent's own store, which keeps every triage. The current
triage isn't stored until it's done, so it never shows up as its own history.
"""

from .alerts import Alert
from .store import Store


def describe(past: dict) -> str:
    """One line per earlier triage: when, the likely cause, and its chat thread."""
    line = f"{past['created_at']}: {past['likely_cause']}"
    notification = past.get("notification") or {}
    if notification.get("thread"):
        line += f" (thread {notification['thread']} in {notification['channel']})"
    return line


class PastTriages:
    """The latest earlier triages of the alert, newest first."""

    def __init__(self, store: Store, limit: int = 3):
        self.store = store
        self.limit = limit

    def __call__(self, alert: Alert) -> dict:
        past = self.store.recent(alert.name, self.limit)
        return {"history": [describe(t) for t in past]}
