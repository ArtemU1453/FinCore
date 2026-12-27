#!/usr/bin/env bash
set -Eeuo pipefail

BACKUP_FILE="\${1:?Usage: verify-postgres-backup.sh /backups/file.dump.age}"
: "\${BACKUP_AGE_IDENTITY_FILE:?Set BACKUP_AGE_IDENTITY_FILE to the mounted age identity file}"

if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "Backup file not found: $BACKUP_FILE" >&2
  exit 2
fi

command -v age >/dev/null
command -v pg_restore >/dev/null
command -v sha256sum >/dev/null
command -v tar >/dev/null

if [[ -f "$BACKUP_FILE.sha256" ]]; then
  (cd "$(dirname "$BACKUP_FILE")" && sha256sum -c "$(basename "$BACKUP_FILE").sha256")
fi

temporary_dump="$(mktemp)"
temporary_files_archive=""
cleanup() {
  rm -f "$temporary_dump" "\${temporary_files_archive:-}"
}
trap cleanup EXIT

age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$BACKUP_FILE" > "$temporary_dump"
pg_restore --list "$temporary_dump" >/dev/null

files_backup_file="\${BACKUP_FILE%.dump.age}.files.tar.gz.age"
if [[ -f "$files_backup_file" ]]; then
  if [[ -f "$files_backup_file.sha256" ]]; then
    (cd "$(dirname "$files_backup_file")" && sha256sum -c "$(basename "$files_backup_file").sha256")
  fi
  temporary_files_archive="$(mktemp)"
  age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$files_backup_file" > "$temporary_files_archive"
  if tar -tzf "$temporary_files_archive" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
    echo "Unsafe path detected in receipt attachment archive." >&2
    exit 2
  fi
  tar -tzf "$temporary_files_archive" >/dev/null
  echo "Receipt attachment archive is decryptable and readable."
else
  echo "No receipt attachment archive found; this may be an older database-only backup."
fi

echo "Backup is decryptable and the PostgreSQL archive directory is readable."
