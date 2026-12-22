import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypedDict

import structlog

from app.domain.exceptions import NoteNotFoundError
from app.domain.notes import Note
from app.domain.users import User
from app.services.ports import NoteRepository

logger = structlog.get_logger(__name__)

NOTE_NOT_FOUND_MESSAGE = "Note not found"


@dataclass(frozen=True, slots=True)
class NewNote:
    title: str
    body: str = ""


class NoteChanges(TypedDict, total=False):
    title: str
    body: str


class NoteService:
    def __init__(self, notes: NoteRepository) -> None:
        self._notes = notes

    async def create(self, owner: User, new_note: NewNote) -> Note:
        note = await self._notes.save(
            Note(owner_id=owner.id, title=new_note.title, body=new_note.body)
        )
        logger.info("note_created", user_id=str(owner.id), note_id=str(note.id))
        return note

    async def list(self, owner: User, limit: int, offset: int) -> tuple[Sequence[Note], int]:
        notes = await self._notes.list_by_owner(owner.id, limit, offset)
        return notes, await self._notes.count_by_owner(owner.id)

    async def get(self, owner: User, id: uuid.UUID) -> Note:
        return await self._owned(owner, id)

    async def update(self, owner: User, id: uuid.UUID, changes: NoteChanges) -> Note:
        note = await self._owned(owner, id)
        if "title" in changes:
            note.title = changes["title"]
        if "body" in changes:
            note.body = changes["body"]
        await self._notes.save(note)
        logger.info(
            "note_updated", user_id=str(owner.id), note_id=str(note.id), fields=sorted(changes)
        )
        return note

    async def delete(self, owner: User, id: uuid.UUID) -> None:
        note = await self._owned(owner, id)
        await self._notes.delete(note)
        logger.info("note_deleted", user_id=str(owner.id), note_id=str(note.id))

    async def _owned(self, owner: User, id: uuid.UUID) -> Note:
        note = await self._notes.get(id)
        # Чужая заметка - 404, а не 403: иначе по ответу можно узнать, что такой id существует.
        # Правило одно для всех ролей, админ и суперюзер чужие заметки тоже не видят
        if note is None or note.owner_id != owner.id:
            raise NoteNotFoundError(NOTE_NOT_FOUND_MESSAGE)
        return note
