import threading
from datetime import datetime, timezone

import pytest

from triage_agent import retention
from triage_agent.store import MemoryStore

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def triage(created_at):
    return {"alert": "A", "fingerprint": "f", "created_at": created_at}


@pytest.mark.parametrize(
    ("raw", "days"), [(None, 120), ("", 120), ("120", 120), ("30", 30), ("0", 0)]
)
def test_parse_days(raw, days):
    assert retention.parse_days(raw) == days


@pytest.mark.parametrize("raw", ["ten", "1.5", "-1"])
def test_parse_days_rejects_bad_values(raw):
    with pytest.raises(ValueError, match="TRIAGE_RETENTION_DAYS"):
        retention.parse_days(raw)


def test_purge_once_deletes_only_triages_past_the_cutoff(capsys):
    store = MemoryStore()
    old = triage("2026-08-16T11:59:59+00:00")  # 121 days old
    edge = triage("2026-08-17T12:00:00+00:00")  # exactly 120 days old: kept
    new = triage("2026-12-14T12:00:00+00:00")
    for item in (old, edge, new):
        store.add(item)
    assert retention.purge_once(store, 120, now=NOW) == 1
    assert store.all() == [edge, new]
    assert "deleted 1 triage(s) created before 2026-08-17T12:00:00+00:00" in capsys.readouterr().out


def test_start_purges_right_away_and_stops_when_told():
    store = MemoryStore()
    store.add(triage("2000-01-01T00:00:00+00:00"))
    purged = threading.Event()
    original = store.purge

    def purge(older_than):
        deleted = original(older_than)
        purged.set()
        return deleted

    store.purge = purge
    stop = retention.start(store, 120, every=60)
    assert purged.wait(2)
    assert store.all() == []
    stop.set()


def test_failed_purge_is_logged_and_retried(capsys):
    calls = []

    class Flaky:
        def purge(self, older_than):
            calls.append(older_than)
            if len(calls) == 1:
                raise ConnectionError("db restarting")
            return 0

    stop = retention.start(Flaky(), 120, every=0.05)
    deadline = threading.Event()
    for _ in range(40):
        if len(calls) >= 2:
            break
        deadline.wait(0.05)
    stop.set()
    assert len(calls) >= 2
    assert "purge failed, will retry" in capsys.readouterr().out


def test_zero_days_keeps_everything(capsys):
    assert retention.start(MemoryStore(), 0) is None
    assert "kept forever" in capsys.readouterr().out
