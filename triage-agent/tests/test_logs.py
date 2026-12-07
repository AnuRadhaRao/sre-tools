import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from triage_agent.alerts import Alert
from triage_agent.logs import ElasticsearchLogs
from triage_agent.model import StubModel
from triage_agent.triage import triage

ES_RESPONSE = {
    "aggregations": {
        "top_errors": {
            "buckets": [
                {
                    "key": "PaymentGatewayTimeout",
                    "doc_count": 77,
                    "example": {
                        "hits": {
                            "hits": [{"_source": {"message": "payment gateway did not answer"}}]
                        }
                    },
                },
                {
                    "key": "InventoryUnavailable",
                    "doc_count": 42,
                    "example": {"hits": {"hits": []}},
                },
            ]
        }
    }
}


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
def fake_es():
    """A stand-in Elasticsearch that records each search and returns ES_RESPONSE."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, json.loads(body)))
            payload = json.dumps(ES_RESPONSE).encode()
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


def test_returns_top_errors_most_common_first(fake_es):
    url, seen = fake_es
    logs = ElasticsearchLogs(url, kibana_url="http://localhost:5601")
    context = logs(make_alert(service="checkout"))
    assert context["top_errors"] == [
        "PaymentGatewayTimeout: payment gateway did not answer (77 in the last 15m)",
        "InventoryUnavailable:  (42 in the last 15m)",
    ]
    path, query = seen[0]
    assert path == "/filebeat-*/_search"
    assert {"term": {"service.name": "checkout"}} in query["query"]["bool"]["filter"]
    assert context["log_search_url"].startswith("http://localhost:5601/app/discover#/?")


def test_alert_without_service_label_skips_the_search(fake_es):
    url, seen = fake_es
    assert ElasticsearchLogs(url)(make_alert()) == {}
    assert seen == []


def test_triage_uses_the_most_common_error_as_likely_cause(fake_es):
    url, _ = fake_es
    result = triage(make_alert(service="checkout"), StubModel(), {"logs": ElasticsearchLogs(url)})
    assert result.likely_cause.startswith("PaymentGatewayTimeout")
    assert len(result.top_errors) == 2
    assert result.sources_missing == []


def test_unreachable_elasticsearch_is_reported_as_missing():
    logs = ElasticsearchLogs("http://127.0.0.1:9", timeout=0.5)
    result = triage(make_alert(service="checkout"), StubModel(), {"logs": logs})
    assert result.sources_missing == ["logs"]
    assert result.top_errors == []
    assert result.log_search_url is None


def test_no_kibana_url_means_no_link():
    assert ElasticsearchLogs("http://es:9200").search_url("checkout") is None


def test_rejects_non_http_url():
    with pytest.raises(ValueError, match="http or https"):
        ElasticsearchLogs("file:///etc/passwd")
