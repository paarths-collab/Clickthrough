# The image the agent under test runs in, for benchmark runs (docs/benchmark-runner.md).
# Not the browser sandbox of a project install: install.sh copies only sandbox/Dockerfile.
#
#   docker build -f sandbox/agent/Dockerfile \
#     --build-arg CLAUDE_CODE_VERSION=<x.y.z> --build-arg PLAYWRIGHT_MCP_VERSION=<x.y.z> \
#     -t ct-agent:<tag> sandbox/agent
#
# Both versions are required: the build fails without them, so no run uses whatever was latest
# on the day. Record the image id the runner reports with the results.
#
# The base has Node, the Playwright browsers and their system libraries (the sample app needs
# Node 22.13 or newer). Python 3 and PyYAML are for the pack's own tools.
FROM mcr.microsoft.com/playwright:v1.58.0-noble
ARG CLAUDE_CODE_VERSION
ARG PLAYWRIGHT_MCP_VERSION
RUN test -n "$CLAUDE_CODE_VERSION" && test -n "$PLAYWRIGHT_MCP_VERSION" \
 && apt-get update && apt-get install -y --no-install-recommends python3 python3-yaml git \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
      "@playwright/mcp@${PLAYWRIGHT_MCP_VERSION}" \
 && npm cache clean --force \
 && node --version && claude --version
# The runner mounts the workspace at /workspace and the run's own config and home folders under
# /agent, and runs as the host user's uid, so nothing here is written at run time.
RUN mkdir -p /agent /workspace && chmod 0777 /agent /workspace
WORKDIR /workspace
