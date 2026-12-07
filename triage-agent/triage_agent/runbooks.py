"""Runbook steps for an alert, read from the runbook its `runbook_url` points at.

Runbooks are Markdown files with a `## Steps` section holding a numbered list.
This source fetches the alert's runbook and returns those steps in order.

The URL comes from the alert, so anyone who can post to the webhook chooses
it. Only URLs under the configured runbooks address are fetched; anything else
is refused, so the agent can't be pointed at other hosts on the network.
"""

import re
import urllib.parse
import urllib.request

from .alerts import Alert

STEP = re.compile(r"^\d+\.\s+(.+)$")
MAX_BYTES = 64 * 1024  # a runbook is a page of text, not a download


def parse_steps(markdown: str) -> list[str]:
    """The numbered items under the `## Steps` heading, in order."""
    steps, in_steps = [], False
    for line in markdown.splitlines():
        if line.startswith("## "):
            in_steps = line[3:].strip().lower() == "steps"
            continue
        if in_steps and (match := STEP.match(line.strip())):
            steps.append(match.group(1))
    return steps


class Runbooks:
    def __init__(self, base_url: str, timeout: float = 3.0):
        if urllib.parse.urlsplit(base_url).scheme not in ("http", "https"):
            raise ValueError(f"RUNBOOKS_URL must be http or https, got {base_url!r}")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout

    def __call__(self, alert: Alert) -> dict:
        url = alert.runbook_url
        if not url:
            return {}  # no runbook linked; not a failure
        if not url.startswith(self.base_url) or ".." in urllib.parse.urlsplit(url).path:
            raise ValueError(f"runbook_url {url!r} is outside {self.base_url}")
        # Checked above to be under the configured http(s) runbooks address.
        with urllib.request.urlopen(url, timeout=self.timeout) as resp:  # noqa: S310
            text = resp.read(MAX_BYTES).decode("utf-8", errors="replace")
        return {"runbook_steps": parse_steps(text)}
