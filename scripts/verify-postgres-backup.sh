#!/usr/bin/env bash
set -Eeuo pipefail

BACKUP_FILE="${1:?Usage: verify-postgres-backup.sh /backups/file.dump.age}"
: "${BACKUP_AGE_IDENTITY_FILE:?Set BACKUP_AGE_IDENTITY_FILE to the mounted age identity file}"

if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "Backup file not found: $BACKUP_FILE" >&2
  exit 2
fi

command -v age >/dev/null
command -v pg_restore >/dev/null
command -v sha256sum >/dev/null

if [[ -f "$BACKUP_FILE.sha256" ]]; then
  (cd "$(dirname "$BACKUP_FILE")" && sha256sum -c "$(basename "$BACKUP_FILE").sha256")
fi

temporary_dump="$(mktemp)"
trap 'rm -f "$temporary_dump"' EXIT

age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$BACKUP_FILE" > "$temporary_dump"
pg_restore --list "$temporary_dump" >/dev/null

echo "Backup is decryptable and the PostgreSQL archive directory is readable."
