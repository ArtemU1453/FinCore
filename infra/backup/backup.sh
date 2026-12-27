#!/bin/sh
set -eu

: "${POSTGRES_HOST:=db}"
: "${POSTGRES_PORT:=5432}"
: "${POSTGRES_DB:=fincore}"
: "${POSTGRES_USER:=fincore}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}"
: "${BACKUP_DIR:=/backups}"
: "${BACKUP_RETENTION_DAYS:=30}"

export PGPASSWORD="$POSTGRES_PASSWORD"
mkdir -p "$BACKUP_DIR"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
final_file="$BACKUP_DIR/fincore_$timestamp.dump"
temporary_file="$final_file.tmp"
cleanup() {
  rm -f "$temporary_file"
}
trap cleanup EXIT

pg_dump \
  --host="$POSTGRES_HOST" \
  --port="$POSTGRES_PORT" \
  --username="$POSTGRES_USER" \
  --dbname="$POSTGRES_DB" \
  --format=custom \
  --no-owner \
  --no-privileges \
  --file="$temporary_file"

pg_restore --list "$temporary_file" >/dev/null
mv "$temporary_file" "$final_file"
trap - EXIT
(
  cd "$BACKUP_DIR"
  sha256sum "$(basename "$final_file")" > "$(basename "$final_file").sha256"
)

find "$BACKUP_DIR" -type f -mtime "+$BACKUP_RETENTION_DAYS" \
  \( -name "fincore_*.dump" -o -name "fincore_*.dump.sha256" \) -delete

printf 'Backup created and verified: %s\n' "$final_file"
