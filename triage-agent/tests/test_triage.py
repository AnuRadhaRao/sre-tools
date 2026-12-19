import threading
import time

import pytest

from triage_agent.alerts import parse_alertmanager
from triage_agent.model import RuleModel
from triage_agent.triage import triage


@pytest.fixture
def alert(alert_payload):
    return parse_alertmanager(alert_payload)[0]


def test_rule_triage_uses_context(alert):
    sources = {
        "logs": lambda a: {
            "top_errors": ["TimeoutError: db pool exhausted", "HTTP 502 from payments"]
        },
        "tickets": lambda a: {"tickets": ["CUST-1", "CUST-2"]},
        "runbook": lambda a: {"runbook_steps": ["Check db pool size", "Restart checkout"]},
    }
    result = triage(alert, RuleModel(), sources)
    assert result.likely_causes == [
        "TimeoutError: db pool exhausted (most common error in the logs)",
        "HTTP 502 from payments (2nd most common error in the logs)",
    ]
    assert result.likely_cause == result.likely_causes[0]
    assert result.impact.startswith("2 open customer ticket(s)")
    assert result.runbook_steps == ["Check db pool size", "Restart checkout"]
    assert result.sources_missing == []


def test_failing_source_is_reported_not_fatal(alert):
    def broken(_):
        raise ConnectionError("chat is down")

    result = triage(alert, RuleModel(), {"chat": broken})
    assert result.sources_missing == ["chat"]
    assert result.likely_cause == alert.description


def test_rejects_model_output_with_wrong_fields(alert):
    class BadModel:
        name = "bad"

        def summarize(self, alert, context):
            return {"impact": "?"}

    with pytest.raises(ValueError, match="expected"):
        triage(alert, BadModel())


def test_rejects_summary_without_a_ranked_cause(alert):
    class Unranked(RuleModel):
        def summarize(self, alert, context):
            return {**super().summarize(alert, context), "likely_causes": []}

    with pytest.raises(ValueError, match="rank at least one cause"):
        triage(alert, Unranked())


def test_sources_are_asked_in_parallel(alert):
    def slow(result):
        def fetch(_):
            time.sleep(0.3)
            return result

        return fetch

    sources = {
        "logs": slow({"top_errors": ["E1"]}),
        "chat": slow({"chat": ["m1"]}),
        "tickets": slow({"tickets": ["CUST-1"]}),
    }
    start = time.monotonic()
    result = triage(alert, RuleModel(), sources)
    # One after another this takes 0.9s; at the same time, about 0.3s.
    assert time.monotonic() - start < 0.6
    assert result.sources_missing == []
    assert result.chat == ["m1"]


def test_slow_source_is_missing_and_does_not_hold_up_triage(alert):
    release = threading.Event()

    def hangs(_):
        release.wait(5)
        return {"chat": ["too late"]}

    sources = {
        "chat": hangs,
        "tickets": lambda a: {"tickets": ["CUST-1"]},
    }
    start = time.monotonic()
    result = triage(alert, RuleModel(), sources, sources_timeout=0.2)
    elapsed = time.monotonic() - start
    release.set()
    assert elapsed < 1
    assert result.sources_missing == ["chat"]
    assert result.chat == []
    assert result.tickets == ["CUST-1"]
