# SPDX-License-Identifier: Apache-2.0
FROM ghcr.io/astral-sh/uv:0.13.15 AS uv-tools
FROM node:22.23.5-bookworm-slim AS javascript-tools

# Share Python, Task and system tools with the released Living Proof development image.
# Keep Health's locked environment and the candidate package under test separate.
FROM ghcr.io/living-proof-labs/livingproof:17.0.22-development@sha256:c6b74eebfa797d2323bf007b18d1d6c64814a650fe4558015a718b1f75ec59d1 AS development
# Health's uv and Node versions are independent of the shared tooling base.
COPY --from=uv-tools /uv /uvx /usr/local/bin/
# Development-only engine for the ordinary JavaScript JSON/BigInt regression.
COPY --from=javascript-tools /usr/local/bin/node /usr/local/bin/node
ENV UV_PROJECT_ENVIRONMENT=/tmp/health-venv UV_CACHE_DIR=/tmp/health-uv-cache HOME=/tmp
WORKDIR /workspace/health
USER vscode
CMD ["sleep", "infinity"]

# Health-owned offline development demonstration; never a production evaluator image.
FROM development AS replay-example
USER root
COPY . /workspace/health
ENV UV_PROJECT_ENVIRONMENT=/opt/replay-example PATH=/opt/replay-example/bin:$PATH
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca GIT_SSL_CAINFO=/run/secrets/ca UV_SYSTEM_CERTS=true; fi; \
    uv sync --locked --no-editable --no-python-downloads && \
    chmod -R a+rX /workspace/health /opt/replay-example
USER vscode
ENTRYPOINT ["python", "/workspace/health/examples/recorded-replay/demo.py"]
CMD ["--output", "/output/demo"]

# Preserve the default development image for existing unqualified builds.
FROM development AS default
