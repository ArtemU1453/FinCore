FROM postgres:17-alpine

RUN apk add --no-cache dcron coreutils

COPY backup.sh /usr/local/bin/fincore-backup
COPY restore.sh /usr/local/bin/fincore-restore
COPY crontab /etc/crontabs/root

RUN chmod 0755 /usr/local/bin/fincore-backup /usr/local/bin/fincore-restore

USER root

CMD ["crond", "-f", "-l", "2"]
