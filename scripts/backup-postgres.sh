#!/usr/bin/env bash
set -Eeuo pipefail

: "\${PGHOST:?PGHOST is required}"
: "\${PGDATABASE:?PGDATABASE is required}"
: "\${PGUSER:?PGUSER is required}"
: "\${BACKUP_AGE_RECIPIENT:?Set BACKUP_AGE_RECIPIENT to an age public recipient}"

BACKUP_DIR="\${BACKUP_DIR:-/backups}"
BACKUP_RETENTION_DAYS="\${BACKUP_RETENTION_DAYS:-30}"
FINCORE_STORAGE_BACKEND="\${FINCORE_STORAGE_BACKEND:-local}"

if ! [[ "$BACKUP_RETENTION_DAYS" =~ ^[0-9]+$ ]] || (( BACKUP_RETENTION_DAYS < 1 )); then
  echo "BACKUP_RETENTION_DAYS must be a positive integer." >&2
  exit 2
fi
if [[ "$FINCORE_STORAGE_BACKEND" != "local" && "$FINCORE_STORAGE_BACKEND" != "s3" ]]; then
  echo "FINCORE_STORAGE_BACKEND must be 'local' or 's3'." >&2
  exit 2
fi

command -v pg_dump >/dev/null
command -v age >/dev/null
command -v sha256sum >/dev/null
command -v tar >/dev/null

umask 077
mkdir -p "$BACKUP_DIR"
chmod 0700 "$BACKUP_DIR"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="$BACKUP_DIR/fincore-$timestamp.dump.age"
temporary_file="$(mktemp "$BACKUP_DIR/.fincore-$timestamp.XXXXXX")"
temporary_files_file=""
temporary_files_dir=""
files_backup_file="$BACKUP_DIR/fincore-$timestamp.files.tar.gz.age"

if [[ "$FINCORE_STORAGE_BACKEND" == "local" ]]; then
  : "\${ATTACHMENTS_DIR:?Set ATTACHMENTS_DIR for local receipt storage}"
  if [[ ! -d "$ATTACHMENTS_DIR" ]]; then
    echo "ATTACHMENTS_DIR does not exist: $ATTACHMENTS_DIR" >&2
    exit 2
  fi
elif [[ -z "\${FINCORE_S3_BUCKET:-}" ]]; then
  echo "FINCORE_S3_BUCKET is required when FINCORE_STORAGE_BACKEND=s3." >&2
  exit 2
fi

if [[ "$FINCORE_STORAGE_BACKEND" == "s3" || -n "\${ATTACHMENTS_DIR:-}" ]]; then
  temporary_files_file="$(mktemp "$BACKUP_DIR/.fincore-$timestamp.files.XXXXXX")"
  temporary_files_dir="$(mktemp -d "$BACKUP_DIR/.fincore-$timestamp.attachments.XXXXXX")"
fi

cleanup() {
  rm -f "$temporary_file" "\${temporary_files_file:-}"
  if [[ -n "$temporary_files_dir" ]]; then
    rm -rf "$temporary_files_dir"
  fi
}
trap cleanup EXIT

echo "Creating encrypted FinCore database backup: $(basename "$backup_file")"
pg_dump --format=custom --no-owner --no-acl |
  age --recipient "$BACKUP_AGE_RECIPIENT" --output "$temporary_file"

test -s "$temporary_file"
mv "$temporary_file" "$backup_file"
sha256sum "$backup_file" > "$backup_file.sha256"

if [[ -n "$temporary_files_file" ]]; then
  echo "Creating encrypted receipt attachment backup."
  if [[ "$FINCORE_STORAGE_BACKEND" == "s3" ]]; then
    python3 /usr/local/bin/s3_attachment_archive.py export --directory "$temporary_files_dir"
  else
    cp -a "$ATTACHMENTS_DIR"/. "$temporary_files_dir"/
  fi
  tar -czf - -C "$temporary_files_dir" . |
    age --recipient "$BACKUP_AGE_RECIPIENT" --output "$temporary_files_file"
  test -s "$temporary_files_file"
  mv "$temporary_files_file" "$files_backup_file"
  sha256sum "$files_backup_file" > "$files_backup_file.sha256"
fi

while IFS= read -r expired; do
  base="\${expired%.dump.age}"
  rm -f "$expired" "$expired.sha256"
  rm -f "$base.files.tar.gz.age" "$base.files.tar.gz.age.sha256"
done < <(
  find "$BACKUP_DIR" -maxdepth 1 -type f \
    -name 'fincore-*.dump.age' -mtime "+$BACKUP_RETENTION_DAYS" -print
)

echo "Backup completed: $backup_file"
if [[ -f "$files_backup_file" ]]; then
  echo "Receipt files backup completed: $files_backup_file"
fi
