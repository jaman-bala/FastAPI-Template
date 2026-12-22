import uuid
from typing import Annotated, Any, cast

from fastapi import APIRouter, Query, status

from app.api.dependencies import CurrentUser, NoteServiceDep
from app.schemas.common import Page, PageParams
from app.schemas.errors import ErrorResponse
from app.schemas.notes import NoteCreate, NoteResponse, NoteUpdate
from app.services.note_service import NewNote, NoteChanges

router = APIRouter(prefix="/notes", tags=["notes"])

_ERRORS: dict[int, dict[str, Any]] = {
    401: {"description": "Нет токена, он истёк или отозван"},
    404: {
        "description": "Заметка не найдена или принадлежит другому пользователю (`note_not_found`)"
    },
}


def _responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse, **_ERRORS[code]} for code in statuses}


@router.post("", status_code=status.HTTP_201_CREATED, responses=_responses(401))
async def create_note(body: NoteCreate, user: CurrentUser, service: NoteServiceDep) -> NoteResponse:
    note = await service.create(user, NewNote(title=body.title, body=body.body))
    return NoteResponse.model_validate(note)


@router.get("", responses=_responses(401))
async def list_notes(
    params: Annotated[PageParams, Query()], user: CurrentUser, service: NoteServiceDep
) -> Page[NoteResponse]:
    notes, total = await service.list(user, params.limit, params.offset)
    return Page(
        items=[NoteResponse.model_validate(note) for note in notes],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@router.get("/{note_id}", responses=_responses(401, 404))
async def read_note(note_id: uuid.UUID, user: CurrentUser, service: NoteServiceDep) -> NoteResponse:
    return NoteResponse.model_validate(await service.get(user, note_id))


@router.patch("/{note_id}", responses=_responses(401, 404))
async def update_note(
    note_id: uuid.UUID, body: NoteUpdate, user: CurrentUser, service: NoteServiceDep
) -> NoteResponse:
    changes = cast(NoteChanges, body.model_dump(exclude_none=True))
    return NoteResponse.model_validate(await service.update(user, note_id, changes))


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_responses(401, 404))
async def delete_note(note_id: uuid.UUID, user: CurrentUser, service: NoteServiceDep) -> None:
    await service.delete(user, note_id)
