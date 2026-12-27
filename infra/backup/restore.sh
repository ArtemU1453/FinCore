#!/bin/sh
set -eu

: "${POSTGRES_HOST:=db}"
: "${POSTGRES_PORT:=5432}"
: "${POSTGRES_DB:=fincore}"
: "${POSTGRES_USER:=fincore}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}"
: "${BACKUP_FILE:?Set BACKUP_FILE to a verified .dump file}"

if [ "${CONFIRM_RESTORE:-}" != "YES" ]; then
  echo "Restore overwrites database objects. Set CONFIRM_RESTORE=YES to continue." >&2
  exit 2
fi

if [ ! -f "$BACKUP_FILE" ] || [ ! -f "$BACKUP_FILE.sha256" ]; then
  echo "Backup file or checksum file not found." >&2
  exit 2
fi

export PGPASSWORD="$POSTGRES_PASSWORD"
(
  cd "$(dirname "$BACKUP_FILE")"
  sha256sum -c "$(basename "$BACKUP_FILE").sha256"
)

pg_restore \
  --host="$POSTGRES_HOST" \
  --port="$POSTGRES_PORT" \
  --username="$POSTGRES_USER" \
  --dbname="$POSTGRES_DB" \
  --clean \
  --if-exists \
  --no-owner \
  --no-privileges \
  --exit-on-error \
  "$BACKUP_FILE"

echo "Restore completed from: $BACKUP_FILE"
