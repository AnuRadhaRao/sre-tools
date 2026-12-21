import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

from triage_agent.handoff import build_handoff, parse_hours
from triage_agent.model import RuleModel
from triage_agent.server import make_server
from triage_agent.store import MemoryStore

NOW = datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)


def triage(at, alert="CheckoutHigh5xxRate", fingerprint="f1", **extra):
    return {
        "alert": alert,
        "fingerprint": fingerprint,
        "severity": "critical",
        "likely_cause": "PaymentGatewayTimeout",
        "created_at": f"2026-12-21T{at}:00+00:00",
        "tickets": [],
        "sources_missing": [],
        "fixed_before": None,
        "notification": {"channel": "#checkout-oncall", "thread": "m1", "tagged": "sam"},
        **extra,
    }


def handoff(*triages, hours=12):
    store = MemoryStore()
    for t in triages:
        store.add(t)
    return build_handoff(store, hours, NOW)


def test_same_alert_with_another_fingerprint_is_one_line():
    result = handoff(triage("11:00"), triage("12:00", fingerprint="other"))
    assert [(a["alert"], a["fires"]) for a in result["alerts"]] == [("CheckoutHigh5xxRate", 2)]


def test_quiet_shift():
    result = handoff(triage("08:00"))  # before the 12-hour window
    assert result["alerts"] == []
    assert result["action_items"] == []
    assert (
        result["text"]
        == "Shift handoff, 2026-12-21 10:00 to 22:00 UTC: quiet shift, no alerts fired."
    )


def test_repeat_alert_is_grouped_and_needs_a_lasting_fix():
    result = handoff(triage("11:00"), triage("14:30", likely_cause="InventoryUnavailable"))
    [alert] = result["alerts"]
    assert alert["fires"] == 2
    assert alert["likely_cause"] == "InventoryUnavailable"  # the latest
    assert result["action_items"] == [
        "CheckoutHigh5xxRate fired 2 times this shift: look for a lasting fix. "
        "Latest likely cause: InventoryUnavailable"
    ]
    assert "- CheckoutHigh5xxRate (critical), 2 times, 11:00 to 14:30." in result["text"]


def test_open_tickets_recent_fire_missing_sources_and_unposted():
    late = triage(
        "21:30",
        alert="InventorySlow",
        fingerprint="f2",
        tickets=["SUP-1042: Order failed", "SUP-1043: Slow page"],
        sources_missing=["logs"],
        notification=None,
    )
    result = handoff(triage("12:00"), late)
    assert result["action_items"] == [
        "Reply to 2 open customer ticket(s) about InventorySlow: SUP-1042, SUP-1043",
        "InventorySlow last fired at 21:30: check it has stopped",
        "Check why logs couldn't be reached while triaging InventorySlow",
        "1 triage(s) of InventorySlow weren't posted to chat: on-call may not have seen them",
    ]
    lines = result["text"].splitlines()
    assert lines[0] == "Shift handoff, 2026-12-21 10:00 to 22:00 UTC: 2 alert(s), 2 triage(s)."
    assert lines[1].endswith("(thread m1 in #checkout-oncall)")
    assert lines[3] == "Action items for the next on-call:"
    assert lines[4].startswith("1. Reply to 2 open customer ticket(s)")


def test_alert_with_nothing_to_do_says_none():
    text = handoff(triage("12:00"))["text"]
    assert text.endswith("Action items for the next on-call:\nNone.")


@pytest.mark.parametrize("value", ["0", "73", "-1", "1.5", "twelve"])
def test_hours_must_be_1_to_72(value):
    with pytest.raises(ValueError, match="1 to 72"):
        parse_hours(value)


def test_hours_default_is_12():
    assert parse_hours(None) == 12


@pytest.fixture
def app():
    srv = make_server(0, RuleModel(), MemoryStore())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def test_handoff_endpoint(app, alert_payload):
    req = urllib.request.Request(
        f"{app}/webhook/alertmanager",
        data=json.dumps(alert_payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=2).close()
    with urllib.request.urlopen(f"{app}/handoff?hours=1", timeout=2) as resp:
        body = json.load(resp)
    assert [a["alert"] for a in body["alerts"]] == ["CheckoutHigh5xxRate"]
    assert body["text"].startswith("Shift handoff, ")


def test_handoff_rejects_bad_hours(app):
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(f"{app}/handoff?hours=500", timeout=2)
    assert err.value.code == 400
