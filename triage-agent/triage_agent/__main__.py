import os
import signal
import sys
import threading

from . import retention
from .chat_tickets import Chat, ResolvedTickets, Tickets
from .history import PastTriages
from .logs import ElasticsearchLogs
from .model import RuleModel
from .notify import ChatNotifier, stored_thread
from .runbooks import Runbooks
from .server import make_server
from .store import MemoryStore, PostgresStore, Store
from .triage import DEFAULT_SOURCES_TIMEOUT


def make_store() -> tuple[Store, str]:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        return MemoryStore(), "memory"
    store = PostgresStore(dsn)
    store.migrate()  # also fails fast if the database is unreachable
    return store, "postgres"


def make_sources(store: Store) -> dict:
    """Context sources: earlier triages always, the rest each turned on by its own setting."""
    sources = {"history": PastTriages(store)}
    if es_url := os.environ.get("ELASTICSEARCH_URL"):
        sources["logs"] = ElasticsearchLogs(es_url, kibana_url=os.environ.get("KIBANA_URL"))
    if runbooks_url := os.environ.get("RUNBOOKS_URL"):
        sources["runbook"] = Runbooks(runbooks_url)
    if chat_url := os.environ.get("CHAT_URL"):
        sources["chat"] = Chat(chat_url)
    if tickets_url := os.environ.get("TICKETS_URL"):
        sources["tickets"] = Tickets(tickets_url)
        sources["resolved_tickets"] = ResolvedTickets(tickets_url)
    return sources


def main() -> int:
    port = int(os.environ.get("PORT", "8080"))
    retention_days = retention.parse_days(os.environ.get("TRIAGE_RETENTION_DAYS"))
    store, store_name = make_store()
    sources = make_sources(store)
    sources_timeout = float(os.environ.get("SOURCES_TIMEOUT", DEFAULT_SOURCES_TIMEOUT))
    notify = None
    if notify_url := os.environ.get("NOTIFY_URL"):
        channel = os.environ.get("NOTIFY_CHANNEL", "#oncall")
        notify = ChatNotifier(notify_url, channel, find_thread=stored_thread(store))
    server = make_server(port, RuleModel(), store, sources, sources_timeout, notify)

    # Containers stop with SIGTERM. Finish in-flight requests instead of being killed.
    def shutdown(signum, _frame):
        print(f"received signal {signum}, shutting down", flush=True)
        threading.Thread(target=server.shutdown).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    print(
        f"triage-agent listening on :{port} (model: rules, store: {store_name}, "
        f"sources: {', '.join(sources) or 'none'}, sources timeout: {sources_timeout}s, "
        f"notify: {notify.channel if notify else 'off'})",
        flush=True,
    )
    stop_retention = retention.start(store, retention_days)
    server.serve_forever()
    if stop_retention:
        stop_retention.set()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
