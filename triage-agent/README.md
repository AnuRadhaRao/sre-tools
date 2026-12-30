# triage-agent

A service that receives an alert and returns a short triage summary for the on-call engineer: impact, likely cause, top errors and runbook steps.

It's a personal project. The goal is an on-call triage agent that pulls together chat history, customer tickets, logs and the runbook for an incoming alert, so the on-call engineer can triage quickly. All the data in this repo is made up. I'm also using it to practise the ideas from TechWorld with Nana's [Docker Tutorial for Beginners](https://www.youtube.com/playlist?list=PLy7NrYWoggjwPggqtFsI_zMAwvG0SqYCb) playlist.

## What works today

- `POST /webhook/alertmanager` accepts an [Alertmanager webhook](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config) body, triages each firing alert, and returns the results. Resolved alerts are skipped.
- `GET /triages` lists stored triages, oldest first. With `DATABASE_URL` set they're kept in Postgres and survive restarts; without it they're held in memory.
- **Shift handoff:** `GET /handoff?hours=12` summarizes the last `hours` (1 to 72, default 12) for the next on-call engineer ([`handoff.py`](triage_agent/handoff.py)). It lists each alert that fired, how often, its latest likely cause and its chat thread, then numbered action items from plain rules: an alert that fired more than once needs a lasting fix; open customer tickets need a reply; an alert that fired in the last hour may still be going; a source that couldn't be reached left a triage incomplete; a triage that wasn't posted to chat may not have been seen. `text` holds the whole handoff as a chat message ready to paste. Resolved alerts aren't tracked yet, so "still going" is a check, not a fact.
- **Terminal CLI:** `python3 -m triage_agent.cli` reads the agent from the on-call engineer's laptop ([`cli.py`](triage_agent/cli.py)). It needs only Python 3.10 or later, no installs: run it from this folder.
  - `latest [--alert NAME]` prints the newest triage the way it was posted to chat.
  - `list [--alert NAME]` prints one line per stored triage: when, severity, alert and likely cause.
  - `handoff [--hours 12]` prints the shift handoff message, ready to paste.

  `TRIAGE_URL` (or `--url`) picks the agent, default `http://127.0.0.1:8080`, the port Compose publishes. It exits 1 when there's nothing to show and 2 when the agent can't be reached or rejects the request, so it fits in scripts.
- `GET /healthz` returns `200 {"status": "ok"}` while the process is serving.
- **Ranked likely causes:** each triage lists up to 3 `likely_causes`, most likely first, each with the reason it's there, and `likely_cause` is the first of them ([`model.py`](triage_agent/model.py)). They're ranked by plain rules, with no AI model, so the same evidence always gives the same list:
  1. an error that is in the logs now and was also blamed in an earlier triage of the same alert;
  2. the most common error in the logs;
  3. the fix from the newest resolved ticket raised by the same alert ("Same as last time");
  4. the other common errors, in order.

  With none of these, the alert's description is the only cause listed. Impact, top errors and runbook steps are copied from the sources unchanged.
- **Logs source:** with `ELASTICSEARCH_URL` set, the agent counts the last 15 minutes of errors for the alert's `service` label in Elasticsearch ([`logs.py`](triage_agent/logs.py)). It adds the top 3 to the triage, plus a Kibana link to the same search when `KIBANA_URL` is set. If Elasticsearch can't be reached, the triage still goes ahead and lists `logs` in `sources_missing`.
- The demo `checkout` service logs each failure as JSON, and with the `logs` profile those lines are searchable in Elasticsearch and Kibana.
- The summary is checked for all its fields, with at least one ranked cause, before it's returned. A context source that fails is listed in `sources_missing` instead of failing the triage.
- An nginx container serves the runbooks in [`runbooks/pages`](runbooks/pages) as Markdown, at the address each alert's `runbook_url` points to.
- **Chat and tickets sources:** with `CHAT_URL` and `TICKETS_URL` set, the agent adds the latest chat messages and open customer tickets for the alert's `service` from the last hour ([`chat_tickets.py`](triage_agent/chat_tickets.py)). The open tickets are counted for `impact`. In Compose both point at `mock-sources`, which serves made-up data. If either can't be reached, it's listed in `sources_missing` and the other still shows. Tickets resolved for the same `service` in the last 120 days come back too, as `resolved_tickets`, each with how it was fixed. Tickets raised by the same alert come first, and the newest of those becomes `fixed_before`, shown in the on-call message as "Fixed before"; another alert's fix is never shown there.
- **Runbook source:** with `RUNBOOKS_URL` set, the agent fetches the alert's `runbook_url` and puts the numbered items under its `## Steps` heading into `runbook_steps` ([`runbooks.py`](triage_agent/runbooks.py)). The URL comes from whoever posts the alert, so only URLs under `RUNBOOKS_URL` are fetched; any other URL, or a runbook that can't be read, lists `runbook` in `sources_missing`.
- **History source:** every triage lists up to 3 earlier triages of the same alert from the agent's store, newest first, with when they happened, what was suspected, and the chat thread they were discussed in ([`history.py`](triage_agent/history.py)). It's always on and needs no setting. With Postgres it survives restarts, so a repeat of last week's alert shows last week's triage. The on-call message adds a "Seen before" line.
- **Sources run in parallel:** the agent asks every source at the same time and waits at most `SOURCES_TIMEOUT` seconds (default 5) for all of them together ([`triage.py`](triage_agent/triage.py)). A source that hasn't answered by then is listed in `sources_missing`, and the triage is stored with whatever the others returned, so one slow tool can't hold up the page.
- **On-call notification:** with `NOTIFY_URL` set, each alert gets one thread in the `NOTIFY_CHANNEL` chat channel (default `#oncall`) as soon as its triage is ready ([`notify.py`](triage_agent/notify.py)). The first post tags whoever is on call for the alert's `service`, so they're notified directly without crowding the channel; the triage goes in as the reply: impact, the numbered likely causes, the first runbook step, and the Kibana and runbook links. Others can join in the thread. If the same alert fires again, the new triage goes into the same thread and tags the engineer again, also after an agent restart: each stored triage records its thread, so the agent finds it in Postgres. A failed post is logged and the triage is still stored, with `notification: null`. The chat source skips the agent's own posts.

**Retention:** triages older than `TRIAGE_RETENTION_DAYS` (default 120) are deleted on start and then every hour, so the store doesn't grow forever ([`retention.py`](triage_agent/retention.py)). 120 days keeps an alert's history across a major service change. `TRIAGE_RETENTION_DAYS=0` keeps everything. Each run logs how many triages it deleted.

Apart from the Postgres driver ([psycopg](https://www.psycopg.org/psycopg3/)), it uses only the Python standard library. The agent creates its table on start ([`schema.sql`](triage_agent/schema.sql)); the full triage is stored as JSONB next to the columns worth filtering on.

## How a triage is put together

When an alert fires, the agent asks each context source about the alert's `service` and combines the answers. Each source is a plain HTTP call, so a stand-in can be swapped for the real system by changing its URL:

```text
 checkout breaks ──> Prometheus ──> Alertmanager ──> agent
                                                       │  alert: service=checkout
             ┌─────────────────┬───────────────┬───────┴──────────┐
             ▼                 ▼               ▼                  ▼
       Elasticsearch       runbooks       mock-sources        mock-sources
       (top errors)        (steps)        /chat               /tickets
             │                 │               │                  │
             └─────────────────┴───────┬───────┴──────────────────┘
                                       ▼
                         triage: impact, ranked likely causes, top errors,
                    chat, tickets, steps, earlier triages
                                       │
                         ┌─────────────┴─────────────┐
                         ▼                           ▼
                     Postgres              thread in #checkout-oncall,
                  (GET /triages)          tagging @<on-call engineer>
```

`mock-sources` stands in for a team chat and a customer ticket system: it answers the same kind of question a real one would ("what's being said about checkout in the last hour?") from made-up data. A source that doesn't answer is listed in `sources_missing`, and the triage goes ahead with the rest.

## Run locally

Requires Python 3.10 or later.

```sh
cd triage-agent
pip install -r requirements.txt
PORT=8080 python3 -m triage_agent      # in-memory store; set DATABASE_URL to use Postgres
curl -X POST localhost:8080/webhook/alertmanager \
  -H 'Content-Type: application/json' -d @examples/alert.json
```

`examples/alert.json` is a made-up alert. The service stops cleanly on `SIGTERM` or `Ctrl+C`.

## Run in Docker

```sh
cd triage-agent
docker build -t triage-agent:dev .
docker run --rm -p 8080:8080 triage-agent:dev
```

Then send `examples/alert.json` as above.

The Dockerfile has three stages:

| Stage | Base | What it does |
| --- | --- | --- |
| `test` | `python:3.12-slim` | Installs pytest and runs the test suite. A failing test fails the build. |
| `build` | `python:3.12-alpine` | Byte-compiles the package. |
| `runtime` | `python:3.12-alpine` | Holds only the compiled package. This is the image you run. |

Base images are pinned by digest, so a rebuild uses the same bases until the pin is updated. The runtime image is about 99 MB. That was 74 MB before the Postgres driver was added (psycopg's binary wheel bundles libpq), and 177 MB with the earlier single-stage `python:3.12-slim` build. It runs the app with `python -m triage_agent`, so `docker stop` reaches the process directly and it shuts down in under a second.

The runtime image also:

- runs as an unprivileged user (uid `10001`), so the app can read its code but can't change it;
- has a `HEALTHCHECK` that calls `/healthz` every 30 seconds, so `docker ps` shows `healthy` or `unhealthy`;
- carries standard [OCI labels](https://github.com/opencontainers/image-spec/blob/main/annotations.md) for the title, source, version and git commit. Pass the last two at build time:

```sh
docker build -t triage-agent:dev \
  --build-arg VERSION=0.1.0 --build-arg REVISION=$(git rev-parse --short HEAD) .
docker inspect -f '{{json .Config.Labels}}' triage-agent:dev
```

## Run the stack with Compose

`compose.yaml` runs the agent with everything it needs to receive a real alert, on one network called `triage`:

```text
loadgen ──> checkout <── scrape ── prometheus ──> alertmanager ──> agent ──> postgres <── adminer
```

| Service | Port | What it is |
| --- | --- | --- |
| `agent` | 8080 | This service. |
| `checkout` | 8081 | A small demo service in [`demo/checkout`](demo/checkout/checkout.py) that can be broken on purpose. It serves `/metrics` in Prometheus format. |
| `loadgen` | none | Sends steady traffic to `checkout`, so it has an error rate. |
| `mock-sources` | 8084 (localhost only) | Stand-in for the team chat, the on-call schedule and the customer ticket system, serving made-up messages, tickets and on-call engineers from [`demo/mock-sources/seed.json`](demo/mock-sources/seed.json) at `/chat`, `/tickets` and `/oncall`. `POST /chat` takes the agent's posts and thread replies, kept in memory until a restart. |
| `prometheus` | 9090 | Scrapes `checkout` and evaluates [`monitoring/rules.yml`](monitoring/rules.yml). |
| `alertmanager` | 9093 | Sends every alert to the agent's webhook ([`monitoring/alertmanager.yml`](monitoring/alertmanager.yml)). |
| `postgres` | none | Stores triages on the named volume `pgdata`. Not published to the host. |
| `adminer` | 8082 | Web UI for the database. Log in with server `postgres`, user `triage` and the password from `.env`. |
| `runbooks` | 8083 (localhost only) | nginx serving the runbooks in [`runbooks/pages`](runbooks/pages), read-only, at `http://runbooks/<name>.md` inside the network ([`runbooks/nginx.conf`](runbooks/nginx.conf)). |

Startup is ordered by health, not just by start: the agent and Adminer wait for Postgres, Alertmanager waits for the agent, and Prometheus and `loadgen` wait for `checkout`. The agent and `checkout` images use the same pattern: tests gate the build, the runtime is Alpine, and the app runs as a non-root user with a health check. Third-party images are pinned by version and digest.

The database password comes from a git-ignored `.env` file. Break `checkout` and watch the alert arrive:

```sh
cd triage-agent
cp .env.example .env                                   # then change POSTGRES_PASSWORD
docker compose up -d --build --wait                   # returns once everything is healthy
curl -X POST 'localhost:8081/admin/fail-rate?rate=0.8' # 80% of checkouts now fail
# about a minute later: the rule fires (30s window, 30s "for"), Alertmanager groups it for 10s
curl -s localhost:8080/triages                         # the agent's triage of CheckoutHigh5xxRate
curl -s 'localhost:8084/chat/thread?id=m1'              # the same triage, in its thread tagging @sam
curl -X POST 'localhost:8081/admin/fail-rate?rate=0'   # fix it again
docker compose down && docker compose up -d --wait     # triages are still there afterwards
curl -s localhost:8080/triages
docker compose down -v                                 # -v also deletes the pgdata volume
```

[`scripts/smoke-test.sh`](scripts/smoke-test.sh) runs the same check end to end against a fresh stack. It breaks `checkout`, waits up to 3 minutes for the triage, checks that it carries the runbook's steps the open customer tickets and the resolved ones, and was posted in a thread that tags the on-call engineer, then restarts the agent and checks that the triage came back from Postgres:

```sh
docker compose up -d --build --wait && scripts/smoke-test.sh
docker compose down -v
```

The rule's windows are seconds rather than minutes so the demo is quick. Inside the network, services reach each other by name, for example `http://agent:8080/healthz`. That is also how the alert's `runbook_url`, `http://runbooks/checkout-5xx.md`, resolves; from the host, the same runbook is at `localhost:8083/checkout-5xx.md`.

### Logs in Elasticsearch and Kibana

Each failed checkout writes one JSON log line with a made-up cause in `error.type`. Some causes are more common than others, so there is always a clear top error. Elasticsearch, Kibana and Filebeat collect those lines. They sit behind the `logs` [profile](https://docs.docker.com/compose/how-tos/profiles/) because Elasticsearch and Kibana need about 2 GB of memory between them:

| Service | Port | What it is |
| --- | --- | --- |
| `elasticsearch` | 9200 (localhost only) | Stores the log events on the named volume `esdata`. Single node, heap capped at 512 MB. |
| `kibana` | 5601 (localhost only) | Search the logs in Discover with the data view `filebeat-*`. |
| `filebeat` | none | Finds the `checkout` container through the Docker socket and ships its log lines ([`logging/filebeat.yml`](logging/filebeat.yml)). |

```sh
docker compose --profile logs up -d --build --wait
curl -X POST 'localhost:8081/admin/fail-rate?rate=0.8'   # break checkout for a minute
curl -X POST 'localhost:8081/admin/fail-rate?rate=0'
curl -s localhost:9200/filebeat-*/_search -H 'Content-Type: application/json' -d '{
  "size": 0,
  "query": {"term": {"service.name": "checkout"}},
  "aggs": {"top_errors": {"terms": {"field": "error.type"}}}
}'                                                         # failures counted by cause
docker compose --profile logs down -v
```

With the `logs` profile running, a triage of `CheckoutHigh5xxRate` names the real top errors:

```json
"top_errors": [
  "PaymentGatewayTimeout: payment gateway did not answer within 5s (107 in the last 15m)",
  "InventoryUnavailable: inventory service returned 503 (57 in the last 15m)",
  "OrdersDbConnectionReset: connection to the orders database was reset (13 in the last 15m)"
],
"log_search_url": "http://localhost:5601/app/discover#/?..."
```

Without the profile, the agent still triages the alert and reports `"sources_missing": ["logs"]`. The Kibana link opens Discover with the same filter. On a fresh Kibana, create the `filebeat-*` data view once first.

Security is turned off in Elasticsearch so the demo needs no certificates or passwords, and both ports are bound to localhost. That is only acceptable on a laptop. The disk-usage check is also off, because it stops a single-node demo once the disk is 90% full.

## Image registry

The image is never published to a public registry. It's kept in a private Docker Hub repository, `anuradhaarao12/devopslearning`. That one repository holds images for several projects, so tags are prefixed with the project name: `triage-agent-<version>`.

The version lives in [`VERSION`](VERSION), so a release starts as a reviewed change to that file. [`scripts/release.sh`](scripts/release.sh) builds the image, tags it, and checks that its labels name the version and the git commit it was built from. It refuses a malformed version or uncommitted changes, so a label always points at real code. Without `--push` it's a dry run.

```sh
scripts/release.sh            # build and tag anuradhaarao12/devopslearning:triage-agent-0.1.0
docker login
scripts/release.sh --push     # build, tag and push it
docker image inspect anuradhaarao12/devopslearning:triage-agent-0.1.0 \
  --format '{{json .Config.Labels}}'
```

With `--push` it builds the image for both `linux/amd64` and `linux/arm64`, so it runs natively on Intel machines and Apple silicon, and it refuses to push over a tag that's already in the registry: a new release always needs a new `VERSION`.

Releases normally come from CI, not a laptop. The [`Release triage-agent`](../.github/workflows/triage-agent-release.yaml) workflow runs `scripts/release.sh --push` when a change to `VERSION` lands on `main` (so it has already passed every check), or by hand from the Actions tab, and writes the digest into the job summary. It needs two repository secrets: `DOCKERHUB_USERNAME`, and `DOCKERHUB_TOKEN`, a Docker Hub personal access token with Read & Write access.

After a push, the script prints the image's digest (`sha256:…`). A tag can be pushed over, but a digest always names the same image, so set `TRIAGE_DIGEST` to it in `.env` and the deploy file pulls exactly that image, for everyone who uses it.

Pulling it needs Docker Hub credentials with access to that repository.

## Deploy a release

[`compose.deploy.yaml`](compose.deploy.yaml) runs a released image from the registry with its Postgres store, and nothing else: no demo services and no build. The tag comes from `TRIAGE_VERSION` (default `0.1.0`), and each source stays off until its `*_URL` is set in `.env`.

```sh
docker login
docker compose -f compose.deploy.yaml up -d --wait
TRIAGE_VERSION=0.2.0 docker compose -f compose.deploy.yaml up -d --wait   # roll forward, or back
```

Both containers are locked down:

- the root filesystem is read-only, with a small `tmpfs` for scratch files;
- `no-new-privileges` is set and all Linux capabilities are dropped. The agent needs none, and Postgres keeps only the five its entrypoint uses to own its data directory and switch to the `postgres` user;
- memory and CPU are capped (agent 128 MB and half a CPU, Postgres 256 MB and one CPU);
- the API is published on `127.0.0.1` only, so put a reverse proxy in front to expose it.

The agent still runs as the image's non-root user (uid 10001), and the triages live on the `pgdata` volume, so they survive a restart or a version change.

A lint check in CI reads the resolved deploy file (`docker compose -f compose.deploy.yaml config`) and fails if any service loses one of these settings, so an edit can't quietly loosen it.

## Test

```sh
cd triage-agent
pip install -r requirements-dev.txt
pytest
```

The store tests also run against Postgres when `TEST_DATABASE_URL` is set; without it, those cases are skipped and only the in-memory store is tested:

```sh
docker run -d --name pg-test -e POSTGRES_PASSWORD=test -p 15432:5432 postgres:17.10-alpine
TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:15432/postgres pytest
docker rm -f pg-test
```

In CI, [`.github/workflows/triage-agent.yaml`](../.github/workflows/triage-agent.yaml) runs the following on every change under `triage-agent/` other than README files. Its **CI passed** job is the check `main` requires before a merge (see the [repo README](../README.md#merging-to-main)):

- It builds the three images (agent, `checkout` and `mock-sources`) with Buildx, with layers cached per image in the GitHub Actions cache. Each Dockerfile's test stage runs the unit tests, so a failing test fails the build.
- It scans each image with [Trivy](https://trivy.dev) and fails if there is a HIGH or CRITICAL vulnerability that already has a fix, in Alpine packages or Python libraries.
- It runs the tests against a Postgres service container. `REQUIRE_DATABASE_TESTS=1` is set there, so if the database is missing, the Postgres cases fail instead of being skipped.
- It loads the two images it just built, starts the whole Compose stack with a throwaway password, and runs the smoke test. If it fails, the job prints every container's logs.
