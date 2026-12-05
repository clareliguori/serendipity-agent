# Container image for running serendipity reports on a schedule in AWS (see infra/)
FROM node:22-bookworm-slim AS node

FROM python:3.12-slim-bookworm

# Node is needed for the filesystem and Brave search MCP servers, which the agent starts with npx
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g \
        @modelcontextprotocol/server-filesystem@2.4.1 \
        @brave/brave-search-mcp-server@2.2.0 \
    && npm cache clean --force

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements-lock.txt ./requirements-lock.txt
COPY cloud/requirements.txt ./cloud/requirements.txt
# libatomic1 is needed by the Node runtime bundled with Playwright. Xvfb provides a virtual
# display so Chromium can run headed (see cloud/entrypoint.sh).
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 xvfb \
    && pip install -r requirements-lock.txt -r cloud/requirements.txt \
    && playwright install --with-deps chromium \
    # readabilipy otherwise runs npm install at first use, which fails as a non-root user
    && cd "$(python -c 'import os, readabilipy; print(os.path.dirname(readabilipy.__file__))')/javascript" \
    && npm install --omit=dev && npm cache clean --force && cd /app \
    && rm -rf /var/lib/apt/lists/*

COPY serendipity_agent.py ./
COPY src ./src
COPY agent_scripts ./agent_scripts
COPY cloud ./cloud

RUN useradd --create-home --uid 1000 serendipity
USER serendipity

# Chromium's sandbox needs privileges Fargate doesn't grant, so the container is the isolation
# boundary. Fargate's /dev/shm is small, so Chromium uses /tmp instead.
ENV PLAYWRIGHT_CHROMIUM_ARGS="--no-sandbox --disable-dev-shm-usage" \
    STRANDS_BROWSER_HEADLESS=false \
    BYPASS_TOOL_CONSENT=true \
    SERENDIPITY_AWS_PROFILE=""

ENTRYPOINT ["/app/cloud/entrypoint.sh"]
CMD ["python", "-m", "cloud.run_report"]
