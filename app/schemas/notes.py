import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.base import RequestModel

NoteTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
NoteBody = Annotated[str, Field(max_length=10_000)]


class NoteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    body: str
    created_at: datetime
    updated_at: datetime


class NoteCreate(RequestModel):
    title: NoteTitle
    body: NoteBody = ""


class NoteUpdate(RequestModel):
    """Меняются только присланные поля. В отличие от ProfileUpdate, null не очищает поле,
    а значит «не менять»: у заметки нет полей, которые могут быть пустыми."""

    title: NoteTitle | None = None
    body: NoteBody | None = None
