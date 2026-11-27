# PostgreSQL backup setup

Backup Center takes logical backups: one `pg_dump --format=custom` archive per database plus an optional `pg_dumpall --globals-only` file. This page covers the database role, version rules, connection modes, password handling, and the two example databases `bookdb` and `bookdb_new`.

## 1. Role and permissions

Create a dedicated login role. On PostgreSQL 14 or newer the predefined role `pg_read_all_data` gives `SELECT` on all tables, views and sequences and `USAGE` on all schemas, which is what `pg_dump` needs:

```sql
CREATE ROLE backup_user LOGIN PASSWORD 'use-a-long-random-password';
GRANT pg_read_all_data TO backup_user;
GRANT CONNECT ON DATABASE bookdb     TO backup_user;
GRANT CONNECT ON DATABASE bookdb_new TO backup_user;
```

Notes:

* `CONNECT` is granted to `PUBLIC` by default; the explicit grants matter when you revoked that.
* Below PostgreSQL 14 `pg_read_all_data` does not exist. Use a role with explicit `SELECT`/`USAGE` grants on everything (not exercised by this project's tests) or a superuser (not recommended).
* The role needs no write permissions and no `CREATEDB`/`CREATEROLE`.
* `pg_dump` takes `ACCESS SHARE` locks; it does not block normal reads and writes, but it waits for (and blocks behind) `ACCESS EXCLUSIVE` locks such as DDL migrations. Avoid running schema migrations during the backup window.
* Row-level security is enforced for `backup_user` unless it has `BYPASSRLS`, so a dump of an RLS-protected table may be incomplete. Grant `BYPASSRLS` only if you use RLS and want a full dump.

### pg_hba.conf

`pg_dump` runs on the production host (host and docker modes) and connects to `postgresql.host:port` (default `localhost:5432`) over TCP. Unix-socket paths are not accepted for `host` (validation allows only letters, digits, `.`, `:` and `-`). Allow the role from loopback:

```
host  bookdb      backup_user  127.0.0.1/32  scram-sha-256
host  bookdb_new  backup_user  127.0.0.1/32  scram-sha-256
host  postgres    backup_user  127.0.0.1/32  scram-sha-256
```

The `postgres` entry is needed because the server-version query and `pg_dumpall` connect to the `postgres` database. `SELECT pg_reload_conf();` applies the change.

## 2. pg_dump version rules

* In host mode the first `pg_dump` on the SSH user's `PATH` is used. Its major version must be greater than or equal to the server's. Otherwise the job stops in `DATABASE_BACKUP` with a permanent failure (`pg_version`): `remote pg_dump (...) is older than the server (PG N); install a compatible client`.
* In docker mode the tools inside the database container are used, so they match the server by construction.
* In tunnel mode the worker runs its own newest installed client.
* **Backup server limits.** The worker image installs PostgreSQL client majors 15, 16, 17 and 18. `pg_restore --list` (archive verification) and the restore test use the newest of these, and `restore-db` defaults to PostgreSQL 17 (`RESTORE_PG_MAJOR` in `.env`). Set `RESTORE_PG_MAJOR` to at least the highest major you back up (for example 18); a restore server older than the dump's source major fails the restore test with an explicit message (`restore server (PG x) is older than the source (PG y)`). Sources on a major newer than 18 need a matching `postgresql-client-N` added to `backend/Dockerfile`.

On Debian/Ubuntu production hosts, install a client from the PGDG repository that matches the server, for example `postgresql-client-16`, and make sure its `bin` directory is on the SSH user's `PATH` (non-interactive SSH shells read different startup files than login shells; test with `ssh backup-reader@host 'command -v pg_dump; pg_dump --version'`).

## 3. Globals (roles and tablespaces)

`pg_dump` does not include roles. With `backup_globals: true` (default) the pipeline also runs:

```
pg_dumpall --globals-only --no-password --no-role-passwords      # default
pg_dumpall --globals-only --no-password                          # globals_role_passwords: true
```

* By default password hashes are not written (`--no-role-passwords`), which also lets a non-superuser run it. After restoring globals you must set role passwords yourself.
* `globals_role_passwords: true` includes password hashes; it requires a superuser role, and the resulting `databases/globals.sql` is sensitive (it is part of every snapshot). Prefer the default.
* Globals are cluster-wide: one file per run, regardless of the number of databases. They are declared as an optional resource; a failure produces a warning (`COMPLETED_WITH_WARNINGS`), not a failed job.
* The restore test does not load globals. Roles, ownership and privileges are therefore not validated; see [RESTORE_GUIDE.md](RESTORE_GUIDE.md#5-manual-full-recovery-validation).

## 4. Modes

| Mode | Where `pg_dump` runs | Connects to | Needs on production | Notes |
| --- | --- | --- | --- | --- |
| `host` (default) | production host, via SSH | `postgresql.host:port` as seen from the production host | `psql`, `pg_dump`, `pg_dumpall` on `PATH` | Dump is written to a file under `remote_tmp_dir/bc-<job>` and pulled with rsync. Source-side SHA-256 is computed on the production host. |
| `docker` | inside the DB container via `docker exec -i -e PGPASSWORD <container>` | inside the container (`host`, default `localhost`) | `docker` usable by the SSH user; `docker_container` name | Dump output is redirected to the remote file by the shell. The SSH user needs access to the Docker daemon, which is effectively root on that host; weigh that before choosing this mode. |
| `tunnel` | the Backup Center worker | `ssh -L 127.0.0.1:<free-port>:<host>:<port>` to the database, then local `pg_dump` | SSH TCP forwarding permitted for the key (see [SSH_SETUP.md](SSH_SETUP.md#4-install-the-public-key-with-restrictions)) | No remote dump file, no PostgreSQL tools needed on production. The "source" SHA-256 is computed on the local copy of the stream, so the transfer is not independently checksummed (limitation). Preflight does not test the database in this mode ("verified during backup"). |

## 5. Password handling

`password_file` is a file on the **backup server** (for YAML sources: `/run/secrets/sources/...`; for UI sources: stored `0600` under `data/secrets/<id>/pg_password`). The worker reads it and:

* host and docker modes: sends it as the first line of the SSH session's standard input. The remote script executes `IFS= read -r PGPASSWORD; export PGPASSWORD` and then `exec`s the tool, so the password is never part of any command line (`argv`), never written to disk on the production host, and is passed to `pg_dump` through its environment. `--no-password` stops any prompt. An empty file leaves `PGPASSWORD` unset (for trust or peer-style setups on a loopback). The password must be a single line.
* tunnel mode: set as `PGPASSWORD` in the environment of the local `pg_dump` process only.
* Logs, events and notifications pass through a redaction filter (password/secret/token patterns, private keys, URL credentials).

The environment of a running process can be read by root and by the same user on the production host; run the SSH user with minimal privileges.

## 6. Configure `bookdb` and `bookdb_new`

```yaml
postgresql:
  mode: host
  host: localhost
  port: 5432
  username: backup_user
  password_file: /run/secrets/sources/postgres_password
  compression: 6
  backup_globals: true
  databases:
    - name: bookdb
      required: true
      required_schemas: [public]
      required_tables: [public.authors, public.books, public.reviews]
      required_extensions: [pg_trgm]
      min_row_counts: { public.books: 3000, public.reviews: 8000 }
      queries:
        - name: every book has an author
          sql: "select count(*) from books b left join authors a on a.id = b.author_id where a.id is null"
          equals: "0"
      media_references:
        - name: covers exist
          query: "select path from media_files"
          directory: media
          max_missing_ratio: 0.0
    - name: bookdb_new
      required: true
      required_tables: [public.books]
      min_row_counts: { public.books: 3000 }
```

This mirrors `config/backup.demo.yaml`. The meaning of every field is in [BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md#postgresql).

Important consequences:

* Databases are dumped **one after another**. `bookdb` and `bookdb_new` are each internally consistent but not consistent with each other: transactions committed between the two dumps may be visible in one and not the other. The job log warns about this and the report records it (see [BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md#3-consistency-modes-and-hooks)). If the two databases must be mutually consistent, use a `write_freeze` hook.
* `required: true` (default) fails the job if that database cannot be dumped. `required: false` turns a failure into a warning and the job can still end `COMPLETED_WITH_WARNINGS`.
* Restore testing loads each dump into a throwaway database on `restore-db`, so extensions used by the dump must exist there (`required extensions not available on restore server` otherwise; see [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#restore-db-extensions)).

## 7. Verify before the first backup

On the production host as the SSH user:

```bash
PGPASSWORD=... psql -h localhost -U backup_user -d bookdb -Atc 'select 1'
pg_dump --version; psql --version
```

From the backup server:

```bash
docker compose exec worker backup-center preflight --source production-01
```

Look for `postgresql server`, `database bookdb`, `database bookdb_new`, and the `remote tool: pg_dump/psql/pg_dumpall` lines.
