# FinCore — резервное копирование и восстановление

## Что сохраняется

Автоматическая копия создаётся в каталоге `backups/`:

- PostgreSQL custom archive со структурой и данными FinCore;
- зашифрованный через age архив файлов чеков;
- SHA-256 checksums обоих архивов.

Файловая часть зависит от `FINCORE_STORAGE_BACKEND`:

- `local` — архивируется каталог `ATTACHMENTS_DIR`;
- `s3` — backup-контейнер перечисляет объекты bucket, скачивает только ключи формата FinCore receipt storage (`32 hex + .pdf/.jpg/.png/.webp/.heic`), проверяет размер и SHA-256 metadata, затем создаёт зашифрованный архив.

Объекты с другими ключами в bucket не затрагиваются. Для простоты и изоляции рекомендуется выделить FinCore отдельный приватный bucket.

## 1. Создать ключ шифрования

Установите age на доверенном компьютере и выполните:

```bash
age-keygen -o fincore-backup-identity.txt
```

Команда покажет публичный recipient вида `age1...`. Запишите его в корневой `.env`:

```dotenv
BACKUP_AGE_RECIPIENT=age1...
BACKUP_RETENTION_DAYS=30
```

**Приватный файл `fincore-backup-identity.txt` храните отдельно от сервера и каталога резервных копий.** Не добавляйте его в Git, не отправляйте в чат и не монтируйте в обычный backup-контейнер. Если потерять приватный ключ, зашифрованные копии нельзя будет расшифровать.

## 2. Подготовить сервер

1. Скопируйте `.env.example` в `.env`.
2. Задайте уникальный `POSTGRES_PASSWORD` и установите такой же пароль в `DATABASE_URL`.
3. Укажите `BACKUP_AGE_RECIPIENT`.
4. Для локальных файлов оставьте `FINCORE_STORAGE_BACKEND=local`.
5. Для S3 укажите `FINCORE_STORAGE_BACKEND=s3`, `FINCORE_S3_BUCKET`, endpoint, region и credentials. Bucket должен быть приватным; используйте отдельную учётную запись с правами ListBucket, GetObject и PutObject только на нужный bucket.
6. Убедитесь, что Docker Compose запускает PostgreSQL и каталог `backups/` находится на постоянном диске с ограниченными правами доступа.

Секреты S3 и age identity не добавляйте в Git. Backup-контейнер получает S3 credentials только при запуске задания.

## 3. Запустить резервную копию вручную

```bash
bash scripts/run-backup.sh
```

Контейнер выполняет `pg_dump`, шифрует архив и атомарно публикует файл `backups/fincore-YYYYMMDDTHHMMSSZ.dump.age` вместе с SHA-256 checksum. Файловый архив получает суффикс `.files.tar.gz.age`. Старые пары копий удаляются по `BACKUP_RETENTION_DAYS` (по умолчанию 30 дней).

При S3-режиме выгружаются все подходящие объекты из bucket, включая объекты-сироты, если запись в БД уже была удалена. Это намеренно безопаснее, чем пропустить файл, на который ещё ссылается резервная копия БД. При восстановлении такие лишние объекты не удаляются.

## 4. Настроить автоматический запуск на Linux

Добавьте задание в crontab пользователя, который имеет доступ к Docker:

```cron
0 3 * * * /bin/bash /opt/FinCore/scripts/run-backup.sh >> /var/log/fincore-backup.log 2>&1
```

Путь `/opt/FinCore` замените на фактический каталог проекта. Задание запускает ежедневную копию в 03:00 по часовому поясу сервера. Следите за логом, результатом выполнения и свободным местом на диске.

## 5. Проверить копию

Подключите приватный identity-файл только на время проверки:

```bash
docker compose --env-file .env --file infra/docker-compose.yml --profile backup run --rm \\
  -v "$HOME/fincore-backup-identity.txt:/keys/identity.txt:ro" \\
  -e BACKUP_AGE_IDENTITY_FILE=/keys/identity.txt \\
  --entrypoint /usr/local/bin/verify-postgres-backup \\
  backup /backups/fincore-YYYYMMDDTHHMMSSZ.dump.age
```

Проверка сверяет checksums, расшифровывает архивы во временные файлы и убеждается, что PostgreSQL и tar могут прочитать их содержимое. Она не требует подключения к S3: архив уже содержит скачанные и зашифрованные документы.

## 6. Восстановить базу и документы

Восстановление изменяет содержимое целевой БД. Сначала остановите API и убедитесь, что выбрана правильная база. По возможности сначала восстановите копию в отдельную staging-БД и проверьте её.

```bash
docker compose --env-file .env --file infra/docker-compose.yml --profile backup run --rm \\
  -v "$HOME/fincore-backup-identity.txt:/keys/identity.txt:ro" \\
  -e BACKUP_AGE_IDENTITY_FILE=/keys/identity.txt \\
  -e FINCORE_CONFIRM_RESTORE=YES \\
  --entrypoint /usr/local/bin/restore-postgres-backup \\
  backup /backups/fincore-YYYYMMDDTHHMMSSZ.dump.age
```

Скрипт требует явное `FINCORE_CONFIRM_RESTORE=YES`, проверяет архив и восстанавливает PostgreSQL в одной транзакции с `--clean --if-exists`.

- В local-режиме файлы распаковываются во временный каталог, затем заменяют содержимое `ATTACHMENTS_DIR`.
- В S3-режиме документы сначала загружаются в настроенный bucket с server-side encryption AES256 и проверкой размера/SHA-256 metadata, затем восстанавливается БД. Существующие объекты с теми же ключами заменяются; посторонние объекты не удаляются.

## Проверка восстановления в CI

GitHub Actions проверяет локальную цепочку backup/restore на временной PostgreSQL и выполняет unit-тесты S3-адаптера с имитацией S3 API. Production-копии, bucket и ключи в CI не используются. Реальный production restore следует периодически проверять в отдельной staging-среде.

## Ограничения

- Автоматический планировщик запускается средствами ОС сервера (cron), а не внутри приложения.
- Зашифрованные копии хранятся в локальном каталоге `backups/`; для защиты от потери самого сервера настройте отдельную репликацию этого каталога.
- S3 backup скачивает объекты в локальный временный каталог контейнера перед упаковкой. Учитывайте свободное место и объём bucket.
- Backup БД и S3 bucket не образуют атомарный snapshot. При штатном append-only потоке загрузки UUID-объекты безопасно попадут в архив; при ручном удалении объектов или массовой очистке bucket следует остановить запись/удаление на время backup.
- Восстановление S3 не удаляет объекты, отсутствующие в архиве. Это предотвращает случайное удаление посторонних данных, но может оставить сиротские файлы.
- Экспорт JSON из интерфейса — дополнительная переносимая копия данных, не замена зашифрованным резервным копиям.

Ручной endpoint `/api/v1/export/archive.zip` по-прежнему включает оригиналы через текущий storage adapter независимо от backend.
