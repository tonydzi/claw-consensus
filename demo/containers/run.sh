#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
if ! docker compose version >/dev/null 2>&1; then
    echo "This demo requires Docker and the Docker Compose plugin." >&2
    exit 1
fi

project="claw-demo-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
compose=(docker compose -p "$project")

cleanup() {
    "${compose[@]}" down --volumes --rmi all
}
trap cleanup EXIT

peer() {
    local service="$1"
    shift
    "${compose[@]}" exec -T "$service" "$@"
}

engine() {
    local service="$1"
    shift
    peer "$service" python reference/consensus.py "$@"
}

"${compose[@]}" build hub
"${compose[@]}" up --no-build --detach
peer hub sh -c 'mkdir -p /bus/_decisions && printf "%s\n" "$1" > /bus/_decisions/consensus.json'     sh '{"leader":"HUB-1","round_cap":3,"timeout_min":30}'
engine hub propose "reindex sample documents overnight" --tier 0
proposal_id="$(peer hub python -c 'import json; print(json.loads(open("/bus/_decisions/log-HUB-1.jsonl").readline())["proposal_id"])')"

# Exchange only the pre-partition history, then let both sides act independently.
peer hub tar -C /bus -cf - _decisions | peer laptop tar -C /bus -xf -
engine laptop respond "$proposal_id" accept "agreed"
peer laptop tar -C /bus -cf - _decisions/log-LAPTOP-2.jsonl | peer hub tar -C /bus -xf -
engine hub commit "$proposal_id"
engine laptop commit "$proposal_id"

# Heal by copying the laptop's updated shard to the hub.
peer laptop tar -C /bus -cf - _decisions/log-LAPTOP-2.jsonl | peer hub tar -C /bus -xf -
engine hub tick
peer hub python - "$proposal_id" <<'PY'
import json
from pathlib import Path
import sys

proposal_id = sys.argv[1]
events = []
for shard in Path("/bus/_decisions").glob("log-*.jsonl"):
    for line in shard.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event["proposal_id"] == proposal_id:
            events.append(event)

committers = {event["actor"] for event in events if event["type"] == "COMMIT"}
escalated = any(
    event["type"] == "ESCALATE" and event.get("text", "").startswith("conflict:")
    for event in events
)
print(f"committers={sorted(committers)}, escalated-for-reconcile={escalated}")
sys.exit(0 if committers == {"HUB-1", "LAPTOP-2"} and escalated else 1)
PY
