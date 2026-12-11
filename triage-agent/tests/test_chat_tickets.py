import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from triage_agent.alerts import Alert
from triage_agent.chat_tickets import Chat, Tickets
from triage_agent.model import StubModel
from triage_agent.triage import triage

MESSAGES = [
    # The agent's own triage post: never read back as context.
    {"channel": "#oncall", "author": "triage-agent", "text": "[critical] ...", "at": "t"},
    {"channel": "#support", "author": "lee", "text": "Customers can't pay", "at": "t"},
    {"channel": "#oncall", "author": "sam", "text": "Payment timeouts again", "at": "t"},
]
TICKETS = [{"id": f"SUP-{n}", "title": f"Order {n} failed", "at": "t"} for n in range(7, 0, -1)]


def make_alert(**labels):
    return Alert(
        name="CheckoutHigh5xxRate",
        status="firing",
        severity="critical",
        summary="",
        description="checkout is failing",
        runbook_url=None,
        starts_at="",
        fingerprint="abc",
        labels=labels,
    )


@pytest.fixture
def fake_api():
    """Answers like mock-sources and records each query."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            seen.append((url.path, parse_qs(url.query)))
            body = {"/chat": {"messages": MESSAGES}, "/tickets": {"tickets": TICKETS}}[url.path]
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", seen
    srv.shutdown()
    srv.server_close()


def test_chat_lists_recent_messages_but_not_the_agents_own(fake_api):
    url, seen = fake_api
    context = Chat(url)(make_alert(service="checkout"))
    assert context == {
        "chat": ["#support lee: Customers can't pay", "#oncall sam: Payment timeouts again"]
    }
    assert seen == [("/chat", {"service": ["checkout"], "minutes": ["60"]})]


def test_tickets_count_all_but_list_the_newest_five(fake_api):
    url, _ = fake_api
    context = Tickets(url)(make_alert(service="checkout"))
    assert context["ticket_count"] == 7
    assert context["tickets"] == [f"SUP-{n}: Order {n} failed" for n in (7, 6, 5, 4, 3)]


def test_triage_shows_chat_tickets_and_impact(fake_api):
    url, _ = fake_api
    result = triage(
        make_alert(service="checkout"),
        StubModel(),
        {"chat": Chat(url), "tickets": Tickets(url)},
    )
    assert result.impact == "7 open customer ticket(s); severity critical"
    assert len(result.chat) == 2 and len(result.tickets) == 5
    assert result.sources_missing == []


def test_no_service_label_means_no_lookup(fake_api):
    url, seen = fake_api
    assert Chat(url)(make_alert()) == {} and Tickets(url)(make_alert()) == {}
    assert seen == []


def test_one_source_down_does_not_hide_the_other(fake_api):
    url, _ = fake_api
    result = triage(
        make_alert(service="checkout"),
        StubModel(),
        {"chat": Chat("http://127.0.0.1:9", timeout=0.5), "tickets": Tickets(url)},
    )
    assert result.sources_missing == ["chat"]
    assert result.chat == [] and len(result.tickets) == 5


def test_url_must_be_http():
    with pytest.raises(ValueError):
        Tickets("file:///etc/passwd")
