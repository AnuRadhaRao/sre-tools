import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from triage_agent.model import RuleModel
from triage_agent.notify import ChatNotifier, format_headline, format_message, stored_thread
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


def test_message_numbers_ranked_causes():
    ranked = {**TRIAGE, "likely_causes": ["Gateway timing out (top error)", "Inventory down"]}
    lines = format_message(ranked).splitlines()
    assert lines[1:4] == [
        "Likely causes:",
        "1. Gateway timing out (top error)",
        "2. Inventory down",
    ]


def test_fix_already_among_the_causes_is_not_repeated():
    fix = "SUP-1 (closed 2026-11-27): Payments failing. Fix: switched region."
    ranked = {**TRIAGE, "fixed_before": fix, "likely_causes": ["E1", f"Same as last time: {fix}"]}
    assert not any(line.startswith("Fixed before") for line in format_message(ranked).splitlines())


def test_message_leaves_out_what_the_triage_lacks():
    bare = {**TRIAGE, "runbook_steps": [], "runbook_url": None, "log_search_url": None}
    bare["sources_missing"] = []
    assert len(format_message(bare).splitlines()) == 2


def test_message_says_what_fixed_it_before():
    item = {
        **TRIAGE,
        "resolved_tickets": ["SUP-0998 (closed 2026-12-15): Promo. Fix: y"],
        "fixed_before": "SUP-0951 (closed 2026-11-24): Payments failing. Fix: x",
    }
    lines = format_message(item).splitlines()
    assert "Fixed before: SUP-0951 (closed 2026-11-24): Payments failing. Fix: x" in lines
    assert not any("SUP-0998" in line for line in lines)  # another alert's fix stays out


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
    roots = set()  # thread ids the fake chat knows; replies to any other are 404

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            service = parse_qs(urlsplit(self.path).query)["service"][0]
            if service in oncall:
                self._send(200, {"service": service, "engineer": oncall[service]})
            else:
                self._send(404, {"error": "nobody"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "thread" in body and body["thread"] not in roots:
                return self._send(404, {"error": "no thread"})
            posts.append(body)
            message_id = f"m{len(posts)}"
            if "thread" not in body:
                roots.add(message_id)
            self._send(201, {"id": message_id, "at": "t"})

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
    yield f"http://127.0.0.1:{srv.server_port}", posts, roots
    srv.shutdown()
    srv.server_close()


def test_first_triage_starts_a_thread_that_tags_on_call(chat_api):
    url, posts, _ = chat_api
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
    url, posts, _ = chat_api
    notifier = ChatNotifier(url, "#checkout-oncall")
    notifier(TRIAGE, "checkout")
    again = notifier(TRIAGE, "checkout")
    assert again["thread"] == "m1"
    assert [p.get("thread") for p in posts] == [None, "m1", "m1", "m1"]
    assert posts[2]["text"] == "@sam CheckoutHigh5xxRate fired again."


def test_no_on_call_engineer_still_posts(chat_api):
    url, posts, _ = chat_api
    result = ChatNotifier(url, "#oncall")(TRIAGE, "inventory")
    assert result["tagged"] is None
    assert posts[0]["text"].startswith("@here")


def test_after_a_restart_the_thread_is_found_in_the_store(chat_api):
    url, posts, roots = chat_api
    roots.add("m7")  # the thread an earlier run of the agent opened
    store = MemoryStore()
    store.add(
        {
            **TRIAGE,
            "created_at": "2026-12-10T10:00:00+00:00",
            "notification": {"channel": "#checkout-oncall", "thread": "m7", "tagged": "sam"},
        }
    )
    store.add(
        {
            **TRIAGE,
            "fingerprint": "other",
            "created_at": "2026-12-11T10:00:00+00:00",
            "notification": {"channel": "#checkout-oncall", "thread": "m9", "tagged": "sam"},
        }
    )
    notifier = ChatNotifier(url, "#checkout-oncall", find_thread=stored_thread(store))
    result = notifier(TRIAGE, "checkout")
    assert result["thread"] == "m7"
    assert [p.get("thread") for p in posts] == ["m7", "m7"]
    assert posts[0]["text"] == "@sam CheckoutHigh5xxRate fired again."


def test_thread_the_chat_no_longer_has_starts_a_new_one(chat_api):
    url, posts, _ = chat_api
    notifier = ChatNotifier(url, "#checkout-oncall", find_thread=lambda triage: "m99")
    result = notifier(TRIAGE, "checkout")
    assert result["thread"] == "m1"
    assert posts[0]["text"].startswith("@sam [critical]")
    assert posts[1]["thread"] == "m1"


def test_notifier_rejects_non_http_url():
    with pytest.raises(ValueError, match="http or https"):
        ChatNotifier("file:///etc/passwd", "#oncall")


def run_agent(notify):
    store = MemoryStore()
    srv = make_server(0, RuleModel(), store, notify=notify)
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
