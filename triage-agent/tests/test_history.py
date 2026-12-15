from triage_agent.alerts import parse_alertmanager
from triage_agent.history import PastTriages
from triage_agent.model import StubModel
from triage_agent.notify import format_message
from triage_agent.store import MemoryStore
from triage_agent.triage import triage


def past(created_at, cause, thread=None):
    item = {"alert": "CheckoutHigh5xxRate", "created_at": created_at, "likely_cause": cause}
    if thread:
        item["notification"] = {"channel": "#checkout-oncall", "thread": thread, "tagged": "sam"}
    return item


def test_history_lists_earlier_triages_newest_first(alert_payload):
    store = MemoryStore()
    store.add(past("2026-12-01T10:00:00+00:00", "DB pool exhausted"))
    store.add(past("2026-12-10T10:00:00+00:00", "PaymentGatewayTimeout", thread="m1"))
    store.add({**past("2026-12-11T10:00:00+00:00", "x"), "alert": "OtherAlert"})
    alert = parse_alertmanager(alert_payload)[0]
    assert PastTriages(store)(alert) == {
        "history": [
            "2026-12-10T10:00:00+00:00: PaymentGatewayTimeout (thread m1 in #checkout-oncall)",
            "2026-12-01T10:00:00+00:00: DB pool exhausted",
        ]
    }


def test_first_triage_has_no_history_and_second_sees_the_first(alert_payload):
    store = MemoryStore()
    alert = parse_alertmanager(alert_payload)[0]
    sources = {"history": PastTriages(store)}
    first = triage(alert, StubModel(), sources).to_dict()
    assert first["history"] == []
    store.add(first)
    second = triage(alert, StubModel(), sources).to_dict()
    assert second["history"] == [f"{first['created_at']}: {first['likely_cause']}"]


def test_notification_says_it_was_seen_before():
    item = {
        "impact": "i",
        "likely_cause": "c",
        "history": ["2026-12-10T10:00:00+00:00: PaymentGatewayTimeout", "2026-12-01: x"],
    }
    assert format_message(item).splitlines()[-1] == (
        "Seen before: 2026-12-10T10:00:00+00:00: PaymentGatewayTimeout (+1 earlier)"
    )
