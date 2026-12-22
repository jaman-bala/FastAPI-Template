"""Интерфейсы, от которых зависят сервисы. Реализации в app/repositories и app/infrastructure."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from app.domain.notes import Note
from app.domain.users import User

# Один текст на любой отказ по токену: причина не подсказывает атакующему, что не так
INVALID_TOKEN_MESSAGE = "Invalid or expired token"  # noqa: S105


class TokenType(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"


@dataclass(frozen=True, slots=True)
class TokenClaims:
    user_id: uuid.UUID
    session_id: str
    jti: str
    type: TokenType


class RotationResult(StrEnum):
    OK = "ok"
    MISSING = "missing"
    REUSED = "reused"


class UserReader(Protocol):
    async def get(self, id: uuid.UUID) -> User | None: ...

    async def get_by_phone(self, phone: str) -> User | None: ...

    async def get_by_login(self, login: str) -> User | None: ...


class UserRepository(UserReader, Protocol):
    async def add(self, entity: User) -> User:
        """Занятый телефон или email -> PhoneAlreadyExistsError, EmailAlreadyExistsError."""
        ...

    async def save(self, entity: User) -> User:
        """Записывает изменения в БД (flush), ошибки уникальности как у add."""
        ...

    async def get_for_update(self, id: uuid.UUID) -> User | None:
        """Читает и блокирует строку до конца транзакции."""
        ...

    async def count(self) -> int: ...

    async def list(self, limit: int, offset: int) -> Sequence[User]: ...


class NoteRepository(Protocol):
    async def get(self, id: uuid.UUID) -> Note | None: ...

    async def add(self, entity: Note) -> Note: ...

    async def save(self, entity: Note) -> Note: ...

    async def delete(self, entity: Note) -> None: ...

    async def list_by_owner(self, owner_id: uuid.UUID, limit: int, offset: int) -> Sequence[Note]:
        """По возрастанию id: это порядок создания (UUIDv7)."""
        ...

    async def count_by_owner(self, owner_id: uuid.UUID) -> int: ...


class TokenCodec(Protocol):
    def encode(self, claims: TokenClaims) -> str: ...

    def decode(self, token: str, expected_type: TokenType) -> TokenClaims:
        """Любая ошибка (подпись, срок, формат, тип) -> AuthenticationError."""
        ...


class SessionStore(Protocol):
    async def create(self, session_id: str, user_id: uuid.UUID, jti: str) -> None: ...

    async def exists(self, session_id: str) -> bool: ...

    async def rotate(
        self, session_id: str, user_id: uuid.UUID, old_jti: str, new_jti: str
    ) -> RotationResult: ...

    async def revoke(self, session_id: str, user_id: uuid.UUID) -> None: ...

    async def revoke_all(self, user_id: uuid.UUID) -> None: ...


class PasswordHasher(Protocol):
    async def hash(self, password: str) -> str: ...

    async def verify(self, password: str, hashed: str | None) -> bool:
        """hashed=None: проверка фиктивного хеша за то же время, результат False."""
        ...


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_seconds: int) -> None:
        """Превышен лимит -> RateLimitedError."""
        ...

    async def reset(self, key: str) -> None: ...


class OtpPurpose(StrEnum):
    """Для чего выдан код: код одной операции не подходит для другой."""

    PASSWORD_RESET = "password_reset"  # noqa: S105


class OtpProvider(Protocol):
    async def send(self, phone: str) -> str:
        """Отправляет код на номер E.164, возвращает токен провайдера для проверки.
        Сбой шлюза -> OtpDeliveryError."""
        ...

    async def verify(self, token: str, code: str) -> bool:
        """False: код неверный или истёк. Сбой шлюза -> OtpDeliveryError."""
        ...


class OtpStore(Protocol):
    async def save(self, purpose: OtpPurpose, phone: str, token: str) -> None:
        """Заменяет прежний токен номера вместе со счётчиком попыток."""
        ...

    async def take_attempt(self, purpose: OtpPurpose, phone: str, max_attempts: int) -> str | None:
        """Атомарно считает попытку. Токен или None, если его нет или попытки кончились
        (тогда токен удаляется)."""
        ...

    async def consume(self, purpose: OtpPurpose, phone: str, token: str) -> bool:
        """Удаляет токен, только если он тот же. True ровно для одного вызова."""
        ...


class FileStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def url(self, key: str) -> str: ...


class ImageProcessor(Protocol):
    async def to_avatar(self, data: bytes) -> bytes: ...
