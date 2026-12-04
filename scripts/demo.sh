#!/usr/bin/env bash
# Send every sample log to the triage API and print the JSON responses.
# Usage: scripts/demo.sh [BASE_URL]      (default http://localhost:8000)
# If API_TOKEN is set in the environment, it is sent as a bearer token (never printed).
set -euo pipefail

BASE_URL="${1:-${BASE_URL:-http://localhost:8000}}"
BASE_URL="${BASE_URL%/}"
SAMPLES_DIR="$(cd "$(dirname "$0")/../samples" && pwd)"

auth=()
if [[ -n "${API_TOKEN:-}" ]]; then
  auth=(-H "Authorization: Bearer ${API_TOKEN}")
fi

pretty() { if command -v jq >/dev/null 2>&1; then jq .; else python3 -m json.tool; fi; }

echo "== GET ${BASE_URL}/health"
curl -fsS --max-time 15 "${BASE_URL}/health" | pretty
echo

fail=0
for f in "${SAMPLES_DIR}"/*.json; do
  name="$(basename "$f" .json)"
  echo "== POST /triage  sample=${name}"
  body_file="$(mktemp)"
  code="$(curl -sS --max-time 120 -o "$body_file" -w '%{http_code}' \
    -H 'Content-Type: application/json' "${auth[@]+"${auth[@]}"}" \
    --data-binary "@${f}" "${BASE_URL}/triage" || echo 000)"
  echo "HTTP ${code}"
  if [[ "$code" == "200" ]]; then pretty < "$body_file"; else cat "$body_file"; echo; fail=1; fi
  rm -f "$body_file"
  echo
done
exit "$fail"
