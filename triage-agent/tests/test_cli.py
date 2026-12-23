import io
import json
import threading
import urllib.request

import pytest

from triage_agent import cli
from triage_agent.model import RuleModel
from triage_agent.server import make_server
from triage_agent.store import MemoryStore


@pytest.fixture
def agent():
    srv = make_server(0, RuleModel(), MemoryStore())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.run(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def fire(agent, payload):
    req = urllib.request.Request(
        f"{agent}/webhook/alertmanager",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=2).close()


def test_latest_prints_the_newest_triage_as_the_chat_message(agent, alert_payload):
    fire(agent, alert_payload)
    code, out, err = run("--url", agent, "latest")
    assert code == 0 and err == ""
    assert out.startswith("[critical] CheckoutHigh5xxRate at ")
    assert "Impact: " in out and "Likely cause" in out


def test_latest_filters_by_alert(agent, alert_payload):
    fire(agent, alert_payload)
    assert run("--url", agent, "latest", "--alert", "CheckoutHigh5xxRate")[0] == 0
    code, out, err = run("--url", agent, "latest", "--alert", "SomethingElse")
    assert (code, out) == (1, "")
    assert "no triages for SomethingElse" in err


def test_list_prints_one_line_per_triage(agent, alert_payload):
    fire(agent, alert_payload)
    fire(agent, alert_payload)
    code, out, _ = run("--url", agent, "list")
    lines = out.splitlines()
    assert code == 0 and len(lines) == 2
    assert all("CheckoutHigh5xxRate: " in line for line in lines)


def test_nothing_stored_exits_1(agent):
    code, out, err = run("--url", agent, "latest")
    assert (code, out) == (1, "")
    assert "no triages yet" in err


def test_handoff_prints_the_chat_ready_text(agent, alert_payload):
    fire(agent, alert_payload)
    code, out, _ = run("--url", agent, "handoff", "--hours", "1")
    assert code == 0
    assert out.startswith("Shift handoff, ")
    assert "CheckoutHigh5xxRate" in out and "Action items for the next on-call:" in out


def test_quiet_shift(agent):
    code, out, _ = run("--url", agent, "handoff")
    assert code == 0 and "quiet shift" in out


def test_agent_error_is_shown_and_exits_2(agent):
    code, out, err = run("--url", agent, "handoff", "--hours", "500")
    assert (code, out) == (2, "")
    assert "answered 400" in err and "hours" in err


def test_unreachable_agent_exits_2():
    code, _, err = run("--url", "http://127.0.0.1:9", "latest")
    assert code == 2 and "could not reach the agent" in err


def test_only_http_urls():
    code, _, err = run("--url", "file:///etc/passwd", "latest")
    assert code == 2 and "must be an http(s) address" in err


def test_triage_url_env_is_the_default(monkeypatch, agent, alert_payload):
    fire(agent, alert_payload)
    monkeypatch.setenv("TRIAGE_URL", agent)
    assert run("list")[0] == 0
