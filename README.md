# Сервис бронирования переговорок

Backend-сервис, через который сотрудники бронируют переговорки. Реализует контракт
[`openapi.yaml`](openapi.yaml) и индивидуальное расширение «Оборудование переговорок».

- Пользователь получает токен, смотрит переговорки и их свободное время, создаёт бронь,
  подтверждает или отменяет её.
- Неподтверждённая бронь отменяется автоматически через 15 минут.
- Рабочие дни сервис берёт у производственного календаря (isdayoff.ru). Если календарь
  недоступен, сервис продолжает работать: рабочими считаются пн–пт, в ответе
  `calendar_data_stale: true`.
- Расширение: справочник оборудования (проектор, доска, ВКС, экран), установка
  оборудования в переговорки и поиск переговорок по оборудованию.

| Документ | Что в нём |
| --- | --- |
| [`TASK.md`](TASK.md) | Исходное задание |
| [`SPEC.md`](SPEC.md) | Требования и план выполнения |
| [`DECISIONS.md`](DECISIONS.md) | Вопросы к заказчику, журнал решений, упрощения |
| [`openapi.yaml`](openapi.yaml) | Контракт: ядро и расширение (раздел `equipment`) |
| [`ЧЕКЛИСТ.md`](ЧЕКЛИСТ.md) | Самопроверка перед сдачей |

## Стек

Python 3.12, FastAPI, SQLAlchemy 2 (async) + asyncpg, PostgreSQL 16, Alembic,
pydantic-settings, httpx, PyJWT, bcrypt. Docker (multi-stage) и Docker Compose.

## Быстрый старт

```bash
docker compose up -d --build
```

Поднимаются три контейнера: `app` (порт 8000), `db` (PostgreSQL, наружу не публикуется)
и `calendar-stub` (заглушка календаря, порт 9000). Сервис стартует, когда БД и заглушка
прошли healthcheck; миграции применяются при старте контейнера (`alembic upgrade head`
в `docker/entrypoint.sh`).

- API: `http://localhost:8000/api/v1`
- Swagger UI по коду: `http://localhost:8000/api/v1/docs`
- Проверка: `curl http://localhost:8000/api/v1/health` → `{"status":"ok"}`

Пользователи создаются миграцией `0002_seed_users`:

| Логин | Пароль | Роль |
| --- | --- | --- |
| `alice` | `alice-secret` | сотрудник |
| `bob` | `bob-secret` | сотрудник |
| `admin` | `admin-secret` | администратор |

Пример:

```bash
TOKEN=$(curl -s localhost:8000/api/v1/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"alice-secret"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s localhost:8000/api/v1/resources -H "Authorization: Bearer $TOKEN"
```

Остановить и удалить данные: `docker compose down -v`.

## Настройки

Значения по умолчанию в `compose.yaml` годятся только для локального запуска. Свои значения —
в `.env` (образец: [`.env.example`](.env.example)); `.env` в git не попадает.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DATABASE_URL` | собирается из `POSTGRES_*` в compose | Строка подключения `postgresql+asyncpg://…` |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `booking` | Учётные данные контейнера БД |
| `JWT_SECRET` | не задан | Секрет подписи токенов. Если не задан, при старте генерируется временный (токены не переживут перезапуск). **В проде задавать обязательно.** |
| `JWT_TTL_MINUTES` | `60` | Время жизни токена |
| `CALENDAR_BASE_URL` | `https://isdayoff.ru` | Адрес календаря при запуске без Docker |
| `CALENDAR_BASE_URL_IN_DOCKER` | `http://calendar-stub:9000` | Адрес календаря для контейнера `app` |
| `CALENDAR_CONNECT_TIMEOUT` / `CALENDAR_READ_TIMEOUT` | `1.0` / `2.0` | Тайм-ауты на соединение и чтение, секунды |
| `CALENDAR_MAX_RETRIES` | `2` | Повторы при тайм-ауте, обрыве и 5xx |
| `APP_TIMEZONE` | `Europe/Moscow` | Пояс, в котором определяются рабочий день и сутки доступности |
| `BOOKING_PENDING_TTL_MINUTES` | `15` | Через сколько неподтверждённая бронь отменяется |
| `EXPIRY_SWEEP_INTERVAL_SECONDS` | `30` | Период фоновой автоотмены |
| `LOG_LEVEL` | `INFO` | Уровень логирования |

## Тесты

Все тесты работают без интернета: календарь — заглушка или подменённый транспорт httpx.

**Приёмочные** (из комплекта, ходят в запущенный сервис по HTTP):

```bash
docker compose up -d --build
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
BASE_URL=http://localhost:8000/api/v1 \
CALENDAR_STUB_URL=http://localhost:9000 \
pytest tests/acceptance -v
```

Повторные прогоны работают без перезапуска. Если перезапускаете заглушку, перезапустите
и сервис (`docker compose restart app calendar-stub`): заглушка помнит дни, по которым её
спрашивали, а сервис кеширует ответы, и после перезапуска только заглушки тесты сбоя
календаря могут получить день, который уже лежит в кеше сервиса.

**Собственные** (`tests/unit` и `tests/integration`, по умолчанию в `pytest`):

```bash
# юнит-тесты: без БД
pytest tests/unit

# интеграционные: нужна отдельная пустая база PostgreSQL, схема пересоздаётся
TEST_DATABASE_URL=postgresql+asyncpg://booking:booking@localhost:5432/booking_test pytest
```

Без `TEST_DATABASE_URL` интеграционные тесты пропускаются.

| Набор | Что проверяет |
| --- | --- |
| `tests/unit/test_booking_rules.py` | Правила времени: длительность, кратность 15 минутам, прошлое, полночь, свободные интервалы |
| `tests/unit/test_calendar_client.py` | Клиент календаря: кеш, повторы только на 5xx/тайм-аут/обрыв, запасное правило, дедлайн, один вызов на одновременные запросы |
| `tests/unit/test_contract_conformance.py` | Пути, методы и `operationId` в `openapi.yaml` совпадают с реальными маршрутами |
| `tests/integration/test_bookings_flow.py` | Автоотмена, просрочка при `confirm`, гонка за лимит 5, повтор по ключу, доступ к чужим броням |
| `tests/integration/test_equipment.py` | Расширение: права, уникальность названия (в том числе при гонке), установка, повторная установка (409), снятие |

## Запуск без Docker

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
cp .env.example .env            # поправьте DATABASE_URL и JWT_SECRET
alembic upgrade head            # схема и пользователи
uvicorn stub_calendar.main:app --port 9000 &   # заглушка календаря
uvicorn app.main:app --port 8000
```

## API

Базовый путь `/api/v1`, авторизация `Authorization: Bearer <token>` (кроме `/auth/token` и `/health`).

| Метод и путь | Кто может | Что делает |
| --- | --- | --- |
| `POST /auth/token` | все | Выдать токен |
| `GET /resources`, `GET /resources/{id}` | любой пользователь | Переговорки (фильтр `is_active`) |
| `POST /resources` | admin | Создать переговорку |
| `GET /resources/{id}/availability?date=` | любой пользователь | Свободные интервалы на дату |
| `GET /bookings` | пользователь | Свои брони: фильтры `resource_id`, `status`, `from`, `to`, сортировка `sort` |
| `POST /bookings` | пользователь | Создать бронь, заголовок `Idempotency-Key` обязателен |
| `GET /bookings/{id}` | владелец | Получить бронь |
| `POST /bookings/{id}/confirm`, `/cancel` | владелец | Подтвердить, отменить |
| `GET /health` | все | Проверка живости |

### Расширение «Оборудование переговорок»

| Метод и путь | Кто может | Что делает |
| --- | --- | --- |
| `GET /equipment` | любой пользователь | Справочник оборудования (фильтр `kind`) |
| `POST /equipment` | admin | Добавить оборудование; 409 `EQUIPMENT_NAME_TAKEN`, если название занято |
| `GET /equipment/{id}` | любой пользователь | Получить оборудование |
| `GET /equipment/{id}/resources` | любой пользователь | Переговорки с этим оборудованием (фильтр `is_active`) |
| `GET /resources/{id}/equipment` | любой пользователь | Оборудование переговорки |
| `POST /resources/{id}/equipment` | admin | Установить оборудование; 409 `EQUIPMENT_ALREADY_INSTALLED` при повторе |
| `GET /resources/{id}/equipment/{equipment_id}` | любой пользователь | Получить установленное оборудование |
| `DELETE /resources/{id}/equipment/{equipment_id}` | admin | Снять оборудование |

Названия оборудования уникальны без учёта регистра и лишних пробелов. Оба конфликтных правила
гарантированы базой (уникальный индекс по `lower(name)` и составной первичный ключ), проверка
в сервисе даёт понятный ответ в обычном случае. Своя миграция — `0003_equipment`.

### Ошибки

Все ошибки — в формате `ErrorResponse`: `{"error": {"code", "message", "details", "request_id"}}`.
`request_id` дублируется в заголовке `X-Request-ID` и в логах. Коды: `VALIDATION_ERROR`,
`NON_WORKING_DAY` (422); `SLOT_TAKEN`, `BOOKING_LIMIT_REACHED`, `RESOURCE_INACTIVE`,
`IDEMPOTENCY_MISMATCH`, `INVALID_STATE`, `EQUIPMENT_NAME_TAKEN`, `EQUIPMENT_ALREADY_INSTALLED` (409);
`INVALID_REQUEST` (400), `UNAUTHORIZED` (401), `FORBIDDEN` (403), `NOT_FOUND` (404),
`INTERNAL_ERROR` (500, без подробностей).

## Устройство

```
app/
  main.py          сборка приложения, lifespan: пул БД, httpx-клиент, фоновая задача
  api/             deps.py (сессии и сервисы), errors.py (единый перевод ошибок в HTTP), routers/
  services/        бизнес-сценарии и границы транзакций; о HTTP ничего не знают
  repositories/    запросы к БД, без commit()
  domain/          доменные исключения, правила времени, перечисления
  clients/         клиент производственного календаря
  workers/         фоновая автоотмена
  db/              модели и сессии
migrations/        0001 схема ядра, 0002 пользователи, 0003 оборудование
```

Ключевые решения (подробно — в [`DECISIONS.md`](DECISIONS.md)):

- Непересечение броней гарантирует исключающее ограничение PostgreSQL с учётом статуса;
  отменённая бронь освобождает слот.
- Идемпотентность создания — таблица `idempotency_keys`, ключ и бронь фиксируются одной транзакцией.
- Вызов календаря — вне транзакции БД; тайм-ауты, повторы с паузой и случайной добавкой, кеш,
  запасное правило.
- Лимит 5 активных броней защищён от гонки блокировкой строки пользователя.
