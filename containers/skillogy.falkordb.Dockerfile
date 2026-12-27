# FalkorDB overlay on the stock v2.2.2 skillogy image.
#
# Same rationale as langgraph.falkordb.Dockerfile: v2.2.2 is the lean stack's
# pinned base, and the skillogy source is byte-identical to the patched tree
# except for the additive backend switch + the new FalkorDB backend/shim. The
# v2.2.2 skillogy image (python:3.13-slim) materializes the package at
# /app/decepticon/ and omits the rest of decepticon/middleware, so the
# dependency-free shim is dropped into a stubbed middleware tree.
#
# Selected at runtime by SKILLOGY_BACKEND=falkordb (docker-compose.lean.yml).
ARG DECEPTICON_VERSION=2.2.2
FROM ghcr.io/bittersecurity/decepticon-skillogy:${DECEPTICON_VERSION}

USER root
COPY packages/decepticon/decepticon/skillogy/__main__.py \
     /app/decepticon/skillogy/__main__.py
COPY packages/decepticon/decepticon/skillogy/server/falkordb_backend.py \
     /app/decepticon/skillogy/server/falkordb_backend.py
COPY packages/decepticon/decepticon/middleware/kg_internal/falkordb_driver.py \
     /app/decepticon/middleware/kg_internal/falkordb_driver.py
RUN touch /app/decepticon/middleware/__init__.py \
          /app/decepticon/middleware/kg_internal/__init__.py \
    && pip install --no-cache-dir "falkordb>=1.5,<2" \
    && chown -R skillogy:skillogy /app/decepticon/middleware
USER skillogy
