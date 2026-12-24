# syntax=docker/dockerfile:1.7
# Zev Bot for Linux: the patched WhatsApp bridge + the pilot (+ optional local panel) in one non-root image.
# Build context = this repository WITH its submodule:  git submodule update --init --recursive
# Not built or tested on the machine this file was written on (no Docker daemon there): see docs/DOCKER.md.

# ---- stage 1: the patched WhatsApp bridge -------------------------------------------------------------------------
# Same steps as scripts/build_bridge_patched.ps1: copy the pinned source, apply the patch table and the Zev Bot patch
# files (docker/patch_bridge.py reads the table from that script), pin whatsmeow, run the patch tests, build with cgo.
FROM golang:1.26.11-bookworm AS bridge
ENV CGO_ENABLED=1 GOTOOLCHAIN=auto
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY third_party/whatsapp-mcp-server/whatsapp-bridge /build/upstream
COPY scripts/build_bridge_patched.ps1 /build/scripts/build_bridge_patched.ps1
COPY scripts/bridge_patch /build/scripts/bridge_patch
COPY docker/patch_bridge.py /build/docker/patch_bridge.py
RUN test -f /build/upstream/go.mod || { echo "bridge source missing: run 'git submodule update --init --recursive' before docker build"; exit 1; }
RUN python3 /build/docker/patch_bridge.py /build/upstream /build/src
WORKDIR /build/src
RUN go get "go.mau.fi/whatsmeow@$(python3 /build/docker/patch_bridge.py --version)" \
 && go mod tidy \
 && go test -tags sqlite_fts5 -run "TestLoggedOutMarker|TestZevbotDirectPath|TestZevbotStream|TestZevbotAuth" -count=1 . \
 && go build -tags sqlite_fts5 -trimpath -o /out/whatsapp-bridge . \
 && grep -aq zevbot-bridge-patch-v3 /out/whatsapp-bridge

# ---- stage 2: runtime (Node for the claude CLI, Python for the bot) -----------------------------------------------
FROM node:22.23.5-bookworm-slim AS runtime
ARG CLAUDE_CODE_VERSION=latest
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 \
    HOME=/home/zevbot ZEVBOT_IN_DOCKER=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates tini socat procps \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force \
 && ln -sf /usr/bin/python3 /usr/local/bin/python
# The node image already has a "node" user (uid 1000): the bot gets its own, fixed uid.
RUN groupadd --gid 10001 zevbot && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/zevbot --shell /usr/sbin/nologin zevbot \
 && install -d -o zevbot -g zevbot /app/zevbot /app/zevbot/bin /app/zevbot/bridge_data /app/zevbot/out /app/zevbot/logs \
      /app/zevbot/state /app/config /app/zevbot-state /app/zevbot-data
WORKDIR /app/zevbot
COPY --chown=zevbot:zevbot . /app/zevbot/
COPY --from=bridge --chown=zevbot:zevbot /out/whatsapp-bridge /app/zevbot/bin/whatsapp-bridge
RUN chmod +x /app/zevbot/docker/entrypoint.sh /app/zevbot/scripts/start_all.sh /app/zevbot/scripts/stop_all.sh
USER zevbot
# Persistent: config (/app/config), session (bridge_data), state + data, out (dry-run log), and the whole home folder,
# where the claude CLI keeps its subscription login (~/.claude and ~/.claude.json).
VOLUME ["/app/config", "/app/zevbot/bridge_data", "/app/zevbot-state", "/app/zevbot-data", "/app/zevbot/out", "/home/zevbot"]
# No EXPOSE and no published bridge port: the bridge listens on 127.0.0.1 inside the container only.
HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 CMD ["/app/zevbot/docker/entrypoint.sh", "healthcheck"]
ENTRYPOINT ["/usr/bin/tini", "--", "/app/zevbot/docker/entrypoint.sh"]
CMD ["run"]
