"""Только то, что неудобно проверять через HTTP. Остальное в test_users_api.py."""

import logging
import uuid
from collections.abc import Sequence
from unittest.mock import AsyncMock

import pytest

from app.core.logging import configure_logging
from app.domain.enums import UserRole
from app.domain.exceptions import LoginRequiredError
from app.domain.users import User
from app.services.auth_service import LoginLimits
from app.services.user_service import NewUser, UserService

PASSWORD = "correct-horse-battery-staple"
NEW_PASSWORD = "another-long-passphrase-42"
SUPERUSER_PHONE = "+996700000301"
USER_PHONE = "+996700000302"
NEW_PHONE = "+996700000303"
EMAIL = "person@example.com"
NEW_EMAIL = "other.person@example.com"


class FakeUsers:
    def __init__(self) -> None:
        self.by_id: dict[uuid.UUID, User] = {}

    async def get(self, id: uuid.UUID) -> User | None:
        return self.by_id.get(id)

    async def get_by_phone(self, phone: str) -> User | None:
        return next((user for user in self.by_id.values() if user.phone == phone), None)

    async def get_by_login(self, login: str) -> User | None:
        users = self.by_id.values()
        return next((user for user in users if login in (user.phone, user.email)), None)

    async def add(self, entity: User) -> User:
        entity.id = uuid.uuid4()
        self.by_id[entity.id] = entity
        return entity

    async def save(self, entity: User) -> User:
        return entity

    async def get_for_update(self, id: uuid.UUID) -> User | None:
        return self.by_id.get(id)

    async def count(self) -> int:
        return len(self.by_id)

    async def list(self, limit: int, offset: int) -> Sequence[User]:
        return list(self.by_id.values())[offset : offset + limit]


class FakeHasher:
    async def hash(self, password: str) -> str:
        return f"hashed:{password}"

    async def verify(self, password: str, hashed: str | None) -> bool:
        return hashed == f"hashed:{password}"


def _service() -> UserService:
    return UserService(
        users=FakeUsers(),
        sessions=AsyncMock(),
        passwords=FakeHasher(),
        limiter=AsyncMock(),
        limits=LoginLimits(per_account=10, per_ip=50, window_seconds=900),
    )


def test_new_user_repr_hides_password() -> None:
    assert PASSWORD not in repr(NewUser(password=PASSWORD, phone=USER_PHONE))


@pytest.fixture
def _logging() -> None:
    # События structlog попадают в caplog через stdlib только после настройки логирования.
    # В фикстуре, а не в тесте: configure_logging заменяет обработчики корневого логгера,
    # и обработчик caplog, добавленный к началу теста, пропал бы
    configure_logging("test")


@pytest.mark.usefixtures("_logging")
async def test_audit_log_has_no_personal_data(caplog: pytest.LogCaptureFixture) -> None:
    service = _service()
    with caplog.at_level(logging.INFO, logger="app.services.user_service"):
        superuser = await service.create_superuser(SUPERUSER_PHONE, PASSWORD)
        user = await service.create(
            superuser, NewUser(password=PASSWORD, phone=USER_PHONE, email=EMAIL, first_name="Ann")
        )
        await service.update(
            superuser, user.id, {"phone": NEW_PHONE, "email": NEW_EMAIL, "first_name": "Bob"}
        )
        await service.set_password(superuser, user.id, NEW_PASSWORD)
        await service.set_status(superuser, user.id, is_active=False)
        await service.set_role(superuser, user.id, UserRole.ADMIN)
        await service.change_password(superuser, PASSWORD, NEW_PASSWORD)

    events = [record.msg for record in caplog.records if isinstance(record.msg, dict)]
    assert [event["event"] for event in events] == [
        "user_created",
        "user_created",
        "user_updated",
        "user_password_set",
        "user_status_changed",
        "user_role_changed",
        "user_password_changed",
    ]
    assert events[2]["fields"] == ["email", "first_name", "phone"]
    assert events[4]["is_active"] is False
    assert events[5]["role"] == "admin"
    assert all(event["user_id"] for event in events)
    assert events[1]["actor_id"] == str(superuser.id)

    logged = repr(events)
    for secret in (
        SUPERUSER_PHONE,
        USER_PHONE,
        NEW_PHONE,
        USER_PHONE.removeprefix("+"),
        EMAIL,
        NEW_EMAIL,
        PASSWORD,
        NEW_PASSWORD,
        "hashed:",
        "Ann",
        "Bob",
    ):
        assert secret not in logged


async def test_create_superuser_by_email() -> None:
    user = await _service().create_superuser(EMAIL, PASSWORD)
    assert (user.phone, user.email, user.role) == (None, EMAIL, UserRole.SUPERUSER)


async def test_create_without_login_is_rejected() -> None:
    service = _service()
    superuser = await service.create_superuser(SUPERUSER_PHONE, PASSWORD)
    with pytest.raises(LoginRequiredError):
        await service.create(superuser, NewUser(password=PASSWORD))
