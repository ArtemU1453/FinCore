FROM postgres:17-alpine

RUN apk add --no-cache age bash coreutils python3 py3-pip \
    && python3 -m venv /opt/backup-venv \
    && /opt/backup-venv/bin/pip install --no-cache-dir "boto3>=1.36,<2.0"

ENV PATH="/opt/backup-venv/bin:\${PATH}"

COPY scripts/backup-postgres.sh /usr/local/bin/backup-postgres
COPY scripts/verify-postgres-backup.sh /usr/local/bin/verify-postgres-backup
COPY scripts/restore-postgres-backup.sh /usr/local/bin/restore-postgres-backup
COPY scripts/s3_attachment_archive.py /usr/local/bin/s3_attachment_archive.py
COPY scripts/test_s3_attachment_archive.py /usr/local/bin/test_s3_attachment_archive.py

RUN chmod 0755 /usr/local/bin/backup-postgres /usr/local/bin/verify-postgres-backup /usr/local/bin/restore-postgres-backup

ENTRYPOINT ["/usr/local/bin/backup-postgres"]
