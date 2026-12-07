import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from triage_agent.alerts import Alert
from triage_agent.model import StubModel
from triage_agent.runbooks import Runbooks, parse_steps
from triage_agent.triage import triage

RUNBOOK = (Path(__file__).parent.parent / "runbooks/pages/checkout-5xx.md").read_text()

ALERT = Alert(
    name="CheckoutHigh5xxRate",
    status="firing",
    severity="critical",
    summary="",
    description="checkout is failing",
    runbook_url=None,
    starts_at="",
    fingerprint="abc",
    labels={"service": "checkout"},
)


@pytest.fixture
def runbook_server():
    """Serves the repo's runbook pages, like the nginx container does."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path != "/checkout-5xx.md":
                self.send_error(404)
                return
            body = RUNBOOK.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()
    server.server_close()


def test_parse_steps_reads_only_the_steps_section():
    markdown = "# T\n\n1. not a step\n\n## Steps\n\n1. First\n2. Second\n\n## Escalate\n\n1. Page\n"
    assert parse_steps(markdown) == ["First", "Second"]


def test_the_checkout_runbook_has_steps():
    steps = parse_steps(RUNBOOK)
    assert len(steps) == 7
    assert steps[0].startswith("Check the current fail rate")


def test_triage_includes_the_runbook_steps(runbook_server):
    base, seen = runbook_server
    alert = replace(ALERT, runbook_url=f"{base}/checkout-5xx.md")
    result = triage(alert, StubModel(), {"runbook": Runbooks(base)})
    assert seen == ["/checkout-5xx.md"]
    assert result.runbook_steps == parse_steps(RUNBOOK)
    assert result.sources_missing == []


def test_no_runbook_url_is_not_a_failure(runbook_server):
    base, seen = runbook_server
    result = triage(ALERT, StubModel(), {"runbook": Runbooks(base)})
    assert seen == [] and result.runbook_steps == [] and result.sources_missing == []


@pytest.mark.parametrize(
    "url",
    ["http://169.254.169.254/latest/meta-data/", "{base}/../secret", "file:///etc/passwd"],
)
def test_urls_outside_the_runbooks_address_are_not_fetched(runbook_server, url):
    base, seen = runbook_server
    alert = replace(ALERT, runbook_url=url.format(base=base))
    result = triage(alert, StubModel(), {"runbook": Runbooks(base)})
    assert seen == []
    assert result.sources_missing == ["runbook"]


def test_missing_runbook_is_listed_as_missing(runbook_server):
    base, _ = runbook_server
    alert = replace(ALERT, runbook_url=f"{base}/nope.md")
    result = triage(alert, StubModel(), {"runbook": Runbooks(base)})
    assert result.sources_missing == ["runbook"]


def test_runbooks_url_must_be_http():
    with pytest.raises(ValueError):
        Runbooks("file:///runbooks")
