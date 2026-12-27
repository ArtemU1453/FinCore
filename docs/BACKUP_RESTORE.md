# Резервное копирование и восстановление FinCore

## Автоматические копии

Docker Compose запускает отдельный контейнер `backup`. Он ежедневно в **02:00 UTC**:

1. Создаёт PostgreSQL custom-format dump.
2. Проверяет, что архив читается через `pg_restore --list`.
3. Атомарно переносит готовый dump в каталог резервных копий.
4. Создаёт SHA-256 checksum.
5. Удаляет dump и checksum старше 30 дней.

Резервные файлы хранятся в отдельном Docker volume `fincore-backups`, не в volume текущих данных PostgreSQL.

Проверить контейнер и журнал:

```bash
docker compose -f infra/docker-compose.yml ps
docker compose -f infra/docker-compose.yml logs backup
```

Создать копию вручную:

```bash
docker compose -f infra/docker-compose.yml exec backup /usr/local/bin/fincore-backup
```

## Ручной экспорт из приложения

В разделе **Настройки → Резервирование и экспорт** доступны:

- JSON — валюты, счета, категории, операции, движения, распределения и курсы;
- CSV — одна строка на каждое движение по счёту, суммы в целых минимальных единицах.

Экспорт не содержит парольные хеши, сессии и Passkey.

## Восстановление

Восстановление разрушительно для текущего содержимого целевой БД. Сначала остановите API и убедитесь, что выбран правильный dump.

Список резервных файлов:

```bash
docker compose -f infra/docker-compose.yml exec backup ls -lh /backups
```

Восстановить выбранную копию:

```bash
docker compose -f infra/docker-compose.yml exec \
  -e BACKUP_FILE=/backups/fincore_YYYYMMDDTHHMMSSZ.dump \
  -e CONFIRM_RESTORE=YES \
  backup /usr/local/bin/fincore-restore
```

Скрипт проверяет SHA-256, затем запускает `pg_restore` с `--clean`, `--if-exists`, `--single-transaction` и `--exit-on-error`.

## Ограничения текущей реализации

- Резервный volume находится на том же сервере, что и PostgreSQL. Отказ или потеря всего сервера может уничтожить обе копии.
- Offsite replication и шифрование backup ещё не настроены.
- Автоматический restore drill на отдельной БД ещё не добавлен.
- CSV — формат для анализа, а не полноценная копия для восстановления.
- Перед production необходимо сменить dev-пароль PostgreSQL и задать надёжные секреты в окружении.

До настройки offsite-копирования и успешного тестового восстановления резервирование нельзя считать полностью готовым для production.
