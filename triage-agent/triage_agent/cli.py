"""triage: read the agent's triages and shift handoff from a terminal.

The on-call engineer's laptop view of the agent. It only reads the agent's HTTP
API, so it works against a local Compose stack or any agent it can reach:

    python -m triage_agent.cli latest                 # newest triage, as posted to chat
    python -m triage_agent.cli latest --alert CheckoutHigh5xxRate
    python -m triage_agent.cli list                   # one line per stored triage
    python -m triage_agent.cli handoff --hours 12     # the shift handoff message

TRIAGE_URL picks the agent (default http://127.0.0.1:8080). Exit codes: 0 done,
1 nothing to show, 2 the agent couldn't be reached or answered with an error.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from .notify import format_message

DEFAULT_URL = "http://127.0.0.1:8080"
TIMEOUT = 5


class AgentError(Exception):
    pass


def fetch(base_url: str, path: str, query: dict | None = None):
    url = base_url.rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise AgentError(f"TRIAGE_URL must be an http(s) address, not {base_url!r}")
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:  # noqa: S310 (scheme checked)
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.load(exc).get("error", exc.reason)
        except (ValueError, AttributeError):
            detail = exc.reason
        raise AgentError(f"{url} answered {exc.code}: {detail}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AgentError(f"could not reach the agent at {base_url}: {exc}") from None


def format_triage(triage: dict) -> str:
    head = f"[{triage['severity']}] {triage['alert']} at {triage['created_at']}"
    return head + "\n" + format_message(triage)


def format_line(triage: dict) -> str:
    return (
        f"{triage['created_at']}  {triage['severity']:<8}  "
        f"{triage['alert']}: {triage['likely_cause']}"
    )


def pick(triages: list[dict], alert: str | None) -> list[dict]:
    return [t for t in triages if alert is None or t["alert"] == alert]


def run(argv: list[str], out=sys.stdout, err=sys.stderr) -> int:
    parser = argparse.ArgumentParser(prog="triage", description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=os.environ.get("TRIAGE_URL", DEFAULT_URL))
    commands = parser.add_subparsers(dest="command", required=True)
    latest = commands.add_parser("latest", help="the newest triage, as posted to chat")
    latest.add_argument("--alert", help="only this alert name")
    listing = commands.add_parser("list", help="one line per stored triage, oldest first")
    listing.add_argument("--alert", help="only this alert name")
    handoff = commands.add_parser("handoff", help="the shift handoff message")
    handoff.add_argument("--hours", type=int, default=12, help="1 to 72 (default 12)")
    args = parser.parse_args(argv)

    try:
        if args.command == "handoff":
            print(fetch(args.url, "/handoff", {"hours": args.hours})["text"], file=out)
            return 0
        triages = pick(fetch(args.url, "/triages"), args.alert)
    except AgentError as exc:
        print(f"triage: {exc}", file=err)
        return 2
    if not triages:
        which = f" for {args.alert}" if args.alert else ""
        print(f"triage: no triages{which} yet", file=err)
        return 1
    if args.command == "latest":
        print(format_triage(triages[-1]), file=out)
    else:
        for t in triages:
            print(format_line(t), file=out)
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
