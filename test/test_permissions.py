from typing import Annotated

import pytest
from conftest import USER_PASSWORD, create_user
from fastapi import APIRouter, Depends, FastAPI
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies import require
from app.domain.enums import Permission, UserRole
from app.domain.users import User

PHONE = "+996700000010"

router = APIRouter(prefix="/_test/permissions")


@router.get("/view", dependencies=[Depends(require(Permission.USERS_VIEW))])
async def view() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/manage-roles")
async def manage_roles(
    user: Annotated[User, Depends(require(Permission.USERS_MANAGE_ROLES, Permission.USERS_EDIT))],
) -> dict[str, str]:
    return {"id": str(user.id)}


@pytest.fixture(scope="module", autouse=True)
def _routes(app: FastAPI) -> None:
    app.include_router(router)


async def _access_token(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/login", json={"login": PHONE, "password": USER_PASSWORD}
    )
    assert response.status_code == 200, response.text
    token: str = response.json()["access_token"]
    return token


@pytest.mark.parametrize(
    ("role", "view_status", "manage_status"),
    [
        (UserRole.USER, 403, 403),
        (UserRole.ADMIN, 200, 403),
        (UserRole.SUPERUSER, 200, 200),
    ],
)
async def test_require_by_role(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    password_hash: str,
    role: UserRole,
    view_status: int,
    manage_status: int,
) -> None:
    await create_user(session_factory, PHONE, password_hash, role=role)
    headers = {"Authorization": f"Bearer {await _access_token(client)}"}
    view_response = await client.get("/_test/permissions/view", headers=headers)
    manage_response = await client.get("/_test/permissions/manage-roles", headers=headers)
    assert view_response.status_code == view_status
    assert manage_response.status_code == manage_status
    if manage_status == 403:
        assert manage_response.json()["code"] == "permission_denied"


async def test_require_without_token_is_401(client: AsyncClient) -> None:
    assert (await client.get("/_test/permissions/view")).status_code == 401


async def test_role_change_applies_to_existing_token(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], password_hash: str
) -> None:
    user = await create_user(session_factory, PHONE, password_hash)
    headers = {"Authorization": f"Bearer {await _access_token(client)}"}
    assert (await client.get("/_test/permissions/view", headers=headers)).status_code == 403

    async with session_factory.begin() as session:
        await session.execute(update(User).where(User.id == user.id).values(role=UserRole.ADMIN))
    assert (await client.get("/_test/permissions/view", headers=headers)).status_code == 200

    async with session_factory.begin() as session:
        await session.execute(update(User).where(User.id == user.id).values(role=UserRole.USER))
    assert (await client.get("/_test/permissions/view", headers=headers)).status_code == 403
