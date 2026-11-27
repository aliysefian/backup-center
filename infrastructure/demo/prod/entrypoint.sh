#!/bin/bash
set -euo pipefail
PGDATA=/var/lib/postgresql/data
mkdir -p "$PGDATA" && chown postgres:postgres "$PGDATA"
# authorised key for the backup reader (public key supplied by the demo setup script)
install -m 600 -o backup-reader /demo/keys/authorized_keys /home/backup-reader/.ssh/authorized_keys
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  gosu postgres /usr/lib/postgresql/16/bin/initdb -D "$PGDATA" --auth-local=trust --auth-host=scram-sha-256 >/dev/null
  echo "host all all 127.0.0.1/32 scram-sha-256" >> "$PGDATA/pg_hba.conf"
  gosu postgres /usr/lib/postgresql/16/bin/pg_ctl -D "$PGDATA" -o "-c listen_addresses=127.0.0.1" -w start >/dev/null
  /demo/seed.sh
  gosu postgres /usr/lib/postgresql/16/bin/pg_ctl -D "$PGDATA" -m fast -w stop >/dev/null
fi
gosu postgres /usr/lib/postgresql/16/bin/postgres -D "$PGDATA" -c listen_addresses=127.0.0.1 &
exec /usr/sbin/sshd -D -e
