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
