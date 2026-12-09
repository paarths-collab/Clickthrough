#!/usr/bin/env bash
# Create the agent's network and start the egress proxy (docs/benchmark-runner.md).
#
#   bash sandbox/agent/network.sh up <log folder>    create both, print the runner's container settings
#   bash sandbox/agent/network.sh down               remove both
#
# ct-agent-internal is a Docker network created with --internal: a container on it has no route
# out. The proxy container is on that network and on the default bridge, and lets through only
# CONNECT to the hosts below. The agent's container joins only ct-agent-internal and gets
# HTTPS_PROXY=http://ct-egress:3128 from the runner. Not run by any test; nothing here has been
# run yet (see "What is not verified" in the doc).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
network=ct-agent-internal
proxy=ct-egress
# The only host the model needs with an API key. Add platform.claude.com only if the confirmation
# run shows that an OAuth token needs it (its log names every host that was refused).
allow=(--allow api.anthropic.com)

case "${1:-}" in
  up)
    log="${2:?give a folder for the egress log}"
    mkdir -p "$log"
    docker network inspect "$network" >/dev/null 2>&1 || docker network create --internal "$network" >/dev/null
    docker run -d --rm --name "$proxy" --network bridge --read-only --cap-drop=ALL \
      --security-opt=no-new-privileges --user "$(id -u):$(id -g)" \
      -v "$here/egress-proxy.py:/egress-proxy.py:ro" -v "$log:/log:rw" \
      python:3.12-slim python3 /egress-proxy.py --listen 0.0.0.0:3128 "${allow[@]}" --log /log/egress.jsonl \
      >/dev/null
    docker network connect "$network" "$proxy"
    echo '"container": {"image": "<ct-agent image>", "network": "'"$network"'", "proxy_url": "http://'"$proxy"':3128",'
    echo '              "memory": "4g", "cpus": 2, "pids_limit": 512}'
    ;;
  down)
    docker rm -f "$proxy" >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    ;;
  *)
    echo "usage: network.sh up <log folder> | down" >&2
    exit 2
    ;;
esac
