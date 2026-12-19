"""Turns the gathered context into the summary the on-call engineer reads.

There is no AI model: the likely causes are ranked by plain rules, so every
cause comes with the evidence behind it and the same context always gives the
same answer.
"""

from typing import Protocol

from .alerts import Alert

# Every model must return exactly these keys. The pipeline checks this before anything is posted.
SUMMARY_FIELDS = ("impact", "likely_cause", "likely_causes", "top_errors", "runbook_steps")

# How many likely causes a triage lists, most likely first.
MAX_CAUSES = 3

ORDINALS = ("most common", "2nd most common", "3rd most common")


class Model(Protocol):
    name: str

    def summarize(self, alert: Alert, context: dict) -> dict: ...


def error_name(error: str) -> str:
    """'PaymentGatewayTimeout: no answer (77 in the last 15m)' -> 'PaymentGatewayTimeout'."""
    return error.split(":", 1)[0].strip()


def rank_causes(alert: Alert, context: dict) -> list[str]:
    """Up to MAX_CAUSES likely causes, most likely first, each with its reason.

    The rules, in order of weight:
    - an error that is in the logs now and was also blamed in an earlier triage
      of this alert: it happened before and is happening again;
    - the most common error in the logs right now;
    - the fix from the newest resolved ticket raised by this same alert;
    - the other common errors, in order.
    With none of these, the alert's own description is the only lead.
    """
    history = context.get("history", [])
    scored = []  # (score, order, line); order keeps ties in the order found
    for rank, error in enumerate(context.get("top_errors", [])[:MAX_CAUSES]):
        name = error_name(error)
        reason = f"{ORDINALS[rank]} error in the logs"
        score = MAX_CAUSES - rank
        if name and any(name in past for past in history):
            reason += ", also blamed in an earlier triage of this alert"
            score += MAX_CAUSES
        scored.append((score, len(scored), f"{error} ({reason})"))
    if fixed := context.get("fixed_before"):
        # Ranks below the top error and above the rest.
        scored.append((MAX_CAUSES - 0.5, len(scored), f"Same as last time: {fixed}"))
    scored.sort(key=lambda item: (-item[0], item[1]))
    causes = [line for _, _, line in scored[:MAX_CAUSES]]
    return causes or [alert.description or "not enough context"]


class RuleModel:
    """Facts (impact, top errors, runbook steps) come straight from the context;
    the likely causes are ranked by rank_causes."""

    name = "rules"

    def summarize(self, alert: Alert, context: dict) -> dict:
        errors = context.get("top_errors", [])
        tickets = context.get("ticket_count", len(context.get("tickets", [])))
        causes = rank_causes(alert, context)
        return {
            "impact": f"{tickets} open customer ticket(s); severity {alert.severity}",
            "likely_cause": causes[0],
            "likely_causes": causes,
            "top_errors": errors[:3],
            "runbook_steps": context.get("runbook_steps", []),
        }
