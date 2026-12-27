FROM postgres:17-alpine

RUN apk add --no-cache age bash coreutils

COPY scripts/backup-postgres.sh /usr/local/bin/backup-postgres
COPY scripts/verify-postgres-backup.sh /usr/local/bin/verify-postgres-backup
COPY scripts/restore-postgres-backup.sh /usr/local/bin/restore-postgres-backup

RUN chmod 0755 /usr/local/bin/backup-postgres /usr/local/bin/verify-postgres-backup /usr/local/bin/restore-postgres-backup

ENTRYPOINT ["/usr/local/bin/backup-postgres"]
