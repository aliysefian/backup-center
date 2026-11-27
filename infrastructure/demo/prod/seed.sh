#!/bin/bash
set -euo pipefail
PSQL="gosu postgres psql -v ON_ERROR_STOP=1 -q"
PW="$(cat /demo/keys/pg_password)"
$PSQL -d postgres -c "create role backup_user login password '$PW'" -c "grant pg_read_all_data to backup_user" -c "create role app_owner nologin" -c "create database bookdb owner app_owner" -c "create database bookdb_new owner app_owner"
$PSQL -d bookdb -f /demo/seed.sql -v which=bookdb
$PSQL -d bookdb_new -f /demo/seed.sql -v which=bookdb_new
$PSQL -d postgres -c "grant connect on database bookdb to backup_user" -c "grant connect on database bookdb_new to backup_user"
python3 /demo/gen_media.py
# keep the media relative-path table of bookdb consistent with the generated files
cd /var/www/application/media && find covers -type f -name '*.jpg' | sort | head -60 | gosu postgres psql -d bookdb -q -c "create table media_files(path text primary key)" -c "copy media_files from stdin"
chmod -R a+rX /var/www/application /var/backups/application
