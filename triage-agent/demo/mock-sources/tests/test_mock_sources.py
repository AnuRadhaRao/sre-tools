import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime

import pytest

from mock_sources import load_seed, make_server

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def app():
    srv = make_server(0, load_seed(), clock=lambda: NOW)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as err:
        return err.code, json.load(err)


def test_chat_is_recent_messages_for_the_service_newest_first(app):
    code, body = get(f"{app}/chat?service=checkout&minutes=60")
    assert code == 200
    texts = [m["text"] for m in body["messages"]]
    assert len(texts) == 3  # the 95-minute-old deploy note is outside the window
    assert texts[0].startswith("Customers reporting failed orders")
    assert body["messages"][0]["at"] == "2026-12-08T11:58:00+00:00"


def test_tickets_are_open_ones_for_the_service(app):
    code, body = get(f"{app}/tickets?service=checkout")
    assert code == 200
    assert [t["id"] for t in body["tickets"]] == ["SUP-1042", "SUP-1041", "SUP-1039"]


def test_other_services_are_not_mixed_in(app):
    _, body = get(f"{app}/tickets?service=inventory")
    assert [t["id"] for t in body["tickets"]] == ["SUP-1040"]


@pytest.mark.parametrize("query", ["", "service=checkout&minutes=0", "service=checkout&minutes=x"])
def test_bad_queries_are_rejected(app, query):
    code, _ = get(f"{app}/chat?{query}")
    assert code == 400


def test_healthz_and_unknown_paths(app):
    assert get(f"{app}/healthz")[0] == 200
    assert get(f"{app}/nope")[0] == 404


def test_seed_must_have_both_lists(tmp_path):
    bad = tmp_path / "seed.json"
    bad.write_text('{"chat": []}')
    with pytest.raises(ValueError):
        load_seed(bad)


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as err:
        return err.code, json.load(err)


MESSAGE = {"service": "checkout", "channel": "#checkout-oncall", "author": "bot", "text": "Hi"}


def test_oncall_names_the_engineer_for_a_service(app):
    assert get(f"{app}/oncall?service=checkout") == (
        200,
        {"service": "checkout", "engineer": "sam"},
    )
    assert get(f"{app}/oncall?service=nope")[0] == 404


def test_posted_message_shows_first_in_the_channel(app):
    assert post(f"{app}/chat", MESSAGE) == (201, {"id": "m1", "at": "2026-12-08T12:00:00+00:00"})
    newest = get(f"{app}/chat?service=checkout&minutes=60")[1]["messages"][0]
    assert newest == {
        "channel": "#checkout-oncall",
        "author": "bot",
        "text": "Hi",
        "id": "m1",
        "at": "2026-12-08T12:00:00+00:00",
    }


def test_thread_replies_stay_out_of_the_channel(app):
    root = post(f"{app}/chat", MESSAGE)[1]["id"]
    assert post(f"{app}/chat", {**MESSAGE, "text": "reply 1", "thread": root})[0] == 201
    assert post(f"{app}/chat", {**MESSAGE, "text": "reply 2", "thread": root})[0] == 201
    channel = get(f"{app}/chat?service=checkout&minutes=60")[1]["messages"]
    assert [m["text"] for m in channel if m["author"] == "bot"] == ["Hi"]
    code, thread = get(f"{app}/chat/thread?id={root}")
    assert code == 200 and thread["root"]["text"] == "Hi"
    assert [r["text"] for r in thread["replies"]] == ["reply 1", "reply 2"]


def test_reply_to_unknown_thread_is_404(app):
    assert post(f"{app}/chat", {**MESSAGE, "thread": "m99"})[0] == 404
    assert get(f"{app}/chat/thread?id=m99")[0] == 404


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"service": "checkout", "channel": "#c", "author": "a"},
        {**MESSAGE, "text": " "},
        {**MESSAGE, "author": 1},
        {**MESSAGE, "thread": 5},
    ],
)
def test_bad_post_is_400(app, body):
    assert post(f"{app}/chat", body)[0] == 400


def test_post_elsewhere_is_404(app):
    assert post(f"{app}/tickets", {})[0] == 404


def test_resolved_tickets_have_fixes_and_respect_the_window(app):
    code, body = get(f"{app}/tickets/resolved?service=checkout&days=120")
    assert code == 200
    assert [t["id"] for t in body["tickets"]] == ["SUP-0998", "SUP-0951", "SUP-0874"]
    assert body["tickets"][1] == {
        "id": "SUP-0951",
        "alert": "CheckoutHigh5xxRate",
        "title": "Payments failing for most customers",
        "resolution": (
            "Payment gateway degraded in us-east; switched the gateway region to us-west,"
            " then back once the provider recovered."
        ),
        "closed_at": "2026-11-17T12:00:00+00:00",
    }
    # SUP-0412 was closed 150 days ago, so only a wider window shows it.
    wide = get(f"{app}/tickets/resolved?service=checkout&days=200")[1]["tickets"]
    assert wide[-1]["id"] == "SUP-0412"


def test_resolved_tickets_raised_by_the_alert_come_first(app):
    url = f"{app}/tickets/resolved?service=checkout&days=120&alert=CheckoutHigh5xxRate"
    tickets = get(url)[1]["tickets"]
    assert [(t["id"], t["alert"]) for t in tickets] == [
        ("SUP-0951", "CheckoutHigh5xxRate"),
        ("SUP-0874", "CheckoutHigh5xxRate"),
        ("SUP-0998", None),
    ]


def test_open_tickets_ignore_old_closed_ones(app):
    ids = [t["id"] for t in get(f"{app}/tickets?service=checkout&minutes=1440")[1]["tickets"]]
    assert ids == ["SUP-1042", "SUP-1041", "SUP-1039"]


@pytest.mark.parametrize("query", ["service=checkout&days=0", "service=checkout&days=x", "days=5"])
def test_bad_resolved_query_is_400(app, query):
    assert get(f"{app}/tickets/resolved?{query}")[0] == 400
