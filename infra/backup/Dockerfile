FROM postgres:17-alpine

COPY backup.sh /usr/local/bin/fincore-backup
COPY restore.sh /usr/local/bin/fincore-restore
COPY scheduler.sh /usr/local/bin/fincore-scheduler

RUN chmod 0755 \
  /usr/local/bin/fincore-backup \
  /usr/local/bin/fincore-restore \
  /usr/local/bin/fincore-scheduler

USER root

CMD ["/usr/local/bin/fincore-scheduler"]
