import uuid
from collections.abc import Sequence

from sqlalchemy import func, select

from app.domain.notes import Note
from app.repositories.base import BaseRepository


class SqlNoteRepository(BaseRepository[Note]):
    model = Note

    async def list_by_owner(self, owner_id: uuid.UUID, limit: int, offset: int) -> Sequence[Note]:
        query = (
            select(Note)
            .where(Note.owner_id == owner_id)
            .order_by(Note.id)
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.scalars(query)
        return result.all()

    async def count_by_owner(self, owner_id: uuid.UUID) -> int:
        query = select(func.count()).select_from(Note).where(Note.owner_id == owner_id)
        result = await self.session.scalar(query)
        return result or 0
