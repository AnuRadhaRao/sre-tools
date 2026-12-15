"""Delete triages older than TRIAGE_RETENTION_DAYS, so the store doesn't grow forever.

The default of 120 days still covers the "seen before" history of an alert
across a major service change. The agent purges once on start and then every
hour, in a background thread. TRIAGE_RETENTION_DAYS=0 keeps triages forever.
"""

import threading
from datetime import datetime, timedelta, timezone

from .store import Store

DEFAULT_RETENTION_DAYS = 120
PURGE_EVERY_SECONDS = 3600


def parse_days(raw: str | None) -> int:
    """The retention setting as whole days; 0 means keep forever."""
    if raw is None or raw.strip() == "":
        return DEFAULT_RETENTION_DAYS
    try:
        days = int(raw)
    except ValueError:
        raise ValueError(f"TRIAGE_RETENTION_DAYS must be a whole number, got {raw!r}") from None
    if days < 0:
        raise ValueError(f"TRIAGE_RETENTION_DAYS can't be negative, got {days}")
    return days


def purge_once(store: Store, days: int, now: datetime | None = None) -> int:
    """Delete triages older than `days`; returns how many were deleted."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    deleted = store.purge(cutoff)
    print(
        f"retention: deleted {deleted} triage(s) created before "
        f"{cutoff.isoformat(timespec='seconds')}",
        flush=True,
    )
    return deleted


def start(store: Store, days: int, every: float = PURGE_EVERY_SECONDS) -> threading.Event | None:
    """Purge now and then every `every` seconds until the returned event is set."""
    if days == 0:
        print("retention: off, triages are kept forever", flush=True)
        return None
    stop = threading.Event()

    def loop():
        while True:
            try:
                purge_once(store, days)
            except Exception as exc:  # a failed purge must never stop the agent
                print(f"retention: purge failed, will retry: {exc!r}", flush=True)
            if stop.wait(every):
                return

    threading.Thread(target=loop, name="retention", daemon=True).start()
    return stop
