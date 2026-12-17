import asyncio
import uuid
from typing import Any

import pytest
from conftest import USER_PASSWORD, create_user
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import UserRole
from app.domain.users import User

USERS_URL = "/api/v1/users"
ME_URL = f"{USERS_URL}/me"
LOGIN_URL = "/api/v1/auth/login"
REFRESH_URL = "/api/v1/auth/refresh"

ACTOR_PHONE = "+996700000101"
TARGET_PHONE = "+996700000102"
OTHER_PHONE = "+996700000103"
TARGET_EMAIL = "target@example.com"
OTHER_EMAIL = "other@example.com"
NEW_PASSWORD = "another-long-passphrase-42"
WEAK_PASSWORD = "short-pass1"

ROLES = [UserRole.USER, UserRole.ADMIN, UserRole.SUPERUSER]
ACTORS: list[UserRole | None] = [None, *ROLES]

Headers = dict[str, str]
Factory = async_sessionmaker[AsyncSession]


async def _login(client: AsyncClient, login: str, password: str = USER_PASSWORD) -> Response:
    return await client.post(LOGIN_URL, json={"login": login, "password": password})


async def _tokens(client: AsyncClient, login: str, password: str = USER_PASSWORD) -> dict[str, str]:
    response = await _login(client, login, password)
    assert response.status_code == 200, response.text
    tokens: dict[str, str] = response.json()
    return tokens


def _bearer(tokens: dict[str, str]) -> Headers:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _refresh(client: AsyncClient, tokens: dict[str, str]) -> Response:
    return await client.post(REFRESH_URL, json={"refresh_token": tokens["refresh_token"]})


async def _logged_in(
    client: AsyncClient, factory: Factory, password_hash: str, phone: str, role: UserRole
) -> tuple[User, Headers]:
    user = await create_user(factory, phone, password_hash, role=role)
    return user, _bearer(await _tokens(client, phone))


async def _actor_headers(
    client: AsyncClient, factory: Factory, password_hash: str, role: UserRole | None
) -> Headers:
    if role is None:
        return {}
    _, headers = await _logged_in(client, factory, password_hash, ACTOR_PHONE, role)
    return headers


async def _load(factory: Factory, user_id: uuid.UUID) -> User:
    async with factory() as session:
        user = await session.get(User, user_id)
    assert user is not None
    return user


def _role_name(role: UserRole | None) -> str:
    return "anonymous" if role is None else role.value


# --- Матрица «роль × эндпоинт × роль цели» -------------------------------------------------

DENIED = {None: (401, 401, 401), UserRole.USER: (403, 403, 403)}
# Коды для цели с ролью user, admin, superuser
TARGET_MATRIX: dict[str, dict[UserRole | None, tuple[int, int, int]]] = {
    "get": {**DENIED, UserRole.ADMIN: (200, 200, 200), UserRole.SUPERUSER: (200, 200, 200)},
    "update": {**DENIED, UserRole.ADMIN: (200, 403, 403), UserRole.SUPERUSER: (200, 200, 200)},
    "phone": {**DENIED, UserRole.ADMIN: (200, 403, 403), UserRole.SUPERUSER: (200, 200, 200)},
    "status": {**DENIED, UserRole.ADMIN: (200, 403, 403), UserRole.SUPERUSER: (200, 200, 200)},
    "role": {**DENIED, UserRole.ADMIN: (403, 403, 403), UserRole.SUPERUSER: (200, 200, 200)},
    "password": {**DENIED, UserRole.ADMIN: (204, 403, 403), UserRole.SUPERUSER: (204, 204, 204)},
}


def _target_request(action: str, target: User) -> tuple[str, str, dict[str, Any] | None]:
    url = f"{USERS_URL}/{target.id}"
    new_role = UserRole.USER if target.role is UserRole.ADMIN else UserRole.ADMIN
    requests: dict[str, tuple[str, str, dict[str, Any] | None]] = {
        "get": ("GET", url, None),
        "update": ("PATCH", url, {"first_name": "Changed"}),
        "phone": ("PATCH", url, {"phone": OTHER_PHONE}),
        "status": ("PATCH", f"{url}/status", {"is_active": False}),
        "role": ("PATCH", f"{url}/role", {"role": new_role.value}),
        "password": ("POST", f"{url}/password", {"password": NEW_PASSWORD}),
    }
    return requests[action]


TARGET_CASES = [
    pytest.param(
        action,
        actor,
        target_role,
        expected[index],
        id=f"{action}-{_role_name(actor)}-on-{target_role.value}",
    )
    for action, expected_by_actor in TARGET_MATRIX.items()
    for actor, expected in expected_by_actor.items()
    for index, target_role in enumerate(ROLES)
]


@pytest.mark.parametrize(("action", "actor", "target_role", "expected"), TARGET_CASES)
async def test_target_matrix(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    action: str,
    actor: UserRole | None,
    target_role: UserRole,
    expected: int,
) -> None:
    headers = await _actor_headers(client, session_factory, password_hash, actor)
    target = await create_user(session_factory, TARGET_PHONE, password_hash, role=target_role)
    method, url, body = _target_request(action, target)

    response = await client.request(method, url, json=body, headers=headers)

    assert response.status_code == expected, response.text
    if expected == 403:
        assert response.json()["code"] == "permission_denied"
    if expected in (401, 403):
        after = await _load(session_factory, target.id)
        assert (after.phone, after.role, after.is_active, after.first_name) == (
            TARGET_PHONE,
            target_role,
            True,
            None,
        )
        assert after.hashed_password == password_hash


CREATE_MATRIX: dict[UserRole | None, tuple[int, int, int]] = {
    **DENIED,
    UserRole.ADMIN: (201, 403, 403),
    UserRole.SUPERUSER: (201, 201, 201),
}
CREATE_CASES = [
    pytest.param(actor, role, expected[index], id=f"{_role_name(actor)}-creates-{role.value}")
    for actor, expected in CREATE_MATRIX.items()
    for index, role in enumerate(ROLES)
]


@pytest.mark.parametrize(("actor", "role", "expected"), CREATE_CASES)
async def test_create_matrix(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    actor: UserRole | None,
    role: UserRole,
    expected: int,
) -> None:
    headers = await _actor_headers(client, session_factory, password_hash, actor)
    response = await client.post(
        USERS_URL,
        json={"phone": TARGET_PHONE, "password": NEW_PASSWORD, "role": role.value},
        headers=headers,
    )
    assert response.status_code == expected, response.text
    if expected == 201:
        assert response.json()["role"] == role.value
        # Созданный пользователь входит с заданным паролем
        assert (await _login(client, TARGET_PHONE, NEW_PASSWORD)).status_code == 200
    else:
        assert (await _login(client, TARGET_PHONE, NEW_PASSWORD)).status_code == 401


SELF_REQUESTS: dict[str, tuple[str, str, dict[str, Any] | None]] = {
    "read-me": ("GET", ME_URL, None),
    "update-me": ("PATCH", ME_URL, {"first_name": "Me"}),
    "change-password": (
        "POST",
        f"{ME_URL}/password",
        {"current_password": USER_PASSWORD, "new_password": NEW_PASSWORD},
    ),
    "list": ("GET", USERS_URL, None),
}
SELF_MATRIX: dict[str, dict[UserRole | None, int]] = {
    "read-me": {None: 401, UserRole.USER: 200, UserRole.ADMIN: 200, UserRole.SUPERUSER: 200},
    "update-me": {None: 401, UserRole.USER: 200, UserRole.ADMIN: 200, UserRole.SUPERUSER: 200},
    "change-password": {
        None: 401,
        UserRole.USER: 204,
        UserRole.ADMIN: 204,
        UserRole.SUPERUSER: 204,
    },
    "list": {None: 401, UserRole.USER: 403, UserRole.ADMIN: 200, UserRole.SUPERUSER: 200},
}
SELF_CASES = [
    pytest.param(name, actor, expected, id=f"{name}-{_role_name(actor)}")
    for name, expected_by_actor in SELF_MATRIX.items()
    for actor, expected in expected_by_actor.items()
]


@pytest.mark.parametrize(("name", "actor", "expected"), SELF_CASES)
async def test_self_matrix(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    name: str,
    actor: UserRole | None,
    expected: int,
) -> None:
    headers = await _actor_headers(client, session_factory, password_hash, actor)
    method, url, body = SELF_REQUESTS[name]
    response = await client.request(method, url, json=body, headers=headers)
    assert response.status_code == expected, response.text


# --- Правила над конкретным пользователем ---------------------------------------------------


@pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.SUPERUSER])
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "/status", {"is_active": False}),
        ("PATCH", "/role", {"role": "user"}),
        ("POST", "/password", {"password": NEW_PASSWORD}),
    ],
)
async def test_self_changes_through_admin_endpoints_denied(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    role: UserRole,
    method: str,
    path: str,
    body: dict[str, Any],
) -> None:
    actor, headers = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, role)
    response = await client.request(
        method, f"{USERS_URL}/{actor.id}{path}", json=body, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"
    after = await _load(session_factory, actor.id)
    assert (after.role, after.is_active, after.hashed_password) == (role, True, password_hash)
    assert (await client.get(ME_URL, headers=headers)).status_code == 200


async def test_change_password_wrong_current(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.USER
    )
    response = await client.post(
        f"{ME_URL}/password",
        json={"current_password": "wrong-password-123", "new_password": NEW_PASSWORD},
        headers=headers,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "wrong_current_password"
    # Не 401: сессия жива, фронтенд не должен разлогинивать
    assert (await client.get(ME_URL, headers=headers)).status_code == 200
    assert (await _login(client, ACTOR_PHONE)).status_code == 200


async def test_change_password_ends_all_sessions(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    await create_user(session_factory, ACTOR_PHONE, password_hash)
    first = await _tokens(client, ACTOR_PHONE)
    second = await _tokens(client, ACTOR_PHONE)

    response = await client.post(
        f"{ME_URL}/password",
        json={"current_password": USER_PASSWORD, "new_password": NEW_PASSWORD},
        headers=_bearer(first),
    )
    assert response.status_code == 204
    for tokens in (first, second):
        assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 401
        assert (await _refresh(client, tokens)).status_code == 401
    assert (await _login(client, ACTOR_PHONE)).status_code == 401
    assert (await _login(client, ACTOR_PHONE, NEW_PASSWORD)).status_code == 200


async def test_change_password_weak_new_password(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.USER
    )
    response = await client.post(
        f"{ME_URL}/password",
        json={"current_password": USER_PASSWORD, "new_password": WEAK_PASSWORD},
        headers=headers,
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "weak_password"
    assert "errors" not in body
    assert WEAK_PASSWORD not in response.text
    assert (await client.get(ME_URL, headers=headers)).status_code == 200


async def test_change_password_rate_limited(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.USER
    )
    body = {"current_password": "wrong-password-123", "new_password": NEW_PASSWORD}
    # Лимит по умолчанию: 10 попыток, как у входа по номеру
    for _ in range(10):
        response = await client.post(f"{ME_URL}/password", json=body, headers=headers)
        assert response.status_code == 400
    limited = await client.post(f"{ME_URL}/password", json=body, headers=headers)
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers


async def test_block_ends_sessions_at_once_and_unblock_works(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash)
    tokens = await _tokens(client, TARGET_PHONE)
    status_url = f"{USERS_URL}/{target.id}/status"

    blocked = await client.patch(status_url, json={"is_active": False}, headers=admin)
    assert blocked.status_code == 200
    assert blocked.json()["is_active"] is False
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 401
    assert (await _refresh(client, tokens)).status_code == 401
    assert (await _login(client, TARGET_PHONE)).status_code == 401

    unblocked = await client.patch(status_url, json={"is_active": True}, headers=admin)
    assert unblocked.status_code == 200
    assert unblocked.json()["is_active"] is True
    assert (await _login(client, TARGET_PHONE)).status_code == 200
    # Старые сессии не воскресают
    assert (await _refresh(client, tokens)).status_code == 401


async def test_status_requires_strict_bool(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash)
    response = await client.patch(
        f"{USERS_URL}/{target.id}/status", json={"is_active": "false"}, headers=admin
    )
    assert response.status_code == 422


async def test_phone_change_ends_sessions_and_new_phone_logs_in(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash)
    tokens = await _tokens(client, TARGET_PHONE)

    response = await client.patch(
        f"{USERS_URL}/{target.id}", json={"phone": "+996 700 000 103"}, headers=admin
    )
    assert response.status_code == 200
    assert response.json()["phone"] == OTHER_PHONE
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 401
    assert (await _refresh(client, tokens)).status_code == 401
    assert (await _login(client, TARGET_PHONE)).status_code == 401
    assert (await _login(client, OTHER_PHONE)).status_code == 200


async def test_update_without_phone_change_keeps_sessions(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash)
    tokens = await _tokens(client, TARGET_PHONE)
    response = await client.patch(
        f"{USERS_URL}/{target.id}",
        json={"phone": TARGET_PHONE, "first_name": "Same"},
        headers=admin,
    )
    assert response.status_code == 200
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 200


async def test_set_password_ends_sessions(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash)
    tokens = await _tokens(client, TARGET_PHONE)
    response = await client.post(
        f"{USERS_URL}/{target.id}/password", json={"password": NEW_PASSWORD}, headers=admin
    )
    assert response.status_code == 204
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 401
    assert (await _login(client, TARGET_PHONE)).status_code == 401
    assert (await _login(client, TARGET_PHONE, NEW_PASSWORD)).status_code == 200


@pytest.mark.parametrize("password", [WEAK_PASSWORD, "+996 700 000 102"])
async def test_set_password_policy(
    client: AsyncClient, session_factory: Factory, password_hash: str, password: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash)
    response = await client.post(
        f"{USERS_URL}/{target.id}/password", json={"password": password}, headers=admin
    )
    assert response.status_code == 422
    assert response.json()["code"] == "weak_password"
    assert password not in response.text


async def test_create_weak_password(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    response = await client.post(
        USERS_URL, json={"phone": TARGET_PHONE, "password": "Password1234"}, headers=admin
    )
    assert response.status_code == 422
    assert response.json()["code"] == "weak_password"
    assert "Password1234" not in response.text


# --- PATCH, уникальность, валидация --------------------------------------------------------


async def test_patch_me_changes_only_sent_fields(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    actor, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.USER
    )
    first = await client.patch(
        ME_URL, json={"first_name": "  Айбек ", "middle_name": "Middle"}, headers=headers
    )
    assert first.status_code == 200
    assert first.json()["first_name"] == "Айбек"

    second = await client.patch(ME_URL, json={"last_name": "Asanov"}, headers=headers)
    assert second.status_code == 200
    body = second.json()
    assert (body["first_name"], body["last_name"], body["middle_name"]) == (
        "Айбек",
        "Asanov",
        "Middle",
    )

    cleared = await client.patch(ME_URL, json={"middle_name": None}, headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["middle_name"] is None
    assert cleared.json()["first_name"] == "Айбек"

    # Изменения записаны в БД: сервис и /me работают в одной сессии
    stored = await _load(session_factory, actor.id)
    assert (stored.first_name, stored.last_name, stored.middle_name) == ("Айбек", "Asanov", None)
    assert (await client.get(ME_URL, headers=headers)).json()["last_name"] == "Asanov"


@pytest.mark.parametrize(
    "body",
    [
        {"role": "superuser"},
        {"hashed_password": "x"},
        {"is_active": False},
        {"phone": OTHER_PHONE},
        {"email": OTHER_EMAIL},
        {"email": None},
    ],
)
async def test_patch_me_rejects_protected_fields(
    client: AsyncClient, session_factory: Factory, password_hash: str, body: dict[str, Any]
) -> None:
    actor, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.USER
    )
    response = await client.patch(ME_URL, json=body, headers=headers)
    assert response.status_code == 422
    assert response.json()["errors"][0]["type"] == "extra_forbidden"
    stored = await _load(session_factory, actor.id)
    assert (stored.role, stored.phone, stored.email) == (UserRole.USER, ACTOR_PHONE, None)


@pytest.mark.parametrize(
    ("phone", "email", "body"),
    [
        (TARGET_PHONE, None, {"phone": None}),
        (None, TARGET_EMAIL, {"email": None}),
        (TARGET_PHONE, TARGET_EMAIL, {"phone": None, "email": None}),
    ],
)
async def test_clearing_last_login_is_rejected(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    phone: str | None,
    email: str | None,
    body: dict[str, Any],
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, phone, password_hash, email=email)
    login = phone or email
    assert login is not None
    tokens = await _tokens(client, login)

    response = await client.patch(
        f"{USERS_URL}/{target.id}", json={**body, "first_name": "Changed"}, headers=admin
    )

    assert response.status_code == 422
    assert response.json()["code"] == "login_required"
    assert "errors" not in response.json()
    stored = await _load(session_factory, target.id)
    assert (stored.phone, stored.email, stored.first_name) == (phone, email, None)
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 200


async def test_clearing_phone_keeps_email_login_and_ends_sessions(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash, email=TARGET_EMAIL)
    tokens = await _tokens(client, TARGET_PHONE)

    response = await client.patch(f"{USERS_URL}/{target.id}", json={"phone": None}, headers=admin)

    assert response.status_code == 200
    assert (response.json()["phone"], response.json()["email"]) == (None, TARGET_EMAIL)
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 401
    assert (await _login(client, TARGET_PHONE)).status_code == 401
    assert (await _login(client, TARGET_EMAIL)).status_code == 200


async def test_parallel_clearing_of_phone_and_email_one_wins(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, TARGET_PHONE, password_hash, email=TARGET_EMAIL)
    url = f"{USERS_URL}/{target.id}"

    responses = await asyncio.gather(
        client.patch(url, json={"phone": None}, headers=admin),
        client.patch(url, json={"email": None}, headers=admin),
    )

    assert sorted(response.status_code for response in responses) == [200, 422]
    stored = await _load(session_factory, target.id)
    assert (stored.phone is None) != (stored.email is None)


async def test_email_change_ends_sessions_and_new_email_logs_in(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, None, password_hash, email=TARGET_EMAIL)
    tokens = await _tokens(client, TARGET_EMAIL)

    response = await client.patch(
        f"{USERS_URL}/{target.id}", json={"email": "Other@Example.com"}, headers=admin
    )

    assert response.status_code == 200
    assert response.json()["email"] == OTHER_EMAIL
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 401
    assert (await _refresh(client, tokens)).status_code == 401
    assert (await _login(client, TARGET_EMAIL)).status_code == 401
    assert (await _login(client, OTHER_EMAIL)).status_code == 200


async def test_unchanged_email_keeps_sessions(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    target = await create_user(session_factory, None, password_hash, email=TARGET_EMAIL)
    tokens = await _tokens(client, TARGET_EMAIL)

    response = await client.patch(
        f"{USERS_URL}/{target.id}",
        json={"email": "TARGET@example.com", "first_name": "Same"},
        headers=admin,
    )

    assert response.status_code == 200
    assert (await client.get(ME_URL, headers=_bearer(tokens))).status_code == 200


async def test_create_with_email_only(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    response = await client.post(
        USERS_URL, json={"email": "Target@Example.com", "password": NEW_PASSWORD}, headers=admin
    )
    assert response.status_code == 201
    assert (response.json()["phone"], response.json()["email"]) == (None, TARGET_EMAIL)
    assert (await _login(client, TARGET_EMAIL, NEW_PASSWORD)).status_code == 200


@pytest.mark.parametrize("body", [{}, {"phone": None}, {"phone": None, "email": None}])
async def test_create_without_phone_and_email_is_rejected(
    client: AsyncClient, session_factory: Factory, password_hash: str, body: dict[str, Any]
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    response = await client.post(USERS_URL, json={**body, "password": NEW_PASSWORD}, headers=admin)
    assert response.status_code == 422
    errors = response.json()["errors"]
    assert [(error["loc"], error["type"]) for error in errors] == [(["body"], "login_required")]
    assert NEW_PASSWORD not in response.text


@pytest.mark.parametrize(
    ("email", "password"),
    [
        (TARGET_EMAIL, "target@example.com"),
        (TARGET_EMAIL, "Target@Example.COM"),
        ("long.target.name@example.com", "Long.Target.Name"),
    ],
)
async def test_create_password_equal_to_email_is_weak(
    client: AsyncClient, session_factory: Factory, password_hash: str, email: str, password: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    response = await client.post(
        USERS_URL, json={"email": email, "password": password}, headers=admin
    )
    assert response.status_code == 422
    assert response.json()["code"] == "weak_password"
    assert "email" in response.json()["detail"]
    assert password not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"first_name": "a\u0000b"},
        {"last_name": "line\nbreak"},
        {"middle_name": "   "},
        {"first_name": "x" * 101},
    ],
)
async def test_patch_me_invalid_values(
    client: AsyncClient, session_factory: Factory, password_hash: str, body: dict[str, Any]
) -> None:
    _, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.USER
    )
    response = await client.patch(ME_URL, json=body, headers=headers)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


async def test_duplicate_phone_and_email(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.SUPERUSER
    )
    created = await client.post(
        USERS_URL,
        json={"phone": TARGET_PHONE, "password": NEW_PASSWORD, "email": "Taken@Example.com"},
        headers=admin,
    )
    assert created.status_code == 201
    # Email хранится в нижнем регистре и сравнивается без учёта регистра
    assert created.json()["email"] == "taken@example.com"

    same_phone = await client.post(
        USERS_URL, json={"phone": TARGET_PHONE, "password": NEW_PASSWORD}, headers=admin
    )
    assert same_phone.status_code == 409
    assert same_phone.json()["code"] == "phone_already_exists"

    same_email = await client.post(
        USERS_URL,
        json={"phone": OTHER_PHONE, "password": NEW_PASSWORD, "email": "TAKEN@example.COM"},
        headers=admin,
    )
    assert same_email.status_code == 409
    assert same_email.json()["code"] == "email_already_exists"

    other = await create_user(session_factory, OTHER_PHONE, password_hash)
    other_url = f"{USERS_URL}/{other.id}"
    update_phone = await client.patch(other_url, json={"phone": TARGET_PHONE}, headers=admin)
    assert update_phone.status_code == 409
    assert update_phone.json()["code"] == "phone_already_exists"
    update_email = await client.patch(other_url, json={"email": "taken@EXAMPLE.com"}, headers=admin)
    assert update_email.status_code == 409
    assert update_email.json()["code"] == "email_already_exists"


async def test_parallel_create_with_same_phone(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    body = {"phone": TARGET_PHONE, "password": NEW_PASSWORD}
    responses = await asyncio.gather(
        *(client.post(USERS_URL, json=body, headers=admin) for _ in range(2))
    )
    assert sorted(response.status_code for response in responses) == [201, 409]


async def test_list_pagination(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    for index in range(4):
        await create_user(session_factory, f"+99670000020{index}", password_hash)

    default = await client.get(USERS_URL, headers=admin)
    assert default.status_code == 200
    body = default.json()
    assert (body["total"], body["limit"], body["offset"], len(body["items"])) == (5, 20, 0, 5)

    first = (await client.get(USERS_URL, params={"limit": 2}, headers=admin)).json()
    last = (await client.get(USERS_URL, params={"limit": 2, "offset": 4}, headers=admin)).json()
    assert len(first["items"]) == 2
    assert len(last["items"]) == 1
    assert first["total"] == last["total"] == 5
    ids = [item["id"] for item in first["items"]]
    assert ids == sorted(ids)
    assert last["items"][0]["id"] not in ids


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"offset": 1_000_001},
        {"offset": 10**30},
        {"limit": "many"},
    ],
)
async def test_list_pagination_bounds(
    client: AsyncClient, session_factory: Factory, password_hash: str, params: dict[str, Any]
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    response = await client.get(USERS_URL, params=params, headers=admin)
    assert response.status_code == 422


@pytest.mark.parametrize("action", ["get", "update", "status", "role", "password"])
async def test_unknown_user_is_404(
    client: AsyncClient, session_factory: Factory, password_hash: str, action: str
) -> None:
    _, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.SUPERUSER
    )
    missing = User(id=uuid.uuid4(), phone=TARGET_PHONE, role=UserRole.USER)
    method, url, body = _target_request(action, missing)
    response = await client.request(method, url, json=body, headers=headers)
    assert response.status_code == 404
    assert response.json()["code"] == "user_not_found"


async def test_malformed_user_id_is_422(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    _, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.SUPERUSER
    )
    assert (await client.get(f"{USERS_URL}/not-a-uuid", headers=headers)).status_code == 422


async def test_responses_never_contain_password_hash(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    actor, headers = await _logged_in(
        client, session_factory, password_hash, ACTOR_PHONE, UserRole.SUPERUSER
    )
    created = await client.post(
        USERS_URL, json={"phone": TARGET_PHONE, "password": NEW_PASSWORD}, headers=headers
    )
    responses = [
        created,
        await client.get(ME_URL, headers=headers),
        await client.get(USERS_URL, headers=headers),
        await client.get(f"{USERS_URL}/{actor.id}", headers=headers),
        await client.patch(ME_URL, json={"first_name": "Name"}, headers=headers),
    ]
    for response in responses:
        assert response.status_code in (200, 201)
        assert "hashed_password" not in response.text
        assert password_hash not in response.text
        assert NEW_PASSWORD not in response.text


@pytest.mark.parametrize(("url", "field"), [(USERS_URL, "phone"), (LOGIN_URL, "login")])
async def test_lone_surrogate_in_password_is_422(
    client: AsyncClient, session_factory: Factory, password_hash: str, url: str, field: str
) -> None:
    _, admin = await _logged_in(client, session_factory, password_hash, ACTOR_PHONE, UserRole.ADMIN)
    # Сырое тело: httpx не закодирует одиночный суррогат в UTF-8. Раньше хеширование падало с 500
    content = f'{{"{field}": "{TARGET_PHONE}", "password": "long-password-\\ud800-xyz"}}'
    response = await client.post(
        url, content=content, headers={**admin, "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["errors"][0]["type"] == "string_unicode"
