"""The shift handoff: what fired during the shift and what the next on-call
engineer should pick up.

It's built from the triages stored during the shift, so it needs no extra data.
Action items come from plain rules over those triages:

- an alert that fired more than once needs a lasting fix, not another restart;
- customer tickets still open on an alert's latest triage need a reply;
- an alert that fired in the shift's last hour may still be going;
- a source that couldn't be reached left the triage incomplete;
- an alert whose triage wasn't posted to chat was never seen by on-call.
"""

from datetime import datetime, timedelta

DEFAULT_HOURS = 12
MAX_HOURS = 72


def parse_hours(value: str | None) -> int:
    """The `hours` query parameter: a whole number from 1 to MAX_HOURS."""
    if value is None:
        return DEFAULT_HOURS
    if not value.isdigit() or not 1 <= int(value) <= MAX_HOURS:
        raise ValueError(f"hours must be a whole number from 1 to {MAX_HOURS}, got {value!r}")
    return int(value)


def ticket_ids(tickets: list) -> list[str]:
    """'SUP-1042: Order failed at payment' -> 'SUP-1042'."""
    return [t.split(":", 1)[0] for t in tickets]


def hhmm(timestamp: str) -> str:
    return datetime.fromisoformat(timestamp).strftime("%H:%M")


def summarize_alerts(triages: list[dict]) -> list[dict]:
    """One entry per alert name, in the order they first fired. Grouped by name, not
    fingerprint, so a handoff reads one problem per line even when the same alert
    came from two sources with different labels."""
    groups: dict[str, list[dict]] = {}
    for t in triages:  # oldest first
        groups.setdefault(t["alert"], []).append(t)
    alerts = []
    for fires in groups.values():
        latest = fires[-1]
        notification = latest.get("notification") or {}
        alerts.append(
            {
                "alert": latest["alert"],
                "severity": latest["severity"],
                "fires": len(fires),
                "first_at": fires[0]["created_at"],
                "last_at": latest["created_at"],
                "likely_cause": latest["likely_cause"],
                "fixed_before": latest.get("fixed_before"),
                "open_tickets": ticket_ids(latest.get("tickets", [])),
                "sources_missing": sorted({s for t in fires for s in t.get("sources_missing", [])}),
                "unposted": sum(1 for t in fires if not t.get("notification")),
                "thread": notification.get("thread"),
                "channel": notification.get("channel"),
            }
        )
    return alerts


def action_items(alerts: list[dict], end: datetime) -> list[str]:
    items = []
    for a in alerts:
        name = a["alert"]
        if a["fires"] > 1:
            items.append(
                f"{name} fired {a['fires']} times this shift: look for a lasting fix. "
                f"Latest likely cause: {a['likely_cause']}"
            )
        if a["open_tickets"]:
            items.append(
                f"Reply to {len(a['open_tickets'])} open customer ticket(s) "
                f"about {name}: {', '.join(a['open_tickets'])}"
            )
        if datetime.fromisoformat(a["last_at"]) >= end - timedelta(hours=1):
            items.append(f"{name} last fired at {hhmm(a['last_at'])}: check it has stopped")
        if a["sources_missing"]:
            items.append(
                f"Check why {', '.join(a['sources_missing'])} couldn't be reached "
                f"while triaging {name}"
            )
        if a["unposted"]:
            items.append(
                f"{a['unposted']} triage(s) of {name} weren't posted to chat: "
                "on-call may not have seen them"
            )
    return items


def format_handoff(start: datetime, end: datetime, alerts: list[dict], items: list[str]) -> str:
    """The handoff as a chat message, ready to post or paste."""
    span = f"{start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC"
    if not alerts:
        return f"Shift handoff, {span}: quiet shift, no alerts fired."
    triages = sum(a["fires"] for a in alerts)
    lines = [f"Shift handoff, {span}: {len(alerts)} alert(s), {triages} triage(s)."]
    for a in alerts:
        when = hhmm(a["first_at"])
        if a["fires"] > 1:
            when = f"{a['fires']} times, {when} to {hhmm(a['last_at'])}"
        line = f"- {a['alert']} ({a['severity']}), {when}. Likely cause: {a['likely_cause']}"
        if a["thread"]:
            line += f" (thread {a['thread']} in {a['channel']})"
        lines.append(line)
    lines.append("Action items for the next on-call:")
    lines.extend(f"{n}. {item}" for n, item in enumerate(items, 1))
    if not items:
        lines.append("None.")
    return "\n".join(lines)


def build_handoff(store, hours: int, now: datetime) -> dict:
    """The handoff for the `hours` before `now`."""
    start = now - timedelta(hours=hours)
    alerts = summarize_alerts(store.since(start))
    items = action_items(alerts, now)
    return {
        "from": start.isoformat(timespec="seconds"),
        "to": now.isoformat(timespec="seconds"),
        "alerts": alerts,
        "action_items": items,
        "text": format_handoff(start, now, alerts, items),
    }
