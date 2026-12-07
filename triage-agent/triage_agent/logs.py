"""Top errors for an alert's service, from the logs in Elasticsearch.

The checkout service logs each failure as JSON with `service.name` and
`error.type`; Filebeat ships those lines into the `filebeat-*` indices.
This source counts the recent errors by type and returns the most common
ones, plus a Kibana link that opens the same search.
"""

import json
import urllib.parse
import urllib.request

from .alerts import Alert


class ElasticsearchLogs:
    def __init__(
        self,
        url: str,
        kibana_url: str | None = None,
        index: str = "filebeat-*",
        window: str = "15m",
        size: int = 3,
        timeout: float = 3.0,
    ):
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise ValueError(f"ELASTICSEARCH_URL must be http or https, got {url!r}")
        self.url = url.rstrip("/")
        self.kibana_url = kibana_url.rstrip("/") if kibana_url else None
        self.index = index
        self.window = window
        self.size = size
        self.timeout = timeout

    def query(self, service: str) -> dict:
        """The Elasticsearch search body: error counts by type for one service."""
        return {
            "size": 0,
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"service.name": service}},
                        {"term": {"level": "error"}},
                        {"range": {"@timestamp": {"gte": f"now-{self.window}"}}},
                    ]
                }
            },
            "aggs": {
                "top_errors": {
                    "terms": {"field": "error.type", "size": self.size},
                    "aggs": {"example": {"top_hits": {"size": 1, "_source": ["message"]}}},
                }
            },
        }

    def search_url(self, service: str) -> str | None:
        """A Kibana Discover link showing the same errors."""
        if not self.kibana_url:
            return None
        kql = f'service.name : "{service}" and level : "error"'
        state = (
            f"_g=(time:(from:now-{self.window},to:now))&_a=(query:(language:kuery,query:'{kql}'))"
        )
        return f"{self.kibana_url}/app/discover#/?{urllib.parse.quote(state, safe='=&():,')}"

    def __call__(self, alert: Alert) -> dict:
        service = alert.labels.get("service")
        if not service:
            return {}  # nothing to search for; not a failure
        # The URL comes from the agent's own config and is checked to be http(s) above.
        req = urllib.request.Request(  # noqa: S310
            f"{self.url}/{self.index}/_search",
            data=json.dumps(self.query(service)).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
            body = json.load(resp)
        errors = []
        for bucket in body["aggregations"]["top_errors"]["buckets"]:
            hits = bucket["example"]["hits"]["hits"]
            message = hits[0]["_source"].get("message", "") if hits else ""
            errors.append(
                f"{bucket['key']}: {message} ({bucket['doc_count']} in the last {self.window})"
            )
        return {"top_errors": errors, "log_search_url": self.search_url(service)}
