import os
import uuid
from datetime import datetime, timezone

import pytest

from triage_agent.store import MemoryStore, PostgresStore

# The Postgres case needs a real database. Locally: start one and set TEST_DATABASE_URL
# (see the README). Without it, only the in-memory store is tested, unless
# REQUIRE_DATABASE_TESTS is set (as in CI), which turns the skip into a failure.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


def triage(alert="CheckoutHigh5xxRate"):
    return {
        "alert": alert,
        "fingerprint": uuid.uuid4().hex[:16],
        "severity": "critical",
        "runbook_url": None,
        "impact": "i",
        "likely_cause": "c",
        "top_errors": ["e"],
        "runbook_steps": [],
        "sources_missing": [],
        "model": "rules",
        "created_at": "2026-11-11T22:00:00+00:00",
    }


@pytest.fixture(params=["memory", "postgres"])
def store(request):
    if request.param == "memory":
        return MemoryStore()
    if not TEST_DATABASE_URL:
        if os.environ.get("REQUIRE_DATABASE_TESTS"):
            pytest.fail("REQUIRE_DATABASE_TESTS is set but TEST_DATABASE_URL is not")
        pytest.skip("TEST_DATABASE_URL not set")
    import psycopg

    pg = PostgresStore(TEST_DATABASE_URL)
    pg.migrate()
    pg.migrate()  # running it twice must be harmless
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        conn.execute("TRUNCATE triages")
    return pg


def test_store_returns_triages_in_insertion_order(store):
    first, second = triage("A"), triage("B")
    store.add(first)
    store.add(second)
    assert store.all() == [first, second]


def test_purge_deletes_triages_created_before_the_cutoff(store):
    old, new = triage("A"), triage("B")
    old["created_at"] = "2026-08-01T00:00:00+00:00"
    new["created_at"] = "2026-12-01T00:00:00+00:00"
    store.add(old)
    store.add(new)
    cutoff = datetime(2026, 9, 1, tzinfo=timezone.utc)
    assert store.purge(cutoff) == 1
    assert store.all() == [new]
    assert store.purge(cutoff) == 0


def test_since_returns_the_window_oldest_first(store):
    before, late, early = triage("A"), triage("B"), triage("C")
    before["created_at"] = "2026-12-21T09:59:59+00:00"
    late["created_at"] = "2026-12-21T21:00:00+00:00"
    early["created_at"] = "2026-12-21T10:00:00+00:00"
    for t in (before, late, early):
        store.add(t)
    start = datetime(2026, 12, 21, 10, tzinfo=timezone.utc)
    assert [t["alert"] for t in store.since(start)] == ["C", "B"]


def test_empty_store_returns_empty_list(store):
    assert store.all() == []


def test_recent_is_newest_first_for_one_alert_only(store):
    old, new, other = triage("A"), triage("A"), triage("B")
    old["created_at"] = "2026-12-01T10:00:00+00:00"
    new["created_at"] = "2026-12-10T10:00:00+00:00"
    for item in (old, other, new):
        store.add(item)
    assert store.recent("A", 5) == [new, old]
    assert store.recent("A", 1) == [new]
    assert store.recent("missing", 5) == []
