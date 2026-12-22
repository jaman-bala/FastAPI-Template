import asyncio

import pytest
from conftest import USER_EMAIL, USER_PASSWORD, USER_PHONE, create_user
from fastapi import APIRouter, FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies import CurrentUser
from app.core.config import Settings
from app.domain.users import User

OTHER_PHONE = "+996700000002"
UNKNOWN_PHONE = "+996700000099"
UNKNOWN_EMAIL = "nobody@example.com"
LOGIN_URL = "/api/v1/auth/login"
REFRESH_URL = "/api/v1/auth/refresh"
LOGOUT_URL = "/api/v1/auth/logout"
LOGOUT_ALL_URL = "/api/v1/auth/logout-all"
ME_URL = "/_test/auth/me"

router = APIRouter(prefix="/_test/auth")


@router.get("/me")
async def me(user: CurrentUser) -> dict[str, str]:
    return {"id": str(user.id)}


@pytest.fixture(scope="module", autouse=True)
def _routes(app: FastAPI) -> None:
    app.include_router(router)


async def _login(
    client: AsyncClient, login: str = USER_PHONE, password: str = USER_PASSWORD
) -> Response:
    return await client.post(LOGIN_URL, json={"login": login, "password": password})


async def _tokens(client: AsyncClient, login: str = USER_PHONE) -> dict[str, str]:
    response = await _login(client, login)
    assert response.status_code == 200, response.text
    tokens: dict[str, str] = response.json()
    return tokens


def _without_request_id(response: Response) -> dict[str, object]:
    body: dict[str, object] = response.json()
    assert body.pop("request_id") == response.headers["X-Request-ID"]
    return body


async def _me(client: AsyncClient, access_token: str) -> Response:
    return await client.get(ME_URL, headers={"Authorization": f"Bearer {access_token}"})


async def _refresh(client: AsyncClient, refresh_token: str) -> Response:
    return await client.post(REFRESH_URL, json={"refresh_token": refresh_token})


async def _set_active(
    factory: async_sessionmaker[AsyncSession], user: User, is_active: bool
) -> None:
    async with factory.begin() as session:
        await session.execute(update(User).where(User.id == user.id).values(is_active=is_active))


async def test_full_cycle(client: AsyncClient, user: User) -> None:
    login = await _login(client)
    assert login.status_code == 200
    body = login.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 15 * 60
    assert login.headers["Cache-Control"] == "no-store"

    me = await _me(client, body["access_token"])
    assert me.status_code == 200
    assert me.json() == {"id": str(user.id)}

    refreshed = await _refresh(client, body["refresh_token"])
    assert refreshed.status_code == 200
    assert refreshed.headers["Cache-Control"] == "no-store"
    new = refreshed.json()
    assert (await _me(client, new["access_token"])).status_code == 200

    logout = await client.post(LOGOUT_URL, json={"refresh_token": new["refresh_token"]})
    assert logout.status_code == 204
    assert (await _me(client, new["access_token"])).status_code == 401
    assert (await _refresh(client, new["refresh_token"])).status_code == 401


async def test_wrong_password_and_unknown_phone_look_the_same(
    client: AsyncClient, user: User
) -> None:
    wrong = await _login(client, password="wrong-password")
    unknown = await _login(client, login=UNKNOWN_PHONE)
    assert wrong.status_code == unknown.status_code == 401
    assert _without_request_id(wrong) == _without_request_id(unknown)
    assert wrong.json()["code"] == "invalid_credentials"
    assert wrong.headers["WWW-Authenticate"] == unknown.headers["WWW-Authenticate"]


async def test_inactive_user_cannot_login(
    client: AsyncClient, user: User, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _set_active(session_factory, user, is_active=False)
    response = await _login(client)
    assert response.status_code == 401
    unknown = await _login(client, login=UNKNOWN_PHONE)
    assert _without_request_id(response) == _without_request_id(unknown)


async def test_phone_in_other_format_logs_in(client: AsyncClient, user: User) -> None:
    assert (await _login(client, login="+996 700 000 001")).status_code == 200


async def test_extra_field_rejected(client: AsyncClient, user: User) -> None:
    response = await client.post(
        LOGIN_URL, json={"login": USER_PHONE, "password": USER_PASSWORD, "role": "superuser"}
    )
    assert response.status_code == 422
    assert USER_PASSWORD not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"login": "not-a-phone", "password": USER_PASSWORD},
        {"login": "not-an@email", "password": USER_PASSWORD},
        {"login": USER_PHONE, "password": USER_PASSWORD + "x" * 128},
    ],
)
async def test_validation_error_does_not_echo_password(
    client: AsyncClient, body: dict[str, str]
) -> None:
    response = await client.post(LOGIN_URL, json=body)
    assert response.status_code == 422
    assert body["password"] not in response.text
    assert body["login"] not in response.text


@pytest.mark.parametrize("login", ["not-a-phone", "not-an@email", "@", "+1"])
async def test_invalid_login_has_translatable_type(client: AsyncClient, login: str) -> None:
    response = await _login(client, login=login)
    assert response.status_code == 422
    error = response.json()["errors"][0]
    assert error["loc"] == ["body", "login"]
    assert error["type"] == "invalid_login"
    assert not error["msg"].startswith("Value error")
    assert login not in error["msg"]


async def test_too_long_login_is_rejected_before_parsing(client: AsyncClient) -> None:
    response = await _login(client, login="a" * 250 + "@example.com")
    assert response.status_code == 422
    assert response.json()["errors"][0]["type"] == "string_too_long"


async def test_old_phone_field_is_rejected(client: AsyncClient, user: User) -> None:
    response = await client.post(LOGIN_URL, json={"phone": USER_PHONE, "password": USER_PASSWORD})
    assert response.status_code == 422


@pytest.mark.parametrize("login", [USER_EMAIL, "Person@Example.COM", " person@example.com"])
async def test_login_by_email_in_any_case(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    password_hash: str,
    login: str,
) -> None:
    user = await create_user(session_factory, USER_PHONE, password_hash, email=USER_EMAIL)
    tokens = await _tokens(client, login)
    assert (await _me(client, tokens["access_token"])).json() == {"id": str(user.id)}
    assert (await _login(client, USER_PHONE)).status_code == 200


async def test_user_with_email_only_logs_in(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], password_hash: str
) -> None:
    user = await create_user(session_factory, None, password_hash, email=USER_EMAIL)
    tokens = await _tokens(client, USER_EMAIL)
    assert (await _me(client, tokens["access_token"])).json() == {"id": str(user.id)}


async def test_unknown_email_unknown_phone_and_wrong_password_look_the_same(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], password_hash: str
) -> None:
    await create_user(session_factory, USER_PHONE, password_hash, email=USER_EMAIL)
    responses = [
        await _login(client, login=USER_EMAIL, password="wrong-password"),
        await _login(client, login=UNKNOWN_EMAIL),
        await _login(client, login=UNKNOWN_PHONE),
    ]
    assert {response.status_code for response in responses} == {401}
    bodies = [_without_request_id(response) for response in responses]
    assert bodies[0] == bodies[1] == bodies[2]
    assert bodies[0]["code"] == "invalid_credentials"


async def test_reused_refresh_kills_session(client: AsyncClient, user: User) -> None:
    old = await _tokens(client)
    new = (await _refresh(client, old["refresh_token"])).json()

    reused = await _refresh(client, old["refresh_token"])
    assert reused.status_code == 401
    assert (await _refresh(client, new["refresh_token"])).status_code == 401
    assert (await _me(client, new["access_token"])).status_code == 401


async def test_parallel_refresh_at_most_one_wins(client: AsyncClient, user: User) -> None:
    tokens = await _tokens(client)
    responses = await asyncio.gather(
        *(_refresh(client, tokens["refresh_token"]) for _ in range(10))
    )
    statuses = [response.status_code for response in responses]
    assert statuses.count(200) <= 1
    assert set(statuses) <= {200, 401}
    # Повторы старого токена считаются кражей: сессия мертва и для победителя
    for response in responses:
        if response.status_code == 200:
            assert (await _refresh(client, response.json()["refresh_token"])).status_code == 401
    assert (await _me(client, tokens["access_token"])).status_code == 401


async def test_refresh_of_blocked_user_revokes_all_sessions(
    client: AsyncClient, app: FastAPI, user: User, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    first = await _tokens(client)
    second = await _tokens(client)
    await _set_active(session_factory, user, is_active=False)

    assert (await _refresh(client, first["refresh_token"])).status_code == 401
    # Сессии удалены, а не просто недоступны из-за is_active
    await _set_active(session_factory, user, is_active=True)
    assert (await _refresh(client, second["refresh_token"])).status_code == 401
    assert (await _me(client, second["access_token"])).status_code == 401
    assert await app.state.redis.exists(f"user_sessions:{user.id}") == 0


async def test_token_types_are_not_interchangeable(client: AsyncClient, user: User) -> None:
    tokens = await _tokens(client)
    assert (await _refresh(client, tokens["access_token"])).status_code == 401
    assert (await _me(client, tokens["refresh_token"])).status_code == 401


async def test_missing_or_garbage_bearer(client: AsyncClient) -> None:
    missing = await client.get(ME_URL)
    garbage = await _me(client, "garbage")
    assert missing.status_code == garbage.status_code == 401
    assert missing.json()["code"] == garbage.json()["code"] == "authentication_failed"


async def test_logout_is_idempotent(client: AsyncClient, user: User) -> None:
    tokens = await _tokens(client)
    body = {"refresh_token": tokens["refresh_token"]}
    assert (await client.post(LOGOUT_URL, json=body)).status_code == 204
    assert (await _me(client, tokens["access_token"])).status_code == 401
    assert (await client.post(LOGOUT_URL, json=body)).status_code == 204
    garbage = await client.post(LOGOUT_URL, json={"refresh_token": "garbage"})
    assert garbage.status_code == 204


async def test_logout_all_kills_only_own_sessions(
    client: AsyncClient, user: User, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await create_user(session_factory, OTHER_PHONE, user.hashed_password)
    first = await _tokens(client)
    second = await _tokens(client)
    other = await _tokens(client, OTHER_PHONE)

    response = await client.post(
        LOGOUT_ALL_URL, headers={"Authorization": f"Bearer {first['access_token']}"}
    )
    assert response.status_code == 204
    for tokens in (first, second):
        assert (await _me(client, tokens["access_token"])).status_code == 401
        assert (await _refresh(client, tokens["refresh_token"])).status_code == 401
    assert (await _me(client, other["access_token"])).status_code == 200
    assert (await _refresh(client, other["refresh_token"])).status_code == 200


async def test_login_over_session_cap_ends_one_session(
    client: AsyncClient, user: User, settings: Settings
) -> None:
    sessions = [await _tokens(client) for _ in range(settings.MAX_SESSIONS_PER_USER + 1)]
    # Входы в одну секунду получают одинаковый score, какая из старых сессий уйдёт, не задано;
    # порядок вытеснения проверяет test/test_session_store.py
    statuses = [
        (await _refresh(client, tokens["refresh_token"])).status_code for tokens in sessions
    ]
    assert statuses.count(401) == 1
    assert statuses[-1] == 200


@pytest.mark.parametrize("login", [USER_PHONE, UNKNOWN_PHONE, USER_EMAIL, UNKNOWN_EMAIL])
async def test_rate_limit_per_account(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    password_hash: str,
    login: str,
) -> None:
    await create_user(session_factory, USER_PHONE, password_hash, email=USER_EMAIL)
    for _ in range(10):
        assert (await _login(client, login=login, password="wrong")).status_code == 401
    limited = await _login(client, login=login, password="wrong")
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"
    assert 1 <= int(limited.headers["Retry-After"]) <= 900
    assert (await _login(client, login=login)).status_code == 429


async def test_email_letter_case_shares_one_counter(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], password_hash: str
) -> None:
    await create_user(session_factory, None, password_hash, email=USER_EMAIL)
    for index in range(10):
        login = USER_EMAIL.upper() if index % 2 else USER_EMAIL
        assert (await _login(client, login=login, password="wrong")).status_code == 401
    assert (await _login(client, login="Person@Example.com")).status_code == 429


async def test_phone_and_email_have_separate_counters(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], password_hash: str
) -> None:
    await create_user(session_factory, USER_PHONE, password_hash, email=USER_EMAIL)
    for _ in range(10):
        assert (await _login(client, login=USER_PHONE, password="wrong")).status_code == 401
    assert (await _login(client, login=USER_PHONE)).status_code == 429
    assert (await _login(client, login=USER_EMAIL)).status_code == 200


async def test_successful_login_resets_phone_counter(client: AsyncClient, user: User) -> None:
    for _ in range(9):
        assert (await _login(client, password="wrong")).status_code == 401
    assert (await _login(client)).status_code == 200
    for _ in range(9):
        assert (await _login(client, password="wrong")).status_code == 401
