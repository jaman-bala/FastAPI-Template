"""Только то, что неудобно проверять через HTTP. Остальное в test_notes_api.py."""

import logging
import uuid
from collections.abc import Sequence

import pytest

from app.core.logging import configure_logging
from app.domain.enums import UserRole
from app.domain.notes import Note
from app.domain.users import User
from app.services.note_service import NewNote, NoteService

TITLE = "Secret title"
BODY = "Secret body"
NEW_TITLE = "Another secret title"


class FakeNotes:
    def __init__(self) -> None:
        self.by_id: dict[uuid.UUID, Note] = {}

    async def get(self, id: uuid.UUID) -> Note | None:
        return self.by_id.get(id)

    async def add(self, entity: Note) -> Note:
        entity.id = uuid.uuid4()
        self.by_id[entity.id] = entity
        return entity

    async def save(self, entity: Note) -> Note:
        return entity

    async def delete(self, entity: Note) -> None:
        del self.by_id[entity.id]

    async def list_by_owner(self, owner_id: uuid.UUID, limit: int, offset: int) -> Sequence[Note]:
        notes = [note for note in self.by_id.values() if note.owner_id == owner_id]
        return notes[offset : offset + limit]

    async def count_by_owner(self, owner_id: uuid.UUID) -> int:
        return sum(1 for note in self.by_id.values() if note.owner_id == owner_id)


@pytest.fixture
def _logging() -> None:
    # Как в test_user_service.py: configure_logging заменяет обработчики корневого логгера,
    # поэтому вызывается до того, как caplog добавит свой
    configure_logging("test")


@pytest.mark.usefixtures("_logging")
async def test_audit_log_has_ids_but_no_note_text(caplog: pytest.LogCaptureFixture) -> None:
    service = NoteService(notes=FakeNotes())
    owner = User(id=uuid.uuid4(), phone="+996700000601", hashed_password="x", role=UserRole.USER)
    with caplog.at_level(logging.INFO, logger="app.services.note_service"):
        note = await service.create(owner, NewNote(title=TITLE, body=BODY))
        await service.update(owner, note.id, {"title": NEW_TITLE, "body": BODY})
        await service.delete(owner, note.id)

    events = [record.msg for record in caplog.records if isinstance(record.msg, dict)]
    assert [event["event"] for event in events] == ["note_created", "note_updated", "note_deleted"]
    assert all(event["user_id"] == str(owner.id) for event in events)
    assert all(event["note_id"] == str(note.id) for event in events)
    assert events[1]["fields"] == ["body", "title"]

    logged = repr(events)
    for secret in (TITLE, BODY, NEW_TITLE):
        assert secret not in logged
