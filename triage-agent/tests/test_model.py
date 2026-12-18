from triage_agent.alerts import Alert
from triage_agent.model import RuleModel, error_name, rank_causes

ALERT = Alert(
    name="CheckoutHigh5xxRate",
    status="firing",
    severity="critical",
    summary="",
    description="5xx rate above 5% for 5 minutes",
    runbook_url=None,
    starts_at="",
    fingerprint="f1",
)
GATEWAY = "PaymentGatewayTimeout: gateway did not answer (77 in the last 15m)"
INVENTORY = "InventoryUnavailable: inventory returned 503 (42 in the last 15m)"
DB = "OrdersDbConnectionReset: connection reset (9 in the last 15m)"
FIX = "SUP-0951 (closed 2026-11-26): Payments failing. Fix: switched gateway region."


def test_error_name():
    assert error_name(GATEWAY) == "PaymentGatewayTimeout"


def test_top_errors_in_order_with_reasons():
    assert rank_causes(ALERT, {"top_errors": [GATEWAY, INVENTORY]}) == [
        f"{GATEWAY} (most common error in the logs)",
        f"{INVENTORY} (2nd most common error in the logs)",
    ]


def test_error_blamed_before_moves_to_the_top():
    history = ["2026-12-10T09:00:00+00:00: InventoryUnavailable: ... (thread m1 in #oncall)"]
    causes = rank_causes(ALERT, {"top_errors": [GATEWAY, INVENTORY], "history": history})
    assert causes[0] == (
        f"{INVENTORY} (2nd most common error in the logs, "
        "also blamed in an earlier triage of this alert)"
    )
    assert causes[1].startswith("PaymentGatewayTimeout")


def test_past_fix_ranks_after_the_top_error_and_before_the_rest():
    causes = rank_causes(ALERT, {"top_errors": [GATEWAY, INVENTORY, DB], "fixed_before": FIX})
    assert causes == [
        f"{GATEWAY} (most common error in the logs)",
        f"Same as last time: {FIX}",
        f"{INVENTORY} (2nd most common error in the logs)",
    ]


def test_past_fix_alone_is_the_first_cause():
    assert rank_causes(ALERT, {"fixed_before": FIX}) == [f"Same as last time: {FIX}"]


def test_no_evidence_falls_back_to_the_description():
    assert rank_causes(ALERT, {}) == ["5xx rate above 5% for 5 minutes"]


def test_same_context_always_gives_the_same_summary():
    context = {"top_errors": [GATEWAY, INVENTORY], "fixed_before": FIX, "tickets": ["C1"]}
    first = RuleModel().summarize(ALERT, context)
    assert first == RuleModel().summarize(ALERT, context)
    assert first["likely_cause"] == first["likely_causes"][0]
    assert first["impact"] == "1 open customer ticket(s); severity critical"
