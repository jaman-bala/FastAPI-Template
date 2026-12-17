import uuid
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import ClassVar

from sqlalchemy import func, select
from sqlalchemy.exc import EmulatedDBAPIException, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.base import Base
from app.domain.exceptions import AlreadyExistsError

UNIQUE_VIOLATION = "23505"


class BaseRepository[T: Base]:
    """Обновления и удаления по произвольному фильтру нет: пустой фильтр задел бы всю таблицу."""

    model: type[T]
    unique_errors: ClassVar[Mapping[str, type[AlreadyExistsError]]] = MappingProxyType({})

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, id: uuid.UUID) -> T | None:
        return await self.session.get(self.model, id)

    async def get_for_update(self, id: uuid.UUID) -> T | None:
        """Строка блокируется до конца транзакции. populate_existing: объект мог уже лежать
        в identity map сессии, без него вернулись бы старые значения вместо заблокированных."""
        query = (
            select(self.model)
            .where(self.model.id == id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return await self.session.scalar(query)

    async def add(self, entity: T) -> T:
        self.session.add(entity)
        await self._flush()
        return entity

    async def save(self, entity: T) -> T:
        """Записывает изменения объекта сессии в БД (без commit)."""
        self.session.add(entity)
        await self._flush()
        return entity

    async def list(self, limit: int, offset: int) -> Sequence[T]:
        query = select(self.model).order_by(self.model.id).limit(limit).offset(offset)
        result = await self.session.scalars(query)
        return result.all()

    async def count(self) -> int:
        result = await self.session.scalar(select(func.count()).select_from(self.model))
        return result or 0

    async def delete(self, entity: T) -> None:
        await self.session.delete(entity)
        await self.session.flush()

    async def _flush(self) -> None:
        try:
            await self.session.flush()
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                raise
            error = self.unique_errors.get(_constraint_name(exc) or "", AlreadyExistsError)
            raise error(f"{self.model.__name__} already exists") from exc


def _constraint_name(exc: IntegrityError) -> str | None:
    orig = exc.orig
    driver_error = orig.orig if isinstance(orig, EmulatedDBAPIException) else orig
    name: str | None = getattr(driver_error, "constraint_name", None)
    return name
