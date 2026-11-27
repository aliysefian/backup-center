# syntax=docker/dockerfile:1
# One image for api / worker / scheduler / init (different commands).
FROM python:3.12.8-slim-bookworm AS builder
WORKDIR /build
COPY requirements.lock pyproject.toml ./
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.lock
COPY src ./src
RUN /opt/venv/bin/pip install --no-cache-dir --no-deps .

FROM python:3.12.8-slim-bookworm AS runtime
ARG BC_UID=1000
ARG BC_GID=1000
ARG RESTIC_VERSION=0.20.0
ARG RESTIC_SHA256_AMD64=0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7
ARG RESTIC_SHA256_ARM64=1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/opt/venv/bin:$PATH HOME=/tmp/home
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg bzip2 openssh-client rsync tini \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-client-15 postgresql-client-16 postgresql-client-17 postgresql-client-18 \
 && arch=$(dpkg --print-architecture) \
 && curl -fsSL -o /tmp/restic.bz2 "https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic_${RESTIC_VERSION}_linux_${arch}.bz2" \
 && if [ "$arch" = "amd64" ]; then echo "${RESTIC_SHA256_AMD64}  /tmp/restic.bz2" | sha256sum -c -; else echo "${RESTIC_SHA256_ARM64}  /tmp/restic.bz2" | sha256sum -c -; fi \
 && bunzip2 -c /tmp/restic.bz2 > /usr/local/bin/restic && chmod 755 /usr/local/bin/restic && rm /tmp/restic.bz2 \
 && apt-get purge -y gnupg bzip2 && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
RUN groupadd -g ${BC_GID} bc && useradd -u ${BC_UID} -g ${BC_GID} -d /tmp/home -s /usr/sbin/nologin bc && install -d -o ${BC_UID} -g ${BC_GID} -m 700 /tmp/home /app /app/data /app/logs
COPY --from=builder /opt/venv /opt/venv
COPY migrations /app/migrations
COPY alembic.ini /app/alembic.ini
WORKDIR /app
ENV BC_MIGRATIONS_DIR=/app/migrations
USER ${BC_UID}:${BC_GID}
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["backup-center", "--help"]
