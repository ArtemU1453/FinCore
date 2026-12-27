# FinCore — техническая спецификация

Версия документа: 1.0  
Статус: базовая спецификация для реализации  
Репозиторий: `ArtemU1453/FinCore`

## 1. Назначение и границы

FinCore — персональная система учёта и контроля денежных средств одного пользователя. Приложение должно работать на iPhone 14 через Safari как устанавливаемое PWA и в обычных настольных/мобильных браузерах.

### Входит в текущий объём

- Доходы, расходы, переводы между собственными счетами и обмен валют.
- Ручное создание и редактирование черновиков операций.
- Счета в разных валютах с ручным заданием начального остатка.
- Категории и подкатегории доходов/расходов.
- Импорт PDF и изображений чеков, OCR и AI-классификация каждой товарной позиции.
- Подтверждение распознанного чека перед созданием проведённой операции.
- Исторические и текущие валютные курсы, ручные корректировки.
- Месячные и произвольные бюджеты.
- Аналитика, поиск, экспорт, резервное копирование.
- Offline-first интерфейс с последующей синхронизацией.

### Не входит в текущий объём

- Инвестиции и брокерские портфели.
- Несколько пользователей, семейные роли и совместные бюджеты.
- Автоматическое подключение к банковским счетам и Open Banking.
- Платёжные поручения и управление реальными банковскими платежами.
- Автоматическое изменение банковских балансов без подтверждённых операций.

## 2. Принятые продуктовые решения

| Параметр | Решение |
|---|---|
| Пользователи | Один владелец |
| Базовая валюта отчётности | BYN |
| Отображение BYN | Официальный SVG-знак; текстовый fallback `BYN` |
| Внутренний код валюты | ISO 4217, `BYN` |
| Другие валюты | Поддерживаются наравне с BYN |
| Устройства | iPhone 14 в приоритете, остальные браузеры |
| Клиент | React + TypeScript, PWA |
| Локальное хранилище | IndexedDB через Dexie |
| Сервер | Python + FastAPI |
| Серверная БД | PostgreSQL |
| Документы | Объектное хранилище |
| Авторизация | Пароль + Passkey/WebAuthn; Face ID используется системой iOS при подтверждении Passkey, если доступно |
| Курсы | Автоматический источник + ручные курсы/переопределения |
| Backup | Автоматические копии + ручной экспорт |
| Бюджеты | Месячные и произвольные |

### Источник и правила валютных курсов

- Основной источник официальных курсов BYN — API Национального банка Республики Беларусь: `https://api.nbrb.by/exrates/rates`.
- Импортируются ежедневные и прочие периодические значения; поле `Cur_Scale` обязательно учитывается.
- Храним направление `foreign_currency → BYN`; нормализованное значение — `Cur_OfficialRate / Cur_Scale`, BYN за одну единицу иностранной валюты.
- Официальные значения не перезаписываются ручными корректировками. Ручной курс добавляется отдельной записью с датой действия, пояснением и приоритетом на эту дату.
- Исторический запрос выбирает последнюю запись не позднее даты операции; при одинаковой дате ручная запись имеет приоритет. Обратные и кросс-курсы рассчитываются через BYN с Decimal.
- Если источник недоступен, ранее сохранённые значения остаются доступны; отсутствие свежего ответа не заменяется выдуманным курсом.

Подробности: `docs/EXCHANGE_RATES.md`.

Face ID не является отдельным веб-API, который приложение может произвольно вызвать. В браузере следует использовать WebAuthn/Passkeys; iOS может подтвердить доступ биометрией Face ID в системном интерфейсе. Пароль остаётся способом восстановления/резервного входа.

## 3. Архитектура приложения

### 3.1. Клиент

- React, TypeScript, Vite.
- PWA manifest и Service Worker для оболочки приложения и статических ресурсов.
- IndexedDB/Dexie для локальной копии рабочих данных и очереди исходящих изменений.
- Адаптивный интерфейс Mobile First.
- Все операции создания/изменения сначала фиксируются локально и получают UUID.
- Состояние синхронизации отображается явно: синхронизировано, ожидает отправки, ошибка/конфликт.

Ограничение iOS: фоновое выполнение веб-приложений может быть приостановлено системой. Синхронизация должна запускаться при открытии приложения, восстановлении сети и явном действии пользователя; нельзя полагаться только на фоновые задачи. Локальное хранение не считается единственной надёжной копией. Документы должны отправляться на сервер при первой доступной возможности и сохраняться в очереди до подтверждения сервера.

### 3.2. Сервер

Модульный монолит FastAPI. На первом этапе не использовать микросервисы.

Модули backend:
- auth
- accounts
- ledger
- transactions
- categories
- currencies
- receipts
- budgets
- analytics
- sync
- backups
- audit

### 3.3. Поток данных

1. Пользователь совершает действие в PWA.
2. Клиент валидирует поля и сохраняет локальную запись.
3. Запись получает UUID, локальную версию и статус синхронизации.
4. Sync API отправляет изменения с ключом идемпотентности.
5. Сервер валидирует бизнес-правила и сохраняет изменения в PostgreSQL транзакционно.
6. Сервер возвращает подтверждённую версию и серверный идентификатор/курсор.
7. Клиент отмечает запись синхронизированной.
8. Входящие серверные изменения загружаются по курсору.

## 4. Денежная модель и правила точности

- Денежные суммы хранятся целыми числами в минимальных единицах валюты: `BIGINT`.
- Количество десятичных знаков задаётся `currencies.minor_units`; для BYN — 2.
- Нельзя использовать JavaScript floating point для финансовых вычислений. На клиенте использовать целочисленную арифметику/decimal-библиотеку; на сервере — целые числа и Decimal.
- Валюта счёта определяет валюту его движений.
- Базовая валюта отчётности по умолчанию — BYN, но настройка должна быть изменяемой без миграции денежных записей.
- Исходные суммы и валюты никогда не заменяются конвертированными значениями.

Формат отображения BYN:
- Короткий UI: сумма + официальный SVG-знак белорусского рубля.
- Международный/экспортный формат: `1 250,50 BYN`.
- ISO-код в API и БД: `BYN`.
- Если SVG недоступен или формат экспортного файла не поддерживает графику, показывать `BYN`.
- Не использовать прежнее текстовое обозначение `Br` как замену официальному графическому знаку и не использовать знак российского рубля `₽`.

## 5. Модель данных PostgreSQL

Все основные сущности имеют UUID, `created_at`, `updated_at`; синхронизируемые сущности дополнительно имеют `version` и `deleted_at`/архивный статус там, где допустимо логическое удаление. Время хранится в UTC (`TIMESTAMPTZ`); отдельно сохраняется локальная дата операции и идентификатор часового пояса, использованный при вводе.

### 5.1. `currencies`

- `code CHAR(3) PRIMARY KEY` — ISO 4217.
- `name TEXT NOT NULL`
- `symbol TEXT NOT NULL`
- `minor_units SMALLINT NOT NULL`
- `is_active BOOLEAN NOT NULL`

Seed: BYN (symbol_key `byn`, minor_units 2), EUR, USD, RUB и другие распространённые валюты. Список расширяемый. `symbol_key` связывает валюту с локальным UI-ресурсом; в финансовых API передаётся только ISO-код.

### 5.2. `app_settings`

Одна запись настроек владельца:
- `id UUID PRIMARY KEY`
- `base_currency_code CHAR(3) REFERENCES currencies(code)`, default BYN.
- `display_locale TEXT`
- `time_zone TEXT`
- `created_at, updated_at`

### 5.3. `accounts`

- `id UUID PRIMARY KEY`
- `name TEXT NOT NULL`
- `account_type TEXT CHECK (...)`: bank, cash, card, savings, other.
- `currency_code CHAR(3) REFERENCES currencies(code)`
- `opening_balance_minor BIGINT NOT NULL`
- `opening_date DATE NOT NULL`
- `is_active BOOLEAN NOT NULL`
- `notes TEXT`
- timestamps, `version BIGINT`

Начальный остаток — исходная точка учёта, а не доход. Карта, привязанная к уже существующему банковскому счёту, не должна создавать второй денежный баланс.

### 5.4. `transactions`

Заголовок финансового события:
- `id UUID PRIMARY KEY`
- `type TEXT CHECK (...)`: income, expense, transfer, fx_exchange, refund, adjustment.
- `status TEXT CHECK (...)`: draft, posted, voided.
- `occurred_at TIMESTAMPTZ NOT NULL`
- `local_date DATE NOT NULL`
- `time_zone TEXT NOT NULL`
- `description TEXT`, `merchant TEXT`, `notes TEXT`
- `source TEXT CHECK (...)`: manual, receipt, import, system.
- `related_transaction_id UUID NULL REFERENCES transactions(id)` — возврат/корректировка исходной операции.
- `created_at, updated_at, posted_at`
- `version BIGINT NOT NULL`

Проведённая операция не редактируется незаметно. Исправление создаёт корректирующую/сторнирующую запись со ссылкой на оригинал.

### 5.5. `account_movements`

Фактические движения по счетам:
- `id UUID PRIMARY KEY`
- `transaction_id UUID REFERENCES transactions(id)`
- `account_id UUID REFERENCES accounts(id)`
- `amount_minor BIGINT NOT NULL` — signed: плюс поступление, минус списание.
- `currency_code CHAR(3) REFERENCES currencies(code)`
- `created_at TIMESTAMPTZ`

Ограничение: `currency_code` движения должна совпадать с валютой счёта. Баланс счёта = начальный остаток + сумма проведённых движений. Баланс не является независимо редактируемым полем.

Для обычного перевода создаются два движения: отрицательное на счёте-источнике и положительное на счёте-получателе. Для обмена валют движения имеют разные валюты; их нельзя складывать без конвертации. Детали обмена хранятся отдельно.

### 5.6. `categories`

- `id UUID PRIMARY KEY`
- `parent_id UUID NULL REFERENCES categories(id)`
- `name TEXT NOT NULL`
- `type TEXT CHECK (type IN ('income','expense'))`
- `icon TEXT`, `color TEXT`, `sort_order INT`
- `is_active BOOLEAN`
- timestamps, `version BIGINT`

Нельзя выбрать категорию дохода для расхода. Удаление использованной категории заменяется архивированием.

### 5.7. `category_allocations`

Распределение операции по категориям:
- `id UUID PRIMARY KEY`
- `transaction_id UUID REFERENCES transactions(id)`
- `category_id UUID REFERENCES categories(id)`
- `direction TEXT CHECK (direction IN ('income','expense'))`
- `amount_minor BIGINT NOT NULL`
- `currency_code CHAR(3) REFERENCES currencies(code)`
- `receipt_item_id UUID NULL`

Сумма распределений должна согласовываться с суммой соответствующего движения по правилам типа операции. Для возврата расходная аллокация может иметь отрицательное значение, чтобы уменьшать чистые расходы категории.

Ключевое разделение: account_movements отвечает за баланс счёта; category_allocations — за аналитику назначения денег. Товарные позиции не создают повторных движений по счёту.

### 5.8. `exchange_rates`

- `id UUID PRIMARY KEY`
- `base_currency CHAR(3)`
- `quote_currency CHAR(3)`
- `rate NUMERIC(24,12) NOT NULL CHECK (rate > 0)`
- `rate_date TIMESTAMPTZ NOT NULL`
- `source TEXT NOT NULL`
- `is_manual_override BOOLEAN NOT NULL DEFAULT FALSE`
- `created_at TIMESTAMPTZ`

Смысл курса фиксирован: количество quote_currency за одну единицу base_currency. Для каждой операции сохраняется применённый курс и его источник. Ручной курс имеет приоритет для выбранной операции/даты, но не переписывает историю уже проведённых операций.

### 5.9. `fx_details`

- `transaction_id UUID PRIMARY KEY REFERENCES transactions(id)`
- `source_currency CHAR(3)`, `source_amount_minor BIGINT`
- `target_currency CHAR(3)`, `target_amount_minor BIGINT`
- `applied_rate NUMERIC(24,12)`
- `fee_amount_minor BIGINT DEFAULT 0`
- `fee_currency CHAR(3)`
- `rate_source TEXT`, `rate_timestamp TIMESTAMPTZ`

### 5.10. `attachments`

- `id UUID PRIMARY KEY`
- `storage_key TEXT NOT NULL`
- `file_name TEXT`, `mime_type TEXT`, `size_bytes BIGINT`
- `sha256 TEXT NOT NULL`
- `upload_status TEXT`: pending, uploaded, failed.
- `created_at TIMESTAMPTZ`

Хранить бинарные документы в объектном хранилище, а не в PostgreSQL. В БД — метаданные и защищённый storage key.

### 5.11. `receipts`

- `id UUID PRIMARY KEY`
- `attachment_id UUID REFERENCES attachments(id)`
- `transaction_id UUID NULL REFERENCES transactions(id)`
- `merchant TEXT`, `receipt_date TIMESTAMPTZ`
- `currency_code CHAR(3)`
- `subtotal_minor BIGINT`, `discount_minor BIGINT`, `tax_minor BIGINT`, `total_minor BIGINT`
- `status TEXT`: uploaded, processing, review_required, confirmed, posted, failed.
- `recognition_data JSONB`
- timestamps

### 5.12. `receipt_items`

- `id UUID PRIMARY KEY`
- `receipt_id UUID REFERENCES receipts(id)`
- `name TEXT NOT NULL`
- `quantity NUMERIC(18,6)`
- `unit TEXT`
- `unit_price_minor BIGINT`
- `gross_total_minor BIGINT`
- `discount_minor BIGINT DEFAULT 0`
- `final_total_minor BIGINT NOT NULL`
- `category_id UUID NULL REFERENCES categories(id)`
- `confidence NUMERIC(5,4)`
- `review_status TEXT`: suggested, approved, corrected, uncertain.
- timestamps

Скидка на весь чек распределяется по позициям детерминированным методом (пропорционально стоимости с контролем округления). Итог позиций и корректировок должен сходиться с итогом чека. Распознанный чек не создаёт проведённый расход до подтверждения владельцем.

### 5.13. `classification_rules`

- `id UUID PRIMARY KEY`
- `match_type TEXT`: exact, contains, regex, merchant.
- `match_value TEXT`
- `category_id UUID REFERENCES categories(id)`
- `priority INT`
- `is_active BOOLEAN`
- timestamps

AI предлагает категорию и confidence. Правила пользователя применяются с приоритетом; низкая уверенность отправляет позицию на ручную проверку.

### 5.14. `budgets`

- `id UUID PRIMARY KEY`
- `name TEXT NOT NULL`
- `category_id UUID NULL REFERENCES categories(id)` — null означает общий бюджет.
- `amount_minor BIGINT NOT NULL CHECK (amount_minor >= 0)`
- `currency_code CHAR(3)`
- `period_type TEXT CHECK (period_type IN ('monthly','custom'))`
- `start_date DATE NOT NULL`, `end_date DATE NULL`
- `rollover_enabled BOOLEAN DEFAULT FALSE`
- `is_active BOOLEAN`
- timestamps, `version BIGINT`

Месячный бюджет повторяется по календарным месяцам. Произвольный бюджет задаёт конкретный интервал. В расходы бюджета включаются проведённые операции и подтверждённые возвраты с соответствующим знаком. Для мультивалютных расходов сумма переводится в валюту бюджета по зафиксированному курсу на дату операции.

### 5.15. Синхронизация и аудит

`sync_clients`: id устройства/клиента, последний подтверждённый cursor, время последней синхронизации.  
`sync_changes`: change_id UUID, entity_type, entity_id, operation, version, payload JSONB, created_at.  
`idempotency_keys`: ключ запроса, endpoint/operation, сохранённый результат, срок хранения.  
`audit_log`: entity_type, entity_id, action, before/after JSONB, timestamp.

Конфликтующие финансовые изменения нельзя разрешать безусловным last-write-wins. Для проведённых операций применяется append-only коррекция; для черновиков и настроек конфликт показывается пользователю или разрешается по версии с сохранением обеих редакций.

## 6. Правила курсов и отчётности

- BYN — валюта общей отчётности по умолчанию.
- Для доходов/расходов фиксируется BYN-эквивалент по курсу, применённому на дату операции. Исторические расходы не меняются при обновлении рыночных курсов.
- Для текущей оценки чистого остатка мультивалютных счетов применяется курс на дату отчёта.
- В отчёте показывать базовую валюту, дату курса и источник.
- При отсутствии курса не подставлять ноль или выдуманное значение: показывать неполную оценку и предлагать ручной курс.
- Автоматический источник курсов подключается через интерфейс провайдера; конкретный поставщик выбирается при реализации после проверки доступности, лицензии и формата API.
- Ручное переопределение должно хранить автора (владелец), дату, валютную пару, значение и причину.

## 7. Чеки и AI

Pipeline:
1. Загрузка PDF/JPG/PNG и сохранение оригинала.
2. Проверка MIME-типа, размера, SHA-256 и возможного дубликата.
3. Извлечение текста OCR; для PDF сначала извлекать текстовый слой, затем OCR для страниц без текста.
4. Парсинг магазина, даты, валюты, строк товаров, скидок, налогов и итога.
5. Классификация каждой позиции с confidence и объяснением/основанием.
6. Сверка суммы строк и итогов.
7. Экран ручной проверки.
8. Подтверждение и атомарное создание расхода, движений, аллокаций и связей с документом.

Ошибка OCR или низкая уверенность не должны автоматически создавать проведённую операцию. Защита от дубликатов использует SHA-256 документа и дополнительные признаки (магазин, дата, сумма); совпадение помечается для проверки, а не безусловно блокируется.

## 8. API v1

Базовый путь: `/api/v1`. Формат JSON. Все изменяющие запросы должны поддерживать idempotency key. Суммы в API передаются как integer minor units вместе с ISO-кодом валюты.

### Auth
- `POST /auth/login`
- `POST /auth/logout`
- `POST /auth/passkeys/register/options`
- `POST /auth/passkeys/register/verify`
- `POST /auth/passkeys/login/options`
- `POST /auth/passkeys/login/verify`
- `POST /auth/password/change`

### Settings and reference data
- `GET/PATCH /settings`
- `GET /currencies`
- `GET/POST/PATCH /categories`
- `GET/POST/PATCH /classification-rules`

### Accounts
- `GET/POST /accounts`
- `GET/PATCH /accounts/{id}`
- `POST /accounts/{id}/archive`
- `GET /accounts/{id}/balance?as_of=...`
- `GET /accounts/balances`

### Transactions
- `GET/POST /transactions`
- `GET/PATCH /transactions/{id}` (только draft)
- `POST /transactions/{id}/post`
- `POST /transactions/{id}/void`
- `POST /transactions/{id}/correct`
- `GET /transactions/{id}/movements`

### Currency
- `GET /exchange-rates?base=BYN&quote=EUR&date=...`
- `POST /exchange-rates/manual`
- `POST /transactions/{id}/fx-details`

### Receipts
- `POST /attachments/upload`
- `POST /receipts`
- `POST /receipts/{id}/analyze`
- `GET /receipts/{id}`
- `PATCH /receipts/{id}/items/{item_id}`
- `POST /receipts/{id}/confirm`
- `POST /receipts/{id}/reject`

### Budgets and analytics
- `GET/POST /budgets`
- `GET/PATCH/DELETE /budgets/{id}` (DELETE только для неиспользуемых/черновых; иначе архив)
- `GET /analytics/summary`
- `GET /analytics/cashflow`
- `GET /analytics/categories`
- `GET /analytics/net-worth`

### Sync, export, backup
- `POST /sync/push`
- `GET /sync/pull?cursor=...`
- `GET /sync/status`
- `POST /exports`
- `GET /exports/{id}`
- `GET /backups/status`

API никогда не принимает от клиента готовый баланс счёта как команду на изменение. Баланс рассчитывается сервером из начального остатка и проведённых движений.

## 9. Безопасность

- HTTPS везде.
- Пароль хранить только в виде стойкого хэша (Argon2id или эквивалент).
- Passkey/WebAuthn хранит публичный ключ и credential metadata; приватный ключ остаётся у аутентификатора.
- Защита от CSRF для cookie-сессий, Secure/HttpOnly/SameSite cookies, ограничение попыток входа.
- Документы приватные, доступ только через авторизованный API или короткоживущие signed URLs.
- Секреты и ключи AI/OCR находятся только на сервере.
- Резервные копии шифруются; ключи резервирования хранятся отдельно от самих копий.
- Экспорт содержит пользовательские данные и должен быть явно инициирован владельцем.
- Логи не должны содержать пароли, токены и полный текст личных документов без необходимости.

## 10. Резервное копирование и экспорт

Автоматически:
- ежедневная полная резервная копия PostgreSQL;
- регулярные архивы/версии файлового хранилища;
- контроль успешности и уведомление об ошибке;
- периодическая проверка восстановления.

Ручной экспорт:
- CSV для операций, счетов, категорий, товарных позиций и бюджетов;
- JSON полного набора структурированных данных;
- отдельный архив оригинальных документов;
- манифест с версиями схемы и контрольными суммами.

Восстановление должно быть протестировано до признания резервирования готовым. Экспорт и backup — разные механизмы: CSV удобен для анализа, но не заменяет полную резервную копию.

## 11. Нефункциональные требования и критерии приёмки

- Интерфейс корректно работает на iPhone 14 в Safari и в современных настольных браузерах.
- Основные действия доступны одной рукой; нижняя навигация и крупные зоны нажатия.
- Создание локальной операции не требует сети.
- Повторная отправка запроса не создаёт дубликат.
- Баланс каждого счёта совпадает с opening balance + проведённые движения.
- Перевод в одной валюте не меняет совокупную сумму собственных средств.
- Обмен валют корректно отражает две валютные стороны и комиссию.
- Чек нельзя провести без сверки суммы и подтверждения.
- Категорийная аналитика не задваивает суммы товарными позициями.
- Исторические суммы BYN не меняются при обновлении курсов.
- Восстановление из резервной копии проверено на тестовом окружении.
- Пользователь может экспортировать данные без обращения к разработчику.

## 12. Графический знак BYN

Официальный знак белорусского рубля утверждён постановлением Правления Национального банка Республики Беларусь от 27 января 2026 г. № 25. В приложении он используется как отдельный векторный ресурс, а не как текстовая подмена или системный шрифт. SVG-ресурс хранится в `apps/web/src/assets/byn-symbol.svg` и воспроизводит утверждённую форму знака по опубликованному изображению Национального банка; перед релизом его геометрию необходимо сверить с оригинальным файлом Нацбанка. Компонент `CurrencyAmount` выводит ресурс для BYN и ISO-код для экспорта/резервного отображения. Справочный векторный файл: [BYN symbol.svg (Wikimedia Commons)](https://commons.wikimedia.org/wiki/File:BYN_symbol.svg). Unicode-кодовая точка U+20C5 не должна быть единственным способом отображения: до широкой поддержки символа на ОС и шрифтах она остаётся необязательным fallback.

## 13. Технические решения, требующие выбора при реализации

Эти решения не блокируют архитектуру, но должны быть проверены до соответствующего этапа:
- Хостинг API/PostgreSQL и регион хранения данных.
- Конкретный поставщик валютных курсов.
- OCR/AI-провайдер и стоимость обработки.
- Объектное хранилище и политика хранения документов.
- Периоды хранения backup и целевые RPO/RTO.
- Лимиты размера PDF/изображений.
