# FastAPI Template

Шаблон бэкенда: FastAPI, PostgreSQL 18, Redis 8, SQLAlchemy 2.1 (async), Alembic, документация
Scalar. Необязательные модули: SeaweedFS (S3) для аватаров и OTP по SMS. Модуль заметок —
образец того, как добавить свою сущность. Нужны Python 3.14,
[uv](https://docs.astral.sh/uv/) и Docker.

## После копирования

1. **Переименуйте проект:** `name` и `description` в `pyproject.toml`, затем `uv lock` (имя
   записано и в `uv.lock`); `PROJECT_NAME` в `.env.example` и значение по умолчанию в
   `app/core/config.py` (оно же заголовок `/docs`); заголовок этого файла. Имя docker
   compose берётся из имени папки, менять его в файлах не нужно.
2. **Свой `.env`:** `cp .env.example .env` и новые секреты: `JWT_SECRET_KEY` (`openssl rand -hex 32`),
   `POSTGRES_PASSWORD`, `REDIS_PASSWORD`. `.env` не коммитится.
3. **Выберите модули.** OTP по SMS ([OTP по SMS](#otp-по-sms-необязательно)) и хранилище файлов
   ([Аватары и файлы](#аватары-и-файлы-необязательно)) по умолчанию выключены. Не нужны совсем —
   удалите по спискам: [без OTP](#otp-не-нужен-совсем), [без файлов](#файлы-не-нужны-совсем).
   Заметки (`/api/v1/notes`) — пример модуля: посмотрите, как он устроен
   ([Как добавить модуль](#как-добавить-модуль)), и [удалите](#заметки-не-нужны-совсем).
4. **Роли и права:** `UserRole` и `Permission` в `app/domain/enums.py`, какие права у роли —
   `ROLE_PERMISSIONS` в `app/domain/permissions.py` (см. [Пользователи и роли](#пользователи-и-роли)).
5. **Перед продакшеном:**
   - `MODE=PROD`: JSON-логи, `/docs` и `/openapi.json` выключены, пароли из примера не принимаются;
   - свои секреты (п. 2) и свои ключи SeaweedFS в `docker/seaweedfs/s3.json` и `.env`, если файлы включены;
   - `CORS_ORIGINS`: точные адреса фронтенда, `*` в PROD запрещена;
   - `SEAWEEDFS_PUBLIC_URL`: адрес, по которому хранилище видят клиенты (если файлы включены);
   - за прокси: `FORWARDED_ALLOW_IPS` с адресом прокси, иначе лимиты входа общие на всех
     (см. [Авторизация](#авторизация) и [Docker](#docker));
   - миграции отдельным шагом до запуска новой версии (см. [Docker](#docker)).

## Структура

```
app/
├── main.py           # create_app: lifespan собирает подключения, подключает роутеры
├── cli.py            # python -m app.cli create-superuser
├── api/              # HTTP: роутеры v1, зависимости, ошибки -> HTTP, middleware, /health, /docs
├── schemas/          # Pydantic: тела запросов и ответов, проверка полей
├── services/         # сценарии (вход, пользователи, заметки, аватары, OTP); ports.py — интерфейсы
├── repositories/     # доступ к БД: BaseRepository и репозитории моделей
├── infrastructure/   # реализации интерфейсов: Redis, JWT, Argon2, S3, Pillow, SMS
├── domain/           # модели SQLAlchemy, роли и права, политика паролей, ошибки
└── core/             # настройки и логирование
alembic/              # миграции (versions/ГГГГ/ММ/)
test/                 # pytest; PostgreSQL, Redis и SeaweedFS поднимаются через testcontainers
docker/seaweedfs/     # ключи SeaweedFS для разработки
```

Слои и допустимые импорты проверяет `uv run lint-imports` (настройки в `pyproject.toml`).

## Быстрый старт

```bash
uv sync
cp .env.example .env                 # для разработки подходит без правок
docker compose up -d                 # PostgreSQL и Redis (остальное в профилях, см. Docker)
uv run alembic upgrade head
uv run python -m app.cli create-superuser   # первый суперюзер: логин (телефон или email) и пароль спросит
uv run uvicorn app.main:app --reload
```

- Документация API: http://localhost:8000/docs (в `MODE=PROD` отключена)
- Проверки: `/health/live` (процесс жив), `/health/ready` (доступны PostgreSQL и Redis; SeaweedFS
  не проверяется: без него не работает только загрузка аватара)

Если порты 5432 или 6379 заняты, поменяйте `POSTGRES_PORT`, `REDIS_PORT` в `.env`
(для SeaweedFS — `SEAWEEDFS_*_PORT`).

## Авторизация

Регистрации нет: пользователей создаёт администратор. Эндпоинты `/api/v1/auth`:

| Запрос | Тело | Ответ |
|---|---|---|
| `POST /login` | `{login, password}` | `{access_token, refresh_token, token_type, expires_in}` |
| `POST /refresh` | `{refresh_token}` | новая пара токенов |
| `POST /logout` | `{refresh_token}` | 204, завершает эту сессию (работает и с истёкшим access) |
| `POST /logout-all` | заголовок `Authorization: Bearer <access>` | 204, завершает все сессии пользователя |

`login` — телефон или email: строка с `@` считается email, остальное телефоном. Телефон
в международном формате (`+996 700 000 001` тоже подходит), хранится в E.164; email хранится
в нижнем регистре. У пользователя есть хотя бы одно из двух.

- **Ротация refresh.** Каждый `refresh` выдаёт новый refresh-токен, старый перестаёт действовать.
  Повтор старого токена считается кражей и завершает всю сессию. Клиент должен отправлять
  один refresh за раз: два параллельных запроса из разных вкладок тоже завершат сессию.
- **Лимиты входа** по IP и по логину (`LOGIN_*` в `.env`), сверх лимита ответ 429 с `Retry-After`.
  Попытка считается до проверки пароля, успешный вход сбрасывает счётчик логина.
- **Не больше `MAX_SESSIONS_PER_USER` сессий на пользователя** (по умолчанию 10). Вход сверх
  лимита завершает сессию, которой дольше всех не пользовались (давнее всех обновляли токен).
- **За прокси** (nginx, балансировщик) запускайте uvicorn с `--proxy-headers` и укажите адрес прокси
  в `FORWARDED_ALLOW_IPS`. Иначе все клиенты будут с IP прокси и упрутся в один общий лимит.
  Заголовок `X-Forwarded-For` от недоверенных адресов игнорируется.
- **Redis хранит сессии.** Политика вытеснения должна быть `noeviction` (так в `docker-compose.yml`),
  иначе Redis молча удалит сессии. Потеря данных Redis разлогинит всех пользователей.
  Если Redis недоступен, вход и защищённые запросы отвечают 503.

## Пользователи и роли

Первого суперюзера создаёт команда (дальше пользователей создают через API):

```bash
uv run python -m app.cli create-superuser                    # логин спросит
uv run python -m app.cli create-superuser --login +996700000001
uv run python -m app.cli create-superuser --login admin@example.com
```

Пароль вводится только скрыто, с подтверждением: аргументом его передать нельзя, иначе он
остался бы в истории shell и в списке процессов. Существующего пользователя команда не меняет:
занятый телефон или email — ошибка.

Эндпоинты `/api/v1/users`:

| Запрос | Право | Что делает |
|---|---|---|
| `GET /me`, `PATCH /me` | любой вошедший | свой профиль: меняются только имена; телефон, email, роль и статус — нет |
| `POST /me/password` | любой вошедший | `{current_password, new_password}`, 204; завершает все сессии, включая текущую |
| `POST /` | `users:create` | создать пользователя, 201 |
| `GET /`, `GET /{id}` | `users:view` | список (`limit` 1..100, по умолчанию 20; `offset`) и один пользователь |
| `PATCH /{id}` | `users:edit` | имена, email, телефон; смена телефона или email завершает все сессии |
| `PATCH /{id}/status` | `users:edit` | `{is_active}`; блокировка сразу завершает все сессии |
| `POST /{id}/password` | `users:edit` | новый пароль, если пользователь забыл старый; завершает все сессии |
| `PATCH /{id}/role` | `users:manage_roles` | `{role}` |

| Роль | Права |
|---|---|
| `user` | только свой профиль |
| `admin` | `users:view`, `users:create`, `users:edit` |
| `superuser` | все права |

- Над `admin` и `superuser` (создать, изменить, задать пароль или телефон, заблокировать) нужно
  право `users:manage_roles`. Иначе админ задал бы суперюзеру пароль и вошёл под ним.
- Свои статус, роль и пароль через `/users/{id}` менять нельзя (свой пароль только через
  `/me/password`, с текущим). Поэтому суперюзер не может случайно лишить себя прав.
- `PATCH` меняет только присланные поля; `null` очищает имя, телефон или email. Очистить
  и телефон, и email нельзя: 422 `login_required`. Email хранится в нижнем регистре.
- Права берутся из роли в БД на каждом запросе: смена роли действует сразу, без нового входа.
- Изменения пользователей пишутся в лог событиями `user_created`, `user_updated`,
  `user_status_changed`, `user_role_changed`, `user_password_set`, `user_password_changed`:
  кто, над кем, новая роль или статус, для `user_updated` только имена полей. Телефонов,
  email и паролей в логе нет.

**Своё право или роль.** Право — член `Permission` в `app/domain/enums.py`, роль — член
`UserRole`. Какие права у роли, задаёт `ROLE_PERMISSIONS` в `app/domain/permissions.py`.
В эндпоинте право проверяет `Depends(require(Permission.X))`. Для нового права
миграция не нужна. Новая роль меняет ограничение в БД, а Alembic изменения `CHECK` **не замечает**,
поэтому миграцию пишут руками (`uv run alembic revision -m "add manager role"`):

```python
def upgrade() -> None:
    op.drop_constraint(op.f("ck_users_user_role"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_user_role"), "users", "role IN ('superuser', 'admin', 'user', 'manager')"
    )
```

**Требования к паролю** (только для новых паролей, вход их не проверяет): от 12 до 128 символов,
не меньше 5 разных символов, не из списка частых паролей, не номер телефона пользователя,
не его email и не часть email до `@`.
Требований вида «заглавная, цифра, спецсимвол» нет намеренно: длина важнее. Список частых
паролей маленький (около 60 очевидных вариантов в `app/domain/password_policy.py`), это не база
утечек вроде Have I Been Pwned. Нарушение даёт 422 с `code: weak_password`.

## OTP по SMS (необязательно)

Готовый модуль кодов по SMS через [Никиту](https://smspro.nikita.kg). Подключается одной настройкой,
по умолчанию выключен:

| `OTP_PROVIDER` | Что происходит |
|---|---|
| `none` (по умолчанию) | OTP выключен: эндпоинтов сброса пароля нет (404, в `/docs` их нет), ключ не нужен |
| `console` | для разработки: код пишется в лог (событие `otp_console_code`), SMS не уходят. В `MODE=PROD` приложение с ним не стартует |
| `nikita` | настоящие SMS. Без `NIKITA_API_KEY` приложение не стартует, в PROD `NIKITA_BASE_URL` только https |

Готовый сценарий, только при включённом OTP, это сброс забытого пароля (`/api/v1/auth/password`):

| Запрос | Тело | Ответ |
|---|---|---|
| `POST /code` | `{phone}` | 202 без тела. Одинаковый для любого номера: есть он в базе, заблокирован или его нет |
| `POST /confirm` | `{phone, code, new_password}` | 204, пароль задан, все сессии завершены, счётчик попыток входа сброшен |

SMS уходит только активному пользователю из базы, в фоне, после ответа. Код: от 4 до 12 печатных
ASCII-символов без пробелов. Неверный, истёкший, не запрошенный и исчерпанный код дают одну и ту же
ошибку 400 `invalid_otp`, неудачный `/confirm` отвечает не быстрее чем за 1 с: по ответу и по времени
нельзя узнать, зарегистрирован ли номер. Требования к паролю проверяются до кода, поэтому слабый
пароль не тратит попытку.

**Подключить Никиту:**

1. В кабинете smspro.nikita.kg получите API-ключ и согласуйте имя отправителя и текст SMS.
2. Код сделайте из 6 цифр, срок жизни равным `OTP_TTL_MINUTES` (по умолчанию 5 минут). Если в кабинете
   включён доступ только с определённых IP, добавьте адрес сервера.
3. В `.env`: `OTP_PROVIDER=nikita`, `NIKITA_API_KEY=<ключ>`.
4. Настоящая отправка в шаблоне не проверялась: для неё нужен ключ, а SMS платные. Протокол реализован
   по официальному описанию и проверен на имитации шлюза. Перед запуском отправьте один код на свой
   номер и проверьте `/confirm`.

Код создаёт, отправляет и проверяет сама Никита: шаблон хранит только её токен. Сбой шлюза при
отправке виден только в логах (`otp_gateway_failed`, `background_task_failed`), клиент всё равно
получает 202. Сбой при проверке даёт 503 `otp_unavailable`. Отправка не повторяется автоматически:
SMS могла уйти, а каждая стоит денег.

**Лимиты** (в `app/services/otp_service.py`, кроме IP):

- одна отправка на номер в 60 секунд, не больше 5 в час (отклонённый паузой запрос часовой лимит не тратит);
- 5 попыток ввода на код, потом код сгорает и нужно запросить новый; новый код заменяет прежний;
- оба эндпоинта считаются в общий лимит по IP, `LOGIN_MAX_ATTEMPTS_PER_IP` за `LOGIN_WINDOW_SECONDS`.

**Своя операция с кодом.** `OtpService` не привязан к сбросу пароля. Добавьте цель в `OtpPurpose`
(`app/services/ports.py`): код одной цели не подходит для другой. Сервис получает `OtpService` из
`app.state.otp_service`, отправку запускайте через `app.state.task_runner`, как в
`app/api/v1/password_reset.py`:

```python
class OtpPurpose(StrEnum):
    PASSWORD_RESET = "password_reset"
    CONFIRM_PAYMENT = "confirm_payment"


# Запрос кода: лимиты в запросе (429 сразу), отправка в фоне
await otp.check_send_limits(OtpPurpose.CONFIRM_PAYMENT, user.phone)
runner.start("payment_code", otp.send(OtpPurpose.CONFIRM_PAYMENT, user.phone))

# Проверка: True один раз на код
if not await otp.verify(OtpPurpose.CONFIRM_PAYMENT, user.phone, code):
    raise InvalidOtpError("Invalid or expired code")
```

**Известные компромиссы:**

- О неудачной отправке SMS пользователь не узнает: ответ одинаковый, сбой только в логах.
- Кто угодно может исчерпать часовой лимит кодов чужого номера, и владелец час не получит код.
  Это цена защиты от накрутки SMS.
- Лимиты попыток и одноразовость кода свои: протокол Никиты их не описывает.

### OTP не нужен совсем

Удалите файлы:

```
app/api/v1/password_reset.py
app/schemas/password_reset.py
app/services/otp_service.py
app/services/password_reset_service.py
app/infrastructure/otp_console.py
app/infrastructure/otp_nikita.py
app/infrastructure/otp_store.py
test/test_otp_nikita.py
test/test_otp_service.py
test/test_password_reset_api.py
```

И уберите ссылки на них:

- `app/main.py`: функцию `otp_lifespan`, её импорты (`Redis`, `otp_router`, `ConsoleOtpProvider`,
  `NikitaOtpProvider`, `create_nikita_client`, `RedisOtpStore`, `OtpService`, `OtpProvider`), строку
  `await stack.enter_async_context(otp_lifespan(...))` и подключение `otp_router`;
- `app/api/v1/router.py`: `otp_router` и импорт `password_reset`;
- `app/api/dependencies.py`: `get_password_reset_service`, `PasswordResetServiceDep` и их импорты.

`TaskRunner` (`app/infrastructure/task_runner.py`) не удаляйте: им удаляются старые аватары.

По желанию: `OtpPurpose`, `OtpProvider`, `OtpStore` в `app/services/ports.py`, `InvalidOtpError` и
`OtpDeliveryError` (и их строки в `app/api/errors.py`), `mask_phone` в `app/domain/phone.py`, настройки
`OTP_*` и `NIKITA_*` в `app/core/config.py`, `.env.example` и их тесты в `test/test_config.py`.

## Аватары и файлы (необязательно)

Хранилище файлов по умолчанию выключено (`FILE_STORAGE=none`): эндпоинтов аватара нет (404,
в `/docs` их нет), SeaweedFS не нужен, `avatar_url` в профиле всегда `null`. Чтобы включить,
в `.env` нужны оба значения:

```
FILE_STORAGE=s3
COMPOSE_PROFILES=files      # docker compose поднимет SeaweedFS и создаст бакет
```

С `FILE_STORAGE=s3` приложение не стартует без `SEAWEEDFS_ACCESS_KEY` и `SEAWEEDFS_SECRET_KEY`.

Эндпоинты `/api/v1/users/me/avatar`, для любого вошедшего:

| Запрос | Тело | Ответ |
|---|---|---|
| `PUT` | файл картинки как есть (не multipart) | 200, профиль (`UserResponse`) с новой `avatar_url` |
| `DELETE` | нет | 204; без аватара тоже 204 |

**Форматы и лимиты.** JPEG, PNG или WebP до `MAX_FILE_SIZE_MB` (по умолчанию 5 MB) и не больше
25 мегапикселей. Тип определяется по содержимому, `Content-Type` и расширение не важны. HEIC, GIF,
SVG, TIFF не принимаются: мобильное приложение должно перевести снимок в JPEG перед загрузкой
(камера iPhone по умолчанию снимает в HEIC). Сервер сохраняет WebP не больше 512x512 без обрезки
и увеличения, с учётом поворота из EXIF, без EXIF (геолокации), ICC и XMP; прозрачность
сохраняется, у анимации берётся первый кадр. Не больше 20 загрузок в час на пользователя.
Файл нужно передать за 60 секунд.

Из браузера тело запроса это сам `File` из `<input type="file">`:

```js
const file = input.files[0];
const response = await fetch("/api/v1/users/me/avatar", {
  method: "PUT",
  headers: { Authorization: `Bearer ${accessToken}` },
  body: file,
});
const user = await response.json();   // user.avatar_url
```

curl:

```bash
curl -X PUT http://localhost:8000/api/v1/users/me/avatar \
  -H "Authorization: Bearer $ACCESS" --data-binary @photo.jpg
```

**Ссылки временные.** `avatar_url` есть во всех ответах с пользователем (`/me`, список, `/{id}`),
`null` без аватара. Это подписанная ссылка на закрытый бакет, живёт `AVATAR_URL_TTL_SECONDS`
(по умолчанию час). В подпись входит время выдачи с точностью до секунды, поэтому ответы
в разные секунды дают разные ссылки на тот же файл: браузер не берёт картинку из кеша после
перезагрузки страницы, а сохранять ссылку надолго нельзя, берите свежую из профиля.
Если проекту нужны постоянные публичные ссылки (CDN, кеш), откройте бакет на чтение
(политика бакета или отдельный публичный бакет) и отдавайте `SEAWEEDFS_PUBLIC_URL/<bucket>/<key>`
вместо подписи. Имя объекта случайное, так что перебором его не найти, но закрыть доступ
к старой ссылке тогда нельзя.

Подпись делается локально, без запроса в SeaweedFS: если хранилище недоступно, профиль
и список пользователей работают, а `PUT` отвечает 503 `storage_unavailable`.

**Настройка:**

- `SEAWEEDFS_PUBLIC_URL` — адрес SeaweedFS, по которому до него дойдёт клиент (браузер, телефон),
  а не адрес внутри docker-сети. Хост входит в подпись: ссылку нельзя переписать на другой адрес
  после выдачи. За nginx укажите публичный адрес прокси, который передаёт запросы в порт S3 (8333)
  с исходным заголовком `Host`.
- За nginx перед приложением задайте `client_max_body_size` не меньше `MAX_FILE_SIZE_MB`
  (по умолчанию у nginx 1 MB, больший файл получит 413 от nginx, а не от API).
- Ключи в `docker/seaweedfs/s3.json` только для разработки. В PROD задайте свои и в `s3.json`,
  и в `SEAWEEDFS_ACCESS_KEY`, `SEAWEEDFS_SECRET_KEY` (ключи из примера PROD не принимает).
- Бакет создаёт сервис `seaweedfs-init` в `docker-compose.yml`. Приложение бакеты не создаёт.

**Как это устроено.** Пока файл загружается, соединение с БД не занято: запрос сначала
проверяет токен и лимит, затем закрывает транзакцию и только потом читает тело. Размер
считается по мере чтения, `Content-Length` не доверяем: загрузка обрывается, как только
превышен лимит. Новый файл кладётся в SeaweedFS до записи в БД, старый удаляется в фоне
только после commit: при откате у пользователя остаётся рабочий старый аватар. Если запись
в БД не удалась, новый файл удаляется сразу.

**Известный компромисс:** если процесс упадёт между загрузкой файла и commit (или SeaweedFS
недоступен в момент удаления), в бакете останется файл, на который никто не ссылается
(в логе `avatar_orphaned` или `background_task_failed`). На работу это не влияет, только место.
Такие файлы находятся сравнением списка объектов бакета с `users.photo`.

### Файлы не нужны совсем

Удалите:

```
app/api/v1/avatars.py
app/services/avatar_service.py
app/infrastructure/storage.py
app/infrastructure/image_processor.py
test/test_avatar_api.py
test/test_storage.py
test/test_image_processor.py
docker/seaweedfs/
```

И уберите ссылки на них:

- `app/main.py`: функцию `file_storage_lifespan`, её импорты (`PillowImageProcessor`,
  `create_file_storage`, `files_router`, `UPLOAD_PATHS`), строку
  `await stack.enter_async_context(file_storage_lifespan(...))`, подключение `files_router`
  и аргумент `exempt_paths` у `BodySizeLimitMiddleware`;
- `app/api/v1/router.py`: `files_router`, `UPLOAD_PATHS` и импорт `avatars`;
- `app/api/dependencies.py`: `get_avatar_service`, `AvatarServiceDep`, `get_file_storage`,
  `FileStorageDep` и их импорты;
- `app/api/v1/users.py`: параметр `storage` у `user_response` и `FileStorageDep` в обработчиках;
  `avatar_url` в `UserResponse` (`app/schemas/users.py`);
- `app/services/ports.py`: `FileStorage`, `ImageProcessor`;
- `docker-compose.yml`: сервисы `seaweedfs`, `seaweedfs-init`, том `seaweedfs_data`, строку
  `SEAWEEDFS_S3_ENDPOINT` в `x-app`;
- `test/conftest.py`: фикстуру `seaweedfs`, функции для S3 (`s3_client`, `bucket_keys`,
  `clear_bucket`, `_create_bucket_when_ready`) и `image_bytes`; проверки аватара в `test/test_docs.py`;
- `pyproject.toml`: `aiobotocore`, `pillow`, `types-aiobotocore[s3]`, затем `uv lock`.

Колонку `users.photo` уберите из модели `User` миграцией (`uv run alembic revision --autogenerate`).

`TaskRunner` не удаляйте, если остаётся OTP: через него уходят SMS.

По желанию: `FileTooLargeError`, `InvalidImageError`, `UploadTimeoutError`,
`StorageUnavailableError` (и их строки в `app/api/errors.py`), настройки `FILE_STORAGE`,
`MAX_FILE_SIZE_MB`, `SEAWEEDFS_*`, `AVATAR_URL_TTL_SECONDS` и проверку `validate_file_storage`
в `app/core/config.py`, `.env.example` и их тесты в `test/test_config.py`.

## Заметки (пример модуля)

Личные заметки пользователя. Модуль нужен как образец: одна сущность со связью на `users`
проходит через все слои. В настоящем проекте его заменяют своими сущностями.

Эндпоинты `/api/v1/notes`, для любого вошедшего:

| Запрос | Тело | Ответ |
|---|---|---|
| `POST /` | `{title, body}` (`body` необязателен) | 201, заметка |
| `GET /` | — | список своих заметок в порядке создания (`limit` 1..100, по умолчанию 20; `offset`) |
| `GET /{id}` | — | заметка |
| `PATCH /{id}` | `{title, body}`, любое из полей | заметка; меняются только присланные поля, `null` поле не меняет |
| `DELETE /{id}` | — | 204 |

- `title` от 1 до 200 символов (пробелы по краям обрезаются), `body` до 10 000 символов.
- Заметку видит только владелец. Чужая заметка отвечает 404 `note_not_found`, как и
  несуществующая: по ответу нельзя узнать, есть ли заметка с таким id. Это правило действует
  и для `admin`, и для `superuser`.
- Проверка владельца живёт в `NoteService`, а не в роутере: любой новый эндпоинт или команда CLI,
  которые пойдут через сервис, получат её автоматически.
- В лог пишутся события `note_created`, `note_updated`, `note_deleted` с id пользователя и заметки.
  Текста заметок в логе нет.
- При удалении пользователя из БД его заметки удаляются (`ON DELETE CASCADE`).

### Заметки не нужны совсем

Удалите файлы:

```
app/domain/notes.py
app/repositories/note_repo.py
app/services/note_service.py
app/schemas/notes.py
app/api/v1/notes.py
test/test_notes_api.py
test/test_note_service.py
```

И уберите ссылки на них:

- `app/domain/__init__.py`: импорт `Note`;
- `app/domain/exceptions.py`: `NoteNotFoundError`;
- `app/services/ports.py`: `NoteRepository` и импорт `Note`;
- `app/api/dependencies.py`: `get_note_service`, `NoteServiceDep` и их импорты;
- `app/api/v1/router.py`: подключение `notes.router` и импорт `notes`;
- строку `note_not_found` в таблице раздела [Ошибки](#ошибки) и этот раздел.

Миграция `create_notes` в `alembic/versions/` последняя в цепочке. Если базы с ней ещё нет,
удалите файл миграции. Если она уже применена, оставьте файл и удалите таблицу новой миграцией
(`uv run alembic revision --autogenerate -m "drop notes"`).

## Как добавить модуль

Порядок тот же, что у заметок: от домена наружу. Рядом с каждым шагом файл-образец.

1. **Модель** — `app/domain/notes.py`. Наследуйте `Base` (даёт `id`, `created_at`, `updated_at`),
   задайте `__tablename__`. Импортируйте модель в `app/domain/__init__.py`, иначе Alembic её не увидит.
2. **Миграция** — `uv run alembic revision --autogenerate -m "create notes"`, прочитайте созданный
   файл и примените: `uv run alembic upgrade head`. Изменения `CHECK` и переименования Alembic
   не замечает, их пишут руками.
3. **Ошибки** — `app/domain/exceptions.py`. Наследуйте готовый класс (`NotFoundError` → 404,
   `AlreadyExistsError` → 409, `PermissionDeniedError` → 403) и задайте свой `code`: HTTP-код
   подберётся по родителю. Новый HTTP-код добавляется одной строкой в `STATUS_BY_ERROR`
   (`app/api/errors.py`). Впишите `code` в таблицу раздела [Ошибки](#ошибки).
4. **Репозиторий** — `app/repositories/note_repo.py`: `class SqlXRepository(BaseRepository[X])`
   с `model = X` и своими запросами. Для уникальных полей заполните `unique_errors` (имя
   ограничения → класс ошибки), как в `app/repositories/user_repo.py`.
5. **Порт** — `Protocol` в `app/services/ports.py` только с теми методами, которые нужны сервису.
   Сервис зависит от порта, а не от репозитория.
6. **Сервис** — `app/services/note_service.py`. Здесь правила и проверки по объекту («чужое
   нельзя»). Сервис не импортирует FastAPI, Redis и прочее (проверяет `lint-imports`) и не делает
   commit: только `flush` через репозиторий. В лог пишите события с id, без личных данных.
7. **Схемы** — `app/schemas/notes.py`. Тела запросов наследуют `RequestModel` (неизвестное
   поле даёт 422), ответ — `BaseModel` с `from_attributes=True`.
8. **Зависимость** — `get_note_service` и `NoteServiceDep` в `app/api/dependencies.py`. Объекты
   на всё время работы (клиенты внешних сервисов) создаются один раз в `lifespan` (`app/main.py`).
9. **Роутер** — `app/api/v1/notes.py`, подключается в `app/api/v1/router.py`. Доступ: `CurrentUser`
   (любой вошедший) или `Depends(require(Permission.X))` (см. [Пользователи и роли](#пользователи-и-роли)).
   Роутер только переводит HTTP в вызов сервиса и обратно.
10. **Тесты** — `test/test_notes_api.py` через HTTP на настоящей БД: успешные случаи, чужой объект,
    запрос без токена, валидация. То, что неудобно проверять через HTTP (например, содержимое лога),
    — на сервисе с поддельным репозиторием, как `test/test_note_service.py`. Таблицу без внешнего
    ключа на `users` добавьте в `TRUNCATE` фикстуры `clean_db` (`test/conftest.py`) и в очистку
    `test/test_cli.py`.
11. **[Проверки](#проверки)** перед коммитом.

**Транзакции.** `SessionDep` открывает сессию на запрос, делает commit после обработчика
и rollback при исключении. Поэтому сервис и репозиторий только пишут в сессию (`flush`), а один
запрос — одна транзакция. Действия во внешних системах, которые нельзя откатить (удаление файла,
отправка SMS), запускайте после commit через `TaskRunner`, как в `app/api/v1/avatars.py`.

**Блокировки.** Если правило проверяется по состоянию строки, а потом строка меняется, читайте её
через `get_for_update`, как `UserService._lock_target`: иначе параллельный запрос изменит строку
между проверкой и записью.

**Таймаут запросов.** PostgreSQL обрывает запрос или ожидание блокировки дольше
`DB_STATEMENT_TIMEOUT_SECONDS` (по умолчанию 30 с): зависший запрос не держит соединение из пула
вечно. Клиент получает 500 `internal_error`, в логе traceback: такой запрос нужно чинить (индекс,
пагинация), а не поднимать лимит. Миграций лимит не касается.

**Размер запроса.** Тело больше `MAX_REQUEST_BODY_KB` (по умолчанию 1024 KB) получает 413
`content_too_large`: FastAPI читает тело в память до проверки токена. Загрузка файлов под этот
лимит не попадает, у неё свой: путь нового эндпоинта загрузки добавьте в `UPLOAD_PATHS`
(`app/api/v1/router.py`) и ограничьте размер в обработчике, как в `app/api/v1/avatars.py`.

## Известные компромиссы архитектуры

Шаблон следует чистой архитектуре там, где это окупается, и отступает от неё в трёх местах.
Это осознанные решения, а не недоделки.

- **Домен — это модели SQLAlchemy.** Отдельных доменных классов и перекладывания «модель БД →
  сущность» нет: сервисы и порты работают с `User` и `Note` напрямую. Меньше кода и нет двойного
  описания полей, но домен зависит от SQLAlchemy, и заменить ORM без переписывания сервисов нельзя.
  От FastAPI, Redis, JWT и прочего сервисы и домен действительно не зависят, это проверяет
  `lint-imports`.
- **Границу транзакции держит слой API.** Commit делает `SessionDep` после обработчика, отдельного
  порта Unit of Work нет. Правило «один запрос — одна транзакция» получается само, но код вне HTTP
  открывает транзакцию сам (как `app/cli.py`: `session_factory.begin()`), а обработчику, которому
  нужно несколько транзакций, приходится вызывать `session.commit()` вручную (`app/api/v1/avatars.py`).
- **Фоновые задачи живут в памяти процесса** (`TaskRunner`): ни очереди, ни повторов. При остановке
  приложение ждёт их до 10 секунд, при падении процесса они теряются: SMS с кодом не уйдёт
  (пользователь запросит код заново), старый файл аватара останется в бакете. Для этих двух задач
  потеря безвредна. Когда появятся задачи, которые терять нельзя (платежи, письма, отчёты), или
  задачи дольше нескольких секунд, ставьте настоящую очередь (taskiq, arq, Celery) и пишите задачу
  в ту же транзакцию, что и данные.

Ещё два ограничения, о которых стоит знать заранее:

- **Один Redis, без кластера.** Скрипты сессий собирают ключи внутри Lua (`session_store.py`),
  в Redis Cluster так нельзя.
- **Один ключ JWT (HS256), без ротации.** Смена `JWT_SECRET_KEY` разлогинит всех пользователей.

## Docker

`docker-compose.yml` — инфраструктура для разработки: все порты слушают только `127.0.0.1`.
`docker compose up -d` поднимает только PostgreSQL и Redis, остальное включается профилями
(`COMPOSE_PROFILES` в `.env` через запятую или `--profile`):

| Профиль | Что поднимает |
|---|---|
| (без профиля) | PostgreSQL, Redis |
| `files` | SeaweedFS и одноразовый `seaweedfs-init`, который создаёт бакет |
| `app` | одноразовый `migrate` (`alembic upgrade head`) и приложение на `127.0.0.1:${APP_PORT}` |

```bash
docker compose --profile app up -d --build                        # приложение в контейнере
docker compose --profile app run --rm app python -m app.cli create-superuser
```

Приложение стартует только после успешного `migrate`. Внутри сети compose адреса PostgreSQL,
Redis и SeaweedFS подставляются вместо `localhost` из `.env`; `SEAWEEDFS_PUBLIC_URL` остаётся
как в `.env`, потому что по нему ходят клиенты, а не приложение.

**Образ** (`Dockerfile`): сборка в два этапа, в итоговом образе только виртуальное окружение
и код, без uv и dev-зависимостей; процесс работает от пользователя `app`, не от root;
`HEALTHCHECK` опрашивает `/health/live`.

**В продакшене:**

- **Миграции отдельным шагом** до запуска новой версии, одним процессом:
  `docker run --rm --env-file .env <образ> alembic upgrade head`. Приложение при старте миграции
  не применяет: несколько экземпляров запустили бы их одновременно.
- **`WEB_CONCURRENCY`** — число процессов uvicorn. У каждого процесса свой пул: всего соединений
  с PostgreSQL до `WEB_CONCURRENCY × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` на экземпляр.
- **`FORWARDED_ALLOW_IPS`** — адрес прокси, которому uvicorn верит в `X-Forwarded-For`
  (см. [Авторизация](#авторизация)). Без него все клиенты приходят с адреса прокси.
- Секреты передавайте окружением, а не файлом `.env` внутри образа: `.env` в образ не попадает.

## Ошибки

Все ошибки приходят в одном формате (схемы `ErrorResponse` и `ValidationErrorResponse` в `/docs`):

```json
{
  "detail": "Validation error",
  "code": "validation_error",
  "request_id": "0f9c3b7e2a8d4c1b9e6f5a4d3c2b1a09",
  "errors": [
    {"loc": ["body", "phone"], "msg": "Invalid phone number, use international format: +<country><number>", "type": "invalid_phone"}
  ]
}
```

`errors` есть только у 422. Остальные ответы содержат `detail`, `code` и `request_id`.

| `code` | HTTP | Что значит / что делать фронтенду |
|---|---|---|
| `validation_error` | 422 | Неверные поля запроса. Подсветить поля из `errors[].loc`, текст выбрать по `errors[].type` (`invalid_phone`, `missing`, `extra_forbidden`, `string_too_long`, ...) |
| `login_required` | 422 | У пользователя не осталось бы ни телефона, ни email (тело без `errors`). Оставить хотя бы одно |
| `weak_password` | 422 | Новый пароль не прошёл требования (тело без `errors`). Показать требования из раздела «Пользователи и роли» |
| `wrong_current_password` | 400 | Неверный текущий пароль при смене своего. Сессия жива, разлогинивать не нужно |
| `invalid_otp` | 400 | Код из SMS неверный, истёк, не запрашивался или попытки кончились. Предложить запросить новый код |
| `invalid_credentials` | 401 | Неверный логин (телефон или email) или пароль. Показать «неверный логин или пароль» |
| `authentication_failed` | 401 | Нет токена, он истёк или отозван. Один раз вызвать `/refresh`, при неудаче отправить на вход |
| `permission_denied` | 403 | Не хватает прав. Показать «нет доступа», повтор не поможет |
| `not_found` | 404 | Нет такого объекта или адреса |
| `upload_timeout` | 408 | Файл не передан за 60 секунд. Повторить на более быстрой сети |
| `user_not_found` | 404 | Нет пользователя с таким id |
| `note_not_found` | 404 | Нет заметки с таким id или она чужая |
| `bad_request` | 400 | Клиент оборвал загрузку аватара. Ответ обычно уже никто не читает |
| `method_not_allowed` | 405 | Метод не поддерживается (ошибка в клиенте), допустимые в заголовке `Allow` |
| `already_exists` | 409 | Объект с такими данными уже есть |
| `phone_already_exists` | 409 | Телефон занят другим пользователем |
| `email_already_exists` | 409 | Email занят другим пользователем |
| `content_too_large` | 413 | Тело запроса больше `MAX_REQUEST_BODY_KB`. Уменьшить запрос, повтор не поможет |
| `file_too_large` | 413 | Файл больше `MAX_FILE_SIZE_MB`. Уменьшить снимок на устройстве и повторить |
| `invalid_image` | 422 | Пустое тело, не JPEG/PNG/WebP, файл повреждён или больше 25 мегапикселей. Предложить другой файл |
| `rate_limited` | 429 | Слишком много попыток. Повторить не раньше, чем через `Retry-After` секунд |
| `service_unavailable` | 503 | БД или Redis временно недоступны. Повторить позже |
| `storage_unavailable` | 503 | Хранилище файлов недоступно, аватар не сохранён. Повторить позже |
| `otp_unavailable` | 503 | SMS-шлюз не ответил при проверке кода. Повторить позже: код действует, но попытка засчитана |
| `internal_error` | 500 | Ошибка на сервере. Показать общий текст и `request_id` |

- Переводите по `code` (для полей по `errors[].type`). `detail` и `msg` написаны для
  разработчика, их текст может меняться: не разбирайте его и не показывайте как есть.
- `request_id` совпадает с заголовком `X-Request-ID` и есть в каждой строке лога этого запроса.
  Показывайте его пользователю при ошибке («код для поддержки»), по нему ищется запрос в логах.
- Заголовки `X-Request-ID` и `Retry-After` доступны из JS и при запросах с другого origin.

## Проверки

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run lint-imports          # границы слоёв
uv run alembic check         # модели и миграции совпадают
uv run pytest                # нужен Docker: тесты поднимают свои PostgreSQL, Redis и SeaweedFS
uv run pytest --cov          # то же с покрытием; порог в pyproject.toml, так запускает CI
```

Проверки перед каждым коммитом (ruff, mypy, lint-imports) включаются один раз:
`uv run pre-commit install`. Хуки в `.pre-commit-config.yaml` запускают инструменты через `uv run`,
поэтому версии те же, что в `uv.lock`.

## Лицензия

[MIT](LICENSE): шаблон можно использовать в любых проектах, включая закрытые и коммерческие.
