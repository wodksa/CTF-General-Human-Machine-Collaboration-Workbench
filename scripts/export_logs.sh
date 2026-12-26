#!/usr/bin/env bash
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <challenge_name_or_project_id> [archive_label]" >&2
  echo "Example: $0 smoke_test" >&2
  echo "Example: $0 proj_001 crypto_rsa" >&2
  exit 1
fi

QUERY="$1"
LABEL="${2:-$1}"
SAFE_LABEL="$(printf '%s' "$LABEL" | sed 's/[^a-zA-Z0-9._-]/_/g')"

if [ -f /opt/cairn-ciscn/configs/.env ]; then
  set -a
  # shellcheck disable=SC1091
  source /opt/cairn-ciscn/configs/.env
  set +a
fi

SERVER_URL="${CAIRN_SERVER_URL:-http://127.0.0.1:8090}"
OUT_DIR="/opt/cairn-ciscn/submissions"
mkdir -p "$OUT_DIR"
OUT_TAR="${OUT_DIR}/${SAFE_LABEL}_logs.tar.gz"

TMP_DIR="$(mktemp -d /tmp/cairn-export-XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT

BUNDLE="${TMP_DIR}/${SAFE_LABEL}_logs"
mkdir -p "$BUNDLE/blackboard" "$BUNDLE/dispatcher_logs" "$BUNDLE/workspace" "$BUNDLE/agent_traces"

PROJECT_INFO="$(/opt/cairn-ciscn/Cairn/cairn/.venv/bin/python - "$SERVER_URL" "$QUERY" << 'PY'
import json, sys, urllib.request
server, query = sys.argv[1].rstrip("/"), sys.argv[2]
with urllib.request.urlopen(f"{server}/projects", timeout=10) as r:
    projects = json.loads(r.read().decode("utf-8"))
match = None
for p in projects:
    if p["id"].lower() == query.lower() or p["title"].lower() == query.lower():
        match = p
        break
if match is None:
    for p in reversed(projects):
        if query.lower() in p["title"].lower():
            match = p
            break
if match is None:
    print("NOT_FOUND")
    sys.exit(0)
print(f"{match['id']}\t{match['title']}\t{match['status']}")
PY
)"

if [ "$PROJECT_INFO" = "NOT_FOUND" ] || [ -z "$PROJECT_INFO" ]; then
  echo "[ERROR] No Cairn project matched '$QUERY' on $SERVER_URL" >&2
  echo "Available projects:" >&2
  curl -fsS "$SERVER_URL/projects" || true
  exit 2
fi

PID="$(printf '%s' "$PROJECT_INFO" | cut -f1)"
TITLE="$(printf '%s' "$PROJECT_INFO" | cut -f2)"
STATUS="$(printf '%s' "$PROJECT_INFO" | cut -f3)"
echo "[*] Exporting project: id=${PID}, title=${TITLE}, status=${STATUS}"

# 1. Blackboard state & chronological reasoning timeline from Cairn Server
curl -fsS "${SERVER_URL}/projects/${PID}" -o "${BUNDLE}/blackboard/project_detail.json"
curl -fsS "${SERVER_URL}/projects/${PID}/export?format=yaml" -o "${BUNDLE}/blackboard/fact_graph.yaml"
curl -fsS "${SERVER_URL}/projects/${PID}/export?format=timeline" -o "${BUNDLE}/blackboard/reasoning_timeline.txt"

# 2. Dispatcher & server logs
for lf in /opt/cairn-ciscn/logs/*.log; do
  [ -f "$lf" ] || continue
  cp "$lf" "${BUNDLE}/dispatcher_logs/"
  if grep -q "project=${PID}" "$lf" 2>/dev/null; then
    grep "project=${PID}" "$lf" > "${BUNDLE}/dispatcher_logs/$(basename "$lf" .log)_${PID}.log" || true
  fi
done

# 3. Container workspace (Exp/solve scripts) & agent reasoning transcripts (excluding bulky .tmp/skills caches)
CONTAINER="cairn-dispatch-${PID}"
if docker inspect "$CONTAINER" >/dev/null 2>&1; then
  echo "[*] Extracting workspace & reasoning traces from container ${CONTAINER}..."
  docker cp "${CONTAINER}:/home/kali/workspace/." "${BUNDLE}/workspace/" 2>/dev/null || true
  rm -rf "${BUNDLE}/workspace/.agents" "${BUNDLE}/workspace/.claude" "${BUNDLE}/workspace/.git" \
         "${BUNDLE}/workspace/AGENTS.md" "${BUNDLE}/workspace/CLAUDE.md"

  docker cp "${CONTAINER}:/tmp/cairn-prompts" "${BUNDLE}/agent_traces/cairn-prompts" 2>/dev/null || true
  docker cp "${CONTAINER}:/tmp/cairn-pi" "${BUNDLE}/agent_traces/cairn-pi" 2>/dev/null || true

  # Codex full JSONL reasoning sessions + history + logs (skip .tmp plugin clones & static skills)
  mkdir -p "${BUNDLE}/agent_traces/codex"
  for sub in sessions log history.jsonl; do
    docker cp "${CONTAINER}:/home/kali/.codex/${sub}" "${BUNDLE}/agent_traces/codex/${sub}" 2>/dev/null || true
  done
  docker cp "${CONTAINER}:/home/kali/.claude/projects" "${BUNDLE}/agent_traces/claude_projects" 2>/dev/null || true
  docker inspect "$CONTAINER" > "${BUNDLE}/agent_traces/container_inspect.json" 2>/dev/null || true
else
  echo "[WARN] Container ${CONTAINER} not found (may have been removed); exporting server/log data only."
fi

# 4. Metadata manifest
cat << META > "${BUNDLE}/MANIFEST.txt"
Exported At : $(date -Iseconds)
Project ID  : ${PID}
Title       : ${TITLE}
Status      : ${STATUS}
Container   : ${CONTAINER}
Server URL  : ${SERVER_URL}
META

tar -czf "$OUT_TAR" -C "$TMP_DIR" "${SAFE_LABEL}_logs"
echo "[OK] Archive created: ${OUT_TAR} ($(du -h "$OUT_TAR" | cut -f1))"
