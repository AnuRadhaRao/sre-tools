"""Where triages are kept: in memory by default, or in Postgres when DATABASE_URL is set."""

import json
import threading
from datetime import datetime
from importlib import resources
from typing import Protocol


class Store(Protocol):
    def purge(self, older_than: datetime) -> int: ...
    def add(self, item: dict) -> None: ...
    def all(self) -> list[dict]: ...
    def recent(self, alert: str, limit: int) -> list[dict]: ...
    def since(self, start: datetime) -> list[dict]: ...


class MemoryStore:
    """Triages in process memory. Lost on restart; fine for tests and a quick local run."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: list[dict] = []

    def purge(self, older_than: datetime) -> int:
        """Delete triages created before `older_than`; returns how many went."""
        with self._lock:
            kept = [t for t in self._items if datetime.fromisoformat(t["created_at"]) >= older_than]
            deleted = len(self._items) - len(kept)
            self._items = kept
        return deleted

    def add(self, item: dict) -> None:
        with self._lock:
            self._items.append(item)

    def all(self) -> list[dict]:
        with self._lock:
            return list(self._items)

    def recent(self, alert: str, limit: int) -> list[dict]:
        """The latest triages of one alert, newest first."""
        with self._lock:
            found = [t for t in self._items if t["alert"] == alert]
        return sorted(found, key=lambda t: t["created_at"], reverse=True)[:limit]

    def since(self, start: datetime) -> list[dict]:
        """Triages created at or after `start`, oldest first."""
        with self._lock:
            found = [t for t in self._items if datetime.fromisoformat(t["created_at"]) >= start]
        return sorted(found, key=lambda t: t["created_at"])


class PostgresStore:
    """Triages in a `triages` table. The full triage is kept as JSONB next to the
    columns worth filtering on, so new triage fields need no schema change."""

    def __init__(self, dsn: str):
        import psycopg  # only needed when a database is configured

        self._psycopg = psycopg
        self._dsn = dsn

    def _connect(self):
        return self._psycopg.connect(self._dsn, connect_timeout=5)

    def migrate(self) -> None:
        """Create the schema if it isn't there yet. Safe to run on every start."""
        schema = resources.files(__package__).joinpath("schema.sql").read_text()
        with self._connect() as conn:
            conn.execute(schema)

    def purge(self, older_than: datetime) -> int:
        """Delete triages created before `older_than`; returns how many went."""
        with self._connect() as conn:
            return conn.execute("DELETE FROM triages WHERE created_at < %s", (older_than,)).rowcount

    def add(self, item: dict) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO triages (alert, fingerprint, severity, created_at, body)"
                " VALUES (%s, %s, %s, %s, %s)",
                (
                    item["alert"],
                    item["fingerprint"],
                    item["severity"],
                    item["created_at"],
                    json.dumps(item),
                ),
            )

    def all(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT body FROM triages ORDER BY id").fetchall()
        return [row[0] for row in rows]

    def recent(self, alert: str, limit: int) -> list[dict]:
        """The latest triages of one alert, newest first (served by the alert, created_at index)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT body FROM triages WHERE alert = %s"
                " ORDER BY created_at DESC, id DESC LIMIT %s",
                (alert, limit),
            ).fetchall()
        return [row[0] for row in rows]

    def since(self, start: datetime) -> list[dict]:
        """Triages created at or after `start`, oldest first (served by the created_at index)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT body FROM triages WHERE created_at >= %s ORDER BY created_at, id",
                (start,),
            ).fetchall()
        return [row[0] for row in rows]
