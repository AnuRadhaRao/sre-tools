import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from triage_agent.model import StubModel
from triage_agent.notify import ChatNotifier, format_headline, format_message
from triage_agent.server import make_server
from triage_agent.store import MemoryStore

TRIAGE = {
    "alert": "CheckoutHigh5xxRate",
    "fingerprint": "abc",
    "severity": "critical",
    "impact": "3 open customer ticket(s); severity critical",
    "likely_cause": "PaymentGatewayTimeout",
    "runbook_steps": ["Check the payment gateway status page", "Roll back the last deploy"],
    "runbook_url": "http://runbooks/checkout-5xx.md",
    "log_search_url": "http://localhost:5601/app/discover#/x",
    "sources_missing": ["chat"],
}


def test_message_leads_with_impact_then_what_to_do():
    assert format_message(TRIAGE).splitlines() == [
        "Impact: 3 open customer ticket(s); severity critical",
        "Likely cause: PaymentGatewayTimeout",
        "First step: Check the payment gateway status page",
        "Logs: http://localhost:5601/app/discover#/x",
        "Runbook: http://runbooks/checkout-5xx.md",
        "Couldn't reach: chat",
    ]


def test_message_leaves_out_what_the_triage_lacks():
    bare = {**TRIAGE, "runbook_steps": [], "runbook_url": None, "log_search_url": None}
    bare["sources_missing"] = []
    assert len(format_message(bare).splitlines()) == 2


def test_headline_tags_the_engineer_first():
    assert format_headline(TRIAGE, "checkout", "sam") == (
        "@sam [critical] CheckoutHigh5xxRate is firing on checkout. Triage below."
    )
    assert format_headline(TRIAGE, "checkout", None).startswith("@here no on-call engineer")


@pytest.fixture
def chat_api():
    """Answers /oncall and POST /chat like mock-sources and records each post."""
    posts = []
    oncall = {"checkout": "sam"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            service = parse_qs(urlsplit(self.path).query)["service"][0]
            if service in oncall:
                self._send(200, {"service": service, "engineer": oncall[service]})
            else:
                self._send(404, {"error": "nobody"})

        def do_POST(self):
            posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._send(201, {"id": f"m{len(posts)}", "at": "t"})

        def _send(self, code, body):
            payload = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", posts
    srv.shutdown()
    srv.server_close()


def test_first_triage_starts_a_thread_that_tags_on_call(chat_api):
    url, posts = chat_api
    result = ChatNotifier(url + "/", "#checkout-oncall")(TRIAGE, "checkout")
    assert result == {"channel": "#checkout-oncall", "thread": "m1", "tagged": "sam"}
    headline, reply = posts
    assert headline["text"].startswith("@sam [critical]")
    assert "thread" not in headline
    assert reply == {
        "service": "checkout",
        "channel": "#checkout-oncall",
        "author": "triage-agent",
        "text": format_message(TRIAGE),
        "thread": "m1",
    }


def test_repeat_alert_goes_to_the_same_thread_and_tags_again(chat_api):
    url, posts = chat_api
    notifier = ChatNotifier(url, "#checkout-oncall")
    notifier(TRIAGE, "checkout")
    again = notifier(TRIAGE, "checkout")
    assert again["thread"] == "m1"
    assert [p.get("thread") for p in posts] == [None, "m1", "m1", "m1"]
    assert posts[2]["text"] == "@sam CheckoutHigh5xxRate fired again."


def test_no_on_call_engineer_still_posts(chat_api):
    url, posts = chat_api
    result = ChatNotifier(url, "#oncall")(TRIAGE, "inventory")
    assert result["tagged"] is None
    assert posts[0]["text"].startswith("@here")


def test_notifier_rejects_non_http_url():
    with pytest.raises(ValueError, match="http or https"):
        ChatNotifier("file:///etc/passwd", "#oncall")


def run_agent(notify):
    store = MemoryStore()
    srv = make_server(0, StubModel(), store, notify=notify)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, store


def post_alert(srv, payload):
    req = urllib.request.Request(
        f"http://127.0.0.1:{srv.server_port}/webhook/alertmanager",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=2) as resp:
        return json.load(resp)


def test_agent_notifies_once_per_triage(alert_payload):
    sent = []

    def notify(triage, service):
        sent.append((triage["alert"], service))
        return {"channel": "#oncall", "thread": "m1", "tagged": "sam"}

    srv, store = run_agent(notify)
    try:
        results = post_alert(srv, alert_payload)
    finally:
        srv.shutdown()
        srv.server_close()
    assert sent == [("CheckoutHigh5xxRate", "checkout")]
    assert results[0]["notification"] == {"channel": "#oncall", "thread": "m1", "tagged": "sam"}
    assert store.all() == results


def test_failed_notify_still_stores_the_triage(alert_payload):
    def down(triage, service):
        raise ConnectionError("chat is down")

    srv, store = run_agent(down)
    try:
        results = post_alert(srv, alert_payload)
    finally:
        srv.shutdown()
        srv.server_close()
    assert results[0]["notification"] is None
    assert store.all() == results
