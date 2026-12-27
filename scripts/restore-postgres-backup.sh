#!/usr/bin/env bash
set -Eeuo pipefail

BACKUP_FILE="\${1:?Usage: restore-postgres-backup.sh /backups/file.dump.age}"
: "\${BACKUP_AGE_IDENTITY_FILE:?Set BACKUP_AGE_IDENTITY_FILE to the mounted age identity file}"
: "\${PGHOST:?PGHOST is required}"
: "\${PGDATABASE:?PGDATABASE is required}"
: "\${PGUSER:?PGUSER is required}"

if [[ "\${FINCORE_CONFIRM_RESTORE:-}" != "YES" ]]; then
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
  rm -f "$temporary_dump" "\${temporary_files_archive:-}"
  if [[ -n "$temporary_files_dir" ]]; then
    rm -rf "$temporary_files_dir"
  fi
}
trap cleanup EXIT

age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$BACKUP_FILE" > "$temporary_dump"
pg_restore --list "$temporary_dump" >/dev/null

files_backup_file="\${2:-\${BACKUP_FILE%.dump.age}.files.tar.gz.age}"
if [[ -f "$files_backup_file" ]]; then
  temporary_files_archive="$(mktemp)"
  temporary_files_dir="$(mktemp -d)"
  age --decrypt --identity "$BACKUP_AGE_IDENTITY_FILE" "$files_backup_file" > "$temporary_files_archive"
  if tar -tzf "$temporary_files_archive" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
    echo "Unsafe path detected in receipt attachment archive." >&2
    exit 2
  fi
  tar -xzf "$temporary_files_archive" -C "$temporary_files_dir"

  if [[ "\${FINCORE_STORAGE_BACKEND:-local}" == "s3" ]]; then
    : "\${FINCORE_S3_BUCKET:?FINCORE_S3_BUCKET is required to restore S3 receipt files}"
    python3 /usr/local/bin/s3_attachment_archive.py import --directory "$temporary_files_dir"
  else
    : "\${ATTACHMENTS_DIR:?Set ATTACHMENTS_DIR to the persistent receipt storage directory}"
    mkdir -p "$ATTACHMENTS_DIR"
  fi
else
  echo "No receipt attachment archive found; database restored without receipt files." >&2
fi

echo "Restoring into database '$PGDATABASE' on '$PGHOST'. Existing objects in the archive may be replaced."
pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error --single-transaction --dbname="$PGDATABASE" "$temporary_dump"

if [[ -n "$temporary_files_dir" && "\${FINCORE_STORAGE_BACKEND:-local}" != "s3" ]]; then
  find "$ATTACHMENTS_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
  cp -a "$temporary_files_dir"/. "$ATTACHMENTS_DIR"/
  echo "Receipt attachments restored to $ATTACHMENTS_DIR."
fi

echo "Restore completed."
