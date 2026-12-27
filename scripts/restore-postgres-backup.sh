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
command -v tar >/dev/null

temporary_dump="$(mktemp)"
temporary_files_archive=""
temporary_files_dir=""
cleanup() {
  rm -f "$temporary_dump" "${temporary_files_archive:-}"
  if [[ -n "$temporary_files_dir" ]]; then
    rm -rf "$temporary_files_dir"
  fi
}
trap cleanup EXIT

age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$BACKUP_FILE" > "$temporary_dump"
pg_restore --list "$temporary_dump" >/dev/null

echo "Restoring into database '$PGDATABASE' on '$PGHOST'. Existing objects in the archive may be replaced."
pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error --single-transaction --dbname="$PGDATABASE" "$temporary_dump"

files_backup_file="${2:-${BACKUP_FILE%.dump.age}.files.tar.gz.age}"
if [[ -f "$files_backup_file" ]]; then
  : "${ATTACHMENTS_DIR:?Set ATTACHMENTS_DIR to the persistent receipt storage directory}"
  if [[ ! -d "$ATTACHMENTS_DIR" ]]; then
    mkdir -p "$ATTACHMENTS_DIR"
  fi
  temporary_files_archive="$(mktemp)"
  temporary_files_dir="$(mktemp -d)"
  age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$files_backup_file" > "$temporary_files_archive"
  tar -tzf "$temporary_files_archive" | grep -E '(^/|(^|/)\.\.(/|$))' && {
    echo "Unsafe path detected in receipt attachment archive." >&2
    exit 2
  } || true
  tar -xzf "$temporary_files_archive" -C "$temporary_files_dir"
  find "$ATTACHMENTS_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
  cp -a "$temporary_files_dir"/. "$ATTACHMENTS_DIR"/
  echo "Receipt attachments restored to $ATTACHMENTS_DIR."
else
  echo "No receipt attachment archive found; database restored without receipt files." >&2
fi

echo "Restore completed."
