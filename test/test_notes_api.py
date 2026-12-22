import uuid
from typing import Any

import pytest
from conftest import USER_PASSWORD, create_user
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import UserRole
from app.domain.notes import Note

NOTES_URL = "/api/v1/notes"
LOGIN_URL = "/api/v1/auth/login"

OWNER_PHONE = "+996700000501"
OTHER_PHONE = "+996700000502"

Headers = dict[str, str]
Factory = async_sessionmaker[AsyncSession]


async def _login(client: AsyncClient, login: str) -> dict[str, str]:
    response = await client.post(LOGIN_URL, json={"login": login, "password": USER_PASSWORD})
    assert response.status_code == 200, response.text
    tokens: dict[str, str] = response.json()
    return tokens


def _bearer(tokens: dict[str, str]) -> Headers:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _headers(
    client: AsyncClient,
    factory: Factory,
    password_hash: str,
    phone: str,
    role: UserRole = UserRole.USER,
) -> Headers:
    await create_user(factory, phone, password_hash, role=role)
    return _bearer(await _login(client, phone))


async def _create(
    client: AsyncClient, headers: Headers, title: str = "Title", body: str = "Body"
) -> dict[str, Any]:
    response = await client.post(NOTES_URL, json={"title": title, "body": body}, headers=headers)
    assert response.status_code == 201, response.text
    note: dict[str, Any] = response.json()
    return note


async def _load(factory: Factory, note_id: str) -> Note | None:
    async with factory() as session:
        return await session.get(Note, uuid.UUID(note_id))


async def test_create_note(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)

    response = await client.post(
        NOTES_URL, json={"title": "  Shopping  ", "body": "Milk"}, headers=headers
    )

    assert response.status_code == 201, response.text
    note = response.json()
    assert set(note) == {"id", "title", "body", "created_at", "updated_at"}
    assert (note["title"], note["body"]) == ("Shopping", "Milk")
    stored = await _load(session_factory, note["id"])
    assert stored is not None
    assert (stored.title, stored.body) == ("Shopping", "Milk")


async def test_create_note_body_defaults_to_empty(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)

    response = await client.post(NOTES_URL, json={"title": "Only title"}, headers=headers)

    assert response.status_code == 201, response.text
    assert response.json()["body"] == ""


@pytest.mark.parametrize(
    ("body", "error_type"),
    [
        pytest.param({"title": ""}, "string_too_short", id="empty-title"),
        pytest.param({"title": "   "}, "string_too_short", id="whitespace-title"),
        pytest.param({"title": "x" * 201}, "string_too_long", id="long-title"),
        pytest.param({"title": "ok", "body": "x" * 10_001}, "string_too_long", id="long-body"),
        pytest.param({"title": "ok", "owner_id": str(uuid.uuid4())}, "extra_forbidden", id="extra"),
        pytest.param({"body": "no title"}, "missing", id="missing-title"),
    ],
)
async def test_create_note_validation(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    body: dict[str, Any],
    error_type: str,
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)

    response = await client.post(NOTES_URL, json=body, headers=headers)

    assert response.status_code == 422
    assert response.json()["errors"][0]["type"] == error_type


async def test_list_notes_returns_only_own_in_creation_order(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    owner = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    other = await _headers(client, session_factory, password_hash, OTHER_PHONE)
    created = [await _create(client, owner, title=f"Note {index}") for index in range(3)]
    await _create(client, other, title="Foreign")

    response = await client.get(NOTES_URL, headers=owner)

    assert response.status_code == 200, response.text
    page = response.json()
    assert [item["id"] for item in page["items"]] == [note["id"] for note in created]
    assert (page["total"], page["limit"], page["offset"]) == (3, 20, 0)

    response = await client.get(NOTES_URL, params={"limit": 1, "offset": 1}, headers=owner)

    page = response.json()
    assert [item["id"] for item in page["items"]] == [created[1]["id"]]
    assert (page["total"], page["limit"], page["offset"]) == (3, 1, 1)


async def test_get_own_note(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    note = await _create(client, headers)

    response = await client.get(f"{NOTES_URL}/{note['id']}", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json() == note


async def test_get_foreign_note_is_not_found(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    owner = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    other = await _headers(client, session_factory, password_hash, OTHER_PHONE)
    note = await _create(client, owner)

    response = await client.get(f"{NOTES_URL}/{note['id']}", headers=other)

    assert response.status_code == 404
    assert response.json()["code"] == "note_not_found"


async def test_get_missing_note_is_not_found(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)

    response = await client.get(f"{NOTES_URL}/{uuid.uuid4()}", headers=headers)

    assert response.status_code == 404
    assert response.json()["code"] == "note_not_found"


async def test_patch_changes_only_sent_field(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    note = await _create(client, headers, title="Old", body="Kept")

    response = await client.patch(
        f"{NOTES_URL}/{note['id']}", json={"title": "New"}, headers=headers
    )

    assert response.status_code == 200, response.text
    assert (response.json()["title"], response.json()["body"]) == ("New", "Kept")
    stored = await _load(session_factory, note["id"])
    assert stored is not None
    assert (stored.title, stored.body) == ("New", "Kept")


async def test_patch_null_changes_nothing(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    note = await _create(client, headers, title="Old", body="Kept")

    response = await client.patch(
        f"{NOTES_URL}/{note['id']}", json={"title": None}, headers=headers
    )

    assert response.status_code == 200, response.text
    assert (response.json()["title"], response.json()["body"]) == ("Old", "Kept")


async def test_patch_foreign_note_is_not_found(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    owner = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    other = await _headers(client, session_factory, password_hash, OTHER_PHONE)
    note = await _create(client, owner, title="Old", body="Kept")

    response = await client.patch(
        f"{NOTES_URL}/{note['id']}", json={"title": "Hacked", "body": "Hacked"}, headers=other
    )

    assert response.status_code == 404
    assert response.json()["code"] == "note_not_found"
    stored = await _load(session_factory, note["id"])
    assert stored is not None
    assert (stored.title, stored.body) == ("Old", "Kept")


async def test_delete_own_note(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    headers = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    note = await _create(client, headers)

    response = await client.delete(f"{NOTES_URL}/{note['id']}", headers=headers)

    assert response.status_code == 204, response.text
    after = await client.get(f"{NOTES_URL}/{note['id']}", headers=headers)
    assert after.status_code == 404
    assert await _load(session_factory, note["id"]) is None


async def test_delete_foreign_note_is_not_found(
    client: AsyncClient, session_factory: Factory, password_hash: str
) -> None:
    owner = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    other = await _headers(client, session_factory, password_hash, OTHER_PHONE)
    note = await _create(client, owner)

    response = await client.delete(f"{NOTES_URL}/{note['id']}", headers=other)

    assert response.status_code == 404
    assert response.json()["code"] == "note_not_found"
    assert await _load(session_factory, note["id"]) is not None


@pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.SUPERUSER])
@pytest.mark.parametrize(
    ("method", "body"),
    [("GET", None), ("PATCH", {"title": "Changed"}), ("DELETE", None)],
)
async def test_privileged_roles_do_not_see_foreign_notes(
    client: AsyncClient,
    session_factory: Factory,
    password_hash: str,
    role: UserRole,
    method: str,
    body: dict[str, Any] | None,
) -> None:
    owner = await _headers(client, session_factory, password_hash, OWNER_PHONE)
    privileged = await _headers(client, session_factory, password_hash, OTHER_PHONE, role=role)
    note = await _create(client, owner, title="Old")

    response = await client.request(
        method, f"{NOTES_URL}/{note['id']}", json=body, headers=privileged
    )

    assert response.status_code == 404
    assert response.json()["code"] == "note_not_found"
    stored = await _load(session_factory, note["id"])
    assert stored is not None
    assert stored.title == "Old"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "", {"title": "Title"}),
        ("GET", "", None),
        ("GET", "/{id}", None),
        ("PATCH", "/{id}", {"title": "Title"}),
        ("DELETE", "/{id}", None),
    ],
)
async def test_notes_require_token(
    client: AsyncClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    url = NOTES_URL + path.format(id=uuid.uuid4())

    response = await client.request(method, url, json=body)

    assert response.status_code == 401
