#!/usr/bin/env bash
set -Eeuo pipefail

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${BACKUP_AGE_RECIPIENT:?Set BACKUP_AGE_RECIPIENT to an age public recipient}"

BACKUP_DIR="${BACKUP_DIR:-/backups}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"

if ! [[ "$BACKUP_RETENTION_DAYS" =~ ^[0-9]+$ ]] || (( BACKUP_RETENTION_DAYS < 1 )); then
  echo "BACKUP_RETENTION_DAYS must be a positive integer." >&2
  exit 2
fi

command -v pg_dump >/dev/null
command -v age >/dev/null
command -v sha256sum >/dev/null

umask 077
mkdir -p "$BACKUP_DIR"
chmod 0700 "$BACKUP_DIR"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="$BACKUP_DIR/fincore-$timestamp.dump.age"
temporary_file="$(mktemp "$BACKUP_DIR/.fincore-$timestamp.XXXXXX")"
trap 'rm -f "$temporary_file"' EXIT

echo "Creating encrypted FinCore database backup: $(basename "$backup_file")"
pg_dump --format=custom --no-owner --no-acl |
  age --recipient "$BACKUP_AGE_RECIPIENT" --output "$temporary_file"

test -s "$temporary_file"
mv "$temporary_file" "$backup_file"
sha256sum "$backup_file" > "$backup_file.sha256"

find "$BACKUP_DIR" -maxdepth 1 -type f \
  -name 'fincore-*.dump.age' -mtime "+$BACKUP_RETENTION_DAYS" -print -delete |
  while IFS= read -r expired; do
    rm -f "$expired.sha256"
  done

echo "Backup completed: $backup_file"
