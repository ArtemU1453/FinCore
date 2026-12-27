#!/bin/sh
set -u

: "${BACKUP_DIR:=/backups}"
mkdir -p "$BACKUP_DIR"
marker_file="$BACKUP_DIR/.last-successful-backup-day"
last_day=""
if [ -f "$marker_file" ]; then
  last_day="$(cat "$marker_file")"
fi

while :; do
  current_day="$(date -u +%Y%m%d)"
  current_time="$(date -u +%H%M)"

  if [ "$current_time" -ge 200 ] && [ "$current_time" -lt 210 ] && [ "$last_day" != "$current_day" ]; then
    if /usr/local/bin/fincore-backup; then
      printf '%s\n' "$current_day" > "$marker_file"
      last_day="$current_day"
    else
      echo "FinCore scheduled backup failed; retrying in five minutes." >&2
      sleep 300
    fi
  else
    sleep 30
  fi
done
