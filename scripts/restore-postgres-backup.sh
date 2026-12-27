#!/usr/bin/env bash
set -Eeuo pipefail

BACKUP_FILE="${1:?Usage: restore-postgres-backup.sh /backups/file.dump.age}"
: "${BACKUP_AGE_IDENTITY_FILE:?Set BACKUP_AGE_IDENTITY_FILE to the mounted age identity file}"
: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"

if [[ "${FINCORE_CONFIRM_RESTORE:-}" != "YES" ]]; then
  echo "Restore is destructive. Set FINCORE_CONFIRM_RESTORE=YES to continue." >&2
  exit 2
fi

if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "Backup file not found: $BACKUP_FILE" >&2
  exit 2
fi

command -v age >/dev/null
command -v pg_restore >/dev/null

temporary_dump="$(mktemp)"
trap 'rm -f "$temporary_dump"' EXIT

age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$BACKUP_FILE" > "$temporary_dump"
pg_restore --list "$temporary_dump" >/dev/null

echo "Restoring into database '$PGDATABASE' on '$PGHOST'. Existing objects in the archive may be replaced."
pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error --single-transaction --dbname="$PGDATABASE" "$temporary_dump"
echo "Restore completed."
