"""Tell the on-call engineer about a triage as soon as it is ready.

Each alert gets one chat thread in the on-call channel. The first post tags
whoever is on call for the alert's service, so they are notified directly;
the triage goes in as a reply in that thread, where others can join in. If the
same alert fires again, the new triage goes into the same thread.

In the demo, mock-sources stands in for the team chat and the on-call
schedule. A failed post is logged and never loses the triage: it is still
stored and served from GET /triages. Each stored triage records its thread, so
after an agent restart a repeat alert still finds its thread in the store. If
the chat no longer has that thread, a new one is started.
"""

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

AUTHOR = "triage-agent"


def format_message(triage: dict) -> str:
    """The triage as a short chat message, most useful line first."""
    lines = [
        f"Impact: {triage['impact']}",
    ]
    causes = triage.get("likely_causes") or [triage["likely_cause"]]
    if len(causes) == 1:
        lines.append(f"Likely cause: {causes[0]}")
    else:
        lines.append("Likely causes:")
        lines.extend(f"{rank}. {cause}" for rank, cause in enumerate(causes, 1))
    if triage.get("runbook_steps"):
        lines.append(f"First step: {triage['runbook_steps'][0]}")
    if history := triage.get("history"):
        more = f" (+{len(history) - 1} earlier)" if len(history) > 1 else ""
        lines.append(f"Seen before: {history[0]}{more}")
    fixed = triage.get("fixed_before")
    if fixed and not any(fixed in cause for cause in causes):  # don't say it twice
        lines.append(f"Fixed before: {fixed}")
    if triage.get("log_search_url"):
        lines.append(f"Logs: {triage['log_search_url']}")
    if triage.get("runbook_url"):
        lines.append(f"Runbook: {triage['runbook_url']}")
    if triage.get("sources_missing"):
        lines.append(f"Couldn't reach: {', '.join(triage['sources_missing'])}")
    return "\n".join(lines)


def format_headline(triage: dict, service: str, engineer: str | None) -> str:
    """The thread's first post: the on-call engineer's tag comes first."""
    tag = f"@{engineer} " if engineer else "@here no on-call engineer found. "
    return f"{tag}[{triage['severity']}] {triage['alert']} is firing on {service}. Triage below."


def stored_thread(store, lookback: int = 20):
    """Finds an alert's thread in the triage store: the newest earlier triage with
    the same fingerprint that was posted to chat."""

    def find(triage: dict) -> str | None:
        for past in store.recent(triage["alert"], lookback):
            notification = past.get("notification") or {}
            if past.get("fingerprint") == triage["fingerprint"] and notification.get("thread"):
                return notification["thread"]
        return None

    return find


class ChatNotifier:
    """Posts each triage in a per-alert thread in one chat channel."""

    def __init__(self, url: str, channel: str, timeout: float = 3.0, find_thread=None):
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise ValueError(f"notify URL must be http or https, got {url!r}")
        self.url = url.rstrip("/")
        self.channel = channel
        self.timeout = timeout
        self._threads = {}  # alert fingerprint -> thread id
        self._find_thread = find_thread  # fallback after a restart, e.g. stored_thread(store)
        self._lock = threading.Lock()

    def _call(self, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        # The URL comes from the agent's own config and is checked to be http(s) above.
        req = urllib.request.Request(  # noqa: S310
            f"{self.url}{path}", data=data, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
            return json.load(resp)

    def on_call(self, service: str) -> str | None:
        """Who is on call for the service, or None if nobody can be found."""
        query = urllib.parse.urlencode({"service": service})
        try:
            return self._call(f"/oncall?{query}")["engineer"]
        except Exception:
            return None

    def _post(self, service: str, text: str, thread: str | None = None) -> str:
        body = {"service": service, "channel": self.channel, "author": AUTHOR, "text": text}
        if thread:
            body["thread"] = thread
        return self._call("/chat", body)["id"]

    def __call__(self, triage: dict, service: str) -> dict:
        """Post the triage; returns where it went and who was tagged."""
        engineer = self.on_call(service)
        fingerprint = triage["fingerprint"]
        with self._lock:  # one thread per alert, even when two triages land at once
            thread = self._threads.get(fingerprint)
            if thread is None and self._find_thread:
                thread = self._find_thread(triage)
            if thread is not None:
                try:
                    # A repeat alert: tag the on-call engineer again, first thing in the thread.
                    tag = f"@{engineer} " if engineer else ""
                    self._post(service, f"{tag}{triage['alert']} fired again.", thread)
                except urllib.error.HTTPError as err:
                    if err.code != 404:
                        raise
                    thread = None  # the chat no longer has that thread
            if thread is None:
                thread = self._post(service, format_headline(triage, service, engineer))
            self._threads[fingerprint] = thread
        self._post(service, format_message(triage), thread)
        return {"channel": self.channel, "thread": thread, "tagged": engineer}
