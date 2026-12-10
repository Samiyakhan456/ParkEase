# PostgreSQL 16 + PostGIS 3, built natively for the host's architecture.
# The official postgis/postgis image is amd64-only; this installs the same PostGIS packages
# from the PostgreSQL apt repository (already configured in the official postgres image),
# which also publishes arm64 builds. See docs/DECISIONS.md.
FROM postgres:16-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        postgresql-16-postgis-3 \
        postgresql-16-postgis-3-scripts \
    && rm -rf /var/lib/apt/lists/*
