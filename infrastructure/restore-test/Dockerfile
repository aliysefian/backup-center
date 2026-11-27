# Isolated PostgreSQL used ONLY for restore testing. Add extensions your production databases need
# (e.g. --build-arg EXTRA_PACKAGES="postgresql-17-postgis-3 postgresql-17-pgvector") so restores do not fail on CREATE EXTENSION.
ARG PG_MAJOR=17
FROM postgres:${PG_MAJOR}
ARG EXTRA_PACKAGES=""
RUN if [ -n "$EXTRA_PACKAGES" ]; then apt-get update && apt-get install -y --no-install-recommends $EXTRA_PACKAGES && rm -rf /var/lib/apt/lists/*; fi
