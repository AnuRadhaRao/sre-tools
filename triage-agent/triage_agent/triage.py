from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .alerts import Alert
from .model import SUMMARY_FIELDS, Model

# How long one triage waits for all its sources together, in seconds.
DEFAULT_SOURCES_TIMEOUT = 5.0


@dataclass(frozen=True)
class Triage:
    alert: str
    fingerprint: str
    severity: str
    runbook_url: str | None
    impact: str
    likely_cause: str
    likely_causes: list
    top_errors: list
    runbook_steps: list
    sources_missing: list
    model: str
    created_at: str
    log_search_url: str | None = None
    chat: list = field(default_factory=list)
    tickets: list = field(default_factory=list)
    history: list = field(default_factory=list)
    resolved_tickets: list = field(default_factory=list)
    fixed_before: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def gather_context(
    alert: Alert, sources: dict, timeout: float = DEFAULT_SOURCES_TIMEOUT
) -> tuple[dict, list]:
    """Ask all sources at once and wait at most `timeout` seconds for them.

    A source that fails or is still running at the deadline is recorded as missing,
    never fatal, so one slow tool can't hold up the whole triage.
    """
    if not sources:
        return {}, []
    pool = ThreadPoolExecutor(max_workers=len(sources), thread_name_prefix="source")
    futures = {name: pool.submit(fetch, alert) for name, fetch in sources.items()}
    wait(futures.values(), timeout=timeout)
    # Don't wait for stragglers: their own socket timeouts end them in the background.
    pool.shutdown(wait=False, cancel_futures=True)

    context, missing = {}, []
    for name, future in futures.items():  # source order, so results are deterministic
        if future.done() and not future.cancelled() and future.exception() is None:
            context.update(future.result())
        else:
            missing.append(name)
    return context, missing


def triage(
    alert: Alert,
    model: Model,
    sources: dict | None = None,
    sources_timeout: float = DEFAULT_SOURCES_TIMEOUT,
) -> Triage:
    context, missing = gather_context(alert, sources or {}, sources_timeout)
    summary = model.summarize(alert, context)
    if set(summary) != set(SUMMARY_FIELDS):
        raise ValueError(
            f"model {model.name} returned fields {sorted(summary)}, "
            f"expected {sorted(SUMMARY_FIELDS)}"
        )
    if not summary["likely_causes"] or summary["likely_cause"] != summary["likely_causes"][0]:
        raise ValueError(f"model {model.name} must rank at least one cause, first one first")
    return Triage(
        alert=alert.name,
        fingerprint=alert.fingerprint,
        severity=alert.severity,
        runbook_url=alert.runbook_url,
        sources_missing=missing,
        model=model.name,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        log_search_url=context.get("log_search_url"),
        chat=context.get("chat", []),
        tickets=context.get("tickets", []),
        history=context.get("history", []),
        resolved_tickets=context.get("resolved_tickets", []),
        fixed_before=context.get("fixed_before"),
        **summary,
    )
