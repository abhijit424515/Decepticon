# FalkorDB overlay on the stock v2.2.2 langgraph image.
#
# v2.2.2 is the HTTP-sandbox engagement model the lean stack targets (main
# demoted the HTTP transport to non-engagement and requires the OpenShell
# gateway). This bakes the KG FalkorDB backend into the published image
# without a source rebuild: the KG files are byte-identical between v2.2.2 and
# the patched source except for the additive backend switch, so copying them
# over the editable workspace install is sufficient.
#
# Selected at runtime by DECEPTICON_KG_BACKEND=falkordb (docker-compose.lean.yml).
ARG DECEPTICON_VERSION=2.2.2
FROM ghcr.io/bittersecurity/decepticon-langgraph:${DECEPTICON_VERSION}

# uv sync installs the workspace members editable, so the live source is under
# /app/packages/decepticon/decepticon/. Overlay the KG backend switch + shim.
COPY packages/decepticon/decepticon/middleware/kg_internal/store.py \
     /app/packages/decepticon/decepticon/middleware/kg_internal/store.py
COPY packages/decepticon/decepticon/middleware/kg_internal/falkordb_driver.py \
     /app/packages/decepticon/decepticon/middleware/kg_internal/falkordb_driver.py

# Redis-protocol graph client; no heavy deps, leaves the frozen uv.lock alone.
RUN uv pip install --python /app/.venv/bin/python "falkordb>=1.5,<2"
