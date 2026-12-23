#!/usr/bin/env sh
# End-to-end check of the running Compose stack. It breaks checkout, waits for
# the alert to travel Prometheus -> Alertmanager -> agent, then restarts the
# agent and checks the triage is still there, so it came from Postgres. It also
# checks the triage carries the steps from the alert's runbook, the open and
# resolved customer tickets from mock-sources, and that it was posted in a
# thread in the on-call channel that tags the on-call engineer, and that the
# terminal CLI shows it.
#
# Run it against a fresh stack:
#   docker compose up -d --build --wait && scripts/smoke-test.sh
set -eu
cd "$(dirname "$0")/.."

AGENT=${AGENT_URL:-http://localhost:8080}
CHECKOUT=${CHECKOUT_URL:-http://localhost:8081}
CHAT=${CHAT_URL:-http://localhost:8084}
TIMEOUT=${SMOKE_TIMEOUT:-180}
ALERT=CheckoutHigh5xxRate

# Prints the stored triage for $ALERT and succeeds, or fails if there is none yet.
find_triage() {
  curl -fsS "$AGENT/triages" | python3 -c '
import json, sys
found = [t for t in json.load(sys.stdin) if t["alert"] == sys.argv[1]]
if not found:
    sys.exit(1)
print(json.dumps(found[-1], indent=2))
' "$ALERT"
}

wait_for_triage() {
  start=$(date +%s)
  until find_triage >/dev/null 2>&1; do
    if [ $(($(date +%s) - start)) -ge "$TIMEOUT" ]; then
      echo "FAIL: no $ALERT triage after ${TIMEOUT}s" >&2
      exit 1
    fi
    sleep 5
  done
  echo "$(($(date +%s) - start))"
}

if find_triage >/dev/null 2>&1; then
  echo "FAIL: a $ALERT triage already exists. Start from a fresh stack: docker compose down -v" >&2
  exit 1
fi

echo "Breaking checkout: 80% of requests now fail"
curl -fsS -X POST "$CHECKOUT/admin/fail-rate?rate=0.8" >/dev/null
trap 'curl -fsS -X POST "$CHECKOUT/admin/fail-rate?rate=0" >/dev/null || true' EXIT

echo "Waiting up to ${TIMEOUT}s for the agent to triage $ALERT"
elapsed=$(wait_for_triage)
echo "ok: triage stored after ${elapsed}s"

# The alert links http://runbooks/checkout-5xx.md, so its steps must be in the triage.
steps=$(find_triage | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["runbook_steps"]))')
if [ "$steps" -eq 0 ]; then
  echo "FAIL: the triage has no runbook steps" >&2
  exit 1
fi
echo "ok: triage has $steps runbook steps"

# mock-sources has open checkout tickets, so the triage must list them.
tickets=$(find_triage | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["tickets"]))')
if [ "$tickets" -eq 0 ]; then
  echo "FAIL: the triage has no customer tickets" >&2
  exit 1
fi
echo "ok: triage has $tickets customer tickets"

# mock-sources has checkout tickets resolved in the last 120 days, each with its fix.
resolved=$(find_triage | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["resolved_tickets"]))')
if [ "$resolved" -eq 0 ]; then
  echo "FAIL: the triage has no resolved tickets" >&2
  exit 1
fi
echo "ok: triage has $resolved resolved tickets with fixes"

# The newest one raised by this same alert is the "fixed before" hint.
fixed=$(find_triage | python3 -c 'import json, sys; print(json.load(sys.stdin)["fixed_before"] or "")')
case "$fixed" in
  SUP-*) echo "ok: triage says what fixed $ALERT before: ${fixed%%:*}" ;;
  *) echo "FAIL: the triage has no fix from an earlier $ALERT ticket" >&2; exit 1 ;;
esac

# The triage ranks its likely causes. This alert was fixed before, so that fix
# must be one of them.
find_triage | python3 -c '
import json, sys
t = json.load(sys.stdin)
causes = t["likely_causes"]
if not causes or t["likely_cause"] != causes[0]:
    sys.exit("FAIL: the triage has no ranked likely causes")
if not any(c.startswith("Same as last time: SUP-") for c in causes):
    sys.exit("FAIL: the earlier fix is not among the likely causes")
print(f"ok: {len(causes)} ranked likely causes, first: {causes[0][:60]}")
' || exit 1

# The agent opens a thread for the alert in the on-call channel: the first post
# tags the on-call engineer, and the triage is the reply.
thread=$(find_triage | python3 -c '
import json, sys
n = json.load(sys.stdin)["notification"] or {}
print(n.get("thread", ""))
')
if [ -z "$thread" ]; then
  echo "FAIL: the triage was not posted to the on-call channel" >&2
  exit 1
fi
curl -fsS "$CHAT/chat/thread?id=$thread" | python3 -c '
import json, sys
t = json.load(sys.stdin)
if not t["root"]["text"].startswith("@sam ") or not t["replies"]:
    sys.exit("FAIL: thread does not tag @sam first or has no triage reply")
' || exit 1
echo "ok: triage posted in thread $thread, tagging @sam"

# The shift handoff lists the alert and gives the next on-call something to do.
curl -fsS "$AGENT/handoff?hours=1" | python3 -c '
import json, sys
h = json.load(sys.stdin)
alerts = [a["alert"] for a in h["alerts"]]
items = len(h["action_items"])
if sys.argv[1] not in alerts or not items:
    sys.exit(f"FAIL: handoff lists {alerts} with {items} action items")
print(f"ok: handoff lists {alerts} with {items} action item(s)")
' "$ALERT" || exit 1

# The terminal CLI, run inside the agent container, shows the same triage.
latest=$(docker compose exec -T agent python -m triage_agent.cli latest --alert "$ALERT") || {
  echo "FAIL: triage CLI could not show the latest $ALERT triage" >&2; exit 1; }
printf '%s\n' "$latest" | grep -q "^Impact: " || {
  echo "FAIL: triage CLI output has no Impact line" >&2; exit 1; }
echo "ok: triage CLI shows the latest $ALERT triage"

echo "Restarting the agent: the triage must come back from Postgres"
docker compose restart agent >/dev/null 2>&1
docker compose up -d --wait agent >/dev/null 2>&1
find_triage >/dev/null || { echo "FAIL: triage missing after agent restart" >&2; exit 1; }
echo "ok: triage survived the restart"
find_triage
