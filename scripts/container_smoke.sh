#!/bin/sh
# Exercise the image's actual CMD and HEALTHCHECK, isolated from external services.
set -eu
image=${1:?usage: container_smoke.sh IMAGE}
container=$(docker run -d --network none --read-only --tmpfs /tmp --cap-drop ALL \
    --health-interval 2s \
    -e OPENPROJECT_URL=https://openproject.invalid \
    -e OPENPROJECT_API_KEY=test-key -e OPENPROJECT_MCP_AUTH_TOKENS=test-bearer \
    "$image")
trap 'docker rm -f "$container" >/dev/null' EXIT
for attempt in $(seq 1 30); do
    status=$(docker inspect -f '{{.State.Status}}/{{.State.Health.Status}}' "$container")
    case "$status" in
        running/healthy) break ;;
        running/starting) sleep 1 ;;
        *) docker logs "$container"; exit 1 ;;
    esac
done
if [ "$status" != running/healthy ]; then
    docker logs "$container"
    exit 1
fi
# The image ships the optional tracing extra. --check must work offline.
docker exec -e OPENPROJECT_MCP_OTEL=1 "$container" openproject-mcp --transport http --check
docker exec -i "$container" python - <<'PY'
import http.client
import json
import os

assert os.getuid() != 0
request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "smoke", "version": "1"},
}}
connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
connection.request("POST", "/mcp", json.dumps(request), {
    "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
    "Authorization": "Bearer test-bearer",
})
response = connection.getresponse()
assert response.status == 200 and b'"serverInfo"' in response.read()
PY
